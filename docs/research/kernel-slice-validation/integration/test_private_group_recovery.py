import json
from pathlib import Path

import pytest
from collab_runtime.kernel import Kernel
from collab_runtime.store import record
from private_feishu_service import PrivateBridge
from private_group_recovery import inspect, resume
from test_private_feishu_service import setup, event


def fixture(tmp_path):
    cfg, policy = setup(tmp_path)
    b = PrivateBridge(cfg, policy)
    mid = "private-repair"
    b.inbound("mac", event("[Mission private-repair] Check."))
    with b.kernel.store.transaction() as db:
        job = db.execute(
            "select * from private_group_jobs where mission=?", (mid,)
        ).fetchone()
        path = Path(policy["state_root"]) / mid
        path.mkdir()
        (path / "contract.json").write_text(job["contract"])
        (path / "feishu-dispatch.lock").touch()
        (path / "observation.json").write_text(
            json.dumps(
                {
                    "projects": [
                        {
                            "mission": mid + ".1",
                            "error": "ValueError",
                            "reason": "unfetched citation",
                        }
                    ]
                }
            )
        )
        kernel = Kernel(path / "mission.sqlite")
        db.execute(
            "UPDATE private_group_jobs SET last_error='RuntimeError', failures=6,retry_at=-1 WHERE mission=?",
            (mid,),
        )
        record(db, mid, "private_work_blocked", mid, reason="RuntimeError")
    return b, mid, kernel


def test_redrive_binds_exact_block_and_never_reopens_a_finished_or_repeated_mission(
    tmp_path,
):
    bridge, mid, kernel = fixture(tmp_path)
    proof = inspect(bridge, mid)
    assert (
        proof["blocked"]
        and not proof["in_flight_private_attempts"]
        and proof["technical_failure"]
    )
    for pins in [
        ("ValueError", proof["contract_sha256"], proof["failure_sha256"]),
        (proof["last_error"], "0" * 64, proof["failure_sha256"]),
    ]:
        with pytest.raises(ValueError, match="fingerprint"):
            resume(bridge, mid, *pins)
    pins = (proof["last_error"], proof["contract_sha256"], proof["failure_sha256"])
    assert resume(bridge, mid, *pins)["scheduled"]
    with bridge.kernel.store.transaction() as db:
        assert db.execute(
            "SELECT failures,last_error,retry_at FROM private_group_jobs"
        ).fetchone()[:] == (6, "RuntimeError", 0)
        assert (
            db.execute(
                "SELECT count(*) FROM journal WHERE event='private_work_blocked'"
            ).fetchone()[0]
            == 1
        )
        db.execute("UPDATE private_group_jobs SET retry_at=-1")
    with pytest.raises(ValueError, match="existing operator"):
        resume(bridge, mid, *pins)
    with bridge.kernel.store.transaction() as db:
        db.execute("UPDATE private_group_jobs SET reply_id='om_settled'")
    with pytest.raises(ValueError, match="undelivered"):
        resume(bridge, mid, *pins)


def test_unknown_private_work_cannot_be_redriven(tmp_path):
    bridge, mid, kernel = fixture(tmp_path)
    kernel.bootstrap(mid, "pair", ["mac", "ubuntu"], 3)
    kernel.bind(mid, "bind", "mac", "test", "mac")
    kernel.add_step(mid, "work", "mac")
    kernel.admit(mid, "work", "private-pending", "bind", {}, reserve=1)
    status = inspect(bridge, mid)
    assert status["in_flight_private_attempts"] == 1
    with pytest.raises(ValueError, match="pending native work"):
        resume(
            bridge,
            mid,
            status["last_error"],
            status["contract_sha256"],
            status["failure_sha256"],
        )
