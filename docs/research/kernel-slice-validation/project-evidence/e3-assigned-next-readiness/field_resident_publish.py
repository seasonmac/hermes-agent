"""Publish only the approved, versioned Mac files for the exact E3 resident candidate."""

import argparse
import json
import os
from pathlib import Path

from activate_controller import LaunchdController, _file, _sync
from field_admission import load_prepared
from field_native_start import _sender_inputs
from field_resident_cutover import _target
from field_resident_stage import (
    RESIDENT_RELEASE, _activation, _destinations, _document, _field_gate, _legacy, _manifest, _sealed,
    _source, _store, _workers,
)
from prepare_activation import PUBLIC_FILE, RELEASE, _json, _launch, _pin, _pinned, _plain


OPERATION = "publish_e3_resident_candidate"


def _authorized(reference, approval):
    plan = _document(_sealed(reference))
    grant = _document(_sealed(approval))
    if (grant != {"operation": OPERATION, "approved": True, "plan_sha256": reference[1]}
            or grant["approved"] is not True or Path(reference[0]).name != "cutover-plan.json"
            or plan["schema"] != "hermes-e3-resident-cutover-v1" or plan["activation_ready"] is not False):
        raise ValueError("no separate approval for the exact resident candidate publication")
    return plan


def _source_inputs(plan):
    sources = plan["sources"]
    field_path, field_pin = sources["original_field"]
    field_path = Path(field_path)
    if field_path.name != "plan.json" or field_path.parent == field_path:
        raise ValueError("publication requires the original sealed A/B plan")
    sealed_field = _document(_sealed(sources["original_field"]))
    if [(row["id"], row["require_terminal_window"]) for row in sealed_field["windows"]] != [("A", None), ("B", "A")]:
        raise ValueError("publication differs from the original A/B window order")
    field, _ = load_prepared(field_path.parent, field_pin)
    activation, artifacts, live = _activation(sources["original_activation"], field)
    _document(_sealed(sources["sender_deployment"]))
    _sender_inputs(sources["sender_deployment"], field_pin, sources["original_activation"][1])
    config = _document(live["controller_config"])
    template = _document(artifacts["prospective-template.json"])
    if field["release"] != RELEASE or field["workers"] != _workers(live["default_template"], template, activation):
        raise ValueError("publication worker pins differ from the original field routes")
    gate = _field_gate(field, field_path.parent, field_pin, sources["sender_deployment"][1], config, template)
    return activation, artifacts, live, config, gate


def _draft_artifacts(draft, activation, original, live, gate):
    base = activation["baseline"]
    tree, policy, template = _destinations(Path(base["source_controller_dir"]))
    plist, raw, _ = _launch(base, live, tree, policy, template)
    policy_value = _document(raw)
    if {"field_admission_v1", "resident_witness_v1"} & policy_value.keys():
        raise ValueError("predecessor policy differs from the ungated original scope")
    artifacts = {name: data for name, data in original.items() if name.startswith("rollback")}
    artifacts.update({
        "activation.plist": plist, "candidate-template.json": original["prospective-template.json"],
        "candidate-policy.json": _json(dict(policy_value, field_admission_v1=gate, resident_witness_v1=True)),
        "field-scope.json": _json({"schema": "hermes-e3-rollback-field-scope-v1",
                                  "field_plan_sha256": gate["field_plan_sha256"],
                                  "windows": {label: row["mission"] for label, row in gate["windows"].items()}}),
    })
    for name, raw in artifacts.items():
        _sealed((draft / name, _pin(raw)))
    return artifacts


def _inventory(root, expected):
    """Read the complete tree and reject links, writable modes and extra entries."""
    directories = {root / parent for name in expected for parent in Path(name).parents}
    paths = {root / name: pin for name, pin in expected.items()}
    if _plain(root, directory=True, private=True) != 0o500 or set(root.rglob("*")) != (directories - {root}) | paths.keys():
        raise ValueError("publication tree is partial or has unexpected entries")
    if any(_plain(path, directory=True, private=True) != 0o500 for path in directories):
        raise ValueError("publication directories must have owner read-only access")
    files = {}
    for path, pin in paths.items():
        if _plain(path, private=True) != 0o400 or path.lstat().st_nlink != 1:
            raise ValueError("publication files must be unique and owner read-only")
        files[path.relative_to(root).as_posix()] = _pinned(path, pin, private=True)
    return files


