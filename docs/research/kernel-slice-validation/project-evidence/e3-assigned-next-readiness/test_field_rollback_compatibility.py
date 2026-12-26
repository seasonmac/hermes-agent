"""Exercise a strict predecessor reuse check on disposable controller snapshots."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integration"))
from test_private_field_admission import field


PRED = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
OTHER_PRED = "4f21b4e69f41bff64eb81ef56cdfb1075188c7cbad98860f15cec3e19eeb7c99"


def snapshot(field, path, *, version=5, statements=()):
    with closing(sqlite3.connect(field.config["database"])) as original, closing(sqlite3.connect(path)) as saved:
        original.backup(saved)
        saved.execute("PRAGMA journal_mode=DELETE")
        with saved:
            if version == 5:
                saved.execute("ALTER TABLE bindings DROP COLUMN submission_principal")
                saved.execute("PRAGMA user_version=5")
            for statement in statements:
                saved.execute(statement)
    path.chmod(0o400)
    return path, sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def scope(tmp_path, field):
    policy = field.policy["field_admission_v1"]
    value = {"schema": "hermes-e3-rollback-field-scope-v1", "field_plan_sha256": policy["field_plan_sha256"],
             "windows": {label: row["mission"] for label, row in policy["windows"].items()}}
    path = tmp_path / "independent-scope.json"
    path.write_text(json.dumps(value))
    path.chmod(0o400)
    return path, sha256(path.read_bytes()).hexdigest()


def check(before, current, scope, predecessor=PRED):
    from field_rollback_compatibility import verify_rollback_compatibility

    try:
        return verify_rollback_compatibility(before=before, current=current, predecessor_release_sha256=predecessor,
                                             field_scope=scope)
    finally:
        assert all(sha256(path.read_bytes()).hexdigest() == pin for path, pin in (before, current))


def release(field, state="released"):
    prepared = field.arm("A")
    if state == "armed":
        return
    field.sender_ack(prepared)
    field.bridge.inbound("mac", field.packet(prepared))
    if state == "held":
        return
    field.record_sender(prepared)
    field.release("A")


@pytest.mark.parametrize("predecessor", [PRED, OTHER_PRED])
def test_known_v5_can_reuse_unchanged_ledger_with_no_field_work(tmp_path, field, scope, predecessor):
    before = snapshot(field, tmp_path / "legacy.sqlite", statements=("DROP TABLE private_field_admissions",))
    current = snapshot(field, tmp_path / "empty-candidate.sqlite")
    result = check(before, current, scope, predecessor)
    assert result == {"predecessor_release_sha256": predecessor, "schema_version": 5, "settled_field_jobs": 0,
                      "before_sha256": before[1], "current_sha256": current[1], "field_scope_sha256": scope[1]}


def test_independent_scope_pin_is_required_even_for_an_empty_ledger(tmp_path, field, scope):
    before = snapshot(field, tmp_path / "before.sqlite")
    current = snapshot(field, tmp_path / "current.sqlite")
    with pytest.raises(ValueError, match="pinned file differs"):
        check(before, current, (scope[0], "0" * 64))


@pytest.mark.parametrize("state", ["armed", "held", "released"])
def test_predecessor_can_never_take_over_unsettled_field_projection_or_job(tmp_path, field, scope, state):
    before = snapshot(field, tmp_path / "before.sqlite")
    release(field, state)
    current = snapshot(field, tmp_path / "current.sqlite")
    with pytest.raises(ValueError, match="nonterminal_field_rollback"):
        check(before, current, scope)


@pytest.mark.parametrize("remove", ["DROP TABLE private_field_admissions", "DELETE FROM private_field_admissions"])
def test_genuine_held_job_without_its_gate_cannot_be_taken_over(tmp_path, field, scope, remove):
    before = snapshot(field, tmp_path / "before.sqlite", statements=("DROP TABLE private_field_admissions",))
    release(field, "held")
    current = snapshot(field, tmp_path / "current.sqlite", statements=(remove,))
    with pytest.raises(ValueError, match="field_rollback_gate_missing"):
        check(before, current, scope)


@pytest.mark.parametrize("damage", ["schema", "schema_disguised", "unknown_runtime", "unknown_field_table", "lost_gate"])
def test_version_authority_and_unknown_or_lost_field_state_fail_closed(tmp_path, field, scope, damage):
    release(field)
    field.bridge.process("field-window-A", lambda *_: dict(body="result", native_session_id="s",
                         native_turn_id="t", evidence_sha256="a" * 64), lambda _: "om_originalreply")
    before = snapshot(field, tmp_path / "before.sqlite")
    changes = {"schema_disguised": ("PRAGMA user_version=5",),
               "unknown_field_table": ("CREATE TABLE private_field_mystery(mission TEXT)",),
               "lost_gate": ("DROP TABLE private_field_admissions",)}
    current = snapshot(field, tmp_path / "current.sqlite", version=6 if damage.startswith("schema") else 5,
                       statements=changes.get(damage, ()))
    with pytest.raises(ValueError):
        check(before, current, scope, "0" * 64 if damage == "unknown_runtime" else PRED)


@pytest.mark.parametrize("damage", [None, "missing-reply-event", "bare-blocked", "changed-proof", "wrong-reply",
                                    "policy-drift", "wrong-plan", "missing-native", "failed-result", "reordered"])
def test_terminal_field_work_requires_auditable_original_receipt(tmp_path, field, scope, damage):
    before = snapshot(field, tmp_path / "before.sqlite")
    release(field)
    if damage != "bare-blocked":
        additions = {"planner_failure": True} if damage == "failed-result" else {}
        field.bridge.process("field-window-A", lambda *_: dict(body="done", native_session_id="s", native_turn_id="t",
                             evidence_sha256="a" * 64, **additions), lambda _: "om_originalreply")
    changes = {
        "missing-reply-event": ("DELETE FROM journal WHERE event='private_group_reply_delivered'",),
        "bare-blocked": ("UPDATE private_group_jobs SET retry_at=-1",),
        "changed-proof": ("UPDATE private_field_admissions SET proof='{}'",),
        "wrong-reply": ("UPDATE private_group_jobs SET reply_id='om_foreign'",),
        "policy-drift": ("UPDATE private_field_admissions SET window_policy=json_set(window_policy,'$.budget',2)",),
        "wrong-plan": ("UPDATE private_field_admissions SET window_policy=json_set(window_policy,'$.field_plan_sha256','"
                       + "0" * 64 + "')",),
        "missing-native": ("DELETE FROM journal WHERE event='feishu_native_result'",),
        "reordered": (
            "UPDATE journal SET seq=-seq WHERE event='terminal'",
            "UPDATE journal SET seq=seq-1 WHERE event='feishu_native_result'",
            "UPDATE journal SET seq=1-seq WHERE event='terminal'",
        ),
    }
    current = snapshot(field, tmp_path / "current.sqlite", statements=changes.get(damage, ()))
    if damage is None:
        assert check(before, current, scope)["settled_field_jobs"] == 1
    else:
        with pytest.raises(ValueError):
            check(before, current, scope)


def test_permanently_blocked_job_is_still_ineligible_for_v5_reuse(tmp_path, field, scope, monkeypatch):
    import private_feishu_service

    before = snapshot(field, tmp_path / "before.sqlite")
    release(field)

    class StopAfterOnePoll:
        def clear(self):
            pass

        def wait(self, _):
            raise StopIteration

    def failed_work(*_):
        raise ValueError("synthetic original branch blocked")

    field.bridge.wake = StopAfterOnePoll()
    monkeypatch.setattr(private_feishu_service, "run_private", failed_work)
    with pytest.raises(StopIteration):
        field.bridge.serve_jobs(lambda _: pytest.fail("blocked field work sent a reply"))
    current = snapshot(field, tmp_path / "current.sqlite")
    with pytest.raises(ValueError, match="nonterminal_field_rollback"):
        check(before, current, scope)
