"""Open the enrolled Ubuntu sender after the original approved deployment settles."""

from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from field_native_start import _require_current_sender, _sender_inputs
from field_resident_stage import _document, _sealed
from field_ubuntu_activation import _grant, _pin, _process
from field_ubuntu_sender_fence import hold_sender_fence, read_sender_fence


def _start_process(reference, deployment, sender):
    receipt = _document(_sealed(reference))
    if not isinstance(receipt, dict) or receipt.keys() != {"handoff", "job_id", "process"}:
        raise ValueError("Ubuntu sender needs the original native Job receipt")
    job, process, handoff = (receipt[key] for key in ("job_id", "process", "handoff"))
    expected = {"purpose": "candidate", "service": sender["service"],
                "plugin_sha256": sender["cli"]["plugin_sha256"], "plan_sha256": deployment["plan_sha256"],
                "approval_sha256": deployment.get("approval_sha256")}
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    if (not isinstance(handoff, dict) or not _pin(handoff.get("nonce")) or not _pin(expected["approval_sha256"])
            or handoff != dict(expected, nonce=handoff["nonce"])
            or not isinstance(job, str) or re.fullmatch(r"/org/freedesktop/systemd1/job/[1-9][0-9]*", job) is None
            or job != deployment.get("start_job_id")
            or sha256(canonical).hexdigest() != deployment.get("start_receipt_sha256")
            or not _process(process) or any(process[key] != value for key, value in sender["active_process"].items())):
        raise ValueError("Ubuntu sender native Job differs from the candidate settlement")
    return process


def _observe(read_live, scope, sender, process, unit_sha256):
    started = datetime.now(UTC)
    profile, selector = read_live(scope, sender, process)
    _require_current_sender(selector, sender, started, datetime.now(UTC))
    system = profile.get("system") if isinstance(profile, dict) else None
    heartbeat = {"connected": True, "fresh": True, "pid": process["pid"], "start_time": process["start_time"]}
    if (not isinstance(system, dict) or type(system.get("uid")) is not int
            or any(system.get(key) != scope[key] for key in ("uid", "profile"))
            or system.get("unit_sha256") != unit_sha256
            or profile.get("process") != process or profile.get("exclusive_writer") is not True
            or profile.get("source_cache_safe") is not True or profile.get("restart_requested") is not False
            or profile.get("loaded_plugin_sha256") != sender["cli"]["plugin_sha256"]
            or profile.get("heartbeat") != heartbeat or selector.get("app_sha256") != scope["app_sha256"]):
        raise ValueError("Ubuntu sender needs the exact exclusive live profile, unit, registered plugin and Feishu app")


def resume_ubuntu_sender(reference, *, settlement, approval, start_receipt, field_plan_sha256,
                         activation_plan_sha256, read_live):
    """Open under maintenance EX using a sealed deployment and independent grant.

    The trusted local reader combines authenticated live profile and activated
    selector evidence for one native process. It adds the verified Feishu app
    SHA to the selector. Neither read operation sends or starts work. The raw
    settlement pin can later be embedded in a separate sender envelope.
    """
    if not callable(read_live) or not all(map(_pin, (field_plan_sha256, activation_plan_sha256))):
        raise ValueError("Ubuntu sender readiness requires sealed plan pins and a trusted live reader")
    deployment = _document(_sealed(settlement))
    sender = _sender_inputs(settlement, field_plan_sha256, activation_plan_sha256)
    operation = deployment.get("plan_sha256")
    if (not _pin(operation) or deployment.get("sender_fence_sha256") != reference[1]
            or "status" in deployment or "sender_fence" in deployment):
        raise ValueError("Ubuntu sender requires the formal candidate settlement for this maintenance scope")
    unit_sha256 = deployment.get("unit_sha256")
    if not _pin(unit_sha256):
        raise ValueError("Ubuntu sender settlement needs an exact effective unit digest")
    _grant(approval, {"operation": "resume_e3_ubuntu_sender", "scope_sha256": reference[1],
                      "operation_sha256": operation, "settlement_sha256": settlement[1]})
    process = _start_process(start_receipt, deployment, sender)
    with hold_sender_fence(reference, mode="maintenance") as lease:
        scope = read_sender_fence(reference)
        if Path(scope["journal_path"]).parent != Path(sender["cli"]["journal_directory"]):
            raise ValueError("Ubuntu sender settlement differs from the maintenance journal")
        _observe(read_live, scope, sender, process, unit_sha256)
        return lease.resume_sender(operation, settlement[1])
