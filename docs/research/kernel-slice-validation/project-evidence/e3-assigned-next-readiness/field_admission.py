"""Prepare exact frozen windows and gate the existing native one-start operation."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from field_score import _pinned_bytes


def _sha(raw):
    return sha256(raw).hexdigest()


def _canonical(body):
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _write(path, raw):
    with path.open("xb") as file:
        file.write(raw)
    path.chmod(0o400)


def _consume_original(marker, raw):
    try:
        with marker.open("xb") as file:
            file.write(raw)
            file.flush()
            os.fchmod(file.fileno(), 0o400)
            os.fsync(file.fileno())
    except FileExistsError as error:
        raise ValueError("original field start was already attempted") from error
    directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _sealed_file(root, name, pin):
    _require(Path(name).name == name, "invalid name in frozen field handoff")
    return _pinned_bytes(root / name, pin)


def _handoff_name(root, reference):
    path = Path(reference)
    _require((path.parent.resolve() == root) if path.is_absolute() else path.parent == Path("."),
             "frozen file reference is outside its handoff")
    return path.name


def _window_files(root, source_archive, frozen, source, preregistered, default, flags, files):
    label, name = frozen["label"], _handoff_name(root, frozen["template_file"])
    members = source["members_sha256"]
    _require(frozen["template_sha256"] == files[name] and frozen["exact_start_count"] == 1
             and frozen["members"] == len(members) == len(set(members)) == source["first_page_count"]
             == source["candidate_worker_projected_members"]
             and frozen["membership_sha256"] == _sha(_canonical(members))
             and frozen["index_body_sha256"] == source["body_sha256"]
             and frozen["exact_index_receipt_sha256"] == source["http_response_receipt_sha256"],
             "field template or exact source seal differs from the authorized window")
    template_raw = _sealed_file(root, name, files[name])
    template = json.loads(template_raw)
    channel, = template["public_request_channels"]
    _require(channel["url"] == preregistered["index"]
             and template == dict(default, **flags, public_request_channels=[channel]),
             "field template differs from the frozen default, source or field-only flags")
    source_raw = _sealed_file(source_archive, label + ".json", source["body_sha256"])
    receipt = _sealed_file(source_archive, label + "-source-receipt.json", source["http_response_receipt_sha256"])
    return template_raw, source_raw, receipt, channel["name"]


def prepare_field(*, handoff, handoff_sha256, scratch, preregistration, source_preflight, source_archive):
    """Materialize the local plan, exact templates and source seals for the proven operator flow."""
    try:
        root, scratch, source_archive = map(Path, (handoff, scratch, source_archive))
        root = root.resolve(strict=True)
        manifest_raw = _sealed_file(root, "masked-receipt.json", handoff_sha256)
        masked = json.loads(manifest_raw)
        files = masked["files"]
        launch_pin, deployment_pin = (files[name] for name in ("launch-intent.json", "deployment-intent.json"))
        launch = json.loads(_sealed_file(root, "launch-intent.json", launch_pin))
        deployment = json.loads(_sealed_file(root, "deployment-intent.json", deployment_pin))
        readback_pin = files["current-route-readback.json"]
        readback = json.loads(_sealed_file(root, "current-route-readback.json", readback_pin))
        default_name = _handoff_name(root, deployment["prospective_default_template"])
        default_pin = deployment["prospective_default_template_sha256"]
        default_raw = _sealed_file(root, default_name, default_pin)
        default = json.loads(default_raw)
        source_pin = launch["source_preflight_outcome_sha256"]
        sampling_pin = launch["source_preregistration_sha256"]
        source = json.loads(_pinned_bytes(Path(source_preflight), source_pin))
        sampling_raw = _pinned_bytes(Path(preregistration), sampling_pin)
        sampling = json.loads(sampling_raw)
        flags = launch["field_template_only_flags"]
        goal = launch["original_marked_goal"]
        roster = launch["authorized_existing_private_route"]
        release, worker = masked["candidate_release"], masked["candidate_public_worker_sha256"]
        _require(launch["deployment_intent_sha256"] == deployment_pin and default_pin == files[default_name]
                 and launch["observed_predeployment_route_sha256"] == readback_pin
                 and release == launch["controller_release"] == deployment["controller_release"]
                 and worker == launch["assigned_worker_sha256"]
                 and goal.startswith("【测试】") and _sha(goal.encode()) == launch["original_marked_goal_sha256"]
                 == sampling["marked_objective_sha256"]
                 and launch["order"] == ["A", "B"] and launch["maximum_starts"] == 2
                 and [row["label"] for row in launch["windows"]] == ["A", "B"]
                 and roster == {"sender": "ubuntu", "recipient": "mac",
                                "controller_roster_sha256": deployment["baseline"]["controller_config_sha256"]}
                 and flags == {"group_proposer_assigned_reads_v1": True, "private_file_acceptance_v1": True}
                 and not (flags.keys() & default.keys()),
                 "local preparation differs from the frozen private field launch")
        routes = deployment["local_and_single_remote_public_worker"]
        workers, models = {}, {}
        for node in ("mac", "ubuntu"):
            closed = routes[node]["closed_worker_sha256_unchanged"]
            provider, model = (readback["nodes"][node][key] for key in ("provider", "model"))
            _require(default["nodes"][node]["sha256"] == routes[node]["source_sha256"] == worker
                     and default["closed_nodes"][node]["sha256"] == closed
                     and all(isinstance(value, str) and value for value in (provider, model)),
                     "frozen routes do not match the exact controller activation")
            workers[node] = [worker, closed]
            models[node] = {"provider": provider, "model": model}
        prepared, windows, protocol_windows, channel_names = {}, {}, [], set()
        sampled = {row["id"]: row for row in sampling["windows"]}
        for frozen in launch["windows"]:
            label, mission = frozen["label"], frozen["mission"]
            previous = None if label == "A" else "A"
            _require(frozen["require_terminal_window"] == previous and re.fullmatch(r"[A-Za-z0-9_-]+", mission),
                     "invalid frozen field window identity or order")
            template, raw, receipt, channel = _window_files(
                root, source_archive, frozen, source["windows"][label], sampled[label], default, flags, files,
            )
            bound = {"id": label, "mission": mission, "template_sha256": frozen["template_sha256"],
                     "require_terminal_window": previous}
            scope = dict(bound, deployment_intent_sha256=deployment_pin,
                         launch_intent_sha256=launch_pin, original_marked_goal_sha256=launch["original_marked_goal_sha256"])
            windows[label] = dict(bound, approval_scope_sha256=_sha(_canonical(scope)))
            prepared[label] = (template, raw, receipt)
            protocol_windows.append(dict(sampled[label], population=sampled[label]["source"]))
            channel_names.add(channel)
        _require(len({row["mission"] for row in windows.values()}) == 2 and len(channel_names) == 1,
                 "frozen windows do not share the original objective and route")
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("missing or invalid frozen field admission evidence") from error

    membership = _canonical({"sampling_sha256": sampling_pin, "windows": source["windows"]})
    protocol = _canonical({"experiment": sampling["experiment"], "goal": goal, "release": release,
                           "channel_name": channel_names.pop(), "windows": protocol_windows,
                           "sampling_sha256": sampling_pin, "membership_sha256": _sha(membership)})
    plan = _canonical({"release": release, "protocol_sha256": _sha(protocol),
                       "default_template_sha256": default_pin,
                       "controller_roster_sha256": roster["controller_roster_sha256"],
                       "goal_sha256": launch["original_marked_goal_sha256"], "workers": workers, "models": models,
                       "windows": list(windows.values())})
    scratch.mkdir(mode=0o700)
    (scratch / "sealed-indexes").mkdir(mode=0o700)
    for label, (template, raw, receipt) in prepared.items():
        folder = scratch / label
        folder.mkdir(mode=0o700)
        _write(folder / "template.json", template)
        _write(folder / "peer-mission", windows[label]["mission"].encode())
        _write(scratch / "sealed-indexes" / (label + ".json"), raw)
        _write(scratch / "sealed-indexes" / (label + "-source-receipt.json"), receipt)
    _write(scratch / "sampling.json", sampling_raw)
    _write(scratch / "membership.json", membership)
    _write(scratch / "protocol.json", protocol)
    _write(scratch / "plan.json", plan)
    return {"plan_sha256": _sha(plan), "protocol_sha256": _sha(protocol),
            "approval_scope_sha256": {label: row["approval_scope_sha256"] for label, row in windows.items()}}


def _private_folder(folder):
    info = folder.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not (info.st_mode & 0o077),
             "field preparation requires its owner-private workspace")


def load_prepared(scratch, plan_sha256):
    """Read the bound plan/protocol in the shape used by the existing watch and proof steps."""
    root = Path(scratch)
    _private_folder(root)
    plan = json.loads(_pinned_bytes(root / "plan.json", plan_sha256))
    protocol = json.loads(_pinned_bytes(root / "protocol.json", plan["protocol_sha256"]))
    _require(plan["release"] == protocol["release"] and _sha(protocol["goal"].encode()) == plan["goal_sha256"],
             "prepared field protocol differs from the frozen plan")
    _pinned_bytes(root / "sampling.json", protocol["sampling_sha256"])
    membership = json.loads(_pinned_bytes(root / "membership.json", protocol["membership_sha256"]))
    _private_folder(root / "sealed-indexes")
    for window in plan["windows"]:
        label = window["id"]
        folder = root / label
        _private_folder(folder)
        _pinned_bytes(folder / "template.json", window["template_sha256"])
        _pinned_bytes(folder / "peer-mission", _sha(window["mission"].encode()))
        source = membership["windows"][label]
        _sealed_file(root / "sealed-indexes", label + ".json", source["body_sha256"])
        _sealed_file(root / "sealed-indexes", label + "-source-receipt.json", source["http_response_receipt_sha256"])
    return plan, protocol


def _resident_runtime_release(plan, plan_sha256, transition, resident, *, sender_deployment_sha256=None):
    if transition is None:
        return plan["release"]

    def unique(pairs):
        values = dict(pairs)
        _require(len(values) == len(pairs), "ambiguous resident transition approval")
        return values

    path, pin = transition
    path = Path(path)
    _private_folder(path.parent)
    info = path.lstat()
    _require(path.is_absolute() and path.resolve() == path and stat.S_ISREG(info.st_mode)
             and info.st_uid == os.getuid() and not info.st_mode & 0o077,
             "resident transition requires a separate owner-private approval")
    record = json.loads(_pinned_bytes(path, pin), object_pairs_hook=unique)
    _require(isinstance(record, dict) and isinstance(resident, dict), "invalid resident transition approval")
    target, sender = resident.get("release"), record.get("sender_deployment_sha256")
    expected = {"schema": "hermes-e3-resident-transition-v1", "authorized": True,
                "original_plan_sha256": plan_sha256, "original_release": plan["release"], "resident_controller": resident,
                "sender_deployment_sha256": sender,
                "approval_scope_sha256": {window["id"]: window["approval_scope_sha256"] for window in plan["windows"]}}
    _require(isinstance(target, str) and re.fullmatch(r"[a-f0-9]{64}", target) and target != plan["release"]
             and isinstance(sender, str) and re.fullmatch(r"[a-f0-9]{64}", sender)
             and sender_deployment_sha256 in (None, sender) and _canonical(record) == _canonical(expected),
             "resident transition approval differs from the original scope or installed candidate")
    return target


def admit_window(scratch, plan_sha256, label, *, original_go, read_runtime, native_start, resident_transition=None):
    """Gate one original start before invoking the existing operator transport adapter.

    The trusted operator supplies the original retained GO and its independent
    digest, and binds the runtime and sender adapters to their authenticated
    routes. The exact window scope goes in GO. read_runtime performs the existing
    authenticated health and original-state checks. native_start issues and
    verifies the single prepared peer projection and restores the default
    controller route. Reconcile an ambiguous outcome against its original native
    scope, retaining the attempt marker beside the original GO.
    An independently sealed resident transition can authorize a new installed
    release while preserving the exact original plan and approval scope.
    Use the native operation inside historical ops.admit after its marker check
    and write. The old whole ops.admit function would try to consume the marker again.
    """
    root = Path(scratch)
    try:
        _require(label in ("A", "B"), "invalid E3 window")
        plan, protocol = load_prepared(root, plan_sha256)
        window, = (row for row in plan["windows"] if row["id"] == label)
        marker = root / label / "launch-started"
        _require(not os.path.lexists(marker), "original field start was already attempted")
        go_path, go_pin = original_go
        go_path = Path(go_path)
        go_dir = go_path.parent.resolve(strict=True)
        _private_folder(go_dir)
        go = _pinned_bytes(go_dir / go_path.name, go_pin)
        scope = window["approval_scope_sha256"]
        _require(go.decode().strip() == scope,
                 "no independently approved GO for this exact original window")
        durable_marker = go_dir / (scope + ".launch-started")
        _require(not os.path.lexists(durable_marker), "original field start was already attempted")
        actual = read_runtime()
        expected_release = _resident_runtime_release(plan, plan_sha256, resident_transition, actual.get("resident_controller"))
        _require(actual["controller_authenticated"] is True and actual["release"] == expected_release
                 and actual["default_template_sha256"] == plan["default_template_sha256"]
                 and actual["controller_roster_sha256"] == plan["controller_roster_sha256"]
                 and all(actual[node]["workers"] == plan["workers"][node] and actual[node]["feishu"] == "connected"
                         and all(actual[node][key] == value for key, value in plan["models"][node].items())
                         for node in ("mac", "ubuntu"))
                 and all(actual[key] == 0 for key in ("inflight_controller_jobs", "unconsumed_current_human_grants",
                                                      "unacknowledged_projections"))
                 and actual["windows"][label]["queued"] is False,
                 "fresh authenticated runtime differs from the sealed original admission")
        previous = window["require_terminal_window"]
        if previous is not None:
            prior = actual["windows"][previous]
            _require(prior.get("replied") is True or prior.get("blocked") is True,
                     "window A has no original terminal result")
        marker_bytes = (scope + "\n").encode()
        _consume_original(durable_marker, marker_bytes)
        _write(marker, marker_bytes)
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("original field admission lacks its exact authorized scope") from error
    return native_start(dict(window, template_path=root / label / "template.json", goal=protocol["goal"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("handoff", "scratch", "preregistration", "source-archive", "source-preflight"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--handoff-sha256", required=True)
    print(json.dumps(prepare_field(**vars(parser.parse_args())), indent=2))
