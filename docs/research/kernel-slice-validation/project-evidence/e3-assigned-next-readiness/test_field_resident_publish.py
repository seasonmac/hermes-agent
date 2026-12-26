"""Verify exact resident publication with the frozen archives and a local site fixture."""

from hashlib import sha256
import json
from pathlib import Path
import plistlib
import stat

import pytest

from activate_controller import LaunchdController
from field_resident_cutover import _target
from field_resident_stage import prepare_resident_stage
from test_prepare_activation import activation, _put
from test_field_resident_stage import RESIDENT, _reference, site


@pytest.fixture
def draft(site):
    output = prepare_resident_stage(**site)
    reference = _reference(output / "cutover-plan.json")
    value = json.loads(reference[0].read_bytes())
    approval = _reference(_put(output.parent / "publish-grant.json", {
        "operation": "publish_e3_resident_candidate", "approved": True, "plan_sha256": reference[1],
    }, mode=0o400))
    live = Path(value["live_plist"])
    service = value["launchd"]["service"]
    original = plistlib.loads(live.read_bytes())["ProgramArguments"]

    class SiteSupervisor(LaunchdController):
        def read(self, name):
            assert name == service
            return original

        def _call(self, *args):
            pytest.fail("publisher invoked launchctl in the isolated site fixture")

    supervisor = SiteSupervisor(value["launchd"]["lock_directory"], live)
    return reference, approval, value, supervisor


def _apply(draft, *, approval=None, reference=None):
    from field_resident_publish import publish_resident_candidate

    planned, grant, _, supervisor = draft
    return publish_resident_candidate(reference or planned, approval=approval or grant, supervisor=supervisor)


def _protected(draft):
    reference, _, value, _ = draft
    old = value["targets"]["predecessor"]
    paths = (reference[0], value["live_plist"], value["config"][0], value["store"]["path"],
             old["policy"][0], old["template"][0])
    return {str(path): (Path(path).stat().st_ino, Path(path).stat().st_mode, Path(path).read_bytes())
            for path in paths}


def _destinations(draft):
    pub = draft[2]["publication"]
    return (Path(pub["controller"]["destination"]), Path(pub["policy"]["destination"]).parent,
            Path(pub["public_workers"]["mac"]["destination"]).parent)


def test_publish_exact_candidate_as_owner_read_only_and_check_retry(draft):
    protected = _protected(draft)
    report = _apply(draft)
    assert report["status"] == "published"
    assert report["release_sha256"] == RESIDENT and report["source_files"] == 98
    roots = _destinations(draft)
    inodes = {}
    for root in roots:
        for path in (root, *root.rglob("*")):
            mode = stat.S_IMODE(path.stat().st_mode)
            assert mode == (0o500 if path.is_dir() else 0o400)
            inodes[path] = path.stat().st_ino
    assert sum(path.is_file() for path in roots[0].rglob("*")) == 98
    reference, _, value, _ = draft
    publication = value["publication"]
    for item in (publication["policy"], publication["template"], publication["public_workers"]["mac"]):
        assert sha256(Path(item["destination"]).read_bytes()).hexdigest() == item["sha256"]
    assert not Path(publication["public_workers"]["ubuntu"]["destination"]).exists()
    assert _protected(draft) == protected
    assert json.loads(reference[0].read_bytes())["activation_ready"] is False
    assert _target(value["targets"]["candidate"], value["config"][0], Path(value["live_plist"])).release == RESIDENT
    assert _apply(draft)["status"] == "already_published"
    assert all(path.stat().st_ino == inode for path, inode in inodes.items())


@pytest.mark.parametrize("damage", ["approval-pin", "switch-grant", "partial-worker", "linked-policy",
                                    "source-bytes", "unexpected-destination", "live-plist", "writable-config",
                                    "wrong-plist-mode"])
def test_invalid_publication_leaves_other_destinations_absent(draft, tmp_path, damage):
    reference, approval, value, _ = draft
    controller, policy, worker = _destinations(draft)
    if damage == "approval-pin":
        approval = approval[0], "f" * 64
    elif damage == "switch-grant":
        approval = _reference(_put(tmp_path / "wrong-operation.json", {
            "operation": "switch_e3_resident_controller", "approved": True, "plan_sha256": reference[1],
        }, mode=0o400))
    elif damage == "partial-worker":
        worker.mkdir(mode=0o700)
    elif damage == "linked-policy":
        policy.symlink_to(worker)
    elif damage == "source-bytes":
        source = Path(value["publication"]["controller"]["source"]) / "native_mission_worker.py"
        source.chmod(0o600)
        source.write_bytes(b"changed")
        source.chmod(0o400)
    elif damage == "unexpected-destination":
        altered = reference[0]
        value["publication"]["controller"]["destination"] = str(tmp_path / "other-controller")
        altered.chmod(0o600)
        reference = _reference(_put(altered, value, mode=0o400))
        approval = _reference(_put(approval[0].with_name("updated-approval.json"), {
            "operation": "publish_e3_resident_candidate", "approved": True, "plan_sha256": reference[1],
        }, mode=0o400))
    elif damage == "live-plist":
        live = Path(value["live_plist"])
        live.write_bytes(b"changed live registration")
    elif damage == "writable-config":
        Path(value["config"][0]).chmod(0o600)
    else:
        Path(value["live_plist"]).chmod(0o400)
    with pytest.raises((ValueError, OSError)):
        _apply(draft, approval=approval, reference=reference)
    assert not controller.exists() and not (tmp_path / "other-controller").exists()
    assert worker.exists() == (damage == "partial-worker")
    assert policy.is_symlink() == (damage == "linked-policy")


def test_retry_recovers_complete_prior_bundle_after_interruption(draft, monkeypatch):
    from field_resident_publish import _publish_bundle

    controller, policy, worker = _destinations(draft)

    def interrupted(path, files):
        if path == policy:
            raise OSError("interrupted between isolated publication bundles")
        _publish_bundle(path, files)

    with monkeypatch.context() as patch:
        patch.setattr("field_resident_publish._publish_bundle", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            _apply(draft)
    assert controller.exists() and not policy.exists() and not worker.exists()
    inode = controller.stat().st_ino
    assert _apply(draft)["status"] == "published"
    assert controller.stat().st_ino == inode and policy.exists() and worker.exists()
