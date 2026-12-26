"""Exercise the Ubuntu staging protocol through a local subprocess only."""

from hashlib import sha256
import json
from pathlib import Path
import shlex
import stat
import subprocess
import sys

import pytest


TARGET = "season@100.121.114.19"
STAGE = "/home/season/.local/share/hermes-mission-workers/.e3-assigned-stage-20261124"
WORKER = "native_mission_worker.py"
SENDER = "mission-feishu-gateway/__init__.py"


def _sealed(root, name, data):
    path = root / name
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    path.write_bytes(raw)
    path.chmod(0o400)
    return path, sha256(raw).hexdigest()


@pytest.fixture
def case(tmp_path, monkeypatch):
    import field_ubuntu_stage as operator

    private = tmp_path / "sealed"
    private.mkdir(mode=0o700)
    site = tmp_path / "worker-root"
    site.mkdir(mode=0o700)
    stage = site / Path(STAGE).name
    payloads = {WORKER: b"fixture with raw bytes\x00\xff\n", SENDER: b"fixture sender\r\n"}
    sources = []
    files = {}
    for name, raw in payloads.items():
        path = tmp_path / Path(name).name
        path.write_bytes(raw)
        sources.append(path)
        files[name] = {"sha256": sha256(raw).hexdigest(), "size_bytes": len(raw), "mode": "0600"}
    monkeypatch.setattr(operator, "ARTIFACTS", files)
    plan = _sealed(private, "plan.json", {
        "operation": "stage_e3_ubuntu_sources", "target": TARGET, "stage": STAGE,
        "directory_mode": "0700", "files": files,
    })
    approval = _sealed(private, "approval.json", {
        "operation": "stage_e3_ubuntu_sources", "approved": True, "plan_sha256": plan[1],
    })
    return operator, stage, payloads, sources, plan, approval


def _local_peer(stage, payloads, *, transform=lambda payload: payload):
    def run(command, *, input, capture_output, timeout, check):
        assert command[-2] == TARGET
        assert set(("BatchMode=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no",
                    "ClearAllForwardings=yes", "ControlPath=none")).issubset(command)
        assert input == b"".join(payloads.values())
        peer = shlex.split(command[-1])
        assert peer[:4] == ["/usr/bin/python3", "-I", "-B", "-c"]
        assert peer[5] == STAGE
        local_path = str(stage.parent.resolve() / stage.name)
        peer[0], peer[5] = sys.executable, local_path
        reply = subprocess.run(peer, input=transform(input), capture_output=capture_output,
                               timeout=timeout, check=check)
        if reply.returncode == 0:
            report = json.loads(reply.stdout)
            assert report["stage"] == local_path
            reply.stdout = json.dumps(dict(report, stage=STAGE)).encode()
        return reply

    return run


def _apply(case, *, run=None, plan=None, approval=None):
    operator, stage, payloads, sources, original_plan, original_approval = case
    return operator.stage_ubuntu(
        plan or original_plan, approval=approval or original_approval,
        worker=sources[0], sender=sources[1], run=run or _local_peer(stage, payloads),
    )


def test_exact_private_stage_can_recover_a_lost_receipt(case):
    operator, stage, payloads, _, plan, _ = case
    existing = stage.parent / "by-sha256"
    existing.mkdir()
    original = existing / "untouched"
    original.write_bytes(b"old worker")
    send = _local_peer(stage, payloads)

    def lose_receipt(command, **kwargs):
        assert send(command, **kwargs).returncode == 0
        raise subprocess.TimeoutExpired(command, 30)

    with pytest.raises(ValueError, match="outcome unknown"):
        _apply(case, run=lose_receipt)

    before = {name: (stage / name).stat().st_ino for name in payloads}
    settled = operator.verify_ubuntu_stage(plan, approval=case[-1], run=_local_peer(stage, {}))
    assert settled["status"] == "verified"
    assert settled["plan_sha256"] == plan[1]
    assert settled["target"] == TARGET and settled["stage"] == STAGE
    assert settled["files"] == operator.stage_plan()["files"]
    for name, raw in payloads.items():
        path = stage / name
        assert path.read_bytes() == raw and stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.stat().st_ino == before[name]
    assert stat.S_IMODE(stage.stat().st_mode) == stat.S_IMODE((stage / SENDER).parent.stat().st_mode) == 0o700
    assert set(stage.parent.iterdir()) == {stage, existing}
    assert original.read_bytes() == b"old worker"
    assert _apply(case)["status"] == "already_staged"


