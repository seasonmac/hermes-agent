"""Verify retained resident activation evidence for the original E3 pair."""

from io import BytesIO
import json
from pathlib import Path
import re
import runpy
from zipfile import BadZipFile, ZipFile

from field_admission import _canonical, _require, _resident_runtime_release, _sha
from field_score import _pinned_bytes
from prepare_activation import KIT


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous resident settlement evidence")
    return result


def _read(reference):
    path, pin = reference
    return json.loads(_pinned_bytes(Path(path), pin), object_pairs_hook=_unique)


def _prepared_windows(launch, launch_pin, deployment_pin):
    windows = []
    for window in launch["windows"]:
        original = {key: window[key] for key in ("mission", "template_sha256", "require_terminal_window")}
        original["id"] = window["label"]
        scope = dict(original, deployment_intent_sha256=deployment_pin, launch_intent_sha256=launch_pin,
                     original_marked_goal_sha256=launch["original_marked_goal_sha256"])
        windows.append(dict(original, approval_scope_sha256=_sha(_canonical(scope))))
    return windows


def _activated(refs, cutover):
    started, attempted, settled = (_read(refs[key]) for key in ("started", "candidate_started", "settled"))
    stamp = started["before_observed_at_ns"]
    before, final = refs["before"], refs["final"]
    before_name, final_name = (Path(item[0]).name for item in (before, final))
    status, legacy = settled["history"], settled["legacy_receipt_sha256"]
    _require(started == attempted == {
        "plan_sha256": refs["cutover_plan"][1], "approval_sha256": refs["cutover_approval"][1],
        "before_file": before_name, "before_sha256": before[1], "before_observed_at_ns": stamp,
    } and type(stamp) is int and stamp > 0
        and settled == dict(started, state="activated", history=status, final_file=final_name,
                            final_sha256=final[1], legacy_receipt_sha256=legacy)
        and ((status, legacy) == ("unchanged", None) or (
            status == "exact_original_completion" and cutover["legacy_identity"] is not None
            and isinstance(legacy, str) and re.fullmatch(r"[0-9a-f]{64}", legacy)
        )) and all(re.fullmatch(r"[A-Za-z0-9_-]+\.sqlite", name) for name in (before_name, final_name)),
        "original cutover did not settle as an activated resident controller")
    for path, pin in (before, final):
        _pinned_bytes(Path(path), pin)
    return stamp


def _build(ref, release):
    lock = _read(ref)
    pin = lock["source_archive_sha256"]
    _require(lock["release_tree_sha256"] == release and re.fullmatch(r"[0-9a-f]{64}", pin)
             and lock["source_archive"] == f"source-{pin}.zip", "build lock differs from the activated release")
    archive = _pinned_bytes(Path(ref[0]).with_name(lock["source_archive"]), pin)
    kit = runpy.run_path(str(KIT / "rebuild.py"))
    try:
        with ZipFile(BytesIO(archive)) as z:
            _require(sorted(z.namelist()) == sorted(lock["files"]), "resident source archive inventory differs")
            sources = {name: z.read(name) for name in z.namelist()}
    except BadZipFile as error:
        raise ValueError("invalid original resident source archive") from error
    _require(all(lock["files"][name] == {"package_path": kit["layout"](name), "sha256": _sha(raw)}
                 for name, raw in sources.items()), "resident source archive differs from its lock")
    return kit["package"](sources, release)


def verify_resident_pair(refs, launch, launch_pin, deployment, deployment_pin):
    """Resolve one independently approved activated release, without live reads."""
    prepared = _read(refs["prepared_plan"])
    plan_pin = refs["prepared_plan"][1]
    windows = _prepared_windows(launch, launch_pin, deployment_pin)
    models = prepared["models"]
    routes = deployment["local_and_single_remote_public_worker"]
    _require(prepared["windows"] == windows and prepared["release"] == launch["controller_release"]
             and prepared["goal_sha256"] == launch["original_marked_goal_sha256"]
             and prepared["default_template_sha256"] == deployment["prospective_default_template_sha256"]
             and prepared["controller_roster_sha256"] == deployment["baseline"]["controller_config_sha256"]
             and prepared["workers"] == {node: [routes[node]["source_sha256"],
                                               routes[node]["closed_worker_sha256_unchanged"]] for node in ("mac", "ubuntu")}
             and models.keys() == {"mac", "ubuntu"}
             and all(model.keys() == {"provider", "model"} and all(isinstance(v, str) and v.strip()
                     for v in model.values()) for model in models.values()), "resident transition changes the original A/B scope")

    cutover, approval, scope = (_read(refs[key]) for key in ("cutover_plan", "cutover_approval", "field_scope"))
    sources = cutover["sources"]
    _require(cutover["schema"] == "hermes-e3-resident-cutover-v1"
             and approval == {"approved": True, "operation": "switch_e3_resident_controller",
                              "plan_sha256": refs["cutover_plan"][1]} and approval["approved"] is True
             and cutover["field_scope"][1] == refs["field_scope"][1]
             and scope == {"schema": "hermes-e3-rollback-field-scope-v1", "field_plan_sha256": plan_pin,
                           "windows": {row["id"]: row["mission"] for row in windows}}
             and sources["original_field"][1] == plan_pin
             and sources["candidate_source"][1] == refs["source_lock"][1]
             and cutover["config"][1] == prepared["controller_roster_sha256"],
             "resident cutover approval differs from the original field plan or source lock")
    stamp = _activated(refs, cutover)

    target = cutover["targets"]["candidate"]
    resident = _read(refs["transition"])["resident_controller"]
    sender = sources["sender_deployment"][1]
    release = _resident_runtime_release(prepared, plan_pin, refs["transition"], resident,
                                        sender_deployment_sha256=sender)
    store, publication = cutover["store"], cutover["publication"]["controller"]
    policy = _read(refs["candidate_policy"])
    gate = policy["field_admission_v1"]
    expected_windows = {
        row["id"]: {key: row[key] for key in ("mission", "template_sha256", "approval_scope_sha256")}
        | {"goal_sha256": prepared["goal_sha256"]} for row in windows
    }
    _require(target["release"] == release == publication["sha256"] and release != cutover["targets"]["predecessor"]["release"]
             and target["policy"][1] == refs["candidate_policy"][1] and policy["resident_witness_v1"] is True
             and gate["field_plan_sha256"] == plan_pin and gate["sender_deployment_sha256"] == sender
             and gate["windows"] == expected_windows
             and target["template"] == [policy["template"], prepared["default_template_sha256"]]
             and resident["package"] == publication["destination"]
             and resident["policy_sha256"] == _sha(_canonical(policy))
             and store == {"path": resident["database"], "device": resident["database_device"],
                           "inode": resident["database_inode"]}
             and isinstance(resident["owner_instance_sha256"], str)
             and re.fullmatch(r"[0-9a-f]{64}", resident["owner_instance_sha256"]),
             "resident approval differs from the activated build, policy, owner or ledger")
    files = _build(refs["source_lock"], release)
    _require(all(_sha(files[name]) == resident[key] for name, key in (
        ("private_feishu_service.py", "service_sha256"), ("private_field_admission.py", "admission_sha256"),
    )) and [_sha(files[name]) for name in ("native_mission_worker.py", "native_generation_worker.py")]
        == prepared["workers"]["mac"] == prepared["workers"]["ubuntu"],
        "resident build does not reproduce the approved admission code or original workers")
    expected = {"resident_controller": resident, "database_identity": store, "policy_sha256": target["policy"][1],
                "default_template_sha256": target["template"][1], "controller_roster_sha256": cutover["config"][1]}
    return release, (expected, models, stamp)
