"""Verify one retained legacy receipt across isolated controller cutover."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import time

import pytest

from test_field_legacy_cutover_guard import backup, continuation, sealed


_BASE = "a" * 64
_CANDIDATE = "b" * 64


@pytest.fixture
def cutover(continuation, tmp_path):
    from mission_feishu_gateway import GatewayBridge

    case = continuation
    original = case["completion"]
    attempt, trigger = case["attempt"], case["trigger"]
    config = case["config"]
    controller = Path(config["database"])
    candidate_after = backup(config, tmp_path / "candidate-completed.sqlite")
    # Reset this synthetic ledger to the original archived claim for recovery
    # tests. The operator under test always receives separately sealed copies.
    with closing(sqlite3.connect(case["before"][0])) as source, closing(sqlite3.connect(controller)) as target:
        source.backup(target)
        request, projection, body = target.execute(
            """SELECT t.request_id,p.id,p.body FROM feishu_turns t JOIN feishu_projections p
                   ON p.mission=t.mission AND p.kind='reply' AND p.platform_message=t.trigger
               WHERE t.attempt=?""",
            (attempt,),
        ).fetchone()
    receiver = config["nodes"]["mac"]
    packet = dict(message_id=trigger, text=f"[MissionBridge {projection}]\n{body}", parent_id=None,
                  chat_id=receiver["chat_id"], receiving_app_id=receiver["app_id"],
                  sender_id=config["nodes"]["ubuntu"]["app_id"], sender_type="app",
                  sender_callback_id="callback-bot", mentions=receiver["self_ids"])
    envelope = dict(header={"app_id": receiver["app_id"], "event_type": "im.message.receive_v1"},
                    event={"sender": {"sender_type": "app", "sender_id": {"open_id": "callback-bot"}},
                           "message": {"chat_type": "group", "message_type": "text", "message_id": trigger,
                                       "chat_id": packet["chat_id"],
                                       "content": json.dumps({"text": "@_user_1 " + packet["text"]}),
                                       "mentions": [{"key": "@_user_1", "id": {"open_id": packet["mentions"][0]}}]}})
    def reject_io(*args, **kwargs):
        pytest.fail("the retained gateway fixture cannot send or call the controller")

    native = GatewayBridge(tmp_path, {"chat_id": packet["chat_id"]}, api=reject_io, send=reject_io)
    with native.db() as db:
        db.execute("INSERT INTO observed VALUES(?,?,?,?,1)",
                   (trigger, json.dumps(packet), "0123456789abcdef", json.dumps(envelope)))
        db.execute("""INSERT INTO turns(trigger,attempt,kind,request_id,native_session,native_turn,result)
                      VALUES(?,?,?,?,?,?,?)""",
                   (trigger, attempt, "continue", request, original["native_session_id"],
                    original["native_turn_id"], json.dumps(original)))
    native_evidence = sealed(native.path)
    identity = {key: case[key] for key in ("mission", "attempt", "trigger", "node", "roster_sha256")}
    return case, controller.stat(), identity, native_evidence, candidate_after


def _history(cutover, *, evidence=None):
    from field_cutover_history import CutoverHistory, LedgerSnapshot
    from field_legacy_cutover_guard import runtime_source_pin

    case, ledger, identity, native_evidence, candidate_after = cutover
    runtime = case["source"], runtime_source_pin(case["source"])
    history = CutoverHistory(contract=case["config"], runtimes={_BASE: runtime, _CANDIDATE: runtime},
                             identity=identity, read_original_gateway=evidence or (lambda: native_evidence))
    before = LedgerSnapshot(case["before"], ledger.st_dev, ledger.st_ino, _BASE, case["accepted"] - 1)
    after = LedgerSnapshot(candidate_after, ledger.st_dev, ledger.st_ino, _CANDIDATE, case["cutoff"])
    return history, before, after


def test_unchanged_then_exact_completion_across_cutover(cutover):
    history, before, after = _history(cutover)
    still = replace(before, observed_at_ns=after.observed_at_ns, release=_CANDIDATE)
    unchanged = history.classify(before, still)
    assert unchanged.status == "unchanged" and unchanged.snapshot == still
    verdict = history.classify(before, after)
    assert verdict.status == "exact_original_completion" and verdict.snapshot == after
    assert verdict.receipt_sha256 == cutover[0]["digest"](cutover[0]["completion"])
    assert sealed(before.reference[0]) == before.reference
    assert sealed(after.reference[0]) == after.reference


def test_history_must_bind_the_approved_config_and_both_package_paths(cutover):
    history, _, _ = _history(cutover)
    case, _, identity, native_evidence, _ = cutover
    packages = {_BASE: case["source"], _CANDIDATE: case["source"]}
    history.check_binding(case["config"], packages)
    leaked_identity = history.identity
    leaked_identity["attempt"] = "foreign"
    assert history.identity == identity
    assert history.read_original_gateway() == native_evidence
    with pytest.raises(ValueError, match="config"):
        history.check_binding(dict(case["config"], lead="ubuntu"), packages)
    with pytest.raises(ValueError, match="package"):
        history.check_binding(case["config"], dict(packages, **{_CANDIDATE: case["source"].parent}))


@pytest.mark.parametrize("change", ["lineage", "window", "release", "missing-receipt", "unrelated", "seal"])
def test_unexplained_or_out_of_window_history_fails_closed(cutover, change):
    history, before, after = _history(cutover, evidence=(lambda: None) if change == "missing-receipt" else None)
    if change == "lineage":
        after = replace(after, inode=before.inode + 1)
    elif change == "window":
        before = replace(before, observed_at_ns=after.observed_at_ns)
    elif change == "release":
        after = replace(after, release="c" * 64)
    elif change == "unrelated":
        with closing(sqlite3.connect(after.reference[0])) as db, db:
            db.execute("UPDATE attempts SET reserve=4999 WHERE id<>?", (cutover[2]["attempt"],))
        after = replace(after, reference=sealed(after.reference[0]))
    elif change == "seal":
        before = replace(before, reference=(before.reference[0], "0" * 64))
    with pytest.raises(ValueError):
        history.classify(before, after)


@pytest.mark.parametrize("commit", [True, False])
def test_recovery_with_lost_ack_proves_delta_once_or_fails_closed(cutover, tmp_path, commit):
    from collab_runtime.feishu_bridge import Bridge
    from field_legacy_delivery import LegacyResultRoute

    case, _, identity, native_evidence, _ = cutover
    history, before, _ = _history(cutover, evidence=lambda: pytest.fail("explicitly pinned gateway was replaced"))
    current = replace(before, observed_at_ns=time.time_ns(), release=_CANDIDATE)
    bridge = Bridge(case["config"])
    calls = []

    def post(operation, receipt):
        assert operation == "result" and receipt == case["completion"]
        calls.append(operation)
        if commit:
            assert bridge.result("mac", receipt) == {"projection": None}
        raise ConnectionError("the listener did not send an acknowledgement")

    route = LegacyResultRoute("mac", identity["roster_sha256"], post)

    def capture():
        return replace(current, reference=backup(case["config"], tmp_path / "recovery.sqlite"),
                       observed_at_ns=time.time_ns())

    if commit:
        assert history.recover(before, current, capture_current=capture, route=route,
                               gateway=native_evidence).status == "exact_original_completion"
    else:
        with pytest.raises(ValueError, match="unconfirmed"):
            history.recover(before, current, capture_current=capture, route=route, gateway=native_evidence)
    with pytest.raises(ValueError, match="already attempted"):
        history.recover(before, current, capture_current=capture, route=route)
    assert calls == ["result"]


def test_recovery_requires_same_release_after_the_send(cutover, tmp_path):
    from collab_runtime.feishu_bridge import Bridge
    from field_legacy_delivery import LegacyResultRoute

    case, _, identity, _, _ = cutover
    history, before, _ = _history(cutover)
    current = replace(before, observed_at_ns=time.time_ns(), release=_CANDIDATE)
    bridge = Bridge(case["config"])
    route = LegacyResultRoute("mac", identity["roster_sha256"], lambda _, receipt: bridge.result("mac", receipt))

    def capture():
        return replace(current, reference=backup(case["config"], tmp_path / "recovery.sqlite"),
                       release=_BASE, observed_at_ns=time.time_ns())

    with pytest.raises(ValueError, match="release"):
        history.recover(before, current, capture_current=capture, route=route)
