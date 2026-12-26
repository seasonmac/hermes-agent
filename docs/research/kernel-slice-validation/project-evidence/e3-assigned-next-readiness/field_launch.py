"""Run the separately authorized Mac activation and one original E3 field window."""

from functools import partial
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from activate_controller import LaunchdController, _activation, _marker_paths, activate
from field_admission import _private_folder, load_prepared
from field_native_start import _activation_inputs, start_original_window
from field_score import _pinned_bytes
from prepare_activation import RELEASE, _plain


def _supervisor(plan, supervisor):
    if supervisor is not None:
        return supervisor
    # Use the same stable service directory as the published activation receipts.
    parent = Path(plan["baseline"]["source_controller_dir"]).parent.parent
    _plain(parent, directory=True, private=True)
    return LaunchdController(parent, plan["destinations"]["launch_plist"])


def activate_mac(stage, plan_sha256, *, approval, read_runtime, read_history, supervisor=None):
    """Switch only the approved Mac service using the authenticated readback callbacks."""
    stage = Path(stage)
    plan, _ = _activation(stage, plan_sha256, approval)
    return activate(stage, plan_sha256, approval=approval, supervisor=_supervisor(plan, supervisor),
                    read_runtime=read_runtime, read_history=read_history)


def _settled_activation(stage, plan_sha256, approval):
    stage = Path(stage)
    plan, _ = _activation(stage, plan_sha256, approval)
    started, settled = _marker_paths(plan["baseline"], plan_sha256)
    try:
        for receipt in (started, settled):
            _plain(receipt, private=True)
        mark, result = (json.loads(receipt.read_bytes()) for receipt in (started, settled))
    except (OSError, ValueError) as error:
        raise ValueError("Mac controller activation has no completed private receipt") from error
    expected = {"release": RELEASE, "activation_plan_sha256": plan_sha256, "approval_sha256": approval[1]}
    history = mark.get("history_sha256") if isinstance(mark, dict) else None
    if (not isinstance(history, str) or not re.fullmatch(r"[0-9a-f]{64}", history)
            or mark != dict(expected, history_sha256=history) or result != dict(mark, state="activated")):
        raise ValueError("Mac activation did not settle under this exact approval")
    return plan, (stage / "activation-plan.json", plan_sha256)


def _check_modules(tree):
    if not sys.dont_write_bytecode:
        raise ValueError("run field admission in a dedicated Python process with bytecode writes disabled (-B)")
    modules = {file.stem: file for file in tree.glob("*.py")}
    modules["collab_runtime"] = tree / "collab_runtime" / "__init__.py"
    modules.update({name: tree / (name.replace(".", "/") + ".py")
                    for name in tuple(sys.modules) if name.startswith("collab_runtime.")})
    for name, file in modules.items():
        try:
            spec = find_spec(name)
        except (ImportError, ValueError) as error:
            raise ValueError("operator process does not resolve the sealed controller source") from error
        if spec is None or spec.origin != str(file):
            raise ValueError("operator process does not resolve the sealed controller source")


def _field_route(scratch, field_plan_sha256, label, activation, activation_plan):
    plan, _ = load_prepared(scratch, field_plan_sha256)
    paths = _activation_inputs(plan, activation_plan)
    if label not in {"A", "B"}:
        raise ValueError("unknown original field window")
    window, = (row for row in plan["windows"] if row["id"] == label)
    path, digest = paths["template"]
    default = json.loads(_pinned_bytes(Path(path), digest))
    scoped = json.loads(_pinned_bytes(scratch / label / "template.json", window["template_sha256"]))
    workers = {node: [row["prospective_sha256"], row["closed_sha256"]]
               for node, row in activation["worker_readback"].items()}
    if plan["workers"] != workers or any(scoped[key] != default[key] for key in ("nodes", "closed_nodes")):
        raise ValueError("original field window differs from the approved Mac and Ubuntu routes")
    return window


def start_window(*, controller, scratch, field_plan_sha256, label, original_go, sender_deployment,
                 read_runtime, supervisor=None, run_sender=subprocess.run):
    """Admit the one original projection after the exact Mac activation settled.

    The controller arguments are the same ``stage``, ``plan_sha256`` and
    ``approval`` passed to ``activate_mac``. Run in a dedicated Python ``-B``
    process resolving the installed 4f21 release. Supply the trusted readback,
    independent Ubuntu sender deployment and retained per-window GO. An
    interruption leaves ``<GO-scope>.admission-route.json`` beside the GO for
    ``field_admission_operator.restore_original`` and native reconciliation.
    """
    activation, activation_plan = _settled_activation(**controller)
    scratch = Path(scratch)
    window = _field_route(scratch, field_plan_sha256, label, activation, activation_plan)
    tree = Path(activation["destinations"]["controller"])
    _check_modules(tree)

    from field_admission_operator import _original, admission_route, server
    from field_sender_operator import bind_sender

    if server.__code__.co_filename != str(tree / "collab_runtime" / "feishu_bridge.py"):
        raise ValueError("temporary listener is outside the sealed controller source")
    original = _original(activation_plan)
    target = _supervisor(activation, supervisor)
    go_path = Path(original_go[0])
    _plain(go_path, private=True)
    go_directory = go_path.parent
    _private_folder(go_directory)
    scope = window["approval_scope_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", scope):
        raise ValueError("invalid original GO scope")
    receipt = go_directory / (scope + ".admission-route.json")
    route = partial(admission_route, activation_plan=activation_plan, supervisor=target, recovery_receipt=receipt)
    sender = bind_sender(scratch, field_plan_sha256, label, activation_plan=activation_plan,
                         sender_deployment=sender_deployment, run=run_sender)

    def read_bound_runtime():
        if (os.path.lexists(receipt) or os.path.lexists(receipt.with_suffix(".json.restored"))
                or target.read(original.service) != original.args):
            raise ValueError("the exact activated route is unavailable for original admission")
        return read_runtime()

    return start_original_window(scratch, field_plan_sha256, label, original_go=original_go,
                                 activation_plan=activation_plan, sender_deployment=sender_deployment,
                                 read_runtime=read_bound_runtime, admission_route=route, project_prepared=sender)
