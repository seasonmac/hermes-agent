"""Open a real local sender fence only with independently sealed witnesses."""

from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_sender_fence import _PHASE_NAME, hold_sender_fence, read_sender_fence
from test_field_ubuntu_sender_fence import scope


def _seal(parent, label, document):
    raw = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    digest = sha256(raw).hexdigest()
    path = parent / f"{label}-{digest}.json"
    if not path.exists():
        path.write_bytes(raw)
        path.chmod(0o400)
    return path, digest


@pytest.fixture
def site(scope):
    reference, _, journal, _, _ = scope
    parent = journal.parent / "sealed"
    parent.mkdir(mode=0o700)
    system = read_sender_fence(reference)
    operation, activation, field, approval_pin = "1" * 64, "2" * 64, "3" * 64, "4" * 64
    unit_pin = "8" * 64
    previous = {"pid": 101, "invocation_sha256": "5" * 64}
    active = {"pid": 102, "invocation_sha256": "6" * 64}
    process = dict(active, start_time=123)
    job = {"process": process, "job_id": "/org/freedesktop/systemd1/job/77", "handoff": {
        "nonce": "7" * 64, "purpose": "candidate", "service": "hermes-gateway.service",
        "plugin_sha256": SENDER_PLUGIN_SHA256, "plan_sha256": operation, "approval_sha256": approval_pin,
    }}
    job_ref = _seal(parent, "start", job)
    deployment = {"schema": "hermes-e3-ubuntu-sender-deployment-v1", "authorized": True, "node": "ubuntu",
                  "service": "hermes-gateway.service", "journal_directory": str(journal.parent),
                  "plugin_sha256": SENDER_PLUGIN_SHA256, "previous_process": previous, "active_process": active,
                  "plan_sha256": operation, "approval_sha256": approval_pin, "field_plan_sha256": field,
                  "activation_plan_sha256": activation, "start_job_id": job["job_id"],
                  "start_receipt_sha256": job_ref[1], "sender_fence_sha256": reference[1], "unit_sha256": unit_pin}
    cli = {"journal_directory": str(journal.parent), "plugin_path": str(journal.parent / "__init__.py"),
           "plugin_sha256": SENDER_PLUGIN_SHA256}
    profile = {"system": {"uid": system["uid"], "profile": system["profile"], "unit_sha256": unit_pin}, "process": process,
               "exclusive_writer": True, "source_cache_safe": True, "loaded_plugin_sha256": SENDER_PLUGIN_SHA256,
               "restart_requested": False, "heartbeat": {"connected": True, "fresh": True, "pid": process["pid"],
                                                          "start_time": process["start_time"]}}
    selector = {"authenticated": True, "node": "ubuntu", "service": "hermes-gateway.service", "cli": cli,
                "active_writers": [dict(cli, process=active)], "retired_process": previous,
                "app_sha256": system["app_sha256"],
                "feishu": {"state": "connected", "heartbeat_current": True, "writer_pid": active["pid"]}}

    def grant(settlement_pin, **changes):
        return _seal(parent, "grant", {"operation": "resume_e3_ubuntu_sender", "approved": True,
                                       "operation_sha256": operation, "scope_sha256": reference[1],
                                       "settlement_sha256": settlement_pin} | changes)

    with hold_sender_fence(reference, mode="maintenance") as lease:
        lease.pause_sender(operation)

    return SimpleNamespace(reference=reference, parent=parent, journal=journal, system=system, field=field,
                           activation=activation, operation=operation, job=job, job_ref=job_ref,
                           deployment=deployment, grant=grant, profile=profile, selector=selector,
                           phase=journal.with_name(_PHASE_NAME))


def _resume(site, *, deployment=None, grant_changes=None, job_ref=None, read_live=None):
    from field_ubuntu_sender_ready import resume_ubuntu_sender

    settlement = _seal(site.parent, "settlement", deployment if deployment is not None else site.deployment)
    grant = site.grant(settlement[1], **(grant_changes or {}))

    def live(scope, sender, process):
        assert scope == site.system
        assert sender["deployment_sha256"] == settlement[1]
        assert process == site.job["process"]
        with pytest.raises(BlockingIOError), hold_sender_fence(site.reference, mode="sender"):
            pytest.fail("live read must run under exclusive maintenance custody")
        return deepcopy(site.profile), dict(deepcopy(site.selector), checked_at_utc=datetime.now(UTC).isoformat())

    return resume_ubuntu_sender(site.reference, settlement=settlement, approval=grant,
                                start_receipt=job_ref or site.job_ref, field_plan_sha256=site.field,
                                activation_plan_sha256=site.activation, read_live=read_live or live)


