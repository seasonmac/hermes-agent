"""Exercise the E3 readback with real isolated Bridge and ledger state."""

from contextlib import closing
from datetime import UTC, datetime
import io
import json
from pathlib import Path
import plistlib
import sqlite3
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest

from test_prepare_activation import _pin, _put, activation


@pytest.fixture
def baseline(activation, tmp_path, monkeypatch):
    integration = Path(__file__).resolve().parents[2] / "integration"
    monkeypatch.syspath_prepend(str(integration))
    from private_feishu_service import PrivateBridge
    from test_private_feishu_service import node

    f = activation
    database = tmp_path / "private-ledger.sqlite"
    config = {"database": str(database), "lead": "mac", "port": 19403,
              "nodes": {name: node(name, peer) for name, peer in (("mac", "ubuntu"), ("ubuntu", "mac"))}}
    policy = {"template": f.base["default_template_path"], "state_root": str(tmp_path / "states"),
              "mission_prefix": "private-"}
    for key, value in (("controller_config", config), ("policy", policy)):
        path = _put(Path(f.base[key + "_path"]), value)
        f.base[key + "_sha256"] = _pin(path.read_bytes())
    f.seal()
    f.scratch.mkdir(mode=0o700)
    stage = f.app.prepare(f.archive, scratch=f.scratch)
    plan_path = stage / "activation-plan.json"
    plan = json.loads(plan_path.read_bytes())
    bridge = PrivateBridge(config, policy)
    database.chmod(0o600)
    observed = {"ports": [], "launches": 0, "remote": 0}

    def launchd(service):
        assert service == plan["launchd"]["service"]
        observed["launches"] += 1
        spec = plistlib.loads(f.plist.read_bytes())
        args = "\n".join("        " + word for word in spec["ProgramArguments"])
        env = "\n".join(f"        {key} => {val}" for key, val in spec["EnvironmentVariables"].items())
        raw = f"state = running\npath = {f.plist}\npid = 123\narguments = {{\n{args}\n}}\nenvironment = {{\n{env}\n}}\n"
        return CompletedProcess([], 0, raw, "")

    def outbox(request, *, timeout):
        assert request.full_url == f"http://127.0.0.1:{config['port']}/v1/outbox"
        assert request.data == b"{}"
        role = bridge.authenticate(request.get_header("Authorization"))
        observed["ports"].append(role)
        reply = io.BytesIO(json.dumps(bridge.outbox(role, {})).encode())
        reply.status = 200
        return reply

    def ubuntu(expected):
        observed["remote"] += 1
        return {"authenticated": True, "node": "ubuntu", "hostname": expected["hostname"], "roster_matches": True,
                "checked_at_utc": datetime.now(UTC).isoformat(), "worker_files": expected["worker_files"],
                "provider": "alibaba-cn", "model": "glm-5.2", "feishu": "connected",
                "journal_pending": {"accepted_work_pending": 0, "terminal_results_unregistered": 0,
                                    "outbox_unrecorded": 0}}

    def mac_gateway(profile, config):
        return {"provider": "custom", "model": "glm-5.3", "feishu": "connected"}

    args = {"activation_plan": (plan_path, _pin(plan_path.read_bytes())), "read_ubuntu": ubuntu,
            "query_launchd": launchd, "open_http": outbox, "read_mac_gateway": mac_gateway,
            "mac_profile": tmp_path}
    return SimpleNamespace(args=args, observed=observed, database=database, plan=plan, bridge=bridge, fixture=f)


def test_activation_readback_authenticates_exact_registration_and_both_roles_without_mutation(baseline):
    from field_controller_readback import bind_controller_readback

    read = bind_controller_readback(**baseline.args)
    before = baseline.database.read_bytes()
    history = read.read_history()
    assert baseline.observed == {"ports": [], "launches": 0, "remote": 0}
    result = read.read_runtime()
    assert result["release"] == baseline.fixture.app.BASE and result["controller_authenticated"] is True
    assert result["history_sha256"] == history["history_sha256"]
    assert result["worker_files"] == {
        "mac": [baseline.fixture.app.OLD_PUBLIC, baseline.fixture.app.CLOSED],
        "ubuntu": [baseline.fixture.app.NEW_PUBLIC, baseline.fixture.app.CLOSED],
    }
    assert result["inflight_controller_jobs"] == result["unconsumed_current_human_grants"] == 0
    assert result["unacknowledged_projections"] == result["active_reservations"] == 0
    assert baseline.observed == {"ports": ["mac", "ubuntu"], "launches": 2, "remote": 1}
    assert baseline.database.read_bytes() == before


