"""Run one original E3 start against the already active resident controller.

The owner supplies the independently sealed deployment binding and a trusted,
read-only observer of the running broker. The local source and file checks bind
this operator to that observation. The transport adapters are separately trusted
operator ports already scoped to the same frozen window and recorded sender.
"""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

from field_admission import _canonical, _require, _resident_runtime_release, _sha, admit_window, load_prepared
from prepare_activation import RELEASE as HISTORICAL_RELEASE, _pinned, _plain


@dataclass(frozen=True)
class ResidentController:
    release: str
    package: str
    database: str
    owner_instance_sha256: str
    service_sha256: str
    admission_sha256: str
    policy_sha256: str
    database_device: int
    database_inode: int


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None and value != "0" * 64


def _local_owner(bridge, resident):
    from private_feishu_service import PrivateBridge
    from private_field_admission import arm_field_window, release_field_window

    _require(type(bridge) is PrivateBridge and type(resident) is ResidentController,
             "resident operator needs the installed PrivateBridge and its sealed binding")
    _require(all(_sha256(pin) for pin in (resident.release, resident.owner_instance_sha256, resident.service_sha256,
                                        resident.admission_sha256, resident.policy_sha256))
             and resident.release != HISTORICAL_RELEASE, "invalid resident controller release binding")
    package, database = Path(resident.package), Path(resident.database)
    _plain(package, directory=True)
    _plain(database.parent, directory=True, private=True)
    _plain(database, private=True)
    info = database.stat()
    _require(type(resident.database_device) is int and type(resident.database_inode) is int
             and (info.st_dev, info.st_ino) == (resident.database_device, resident.database_inode)
             and bridge.kernel.store.path == database and Path(bridge.config["database"]) == database,
             "resident operator and active broker do not share the exact controller database")
    source = package / "private_feishu_service.py"
    admission = package / "private_field_admission.py"
    _require(Path(PrivateBridge.inbound.__code__.co_filename) == source
             and all(Path(operation.__code__.co_filename) == admission for operation in (arm_field_window, release_field_window)),
             "resident operator was loaded from a different installed package")
    _pinned(source, resident.service_sha256)
    _pinned(admission, resident.admission_sha256)
    _require(_sha(_canonical(bridge.private)) == resident.policy_sha256,
             "resident operator uses a different active controller policy")


def _prepared(bridge, resident, scratch, plan_pin, label, transition):
    from private_field_admission import roster_sha256

    _local_owner(bridge, resident)
    root = Path(scratch)
    plan, _ = load_prepared(root, plan_pin)
    _require(label in {"A", "B"} and [window["id"] for window in plan["windows"]] == ["A", "B"],
             "resident controller differs from the original field plan")
    template = _pinned(Path(bridge.private["template"]), plan["default_template_sha256"], private=True)
    _require(json.loads(template) == bridge.template and (bridge.lead, bridge.peer) == ("mac", "ubuntu"),
             "active controller template or native roles differ from the frozen plan")
    _require(set(bridge.field_windows) == {window["mission"] for window in plan["windows"]},
             "resident controller has a different enrolled field pair")
    for position, window in enumerate(plan["windows"]):
        active = bridge.field_windows[window["mission"]]
        _require(tuple(active[key] for key in ("label", "template_sha256", "approval_scope_sha256"))
                 == tuple(window[key] for key in ("id", "template_sha256", "approval_scope_sha256"))
                 and window["require_terminal_window"] == (None if position == 0 else "A")
                 and active["field_plan_sha256"] == plan_pin and active["goal_sha256"] == plan["goal_sha256"]
                 and active["roster_sha256"] == roster_sha256(bridge.config),
                 "resident field enrollment differs from the original window scope")
    selected = plan["windows"][0 if label == "A" else 1]
    expected = _resident_runtime_release(
        plan, plan_pin, transition, asdict(resident),
        sender_deployment_sha256=bridge.field_windows[selected["mission"]]["sender_deployment_sha256"],
    )
    _require(expected == resident.release, "resident controller differs from the approved field release")
    return plan, selected