def test_read_only_verification_does_not_create_a_missing_stage(case):
    operator, stage, _, _, plan, approval = case
    with pytest.raises(ValueError, match="unsafe or partial"):
        operator.verify_ubuntu_stage(plan, approval=approval, run=_local_peer(stage, {}))
    assert not stage.exists()


@pytest.mark.parametrize("wrong", ["approval-digest", "approval-for-other-plan", "approval-symlink",
                                  "plan-drift", "worker-drift", "sender-drift"])
def test_unbound_approval_plan_or_sources_never_leave_the_mac(case, wrong):
    _, stage, _, sources, plan, approval = case
    if wrong == "approval-digest":
        approval = approval[0], "f" * 64
    elif wrong == "approval-for-other-plan":
        approval = _sealed(approval[0].parent, "wrong.json", {
            "operation": "stage_e3_ubuntu_sources", "approved": True, "plan_sha256": "f" * 64,
        })
    elif wrong == "approval-symlink":
        link = approval[0].with_name("linked.json")
        link.symlink_to(approval[0])
        approval = link, approval[1]
    elif wrong == "plan-drift":
        document = json.loads(plan[0].read_bytes())
        document["stage"] = "/home/season/.local/share/hermes-mission-workers/by-sha256"
        plan = _sealed(plan[0].parent, "wrong.json", document)
    else:
        sources[int(wrong == "sender-drift")].write_bytes(b"corrupt")

    def prohibited(*args, **kwargs):
        pytest.fail("unvalidated bytes reached the SSH adapter")

    with pytest.raises(ValueError):
        _apply(case, run=prohibited, plan=plan, approval=approval)
    assert not stage.exists()


@pytest.mark.parametrize("wrong", ["partial", "leaf-symlink", "stage-symlink", "extra", "permissions", "hardlink"])
def test_existing_unsafe_stage_is_neither_adopted_nor_rewritten(case, wrong):
    _, stage, payloads, _, _, _ = case
    original = stage.parent / "other"
    original.mkdir(mode=0o700)
    old = original / "sentinel"
    old.write_bytes(payloads[WORKER])
    old.chmod(0o600)
    if wrong == "stage-symlink":
        stage.symlink_to(original, target_is_directory=True)
    elif wrong == "partial":
        stage.mkdir(mode=0o700)
        (stage / WORKER).write_bytes(b"incomplete")
    else:
        assert _apply(case)["status"] == "staged"
        if wrong == "leaf-symlink":
            (stage / WORKER).unlink()
            (stage / WORKER).symlink_to(old)
        elif wrong == "hardlink":
            (stage / WORKER).unlink()
            (stage / WORKER).hardlink_to(old)
        elif wrong == "permissions":
            (stage / WORKER).chmod(0o644)
        else:
            (stage / "extra").touch()

    with pytest.raises(ValueError, match="unsafe or partial"):
        _apply(case)

    assert list(original.iterdir()) == [old] and old.read_bytes() == payloads[WORKER]
    if wrong == "partial":
        assert {path.name for path in stage.iterdir()} == {WORKER}
        assert (stage / WORKER).read_bytes() == b"incomplete"


@pytest.mark.parametrize("transform", [lambda raw: raw[:-1], lambda raw: raw + b"x",
                                       lambda raw: b"x" + raw[1:]])
def test_remote_rechecks_all_bytes_before_first_write(case, transform):
    _, stage, payloads, _, _, _ = case
    with pytest.raises(ValueError, match="remote source packet differs"):
        _apply(case, run=_local_peer(stage, payloads, transform=transform))
    assert not stage.exists()