def test_history_commits_projection_contract_and_reservation_rows(baseline):
    from field_controller_readback import bind_controller_readback

    read = bind_controller_readback(**baseline.args)
    before = read.read_history()
    seed = baseline.bridge.prepare_start("private-test", "Isolated readback fixture")
    reserved = read.read_history()
    assert reserved["history_sha256"] != before["history_sha256"]
    assert reserved["unacknowledged_projections"] == 1
    with closing(sqlite3.connect(baseline.database)) as db:
        db.execute("UPDATE feishu_contracts SET reserve=reserve+1 WHERE mission='private-test'")
        db.commit()
    assert read.read_history()["history_sha256"] != reserved["history_sha256"]
    result = read.read_runtime()
    assert result["unacknowledged_projections"] == 1 and result["controller_authenticated"]
    assert seed["projection_id"]


def test_native_reservation_counts_current_work_but_preserves_reconciled_block_history(baseline):
    from collab_runtime.store import record

    from field_controller_readback import bind_controller_readback
    from test_private_feishu_service import event

    read = bind_controller_readback(**baseline.args)
    before = read.read_history()
    mission = "private-readback-reservation"
    received = baseline.bridge.inbound("mac", event(f"[Mission {mission}] Isolated test."))
    assert received["action"] == "private_queued"
    pending = read.read_history()
    assert pending["history_sha256"] != before["history_sha256"]
    assert pending["inflight_controller_jobs"] == 1 and pending["active_reservations"] > 0
    with baseline.bridge.kernel.store.transaction() as db:
        db.execute("UPDATE private_group_jobs SET retry_at=-1 WHERE mission=?", (mission,))
        record(db, mission, "private_work_blocked", mission, reason="fixture stop")
    terminal = read.read_history()
    assert terminal["inflight_controller_jobs"] == terminal["active_reservations"] == 0
    assert terminal["history_sha256"] not in {before["history_sha256"], pending["history_sha256"]}


@pytest.mark.parametrize("drift", ["remote-path", "remote-digest", "remote-stale", "remote-mutation",
                                  "outbox", "pid", "policy"])
def test_untrusted_drift_fails_closed_no_ledger_mutation(baseline, drift):
    from field_controller_readback import bind_controller_readback

    args = baseline.args
    if drift.startswith("remote-"):
        original = args["read_ubuntu"]

        def remote(expect):
            reply = original(expect)
            if drift == "remote-stale":
                reply["checked_at_utc"] = "2020-01-01T00:00:00+00:00"
            elif drift == "remote-mutation":
                expect["worker_files"]["prospective"]["sha256"] = "0" * 64
            else:
                files = {name: dict(item) for name, item in reply["worker_files"].items()}
                files["prospective"]["path" if drift == "remote-path" else "sha256"] = "/wrong-observed-file"
                reply["worker_files"] = files
            return reply

        args["read_ubuntu"] = remote
    if drift == "outbox":
        def unrelated(request, *, timeout):
            response = io.BytesIO(b'{"projections":[{"projection_id":"foreign"}]}')
            response.status = 200
            return response
        args["open_http"] = unrelated
    if drift == "pid":
        original = args["query_launchd"]

        def restart(service):
            answer = original(service)
            if baseline.observed["launches"] > 1:
                answer.stdout = answer.stdout.replace("pid = 123", "pid = 456")
            return answer

        args["query_launchd"] = restart
    if drift == "policy":
        path = Path(baseline.plan["baseline"]["policy_path"])
        path.write_bytes(path.read_bytes() + b" ")
    before = baseline.database.read_bytes()
    with pytest.raises((RuntimeError, ValueError)):
        bind_controller_readback(**args).read_runtime()
    assert baseline.database.read_bytes() == before