def _active(bridge, resident, plan, read_runtime):
    _local_owner(bridge, resident)
    observed = read_runtime()
    _require(isinstance(observed, dict) and observed.get("controller_authenticated") is True
             and observed.get("release") == resident.release
             and observed.get("default_template_sha256") == plan["default_template_sha256"]
             and observed.get("controller_roster_sha256") == plan["controller_roster_sha256"]
             and _canonical(observed.get("resident_controller")) == _canonical(asdict(resident)),
             "authenticated active broker or original store identity changed")
    _local_owner(bridge, resident)
    return observed


def _original_go(window, original_go):
    path, pin = original_go
    go = Path(path)
    _plain(go.parent, directory=True, private=True)
    _require(_pinned(go, pin, private=True).decode().strip() == window["approval_scope_sha256"],
             "resident operator uses a different original GO")
    return go


def _release(bridge, resident, plan, label, read_runtime, read_original_ack, *, sent_ack=None):
    from private_field_admission import OriginalSenderAck, release_field_window

    def resolve(**scope):
        _active(bridge, resident, plan, read_runtime)
        receipt = read_original_ack(**scope)
        _active(bridge, resident, plan, read_runtime)
        if sent_ack is not None:
            _require(type(receipt) is OriginalSenderAck and receipt.native_message == sent_ack["native_message"],
                     "original sender ACK differs from the independent readback")
        return receipt

    return release_field_window(bridge, label, resolve_original_ack=resolve)


def start_resident_window(scratch, plan_sha256, label, *, bridge, resident, original_go, read_runtime,
                          sender, project_prepared, read_original_ack, resident_transition=None):
    """Consume the existing GO, prepare one projection, and call the bound sender once."""
    from private_field_admission import arm_field_window

    plan, window = _prepared(bridge, resident, scratch, plan_sha256, label, resident_transition)
    _original_go(window, original_go)
    active = bridge.field_windows[window["mission"]]
    _require(callable(project_prepared) and callable(read_original_ack) and callable(read_runtime)
             and isinstance(sender, dict) and sender.get("node") == bridge.peer
             and sender.get("service") == "hermes-gateway.service"
             and sender.get("deployment_sha256") == active["sender_deployment_sha256"],
             "sender does not match the prospectively approved resident route")

    def prepare_and_send(original):
        _active(bridge, resident, plan, read_runtime)
        template = _pinned(original["template_path"], original["template_sha256"], private=True)
        projection = arm_field_window(bridge, label, goal=original["goal"], template_bytes=template, original_go=original_go)
        _active(bridge, resident, plan, read_runtime)
        ack = project_prepared(dict(projection), sender=sender)
        _require(isinstance(ack, dict) and ack.keys() == {"projection_id", "native_message", "recorded"}
                 and ack["projection_id"] == projection["projection_id"] and type(ack["recorded"]) is int
                 and ack["recorded"] == 1 and isinstance(ack["native_message"], str)
                 and re.fullmatch(r"om_[a-zA-Z0-9]+", ack["native_message"]) is not None,
                 "original native send needs independent readback")
        return _release(bridge, resident, plan, label, read_runtime, read_original_ack, sent_ack=ack)

    return admit_window(scratch, plan_sha256, label, original_go=original_go,
                        read_runtime=lambda: _active(bridge, resident, plan, read_runtime), native_start=prepare_and_send,
                        resident_transition=resident_transition)


def resume_resident_window(scratch, plan_sha256, label, *, bridge, resident, original_go, read_runtime, read_original_ack,
                           resident_transition=None):
    """Read back the original prepared projection once. Only the original release may advance."""
    plan, window = _prepared(bridge, resident, scratch, plan_sha256, label, resident_transition)
    _require(callable(read_original_ack) and callable(read_runtime), "resident recovery needs original readback")
    scope = window["approval_scope_sha256"]
    marker_pin = _sha((scope + "\n").encode())
    go = _original_go(window, original_go)
    _pinned(go.with_name(scope + ".launch-started"), marker_pin, private=True)
    _pinned(Path(scratch) / label / "launch-started", marker_pin, private=True)
    with bridge.kernel.store.transaction(write=False) as db:
        enrolled = db.execute("""SELECT window_policy FROM private_field_admissions
                                 WHERE mission=? AND approval_scope=?""", (window["mission"], scope)).fetchone()
        _require(enrolled is not None and enrolled[0] == _canonical(bridge.field_windows[window["mission"]]).decode(),
                 "original field window has no exact persisted arm to recover")
    return _release(bridge, resident, plan, label, read_runtime, read_original_ack)
