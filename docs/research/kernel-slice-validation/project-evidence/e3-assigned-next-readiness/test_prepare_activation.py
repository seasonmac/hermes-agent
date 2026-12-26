"""Prepare the exact release locally without changing the active controller."""

from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import plistlib
import runpy
import stat
from types import SimpleNamespace

import pytest


def _pin(raw):
    return sha256(raw).hexdigest()


def _put(path, value, *, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
    path.chmod(mode)
    return path


@pytest.fixture
def activation(tmp_path, monkeypatch):
    import prepare_activation as app

    release, baseline = app.RELEASE, app.BASE
    app_root = tmp_path / "simulated-service"
    releases = app_root / "versions"
    source = tmp_path / "sealed-source"
    build = runpy.run_path(str(app.KIT / "rebuild.py"))["build"]
    with redirect_stdout(io.StringIO()):
        for pin, directory in ((release, source), (baseline, releases)):
            build(SimpleNamespace(source=app.KIT / "releases" / pin[:8], output=directory, release=pin))
    old_tree, candidate_tree = releases / baseline, source / release
    current = {"nodes": {}, "closed_nodes": {}, "slots": 10}
    wanted = {"nodes": {}, "closed_nodes": {}, "slots": 10}
    workers, nodes = {}, {}
    for name in ("mac", "ubuntu"):
        store = tmp_path / "workers" / name
        old = store / app.OLD_PUBLIC / app.PUBLIC_FILE
        new = store / app.NEW_PUBLIC / app.PUBLIC_FILE
        closed = store / ("d" * 64) / app.CLOSED_FILE
        if name == "mac":
            _put(old, (old_tree / app.PUBLIC_FILE).read_bytes())
            _put(closed, (old_tree / app.CLOSED_FILE).read_bytes())
        common = {"hostname": name, "python": "/usr/bin/python3", "repo": "/repo", "state": str(store / "state")}
        if name == "ubuntu":
            common["ssh"] = "fixture@ubuntu.test"
        current["nodes"][name] = dict(common, worker=str(old), sha256=app.OLD_PUBLIC)
        wanted["nodes"][name] = dict(common, worker=str(new), sha256=app.NEW_PUBLIC)
        current["closed_nodes"][name] = wanted["closed_nodes"][name] = dict(common, worker=str(closed), sha256=app.CLOSED)
        workers[name] = dict(source=str(candidate_tree / app.PUBLIC_FILE), source_sha256=app.NEW_PUBLIC,
                             source_bytes=(candidate_tree / app.PUBLIC_FILE).stat().st_size,
                             old_worker_preserved=str(old), new_versioned_destination=str(new),
                             closed_worker_sha256_unchanged=app.CLOSED,
                             **({"recorded_target": common["ssh"]} if name == "ubuntu" else {}))
        nodes[name] = {"worker_sha256": [app.OLD_PUBLIC, app.CLOSED]}
    controller = _put(app_root / "controller.json", {"database": "/fixture/database"})
    old_template = _put(app_root / "old-policy/template.json", current)
    policy = _put(app_root / "old-policy/private.json", {"template": str(old_template), "state_root": "/fixture/state"})
    original_plist = {"Label": "local.fixture", "KeepAlive": True,
                      "ProgramArguments": ["/usr/bin/python3", "-B", str(old_tree / app.SERVICE), "--config",
                                           str(controller), "--private-config", str(policy), "serve"],
                      "EnvironmentVariables": {"PYTHONPATH": str(old_tree), "SAME": "value"}}
    plist = _put(tmp_path / "LaunchAgents/local.fixture.plist", plistlib.dumps(original_plist))
    base = {"controller_release": baseline, "source_controller_dir": str(old_tree)}
    for name, path in (("launch_plist", plist), ("controller_config", controller),
                       ("policy", policy), ("default_template", old_template)):
        base[name + "_path"] = str(path)
        base[name + "_sha256"] = _pin(path.read_bytes())
    archive = tmp_path / "fixture-handoff"
    target = _put(archive / "prospective-default-template.json", wanted, mode=0o400)
    proof = (app.KIT / "releases" / release[:8] / "rebuild-proof.json").read_bytes()
    manifest = dict(baseline=base, controller_release=release, controller_files=96,
                    controller_source_tree=str(candidate_tree), controller_destination_tree=str(releases / release),
                    controller_source_archive_sha256=json.loads(proof)["source_archive_sha256"],
                    candidate_rebuild_proof_sha256=_pin(proof),
                    cold_verification_sha256=json.loads(proof)["replay_sha256"],
                    local_and_single_remote_public_worker=workers,
                    prospective_default_template=str(target), prospective_default_template_sha256=_pin(target.read_bytes()),
                    controller_switch_authorized=False, worker_transfer_authorized=False,
                    controller_switches_performed=0, worker_transfers_performed=0, remote_worker_file_count_requested=1,
                    default_optional_flags_absent=True, previous_controller_and_worker_retained=True,
                    operator_allowlists_unchanged=True, schema=1)
    readback = dict(observed_controller_release=baseline, default_template_sha256=base["default_template_sha256"],
                    authenticated_loopback_read_only=True, nodes=nodes)

    def seal():
        archive.chmod(0o700)
        target.chmod(0o600)
        _put(target, wanted, mode=0o400)
        manifest["prospective_default_template_sha256"] = _pin(target.read_bytes())
        for name, item in (("deployment-intent", manifest), ("current-route-readback", readback)):
            path = archive / (name + ".json")
            if path.exists():
                path.chmod(0o600)
            _put(path, item, mode=0o400)
        receipt = _put(tmp_path / "public-receipt.json", dict(
            archive_basename=archive.name, candidate_release=release, candidate_public_worker_sha256=app.NEW_PUBLIC,
            files={p.name: _pin(p.read_bytes()) for p in archive.iterdir()},
        ))
        monkeypatch.setattr(app, "HANDOFF_RECEIPT", receipt)
        monkeypatch.setattr(app, "HANDOFF_RECEIPT_SHA256", _pin(receipt.read_bytes()))
        archive.chmod(0o500)

    seal()
    return SimpleNamespace(app=app, archive=archive, scratch=tmp_path / "scratch", base=base,
                           wanted=wanted, intent=manifest, readback=readback, seal=seal, plist=plist,
                           original_plist=original_plist, candidate_tree=candidate_tree, target=target)


def test_stage_exact_candidate_launch_and_backup_in_fresh_scratch(activation):
    f = activation
    f.scratch.mkdir(mode=0o700)
    original = {path: Path(path).read_bytes() for name, path in f.base.items() if name.endswith("_path")}
    output = f.app.prepare(f.archive, scratch=f.scratch)
    plan = json.loads((output / "activation-plan.json").read_bytes())
    assert plan["activation_ready"] is False and plan["controller_files"] == 96
    assert plan["launchd"]["service"] == plan["launchd"]["domain"] + "/local.fixture"
    assert plan["worker_readback"]["mac"]["closed_sha256"] == f.app.CLOSED
    assert plan["worker_readback"]["ubuntu"]["actual"] is False
    assert (output / "controller" / f.app.RELEASE / f.app.PUBLIC_FILE).read_bytes() == (
        f.candidate_tree / f.app.PUBLIC_FILE).read_bytes()
    assert (output / "prospective-template.json").read_bytes() == f.target.read_bytes()
    assert (output / "rollback.plist").read_bytes() == original[str(f.plist)]
    active = plan["destinations"]
    proposed = plistlib.loads((output / "activation.plist").read_bytes())
    expected = plistlib.loads(original[str(f.plist)])
    expected["ProgramArguments"][2] = active["controller"] + "/" + f.app.SERVICE
    expected["ProgramArguments"][6] = active["policy"]
    expected["EnvironmentVariables"]["PYTHONPATH"] = active["controller"]
    assert proposed == expected
    assert json.loads((output / "prospective-policy.json").read_bytes()) == {
        "template": active["template"], "state_root": "/fixture/state",
    }
    assert stat.S_IMODE(output.stat().st_mode) == 0o500
    assert stat.S_IMODE((output / "activation.plist").stat().st_mode) == 0o400
    assert all(Path(path).read_bytes() == raw for path, raw in original.items())
    assert not Path(active["controller"]).exists() and not Path(active["policy"]).exists()


@pytest.mark.parametrize("damage, match", [
    ("baseline", "baseline.*default_template"),
    ("tree", "candidate.*tree"),
    ("closed", "closed route"),
    ("node-role", "archived worker roles"),
    ("worker", "pinned file differs"),
    ("archive", "pinned file differs"),
    ("symlink", "scratch"),
])
def test_bad_authority_or_scratch_never_stages(activation, damage, match):
    f = activation
    if damage == "symlink":
        f.scratch.symlink_to(f.candidate_tree, target_is_directory=True)
    else:
        f.scratch.mkdir(mode=0o700)
    if damage == "baseline":
        Path(f.base["default_template_path"]).write_bytes(b"changed live template")
    elif damage == "tree":
        (f.candidate_tree / "extra.pyc").touch()
    elif damage == "closed":
        f.wanted["closed_nodes"]["ubuntu"]["sha256"] = f.app.NEW_PUBLIC
        f.seal()
    elif damage == "node-role":
        f.readback["nodes"]["ubuntu"]["worker_sha256"].reverse()
        f.seal()
    elif damage == "worker":
        routes = json.loads(Path(f.base["default_template_path"]).read_bytes())
        Path(routes["closed_nodes"]["mac"]["worker"]).write_bytes(b"different executable")
    elif damage == "archive":
        f.target.chmod(0o600)
        f.target.write_bytes(b"different template")
        f.target.chmod(0o400)
    with pytest.raises(ValueError, match=match):
        f.app.prepare(f.archive, scratch=f.scratch)
    if damage != "symlink":
        assert not list(f.scratch.iterdir())