def test_approved_original_job_resumes_persistently_and_rereads_without_rewrite(site):
    ready = _resume(site)
    assert ready["operation_sha256"] == site.operation
    pin = _seal(site.parent, "settlement", site.deployment)[1]
    assert ready["receipt_sha256"] == pin
    with hold_sender_fence(site.reference, mode="sender") as lease:
        assert lease.require_sender_ready(pin) == ready
    before = site.phase.stat()
    assert _resume(site) == ready
    assert site.phase.stat() == before


@pytest.mark.parametrize("changes", [
    {"schema": "hermes-e3-ubuntu-observed-baseline-v1"},
    {"schema": "hermes-e3-ubuntu-observed-candidate-forward-local-v1", "status": "forward_only"},
    {"status": "rolled_back"},
    {"sender_fence": {}},
    {"plan_sha256": "a" * 64},
    {"sender_fence_sha256": "a" * 64},
    {"start_job_id": "/org/freedesktop/systemd1/job/78"},
    {"start_receipt_sha256": "a" * 64},
])
def test_foreign_maintenance_or_nonformal_settlement_leaves_pause_untouched(site, changes):
    saved = site.phase.read_bytes()
    with pytest.raises(ValueError):
        _resume(site, deployment=site.deployment | changes, read_live=lambda *_: pytest.fail("unexpected live read"))
    assert site.phase.read_bytes() == saved


@pytest.mark.parametrize("changes", [
    {"approved": False}, {"operation_sha256": "a" * 64},
    {"scope_sha256": "a" * 64}, {"settlement_sha256": "a" * 64},
])
def test_requires_independent_approval_for_exact_candidate_settlement(site, changes):
    saved = site.phase.read_bytes()
    with pytest.raises(ValueError, match="independent approval"):
        _resume(site, grant_changes=changes, read_live=lambda *_: pytest.fail("unexpected live read"))
    assert site.phase.read_bytes() == saved


def test_native_job_for_another_handoff_is_rejected_even_when_individually_pinned(site):
    job = deepcopy(site.job)
    job["handoff"]["purpose"] = "rollback"
    ref = _seal(site.parent, "other-start", job)
    saved = site.phase.read_bytes()
    with pytest.raises(ValueError, match="native Job"):
        _resume(site, job_ref=ref, deployment=site.deployment | {"start_receipt_sha256": ref[1]},
                read_live=lambda *_: pytest.fail("unexpected live read"))
    assert site.phase.read_bytes() == saved


def test_legacy_deployment_without_effective_unit_pin_cannot_open_the_gate(site):
    deployment = {key: value for key, value in site.deployment.items() if key != "unit_sha256"}
    saved = site.phase.read_bytes()
    with pytest.raises(ValueError, match="unit"):
        _resume(site, deployment=deployment, read_live=lambda *_: pytest.fail("unexpected live read"))
    assert site.phase.read_bytes() == saved


@pytest.mark.parametrize(("which", "changes"), [
    ("profile", {"exclusive_writer": False}),
    ("profile", {"process": {"pid": 102, "invocation_sha256": "6" * 64, "start_time": 124}}),
    ("profile", {"loaded_plugin_sha256": "a" * 64}),
    ("system", {"unit_sha256": "a" * 64}),
    ("selector", {"app_sha256": "a" * 64}),
    ("selector", {"checked_at_utc": "2026-01-01T00:00:00Z"}),
])
def test_noncurrent_live_writer_leaves_original_pause_untouched(site, which, changes):
    def live(*_):
        profile, selector = deepcopy(site.profile), dict(deepcopy(site.selector), checked_at_utc=datetime.now(UTC).isoformat())
        {"profile": profile, "selector": selector, "system": profile["system"]}[which].update(changes)
        return profile, selector

    saved = site.phase.read_bytes()
    with pytest.raises(ValueError):
        _resume(site, read_live=live)
    assert site.phase.read_bytes() == saved
