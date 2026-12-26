"""Exercise the cutover verifier with normal Bridge dispatch and result handling."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import time

import pytest


def sealed(path):
    path.chmod(0o600)
    return path, sha256(path.read_bytes()).hexdigest()


def backup(config, path):
    with closing(sqlite3.connect(config["database"])) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    return sealed(path)


@pytest.fixture
def continuation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "integration"))
    from collab_runtime import feishu_bridge
    from collab_runtime.store import digest
    from test_private_feishu_service import setup

    config, _ = setup(tmp_path)
    bridge = feishu_bridge.Bridge(config)
    mission, trigger, nonce = "legacy-original", "om_original", "0123456789abcdef"

    def deliver(source, node, platform_id, projection):
        bridge.project(source, {"projection_id": projection["projection_id"], "message_id": platform_id,
                                "chat_id": projection["chat_id"]})
        receiver = config["nodes"][node]
        return bridge.inbound(node, dict(message_id=platform_id, text=projection["text"], parent_id=None,
                                         chat_id=receiver["chat_id"], receiving_app_id=receiver["app_id"],
                                         sender_id=config["nodes"][source]["app_id"], sender_type="app",
                                         mentions=receiver["self_ids"], delivery_nonce=nonce))

    def result(node, turn, message, kind):
        return dict(chat_id=config["nodes"][node]["chat_id"], attempt_id=turn["attempt_id"], kind=kind,
                    body="Synthetic retained result", trigger_message_id=message,
                    native_session_id=f"session-{node}", native_turn_id=f"turn-{message}")

    start = bridge.prepare_start(mission, "Original test continuation", policy="one_round", budget=15000, reserve=5000)
    lead = deliver("ubuntu", "mac", "om_seed", start)
    request = bridge.result("mac", result("mac", lead, "om_seed", "request"))["projection"]
    peer = deliver("mac", "ubuntu", "om_request", request)
    reply = bridge.result("ubuntu", result("ubuntu", peer, "om_request", "reply"))["projection"]
    old = deliver("ubuntu", "mac", trigger, reply)
    completion = result("mac", old, trigger, "complete")
    with bridge.kernel.store.transaction(write=False) as db:
        roster = sha256(db.execute("SELECT scope FROM feishu_binding").fetchone()[0].encode()).hexdigest()
    before = backup(config, tmp_path / "before.sqlite")
    accepted = time.time_ns()
    assert bridge.result("mac", completion) == {"projection": None}
    cutoff = time.time_ns()
    return dict(config=config, before=before, completion=completion, mission=mission, roster_sha256=roster,
                attempt=old["attempt_id"], trigger=trigger, node="mac", accepted=accepted,
                cutoff=cutoff, digest=digest, source=Path(feishu_bridge.__file__).resolve().parent)


def verify(case, after, *, evidence=None):
    from field_legacy_cutover_guard import runtime_source_pin, verify_legacy_cutover

    def resolver(**identity):
        assert identity == {k: case[k] for k in ("mission", "attempt", "trigger", "node", "roster_sha256")}
        return case["completion"]

    return verify_legacy_cutover(
        before=case["before"], after=after, contract=case["config"], runtime=(case["source"], runtime_source_pin(case["source"])),
        accepted_at_ns=case["accepted"], accepted_interval_ns=(case["accepted"], case["cutoff"]),
        resolve_original=evidence or resolver,
        **{k: case[k] for k in ("mission", "attempt", "trigger", "node", "roster_sha256")},
    )


def test_exact_normal_completion_and_duplicate_are_the_only_allowed_delta(continuation, tmp_path):
    case = continuation
    after = backup(case["config"], tmp_path / "after.sqlite")
    verdict = verify(case, after)
    assert verdict["status"] == "exact_original_completion"
    assert verdict["held_units"] == 5000 and verdict["duplicate_idempotent"] is True
    assert verdict["receipt_sha256"] == case["digest"](case["completion"])
    assert sealed(case["before"][0]) == case["before"] and sealed(after[0]) == after


@pytest.mark.parametrize("change", ["usage", "projection", "foreign_attempt", "extra_journal", "clock", "missing_native", "foreign_receipt"])
def test_cutover_refuses_unproven_or_additional_changes(continuation, tmp_path, change):
    case = continuation
    statements = {
        "usage": ("INSERT INTO usage VALUES(?,?,1,0)", (case["attempt"], "unproved-use")),
        "projection": ("UPDATE feishu_projections SET body='edited' WHERE rowid=1", ()),
        "foreign_attempt": ("UPDATE attempts SET reserve=4999 WHERE id<>?", (case["attempt"],)),
        "extra_journal": ("INSERT INTO journal(mission,event,subject,details,recorded_at_ns) VALUES(?,?,?,?,?)",
                          (case["mission"], "extra", case["attempt"], "{}", case["cutoff"])),
        "clock": ("UPDATE journal SET recorded_at_ns=1 WHERE seq=(SELECT max(seq) FROM journal)", ()),
    }
    evidence = None
    if change in statements:
        with closing(sqlite3.connect(case["config"]["database"])) as db, db:
            db.execute(*statements[change])
    elif change == "missing_native":
        evidence = lambda **_: None
    elif change == "foreign_receipt":
        foreign = dict(case["completion"], trigger_message_id="om_wrong")
        evidence = lambda **_: foreign
    after = backup(case["config"], tmp_path / "after.sqlite")
    with pytest.raises(ValueError):
        verify(case, after, evidence=evidence)
