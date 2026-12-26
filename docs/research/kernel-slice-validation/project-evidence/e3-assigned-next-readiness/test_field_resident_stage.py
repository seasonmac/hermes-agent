"""Exercise E3 site preparation using exact release archives and isolated site files."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from field_admission import _canonical
from prepare_activation import RELEASE
from test_prepare_activation import _pin, _put, activation


RESIDENT = "e0a0ed92b7c5832c18790c636182bc1bb19d097b514b9d992b458297dfee91e5"
CANDIDATE_LOCK = "1772cb5d045803bb619a7eec61d52f31276ec79821ae2fc025acd305549527d6"


def _reference(path):
    return path, _pin(path.read_bytes())


def _seal_tree(path):
    for member in sorted(path.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        member.chmod(0o500 if member.is_dir() else 0o400)
    path.chmod(0o500)


def _field_plan(root, original, config_pin):
    windows, membership = [], {}
    goal = "【测试】Follow the isolated scope."
    for label, previous in (("A", None), ("B", "A")):
        template = dict(original, private_file_acceptance_v1=True, group_proposer_assigned_reads_v1=True,
                        public_request_channels=[{"name": "test-channel", "url": f"https://fixtures.invalid/{label}"}])
        window = f"original-window-{label}"
        raw = _canonical(template)
        _put(root / label / "template.json", raw, mode=0o400)
        _put(root / label / "peer-mission", window.encode(), mode=0o400)
        index = _put(root / "sealed-indexes" / f"{label}.json", b"{}", mode=0o400)
        receipt = _put(root / "sealed-indexes" / f"{label}-source-receipt.json", b"[]", mode=0o400)
        membership[label] = dict(body_sha256=_reference(index)[1], http_response_receipt_sha256=_reference(receipt)[1])
        windows.append(dict(id=label, mission=window, require_terminal_window=previous,
                            template_sha256=_pin(raw), approval_scope_sha256=_pin(label.encode())))
    for path in (root, root / "A", root / "B", root / "sealed-indexes"):
        path.chmod(0o700)
    source = _put(root / "membership.json", {"windows": membership}, mode=0o400)
    sampling = _put(root / "sampling.json", b"{}", mode=0o400)
    protocol = _put(root / "protocol.json", dict(goal=goal, release=RELEASE,
                    sampling_sha256=_reference(sampling)[1], membership_sha256=_reference(source)[1]), mode=0o400)
    return _put(root / "plan.json", dict(release=RELEASE, goal_sha256=_pin(goal.encode()),
                controller_roster_sha256=config_pin, default_template_sha256=_pin(json.dumps(original).encode()),
                workers={node: [original["nodes"][node]["sha256"], original["closed_nodes"][node]["sha256"]]
                         for node in ("mac", "ubuntu")},
                models={node: {"provider": "fixture-provider", "model": node} for node in ("mac", "ubuntu")},
                protocol_sha256=_reference(protocol)[1], windows=windows), mode=0o400)


@pytest.fixture
def site(activation, tmp_path, monkeypatch, request):
    f = activation
    database = tmp_path / "ledger.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA user_version=5")
        connection.execute("CREATE TABLE original(id PRIMARY KEY)")
    database.chmod(0o600)
    config = {"database": str(database), "lead": "mac", "port": 7342, "budget": 50000, "reserve": 5000,
              "nodes": {node: {"token": f"private-{node}", "app_id": f"app-{node}"} for node in ("mac", "ubuntu")}}
    if getattr(request, "param", None) == "duplicate-role-token":
        config["nodes"]["ubuntu"]["token"] = config["nodes"]["mac"]["token"]
    blueprints = ("controller_config", "policy", "default_template")
    for item in blueprints:
        path = Path(f.base[item + "_path"])
        if item == "controller_config":
            _put(path, config, mode=0o400)
        elif item == "policy":
            policy = json.loads(path.read_bytes())
            _put(path, dict(policy, mission_prefix="private-", extra_behavior={"enabled": True}), mode=0o400)
        else:
            path.chmod(0o400)
        path.parent.chmod(0o700)
        f.base[item + "_sha256"] = _reference(path)[1]
    f.plist.parent.chmod(0o700)
    _seal_tree(Path(f.base["source_controller_dir"]))
    f.seal()
    f.scratch.mkdir(mode=0o700)
    old = f.app.prepare(f.archive, scratch=f.scratch)
    monkeypatch.syspath_prepend(str(old / "controller" / RELEASE))
    if getattr(request, "param", None) == "writable-predecessor":
        Path(f.base["source_controller_dir"]).chmod(0o700)
        for item in blueprints:
            Path(f.base[item + "_path"]).chmod(0o600)
    prepared = _field_plan(tmp_path / "field", f.wanted, f.base["controller_config_sha256"])
    activation_pin, field_pin = _reference(old / "activation-plan.json")[1], _reference(prepared)[1]
    sender = _put(tmp_path / "sender.json", dict(schema="hermes-e3-ubuntu-sender-deployment-v1", authorized=True,
                  node="ubuntu", field_plan_sha256=field_pin, activation_plan_sha256=activation_pin,
                  service="hermes-gateway.service", journal_directory="/fixture/mission-feishu-gateway",
                  plugin_sha256="48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980",
                  previous_process={"pid": 42, "invocation_sha256": "1" * 64},
                  active_process={"pid": 43, "invocation_sha256": "2" * 64}), mode=0o400)
    stat = database.stat()
    output = tmp_path / "proposal"
    output.mkdir(mode=0o700)
    return dict(scratch=output, activation_plan=_reference(old / "activation-plan.json"),
                candidate_source=(f.app.KIT / "releases" / RESIDENT[:8] / "source-lock.json", CANDIDATE_LOCK),
                field_preparation=(prepared.parent, field_pin), sender_deployment=_reference(sender),
                live_store={"path": str(database), "device": stat.st_dev, "inode": stat.st_ino})


def test_stage_binds_original_windows_preserves_site_and_fits_the_existing_switch(site):
    from field_resident_cutover import _plan, _target
    from field_resident_stage import prepare_resident_stage

    original, _ = site["activation_plan"]
    frozen = json.loads(original.read_bytes())
    current = {name: Path(path) for name, path in frozen["baseline"].items() if name.endswith("_path")}
    current["store"] = Path(site["live_store"]["path"])
    before = {path: (path.stat(), path.read_bytes()) for path in current.values()}
    output = prepare_resident_stage(**site)
    manifest_ref = _reference(output / "cutover-plan.json")
    manifest = json.loads(manifest_ref[0].read_bytes())
    assert manifest["activation_ready"] is False
    assert manifest["store"] == site["live_store"]
    assert manifest["targets"]["candidate"]["release"] == RESIDENT
    assert manifest["launchd"]["lock_file"] == str(
        Path(frozen["baseline"]["source_controller_dir"]).parent.parent / (current["launch_plist_path"].stem + ".switch.lock")
    )
    assert not list(output.glob("*approval*"))
    for path, (stat, raw) in before.items():
        assert (path.stat().st_ino, path.stat().st_mode, path.read_bytes()) == (stat.st_ino, stat.st_mode, raw)
    for name, key in (("rollback.plist", "launch_plist_path"), ("rollback-policy.json", "policy_path"),
                      ("rollback-template.json", "default_template_path")):
        assert (output / name).read_bytes() == before[current[key]][1]
    assert (output / "candidate-template.json").read_bytes() == (original.parent / "prospective-template.json").read_bytes()

    policy = json.loads((output / "candidate-policy.json").read_bytes())
    tree = Path(manifest["publication"]["controller"]["source"])
    load_candidate = """