def _scope(reference, plan):
    activation, original, live, config, gate = _source_inputs(plan)
    _store(plan["store"], config)
    draft = Path(reference[0]).parent
    sources = plan["sources"]
    artifact = _draft_artifacts(draft, activation, original, live, gate)
    source = _source(sources["candidate_source"])
    lock = _document(_pinned(source, sources["candidate_source"][1]))
    _pinned(source.parent / lock["source_archive"], lock["source_archive_sha256"])
    tree = draft / "controller" / RESIDENT_RELEASE
    files = _inventory(tree, {item["package_path"]: item["sha256"] for item in lock["files"].values()})
    identity = _legacy(sources.get("legacy_identity"), gate, plan["recover_original"])
    expected = _manifest(draft, activation, tree, plan["store"], artifact, sources, identity, plan["recover_original"])
    # A formerly writable predecessor may have been independently sealed after drafting.
    if {key: value for key, value in plan.items() if key != "predecessor_permission_seal"} != {
            key: value for key, value in expected.items() if key != "predecessor_permission_seal"}:
        raise ValueError("publication differs from the exact draft inputs or destinations")
    publication = expected["publication"]
    policy = Path(publication["policy"]["destination"])
    template = Path(publication["template"]["destination"])
    worker = Path(publication["public_workers"]["mac"]["destination"])
    return {
        Path(publication["controller"]["destination"]): files,
        policy.parent: {policy.name: artifact["candidate-policy.json"], template.name: artifact["candidate-template.json"]},
        worker.parent: {worker.name: files[PUBLIC_FILE]},
    }


def _check_bundles(bundles):
    missing = []
    for path, files in bundles.items():
        _plain(path.parent, directory=True)
        parent = path.parent.lstat()
        if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
            raise ValueError("publication parent can be written by another account")
        if not os.path.lexists(path):
            missing.append(path)
        else:
            _inventory(path, {name: _pin(raw) for name, raw in files.items()})
    return missing


def _publish_bundle(root, files):
    root.mkdir(mode=0o700)
    directories = {root}
    for name, raw in files.items():
        path = root / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directories.update(item for item in path.parents if item.is_relative_to(root))
        _file(path, raw, accept_matching=False)
        path.chmod(0o400)
        _sync(path)
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        directory.chmod(0o500)
        _sync(directory, directory=True)
    _sync(root.parent, directory=True)


def _predecessor(plan, live, supervisor, service, pin):
    if any(os.path.lexists(live.parent / (pin + suffix))
           for suffix in (".cutover-started", ".cutover-candidate-started", ".cutover-settled")):
        raise ValueError("resident cutover was already attempted")
    _store(plan["store"], _document(_sealed(plan["config"])))
    target = _target(plan["targets"]["predecessor"], plan["config"][0], live)
    if _plain(live, private=True) != 0o600:
        raise ValueError("running predecessor plist permissions differ from the sealed plan")
    with os.fdopen(os.open(live, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as plist:
        info = os.fstat(plist.fileno())
        raw = plist.read()
    if (info.st_nlink != 1 or raw != target.plist or supervisor.read(service) != list(target.command)
            or not os.path.samestat(live.lstat(), info)):
        raise ValueError("running predecessor differs from the approved publication scope")
    return info.st_dev, info.st_ino


def publish_resident_candidate(reference, *, approval, supervisor=None):
    """With an independently pinned owner grant, publish the three exact Mac bundles."""
    plan = _authorized(reference, approval)
    bundles = _scope(reference, plan)
    live = Path(plan["live_plist"])
    lock = Path(plan["launchd"]["lock_directory"])
    service = plan["launchd"]["service"]
    supervisor = supervisor or LaunchdController(lock, live)
    if supervisor.lock_directory != lock or supervisor.plist != live:
        raise ValueError("publication must use the original service switch lock")
    with supervisor.exclusive(service):
        if _authorized(reference, approval) != plan or _scope(reference, plan) != bundles:
            raise ValueError("publication inputs changed before locking")
        registered = _predecessor(plan, live, supervisor, service, reference[1])
        missing = _check_bundles(bundles)
        for path in missing:
            _publish_bundle(path, bundles[path])
        if _check_bundles(bundles):
            raise ValueError("publication is incomplete after writing")
        _target(plan["targets"]["candidate"], plan["config"][0], live)
        if _predecessor(plan, live, supervisor, service, reference[1]) != registered:
            raise ValueError("running predecessor registration changed during publication")
    return {"status": "published" if missing else "already_published", "release_sha256": RESIDENT_RELEASE,
            "source_files": len(next(iter(bundles.values()))), "plan_sha256": reference[1],
            "approval_sha256": approval[1],
            "mac_public_worker_sha256": plan["publication"]["public_workers"]["mac"]["sha256"],
            "policy_sha256": plan["publication"]["policy"]["sha256"],
            "template_sha256": plan["publication"]["template"]["sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", nargs=2, metavar=("PATH", "SHA256"), required=True)
    parser.add_argument("--approval", nargs=2, metavar=("PATH", "SHA256"), required=True)
    args = parser.parse_args()
    print(json.dumps(publish_resident_candidate(args.plan, approval=args.approval), sort_keys=True))


if __name__ == "__main__":
    main()
