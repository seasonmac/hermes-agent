"""Exercise one authorized O1 schedule without a live readback or launchd job."""

from datetime import UTC, datetime, timedelta
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import sys

import pytest


START = datetime.now(UTC).replace(microsecond=0) - timedelta(days=1)
NODES = {"mac": "1" * 64, "ubuntu": "2" * 64}
VERSIONS = {"mac": "mac-v1", "ubuntu": "ubuntu-v1"}
SCOPE = {"scope": "field", "mission": "o1-schedule-fixture", "contract_sha256": "a" * 64,
         "controller_sha256": "b" * 64}


def seal(root, name, body):
    path = root / name
    path.write_text(json.dumps(body))
    path.chmod(0o400)
    return {"path": name, "sha256": sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def approved(tmp_path):
    plan = seal(tmp_path, "plan.json", dict(
        SCOPE, schema="hermes-o1-observation-plan-v1", node_versions=VERSIONS, node_identities=NODES,
        node_readback_receipts="hermes-o1-node-readback-v1", maximum_gap_seconds={"72h": 3600, "7d": 3600},
        frozen_at=START.isoformat(), authorized_until=(START + timedelta(days=14)).isoformat(),
    ))
    routes = seal(tmp_path, "routes.json", dict(schema="hermes-o1-node-route-v1",
                                              observation_plan_sha256=plan["sha256"]))
    settings = {"schema": "hermes-o1-schedule-v1", "gate": "72h", "interval_seconds": 1800,
                "plan": plan, "routes": routes, "manifest": "manifest.json"}
    ref = seal(tmp_path, "schedule.json", settings)
    return (tmp_path / ref["path"], ref["sha256"]), settings


def fake_pair(settings, at, seen, *, fail=None):
    def bind(plan, pin, gate):
        assert plan.name == settings["plan"]["path"] and pin == settings["plan"]["sha256"]
        assert gate == settings["gate"]

        def read(node):
            seen.append(node)
            if fail == node:
                raise ValueError("PRIVATE_TOKEN_EXAMPLE should never be persisted")
            return json.dumps(dict(
                SCOPE, schema="hermes-o1-node-readback-v1", node=node, authenticated=True, gate=gate,
                observation_plan_sha256=pin, node_identity_sha256=NODES[node], node_version=VERSIONS[node],
                observed_at=at.isoformat(), service_state="healthy",
            )).encode()

        return read

    return bind


def test_render_is_local_only_and_generates_one_bounded_launchd_job(approved):
    from schedule import render

    (path, _), settings = approved
    settings["interval_seconds"] = 6
    path.chmod(0o600)
    pin = seal(path.parent, path.name, settings)["sha256"]
    assert not (path.parent / "manifest.json").exists()
    plist = plistlib.loads(render(path, pin, Path(sys.executable)))
    assert plist["Label"] == "com.hermes.o1-observation." + pin[:16]
    assert plist["StartInterval"] == settings["interval_seconds"]
    assert plist.get("ThrottleInterval") == plist["StartInterval"]
    assert plist["ProgramArguments"][0:3] == [sys.executable, "-I", "-B"]
    assert plist["ProgramArguments"][-4:] == ["run", str(path), "--settings-sha256", pin]
    assert plist["WorkingDirectory"] == str(path.parent) and plist["Umask"] == 0o077
    assert all(Path(plist[key]).parent == path.parent for key in ("StandardOutPath", "StandardErrorPath"))
    assert not (plist.keys() & {"KeepAlive", "RunAtLoad", "StartCalendarInterval"})
    assert not (path.parent / "manifest.json").exists()


def test_one_actual_sample_per_tick_after_gap_and_no_automatic_terminal(approved):
    from schedule import run_tick

    args, settings = approved
    path = args[0].parent / settings["manifest"]
    seen = []
    for at in (START + timedelta(seconds=1), START + timedelta(days=4)):
        result = run_tick(*args, bind=fake_pair(settings, at, seen), clock=lambda: at)
        assert result["state"] == "captured"
    report = json.loads(path.read_bytes())
    window, = report["windows"]
    assert window["gate"] == "72h" and len(window["checkpoints"]) == 2
    checkpoints = [json.loads((path.parent / ref["path"]).read_bytes()) for ref in window["checkpoints"]]
    assert all("terminal" not in item for item in checkpoints)
    assert checkpoints[-1]["observed_at"] == (START + timedelta(days=4)).isoformat()
    assert seen == ["mac", "ubuntu", "mac", "ubuntu"]


@pytest.mark.parametrize("mode", ["settings_pin", "plan_pin", "route_pin", "wide_cadence", "wrong_gate", "stage_gate",
                                  "before", "expired"])
def test_preflight_refuses_drift_or_outside_time_without_node_access(approved, mode):
    from schedule import run_tick

    (path, pin), settings = approved
    at = START + timedelta(seconds=1)
    if mode == "settings_pin":
        pin = "0" * 64
    elif mode in {"plan_pin", "route_pin"}:
        reference = settings["plan" if mode == "plan_pin" else "routes"]
        private = path.parent / reference["path"]
        private.chmod(0o600)
        private.write_bytes(private.read_bytes() + b" ")
    elif mode in {"wide_cadence", "wrong_gate", "stage_gate"}:
        if mode == "wide_cadence":
            settings["interval_seconds"] = 3600
        else:
            settings["gate"] = "30d" if mode == "wrong_gate" else "7d"
        path.chmod(0o600)
        pin = seal(path.parent, path.name, settings)["sha256"]
    else:
        at = START - timedelta(seconds=1) if mode == "before" else START + timedelta(days=14)

    def forbidden(*_):
        pytest.fail("an unapproved tick attempted to bind node reads")

    if mode in {"before", "expired", "stage_gate"}:
        state = {"before": "before_start", "expired": "expired", "stage_gate": "failed"}[mode]
        assert run_tick(path, pin, bind=forbidden, clock=lambda: at)["state"] == state
    else:
        with pytest.raises(ValueError):
            run_tick(path, pin, bind=forbidden, clock=lambda: at)
    assert not (path.parent / settings["manifest"]).exists()


def test_overlap_is_a_noop_even_with_a_valid_plan(approved):
    from schedule import LOCK_NAME, run_tick

    (path, pin), _ = approved
    lock = path.parent / LOCK_NAME
    lock.touch(mode=0o600)
    with lock.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        result = run_tick(path, pin, bind=lambda *_: pytest.fail("overlapping tick bound a route"),
                          clock=lambda: START + timedelta(seconds=1))
    assert result == {"state": "overlap"}


@pytest.mark.parametrize("end_state", ["utc", "regressed", "unavailable"])
def test_failed_node_retains_only_redacted_evidence_without_retry_or_partial_checkpoint(approved, end_state):
    from schedule import run_tick

    args, settings = approved
    root = args[0].parent
    at = START + timedelta(seconds=1)
    ended = at + timedelta(seconds=5) if end_state == "utc" else at - timedelta(seconds=1)
    values = (at, at) if end_state == "unavailable" else (at, at, ended)
    clock = iter(values)
    seen = []
    result = run_tick(*args, bind=fake_pair(settings, at, seen, fail="ubuntu"), clock=lambda: next(clock))
    assert result["state"] == "failed" and seen == ["mac", "ubuntu"]
    (failure,) = (root / "scheduler-events").glob("*.json")
    data = failure.read_bytes()
    assert "PRIVATE_TOKEN_EXAMPLE" not in data.decode()
    assert result["event"] == {"path": failure.relative_to(root).as_posix(), "sha256": sha256(data).hexdigest()}
    event = json.loads(data)
    expected = {"schema": "hermes-o1-schedule-event-v1", "gate": "72h", "status": "capture_failed",
                "started_at": at.isoformat(), "settings_sha256": args[1],
                "observation_plan_sha256": settings["plan"]["sha256"]}
    if end_state == "utc":
        expected["ended_at"] = ended.isoformat()
    assert event == expected
    assert failure.stat().st_mode & 0o777 == 0o400
    assert not (root / "manifest.json").exists() and not (root / "checkpoints").exists()
