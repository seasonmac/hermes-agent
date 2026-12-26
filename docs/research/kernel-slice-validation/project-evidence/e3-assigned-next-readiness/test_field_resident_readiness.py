"""Verify exact historical worker authority and current resident readback together."""

from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_field_controller_readback import baseline  # noqa: F401
from test_prepare_activation import _pin, _put, activation  # noqa: F401


@pytest.fixture
def readiness(baseline, tmp_path):
    from field_admission import load_prepared, prepare_field
    from field_native_start import SENDER_PLUGIN_SHA256
    from test_field_admission import _fixture
    from test_field_sender_operator import _write_private

    f = baseline.fixture
    activation_plan = baseline.args["activation_plan"]
    worker = baseline.plan["worker_readback"]["mac"]["prospective"]
    _put(Path(worker), (f.candidate_tree / f.app.PUBLIC_FILE).read_bytes())
    assert not Path(baseline.plan["destinations"]["controller"]).exists()
    assert not Path(baseline.plan["destinations"]["template"]).exists()

    root = tmp_path / "field"
    root.mkdir(mode=0o700)
    field_inputs, _, _ = _fixture(root)
    scratch = field_inputs["scratch"]
    field, protocol = load_prepared(scratch, prepare_field(**field_inputs)["plan_sha256"])
    protocol["release"] = f.app.RELEASE
    field.update(release=f.app.RELEASE, protocol_sha256=_write_private(scratch / "protocol.json", protocol),
                 default_template_sha256=baseline.plan["artifacts"]["prospective-template.json"],
                 controller_roster_sha256=baseline.plan["baseline"]["controller_config_sha256"],
                 workers={node: [f.app.NEW_PUBLIC, f.app.CLOSED] for node in ("mac", "ubuntu")})
    field_pin = _write_private(scratch / "plan.json", field)
    sender_path = root / "sender.json"
    sender_pin = _write_private(sender_path, {
        "schema": "hermes-e3-ubuntu-sender-deployment-v1", "authorized": True, "node": "ubuntu",
        "service": "hermes-gateway.service", "field_plan_sha256": field_pin, "activation_plan_sha256": activation_plan[1],
        "plugin_sha256": SENDER_PLUGIN_SHA256, "journal_directory": "/fixture/plugins/mission-feishu-gateway",
        "previous_process": {"pid": 9, "invocation_sha256": "2" * 64},
        "active_process": {"pid": 10, "invocation_sha256": "3" * 64},
    })

    db = baseline.database
    identity = {"path": str(db), "device": db.stat().st_dev, "inode": db.stat().st_ino}
    release = _pin(b"new isolated resident controller release")
    facts = {
        "release": release, "controller_pid": 123, "controller_authenticated": True,
        "controller_roster_sha256": field["controller_roster_sha256"],
        "default_template_sha256": field["default_template_sha256"], "history_sha256": _pin(db.read_bytes()),
        "policy_sha256": _pin(b"resident policy fixture"), "database_identity": identity,
        "resident_controller": {
            "release": release, "package": str(root / "resident"), "database": identity["path"],
            "database_device": identity["device"], "database_inode": identity["inode"],
            "owner_instance_sha256": _pin(b"stable isolated process"),
            "service_sha256": _pin(b"service"), "admission_sha256": _pin(b"admission"),
            "policy_sha256": _pin(b"canonical policy"),
        },
        "unacknowledged_projections": 0, "unconsumed_current_human_grants": 0, "inflight_controller_jobs": 0,
        "windows": {"A": {"queued": False}, "B": {"queued": False}},
    }
    order = []

    def controller():
        order.append("controller")
        return dict(facts, checked_at_utc=datetime.now(UTC).isoformat())

    def read_mac_gateway(profile, config):
        order.append("mac")
        assert profile == tmp_path and config["database"] == str(db)
        return dict(field["models"]["mac"], feishu="connected")

    def ubuntu(expected):
        order.append("ubuntu")
        sender = expected["sender"]
        assert expected["models"] == field["models"]["ubuntu"]
        assert sender["deployment_sha256"] == sender_pin
        assert expected["worker_files"]["prospective"]["path"] == baseline.plan["worker_readback"]["ubuntu"]["prospective"]
        return dict(baseline.args["read_ubuntu"](expected), ubuntu_sender={
            "checked_at_utc": datetime.now(UTC).isoformat(), "authenticated": True, "node": "ubuntu",
            "service": "hermes-gateway.service", "active_writers": [dict(sender["cli"], process=sender["active_process"])],
            "retired_process": sender["previous_process"], "cli": sender["cli"],
            "feishu": {"state": "connected", "writer_pid": 10, "heartbeat_current": True},
        })

    kwargs = dict(activation_plan=activation_plan, sender_deployment=(sender_path, sender_pin), mac_profile=tmp_path,
                  read_controller=controller, read_mac_gateway=read_mac_gateway, read_ubuntu=ubuntu)
    return SimpleNamespace(args=(scratch, field_pin), kwargs=kwargs, facts=facts, order=order, field=field,
                           database=db, worker=Path(worker), sender_path=sender_path)