def test_exact_candidate_uses_same_policy_and_worker_shapes_for_native_admission(baseline, tmp_path):
    from activate_controller import activate
    from field_admission import load_prepared, prepare_field
    from field_controller_readback import bind_controller_readback
    from field_native_start import SENDER_PLUGIN_SHA256
    from test_activate_controller import Supervisor
    from test_field_admission import _fixture
    from test_field_sender_operator import _write_private

    stage, activation_pin = baseline.args["activation_plan"]
    approval = _put(tmp_path / "isolated-approval.json", {
        "operation": "activate_e3_mac_controller", "approved": True,
        "activation_plan_sha256": activation_pin, "release": baseline.fixture.app.RELEASE,
    }, mode=0o400)
    read = bind_controller_readback(**baseline.args)
    prior = read.read_history()
    proof = activate(stage.parent, activation_pin, approval=(approval, _pin(approval.read_bytes())),
                     supervisor=Supervisor(baseline.plan), read_runtime=read.read_runtime, read_history=read.read_history)
    assert proof["history_sha256"] == prior["history_sha256"] == read.read_runtime()["history_sha256"]

    field_root = tmp_path / "field"
    field_root.mkdir()
    field_args, _, _ = _fixture(field_root)
    prepared = prepare_field(**field_args)
    scratch = field_args["scratch"]
    frozen, protocol = load_prepared(scratch, prepared["plan_sha256"])
    release, closed, public = (baseline.fixture.app.RELEASE, baseline.fixture.app.CLOSED, baseline.fixture.app.NEW_PUBLIC)
    protocol["release"] = release
    frozen.update(release=release, protocol_sha256=_write_private(scratch / "protocol.json", protocol),
                  default_template_sha256=baseline.plan["artifacts"]["prospective-template.json"],
                  controller_roster_sha256=baseline.plan["baseline"]["controller_config_sha256"],
                  workers={"mac": [public, closed], "ubuntu": [public, closed]})
    field_pin = _write_private(scratch / "plan.json", frozen)
    sender_file = field_root / "sender.json"
    sender_pin = _write_private(sender_file, {
        "schema": "hermes-e3-ubuntu-sender-deployment-v1", "authorized": True, "node": "ubuntu",
        "service": "hermes-gateway.service", "field_plan_sha256": field_pin, "activation_plan_sha256": activation_pin,
        "plugin_sha256": SENDER_PLUGIN_SHA256, "journal_directory": "/fixture/plugins/mission-feishu-gateway",
        "previous_process": {"pid": 9, "invocation_sha256": "2" * 64},
        "active_process": {"pid": 10, "invocation_sha256": "3" * 64},
    })

    def ubuntu(expect):
        peer = expect["sender"]
        assert expect["models"] == frozen["models"]["ubuntu"] and peer["deployment_sha256"] == sender_pin
        return dict(baseline.args["read_ubuntu"](expect), ubuntu_sender={
            "checked_at_utc": datetime.now(UTC).isoformat(), "authenticated": True, "node": "ubuntu",
            "service": peer["service"], "active_writers": [dict(peer["cli"], process=peer["active_process"])],
            "retired_process": peer["previous_process"], "cli": peer["cli"],
            "feishu": {"state": "connected", "writer_pid": 10, "heartbeat_current": True},
        })

    options = dict(baseline.args, scratch=scratch, plan_sha256=field_pin, sender_deployment=(sender_file, sender_pin))
    native = bind_controller_readback(**dict(options, read_ubuntu=ubuntu))
    result = native.read_runtime()
    assert result["release"] == release and result["mac"]["workers"] == result["ubuntu"]["workers"] == [public, closed]
    assert result["active_policy_path"] == baseline.plan["destinations"]["policy"]
    assert result["active_policy_sha256"] == baseline.plan["artifacts"]["prospective-policy.json"]
    assert result["controller_roster_sha256"] == frozen["controller_roster_sha256"]
    assert result["windows"] == {
        label: {"queued": False, "replied": False, "blocked": False} for label in ("A", "B")
    }
    assert result["ubuntu_sender"]["active_writers"][0]["process"]["pid"] == 10
    baseline.bridge.prepare_start(frozen["windows"][0]["mission"], protocol["goal"])
    later = native.read_runtime()
    assert later["windows"]["A"] == {"queued": True, "replied": False, "blocked": False}
    assert later["windows"]["B"] == {"queued": False, "replied": False, "blocked": False}
