"""Build a sealed offline proposal for the exact E3 resident controller switch."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import tempfile
from types import SimpleNamespace

from activate_controller import _paths
from field_admission import _canonical, load_prepared
from field_native_start import _activation_inputs, _sender_inputs
from prepare_activation import (
    BASE, BASE_FILES, CLOSED, CLOSED_FILE, KIT, NEW_PUBLIC, NODES, OLD_PUBLIC, PUBLIC_FILE, RELEASE,
    _baseline, _json, _launch, _pin, _pinned, _plain, _scratch, _tree,
)


RESIDENT_RELEASE = "e0a0ed92b7c5832c18790c636182bc1bb19d097b514b9d992b458297dfee91e5"
SOURCE_LOCK_SHA256 = "1772cb5d045803bb619a7eec61d52f31276ec79821ae2fc025acd305549527d6"
_ARTIFACTS = ("activation.plist", "prospective-policy.json", "prospective-template.json",
              "rollback.plist", "rollback-policy.json", "rollback-template.json")
_FIELD_FLAGS = {"private_file_acceptance_v1": True, "group_proposer_assigned_reads_v1": True}


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("ambiguous JSON in stage inputs")
    return values


def _document(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _sealed(reference):
    path, pin = reference
    path = Path(path)
    _plain(path.parent, directory=True, private=True)
    if _plain(path, private=True) & 0o222 or path.lstat().st_nlink != 1:
        raise ValueError("expected independently sealed stage input")
    return _pinned(path, pin, private=True)


def _activation(activation_plan, field):
    pin = activation_plan[1]
    path = Path(activation_plan[0])
    if path.name != "activation-plan.json":
        raise ValueError("expected the original 4f21 activation preparation")
    activation = _document(_sealed((path, pin)))
    _activation_inputs(field, activation_plan)
    base = activation["baseline"]
    if (base["controller_release"] != BASE or Path(base["source_controller_dir"]).name != BASE
            or activation["controller_files"] != 96 or activation["worker_sha256"] != NEW_PUBLIC):
        raise ValueError("activation preparation differs from the frozen predecessor or worker")
    artifacts = {name: _sealed((path.parent / name, activation["artifacts"][name])) for name in _ARTIFACTS}
    current = _baseline(base)
    _paths(activation, artifacts, current)
    return activation, artifacts, current


def _store(identity, config):
    if (identity.keys() != {"path", "device", "inode"}
            or any(type(identity[key]) is not int for key in ("device", "inode"))
            or config["database"] != identity["path"]):
        raise ValueError("observed store differs from the original controller config")
    path = Path(identity["path"])
    _plain(path.parent, directory=True, private=True)
    _plain(path, private=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        info, header = os.fstat(file.fileno()), file.read(64)
    if ((info.st_dev, info.st_ino) != (identity["device"], identity["inode"]) or info.st_nlink != 1
            or header[:16] != b"SQLite format 3\0" or header[18:20] != b"\1\1"
            or int.from_bytes(header[60:64], "big") != 5
            or any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm"))):
        raise ValueError("observed v5 store identity or rollback-journal mode differs")


def _workers(original, default, activation):
    current = _document(original)
    routes = activation["worker_readback"]
    if (routes.keys() != NODES or default["nodes"].keys() != NODES or current["nodes"].keys() != NODES
            or current["closed_nodes"].keys() != NODES
            or default["closed_nodes"] != current["closed_nodes"]
            or {key: value for key, value in default.items() if key != "nodes"}
            != {key: value for key, value in current.items() if key != "nodes"}
            or _FIELD_FLAGS.keys() & default.keys()):
        raise ValueError("default template changes the predecessor's non-public routes")
    pins = {}
    for node in ("mac", "ubuntu"):
        old, closed = current["nodes"][node], current["closed_nodes"][node]
        old_path, closed_path = Path(old["worker"]), Path(closed["worker"])
        new_path = old_path.parent.with_name(NEW_PUBLIC) / PUBLIC_FILE
        route = routes[node]
        if (old_path.name != PUBLIC_FILE or old_path.parent.name != OLD_PUBLIC
                or closed_path.name != CLOSED_FILE or old["sha256"] != OLD_PUBLIC or closed["sha256"] != CLOSED
                or default["nodes"][node] != dict(old, worker=str(new_path), sha256=NEW_PUBLIC)
                or (route["public"], route["closed"], route["prospective"]) != tuple(map(str, (old_path, closed_path, new_path)))
                or (route["public_sha256"], route["closed_sha256"], route["prospective_sha256"])
                != (OLD_PUBLIC, CLOSED, NEW_PUBLIC)):
            raise ValueError("original 4f21 worker paths or release pins differ")
        if node == "mac":
            _pinned(old_path, OLD_PUBLIC, private=True)
            _pinned(closed_path, CLOSED, private=True)
            if os.path.lexists(new_path):
                _pinned(new_path, NEW_PUBLIC, private=True)
        pins[node] = [NEW_PUBLIC, CLOSED]
    return pins


def _field_gate(field, folder, plan_pin, sender_pin, config, default):
    rows = field["windows"]
    budget, reserve = config.get("budget", 1000000), config.get("reserve", 10000)
    if ((type(budget), type(reserve)) != (int, int) or not 0 < reserve <= budget <= 2**63 - 1
            or any(len({row[key] for row in rows}) != 2 for key in ("mission", "approval_scope_sha256"))):
        raise ValueError("original A/B identity or budget differs")
    nodes, port = config["nodes"], config.get("port")
    tokens = [node.get("token") for node in nodes.values()]
    if (config["lead"] != "mac" or nodes.keys() != NODES or type(port) is not int or not 1 <= port <= 65535
            or not all(isinstance(token, str) and token.strip() for token in tokens) or len(set(tokens)) != 2):
        raise ValueError("resident witness requires exact independent loopback roles")
    roster = {name: {key: value for key, value in role.items() if key != "token"}
              for name, role in nodes.items()}
    windows = {}
    for row in rows:
        label = row["id"]
        template = _document(_sealed((folder / label / "template.json", row["template_sha256"])))
        channels = template["public_request_channels"]
        if (re.fullmatch(r"[A-Za-z0-9_-]{2,100}", row["mission"]) is None
                or any(re.fullmatch(r"[0-9a-f]{64}", row[key]) is None
                       for key in ("template_sha256", "approval_scope_sha256"))
                or len(channels) != 1 or template != dict(default, **_FIELD_FLAGS, public_request_channels=channels)):
            raise ValueError("field window differs from the original assigned-read scope")
        windows[label] = {key: row[key] for key in ("mission", "template_sha256", "approval_scope_sha256")}
        windows[label]["goal_sha256"] = field["goal_sha256"]
    return dict(field_plan_sha256=plan_pin, roster_sha256=_pin(_canonical([config["lead"], roster])),
                sender_deployment_sha256=sender_pin, budget=budget, reserve=reserve, windows=windows)


def _legacy(reference, gate, recover):
    if type(recover) is not bool or recover and reference is None:
        raise ValueError("original recovery needs a retained original identity")
    if reference is None:
        return None
    identity = _document(_sealed(reference))
    if (identity.keys() != {"mission", "attempt", "trigger", "node", "roster_sha256"}
            or any(not isinstance(value, str) or not value.strip() for value in identity.values())
            or identity["node"] not in NODES or identity["roster_sha256"] != gate["roster_sha256"]
            or any(row["mission"] == identity["mission"] for row in gate["windows"].values())):
        raise ValueError("original recovery identity differs from the predecessor roster")
    return identity


def _source(reference):
    path, pin = reference
    path = Path(path)
    if path.name != "source-lock.json" or pin != SOURCE_LOCK_SHA256:
        raise ValueError("expected exact e0a0ed92 candidate source lock")
    lock = _document(_pinned(path, pin))
    _plain(path.parent / lock["source_archive"])
    if lock["release_tree_sha256"] != RESIDENT_RELEASE or len(lock["files"]) != 98:
        raise ValueError("unexpected candidate release or source inventory")
    return path


def _ref(path, pin):
    return [str(path), pin]


def _destinations(old_tree):
    policy_dir = old_tree.parent.parent / f"private-e3-{RESIDENT_RELEASE[:8]}-policy"
    return old_tree.with_name(RESIDENT_RELEASE), policy_dir / "private.json", policy_dir / "template.json"


def _predecessor_permission_seal(base, controller):
    def needs_seal(path):
        info = path.lstat()
        return info.st_uid != os.getuid() or bool(info.st_mode & 0o277)

    paths = [Path(base[key + "_path"]) for key in ("controller_config", "policy", "default_template")]
    return {
        "controller_tree": str(controller) if needs_seal(controller) or any(map(needs_seal, controller.rglob("*"))) else None,
        "settings": [str(path) for path in paths if needs_seal(path)],
    }


def _manifest(output, activation, tree, store, artifacts, sources, identity, recover):
    base = activation["baseline"]
    old_tree = Path(base["source_controller_dir"])
    controller, policy, template = _destinations(old_tree)
    lock_directory = old_tree.parent.parent
    lock_file = lock_directory / (Path(base["launch_plist_path"]).stem + ".switch.lock")
    published = {
        "controller": {"source": str(tree), "destination": str(controller), "sha256": RESIDENT_RELEASE},
        "policy": {"source": str(output / "candidate-policy.json"),
                   "destination": str(policy), "sha256": _pin(artifacts["candidate-policy.json"])},
        "template": {"source": str(output / "candidate-template.json"),
                     "destination": str(template), "sha256": _pin(artifacts["candidate-template.json"])},
        "launch_plist": {"source": str(output / "activation.plist"), "destination": base["launch_plist_path"],
                         "sha256": _pin(artifacts["activation.plist"]), "stage_before_cutover": False},
        "public_workers": {node: {"source": str(tree / PUBLIC_FILE), "destination": route["prospective"],
                                  "sha256": NEW_PUBLIC} for node, route in activation["worker_readback"].items()},
    }
    predecessor = dict(release=BASE, plist=_ref(output / "rollback.plist", base["launch_plist_sha256"]),
                       policy=_ref(base["policy_path"], base["policy_sha256"]),
                       template=_ref(base["default_template_path"], base["default_template_sha256"]))
    candidate = dict(release=RESIDENT_RELEASE, plist=_ref(output / "activation.plist", published["launch_plist"]["sha256"]),
                     policy=_ref(policy, published["policy"]["sha256"]),
                     template=_ref(template, published["template"]["sha256"]))
    return {
        "schema": "hermes-e3-resident-cutover-v1", "activation_ready": False,
        "live_plist": base["launch_plist_path"],
        "config": _ref(base["controller_config_path"], base["controller_config_sha256"]),
        "store": dict(store), "targets": {"predecessor": predecessor, "candidate": candidate},
        "field_scope": _ref(output / "field-scope.json", _pin(artifacts["field-scope.json"])),
        "legacy_identity": identity, "recover_original": recover,
        "launchd": dict(activation["launchd"], lock_directory=str(lock_directory), lock_file=str(lock_file)),
        "predecessor_permission_seal": _predecessor_permission_seal(base, old_tree),
        "publication": published, "sources": {name: _ref(*value) for name, value in sources.items()},
        "artifacts": {name: _pin(raw) for name, raw in artifacts.items()},
    }


def prepare_resident_stage(*, scratch, activation_plan, candidate_source, field_preparation, sender_deployment,
                           live_store, legacy_identity=None, recover_original=False):
    """Read pinned site inputs and write draft bytes only in a separate private temp directory.

    Each file argument is a (path, sha256) pair. `candidate_source` pins the
    exact source lock, `field_preparation` gives its directory and plan pin,
    and `live_store` is the independently observed path/device/inode tuple
    expressed as a mapping. The proposal includes files for separate publication
    and review. It supplies no approval, evidence of current process health, or
    authority to initialize a ledger, publish files, or start a field window.
    """
    scratch = Path(scratch)
    folder, field_pin = Path(field_preparation[0]), field_preparation[1]
    source = _source(candidate_source)
    raw_field = _document(_sealed((folder / "plan.json", field_pin)))
    if [(row["id"], row["require_terminal_window"]) for row in raw_field["windows"]] != [("A", None), ("B", "A")]:
        raise ValueError("original A/B scope or order differs")
    field, _ = load_prepared(folder, field_pin)
    activation, original, live = _activation(activation_plan, field)
    base = activation["baseline"]
    _document(_sealed(sender_deployment))
    _sender_inputs(sender_deployment, field_pin, activation_plan[1])
    config = _document(live["controller_config"])
    _store(live_store, config)
    old_tree = Path(base["source_controller_dir"])
    rebuild = runpy.run_path(str(KIT / "rebuild.py"))
    _tree(old_tree, BASE, rebuild["tree_digest"], role="predecessor")
    template = original["prospective-template.json"]
    default = _document(template)
    if field["release"] != RELEASE or field["workers"] != _workers(live["default_template"], default, activation):
        raise ValueError("field plan differs from the original 4f21 template and workers")
    gate = _field_gate(field, folder, field_pin, sender_deployment[1], config, default)
    identity = _legacy(legacy_identity, gate, recover_original)
    controller, policy_path, template_path = _destinations(old_tree)
    plist, raw, _ = _launch(base, live, controller, policy_path, template_path)
    policy = _document(raw)
    if ({"field_admission_v1", "resident_witness_v1"} & policy.keys()
            or not isinstance(policy.get("mission_prefix"), str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,100}", policy["mission_prefix"]) is None):
        raise ValueError("predecessor policy differs from the ungated original scope")
    sources = dict(original_activation=activation_plan, candidate_source=candidate_source,
                   original_field=(folder / "plan.json", field_pin), sender_deployment=sender_deployment)
    if legacy_identity is not None:
        sources["legacy_identity"] = legacy_identity
    protected = [old_tree.parent.parent, Path(live_store["path"]), folder, source.parent,
                 Path(activation_plan[0]).parent, *(
        Path(base[name + "_path"]) for name in BASE_FILES
    ), *(Path(path) for path, _ in sources.values())]
    _scratch(scratch, protected)
    artifacts = {key: value for key, value in original.items() if key.startswith("rollback")}
    artifacts.update({"activation.plist": plist, "candidate-template.json": template,
                      "candidate-policy.json": _json(dict(policy, field_admission_v1=gate, resident_witness_v1=True)),
                      "field-scope.json": _json({"schema": "hermes-e3-rollback-field-scope-v1",
                          "field_plan_sha256": field_pin,
                          "windows": {label: row["mission"] for label, row in gate["windows"].items()}})})
    return _write_stage(scratch, source, rebuild, activation, live_store, artifacts, sources, identity, recover_original)


def _write_stage(scratch, source, rebuild, activation, store, artifacts, sources, identity, recover):
    output = Path(tempfile.mkdtemp(prefix=f"hermes-e3-{RESIDENT_RELEASE[:8]}-", dir=scratch))
    try:
        with redirect_stdout(StringIO()):
            rebuild["build"](SimpleNamespace(source=source.parent, output=output / "controller", release=RESIDENT_RELEASE))
        tree = output / "controller" / RESIDENT_RELEASE
        for filename, pin in ((PUBLIC_FILE, NEW_PUBLIC), (CLOSED_FILE, CLOSED)):
            _pinned(tree / filename, pin)
        plan = _manifest(output, activation, tree, store, artifacts, sources, identity, recover)
        for name, raw in {**artifacts, "cutover-plan.json": _json(plan)}.items():
            (output / name).write_bytes(raw)
        _store(store, _document(_baseline(activation["baseline"])["controller_config"]))
        for path in sorted(output.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            path.chmod(0o500 if path.is_dir() else 0o400)
        output.chmod(0o500)
    except BaseException:
        for path in (output, *output.rglob("*")):
            if path.is_dir():
                path.chmod(0o700)
        shutil.rmtree(output)
        raise
    return output