def _read(case):
    from field_resident_readiness import bind_resident_readiness

    return bind_resident_readiness(*case.args, **case.kwargs)()


def test_attaches_exact_two_node_facts_and_preserves_resident_and_store(readiness):
    before = readiness.database.read_bytes()
    observed = _read(readiness)
    assert readiness.order == ["controller", "mac", "ubuntu", "controller"]
    assert {key: observed[key] for key in readiness.facts} == readiness.facts
    for node in ("mac", "ubuntu"):
        assert observed[node] == dict(readiness.field["models"][node], feishu="connected",
                                      workers=readiness.field["workers"][node])
    assert observed["ubuntu_sender"]["active_writers"][0]["process"]["pid"] == 10
    assert readiness.database.read_bytes() == before


@pytest.mark.parametrize("drift", [
    "process", "inode", "controller-stale", "historical-kind", "ledger-during-peer", "worker-during-peer",
    "worker-remote", "sender-remote", "peer-stale", "peer-auth", "model-remote", "model-local", "sender-seal",
])
def test_rejects_different_or_unverified_facts(readiness, drift):
    case = readiness
    if drift == "sender-seal":
        case.kwargs["sender_deployment"] = (case.sender_path, "f" * 64)
    elif drift in {"controller-stale", "historical-kind"}:
        controller = case.kwargs["read_controller"]

        def bad_controller():
            result = controller()
            if drift == "historical-kind":
                del result["resident_controller"]
            else:
                result["checked_at_utc"] = "2026-11-01T00:00:00+00:00"
            return result

        case.kwargs["read_controller"] = bad_controller
    elif drift == "model-local":
        case.kwargs["read_mac_gateway"] = lambda *_: {"provider": "custom", "model": "changed", "feishu": "connected"}
    else:
        read_peer = case.kwargs["read_ubuntu"]

        def peer(expected):
            result = deepcopy(read_peer(expected))
            if drift == "process":
                case.facts["resident_controller"]["owner_instance_sha256"] = _pin(b"different process")
            elif drift == "inode":
                case.facts["database_identity"]["inode"] += 1
                case.facts["resident_controller"]["database_inode"] += 1
            elif drift == "ledger-during-peer":
                case.facts["history_sha256"] = _pin(b"ledger changed")
            elif drift == "worker-during-peer":
                case.worker.write_bytes(b"different executable")
            elif drift == "worker-remote":
                result["worker_files"]["prospective"]["sha256"] = "1" * 64
            elif drift == "sender-remote":
                result["ubuntu_sender"]["active_writers"] = []
            elif drift == "peer-stale":
                result["checked_at_utc"] = "2026-11-01T00:00:00+00:00"
            elif drift == "peer-auth":
                result["authenticated"] = False
            else:
                result["model"] = "changed"
            return result

        case.kwargs["read_ubuntu"] = peer
    with pytest.raises((ValueError, RuntimeError)):
        _read(case)
