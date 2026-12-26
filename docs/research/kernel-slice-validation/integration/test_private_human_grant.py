"""Local administrator admission for a single native Feishu goal."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from threading import Barrier

import pytest
from collab_runtime.store import Rejected, digest
from private_feishu_service import PrivateBridge, main
from test_private_feishu_service import event, setup


GOAL = "Investigate one private mobile application opportunity."


def issue(tmp_path, monkeypatch, capsys):
    config, private = setup(tmp_path)
    config["nodes"]["mac"]["operator_ids"] = []
    args = ["private_feishu_service.py"]
    for flag, name, contents in [("--config", "controller.json", config), ("--private-config", "service.json", private)]:
        path = tmp_path / name
        path.write_text(json.dumps(contents))
        path.chmod(0o600)
        args.extend([flag, str(path)])
    monkeypatch.setattr(sys, "argv", [*args, "issue-goal", "--goal", GOAL, "--ttl-seconds", "900"])
    main()
    ticket = json.loads(capsys.readouterr().out)
    return PrivateBridge(config, private), ticket["mission"], config, private


def test_scoped_goal_rejects_other_inputs_then_binds_first_concurrent_human(tmp_path, monkeypatch, capsys):
    bridge, mission, config, private = issue(tmp_path, monkeypatch, capsys)
    command = f"[Mission {mission}] {GOAL}"
    for bad in [
        event(f"[Mission {mission}] Other objective"),
        event("[Mission private-other] " + GOAL),
        event(command, sender_type="app"),
        event(command, mentions=["other"]),
        event(command, receiving_app_id="other"),
        event(command, chat_id="other"),
    ]:
        assert bridge.inbound("mac", bad)["action"] in ("ignore", "pass")
    with pytest.raises(Rejected, match="unsafe_directed_output"):
        bridge.inbound("mac", event(command, directed_output_safe=False))
    (tmp_path / "state" / mission).mkdir()
    with pytest.raises(Rejected, match="private_state_directory_already_exists"):
        bridge.inbound("mac", event(command))
    (tmp_path / "state" / mission).rmdir()
    callbacks = [event(command, sender_id=f"human-{i}", message_id=f"om_user{i}") for i in range(2)]
    barrier = Barrier(2)

    def receive(packet):
        barrier.wait(timeout=5)
        return bridge.inbound("mac", packet)["action"]

    with ThreadPoolExecutor(2) as workers:
        actions = list(workers.map(receive, callbacks))
    assert sorted(actions) == ["ignore", "private_queued"]
    winner = callbacks[actions.index("private_queued")]
    reopened = PrivateBridge(config, private)
    assert reopened.inbound("mac", winner)["action"] == "private_queued"
    assert reopened.inbound("mac", dict(winner, sender_id="other"))["action"] == "ignore"
    assert reopened.inbound("mac", dict(winner, message_id="om_other"))["action"] == "ignore"
    assert reopened.nodes["mac"]["operator_ids"] == []
    with reopened.kernel.store.transaction(write=False) as db:
        job = db.execute("SELECT * FROM private_group_jobs").fetchone()
        assert job["trigger"] == winner["message_id"]
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
        entry = db.execute("SELECT * FROM journal WHERE event='private_human_grant_consumed'").fetchone()
        assert entry["subject"] == job["attempt"]
        assert json.loads(entry["details"])["sender_sha256"] == digest(winner["sender_id"])
    path = Path(private["template"])
    path.write_text(json.dumps({"lead": "mac", "slots": 2}))
    reopened = PrivateBridge(config, private)
    deliveries = []

    def finish(state, contract):
        assert contract == {"mission": mission, "goal": GOAL, "slots": 8, "lead": "mac"}
        return dict(body="Private review ended.", native_turn_id="t", native_session_id="s", evidence_sha256="b"*64)

    reopened.process(mission, finish, lambda data: deliveries.append(data) or "om_done")
    assert deliveries[0]["trigger"] == winner["message_id"]
    assert reopened.inbound("mac", winner)["action"] == "ignore"
    reopened.process(mission, lambda *_: pytest.fail("unexpected duplicate dispatch"), lambda *_: pytest.fail("duplicate reply"))


def test_expired_grant_never_admits_or_creates_a_group_job(tmp_path, monkeypatch, capsys):
    import time

    bridge, mission, _, _ = issue(tmp_path, monkeypatch, capsys)
    stamp = time.time() + 901
    monkeypatch.setattr(time, "time", lambda: stamp)
    assert bridge.inbound("mac", event(f"[Mission {mission}] {GOAL}")) == {"action": "ignore"}
    with bridge.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM private_group_jobs").fetchone()[0] == 0


def test_ticket_keeps_issued_private_scope_after_service_template_and_prefix_change(tmp_path, monkeypatch, capsys):
    bridge, mission, config, private = issue(tmp_path, monkeypatch, capsys)
    Path(private["template"]).write_text(json.dumps({"lead": "mac", "slots": 2}))
    changed = PrivateBridge(config, dict(private, mission_prefix="new-private-"))
    packet = event(f"[Mission {mission}] {GOAL}")
    assert changed.inbound("mac", packet)["action"] == "private_queued"
    with changed.kernel.store.transaction(write=False) as db:
        job = db.execute("SELECT contract FROM private_group_jobs WHERE mission=?", (mission,)).fetchone()
        assert json.loads(job[0])["slots"] == 8