import json
import sys

sys.path.insert(0, sys.argv[1])
from private_field_admission import policy
from private_resident_witness import enabled

configured = json.load(sys.stdin)
windows = policy(configured)
print(json.dumps([enabled(configured, windows), sorted(windows)]))
"""
    parsed = subprocess.run([sys.executable, "-I", "-B", "-c", load_candidate, str(tree)],
                            input=json.dumps(policy), text=True, capture_output=True, check=True, timeout=10)
    assert json.loads(parsed.stdout) == [True, ["original-window-A", "original-window-B"]]
    prospective = json.loads((original.parent / "prospective-policy.json").read_bytes())
    prospective["template"] = manifest["targets"]["candidate"]["template"][0]
    assert policy.pop("resident_witness_v1") is True
    gate = policy.pop("field_admission_v1")
    assert policy == prospective
    config = json.loads(before[current["controller_config_path"]][1])
    roster = [config["lead"], {node: {"app_id": f"app-{node}"} for node in ("mac", "ubuntu")}]
    assert gate["roster_sha256"] == _pin(_canonical(roster))
    assert (gate["budget"], gate["reserve"]) == (50000, 5000)
    assert gate["sender_deployment_sha256"] == site["sender_deployment"][1]
    assert gate["field_plan_sha256"] == site["field_preparation"][1]
    sealed_plan = json.loads((site["field_preparation"][0] / "plan.json").read_bytes())
    assert gate["windows"] == {
        row["id"]: {key: row[key] for key in ("mission", "template_sha256", "approval_scope_sha256")}
        | {"goal_sha256": sealed_plan["goal_sha256"]} for row in sealed_plan["windows"]
    }

    paths = manifest["publication"]
    assert paths["launch_plist"]["stage_before_cutover"] is False
    for node, ref in paths["public_workers"].items():
        assert ref["destination"] == frozen["worker_readback"][node]["prospective"]
        assert _reference(Path(ref["source"]))[1] == ref["sha256"] == frozen["worker_sha256"]
        assert not Path(ref["destination"]).exists()
    for name in ("controller", "policy", "template"):
        assert not Path(paths[name]["destination"]).exists()
    shutil.copytree(paths["controller"]["source"], paths["controller"]["destination"])
    for name in ("policy", "template"):
        source, destination = (Path(paths[name][key]) for key in ("source", "destination"))
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(source, destination)
    approval = _put(output.parent / "test-only-approval.json",
                    dict(approved=True, operation="switch_e3_resident_controller", plan_sha256=manifest_ref[1]), mode=0o400)
    plan, live = _plan(manifest_ref, _reference(approval))
    for role in ("candidate", "predecessor"):
        target = _target(plan["targets"][role], plan["config"][0], live)
        assert target.release == plan["targets"][role]["release"]


@pytest.mark.parametrize("damage", ["activation", "store", "sender", "source", "field", "sender-scope",
                                   "source-bytes", "live-plist"])
def test_mismatched_independent_input_leaves_no_proposal(site, damage):
    from field_resident_stage import prepare_resident_stage

    if damage == "store":
        site["live_store"]["inode"] += 1
    elif damage == "field":
        folder, _ = site["field_preparation"]
        site["field_preparation"] = (folder, "f" * 64)
    elif damage == "sender-scope":
        path, _ = site["sender_deployment"]
        receipt = json.loads(path.read_bytes())
        path.chmod(0o600)
        _put(path, dict(receipt, field_plan_sha256="e" * 64), mode=0o400)
        site["sender_deployment"] = _reference(path)
    elif damage == "source-bytes":
        source = site["scratch"].parent / "candidate-source"
        source.mkdir(mode=0o700)
        lock, pin = site["candidate_source"]
        shutil.copy2(lock, source / lock.name)
        name = json.loads(lock.read_bytes())["source_archive"]
        _put(source / name, b"archive changed independently of its lock")
        site["candidate_source"] = (source / lock.name, pin)
    elif damage == "live-plist":
        plan = json.loads(site["activation_plan"][0].read_bytes())
        _put(Path(plan["baseline"]["launch_plist_path"]), b"changed live launch bytes")
    else:
        key = {"activation": "activation_plan", "sender": "sender_deployment", "source": "candidate_source"}[damage]
        path, _ = site[key]
        site[key] = path, "f" * 64
    with pytest.raises(ValueError):
        prepare_resident_stage(**site)
    assert not list(site["scratch"].iterdir())


@pytest.mark.parametrize("site", ["duplicate-role-token"], indirect=True)
def test_witness_needs_independent_existing_controller_roles(site):
    from field_resident_stage import prepare_resident_stage

    with pytest.raises(ValueError, match="independent loopback roles"):
        prepare_resident_stage(**site)
    assert not list(site["scratch"].iterdir())


@pytest.mark.parametrize("site", ["writable-predecessor"], indirect=True)
def test_proposal_records_required_predecessor_permission_seal_without_changing_modes(site):
    from field_resident_stage import prepare_resident_stage

    base = json.loads(site["activation_plan"][0].read_bytes())["baseline"]
    originals = [Path(base[key + "_path"]) for key in ("controller_config", "policy", "default_template")]
    output = prepare_resident_stage(**site)
    published = json.loads((output / "cutover-plan.json").read_bytes())
    assert published["predecessor_permission_seal"] == {
        "controller_tree": base["source_controller_dir"], "settings": [str(path) for path in originals],
    }
    assert all(path.stat().st_mode & 0o222 for path in [*originals, Path(base["source_controller_dir"])])
