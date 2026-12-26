"""The file lane may lease only private, identified disposable volumes."""

from pathlib import Path
import plistlib
import subprocess

import pytest


@pytest.fixture
def host(tmp_path, monkeypatch):
    import private_browser_file_storage as storage

    class LocalLifecycle:
        image = None
        mountpoint = None
        mounted = False
        failed_attach = False
        contradictory_mount = False
        stuck_detach = False

        def __init__(self):
            self.detach_calls = []

        def entity(self, mountpoint):
            return {
                "system-entities": [
                    {"dev-entry": "/dev/disk83", "mount-point": str(mountpoint)}
                ]
            }

        def command(self, action, *args):
            if action == "create":
                assert args[1] == "64m" and args[7] == "NONE"
                self.image = Path(args[-1])
                self.image.touch()
                return b""
            if action == "attach":
                self.mountpoint = Path(args[args.index("-mountpoint") + 1])
                if self.failed_attach:
                    raise subprocess.CalledProcessError(1, ["hdiutil", "attach"])
                self.mounted = True
                return plistlib.dumps(self.entity(self.mountpoint))
            if action == "info":
                mount = (
                    self.mountpoint.parent / "other"
                    if self.contradictory_mount
                    else self.mountpoint
                )
                records = (
                    [{**self.entity(mount), "image-path": str(self.image)}]
                    if self.mounted
                    else []
                )
                return plistlib.dumps({"images": records})
            if action == "detach":
                self.detach_calls.append(args)
                if not self.stuck_detach:
                    work = self.mountpoint / "private"
                    if work.exists():
                        work.rmdir()
                    self.mounted = False
                return b""
            raise AssertionError(action)

    lifecycle = LocalLifecycle()
    monkeypatch.setattr(storage, "_hdi", lifecycle.command)
    monkeypatch.setattr(storage, "_check_backing", lambda image: None)
    monkeypatch.setattr(
        storage, "_check_mount", lambda mountpoint, device, host_device: None
    )
    monkeypatch.setattr(storage, "_capacity", lambda path: storage.CAPACITY_BYTES)
    parent = tmp_path / "state"
    parent.mkdir(mode=0o700)
    return storage, parent, lifecycle


def test_private_scratch_is_removed_after_success_or_body_failure(host):
    storage, parent, lifecycle = host

    with pytest.raises(RuntimeError, match="browser failed"):
        with storage._scratch_volume(parent) as work:
            assert work.is_relative_to(parent) and work.stat().st_mode & 0o777 == 0o700
            assert lifecycle.mounted
            raise RuntimeError("browser failed")
    assert lifecycle.detach_calls == [("/dev/disk83",)]
    assert not any(parent.iterdir())

    with storage._scratch_volume(parent) as work:
        assert work.is_dir() and lifecycle.mounted
    assert lifecycle.detach_calls == [("/dev/disk83",), ("/dev/disk83",)]
    assert not any(parent.iterdir())


def test_mount_failure_has_no_fallback_directory(host):
    storage, parent, lifecycle = host
    lifecycle.failed_attach = True
    with pytest.raises(ValueError, match="bounded browser storage"):
        with storage._scratch_volume(parent):
            pytest.fail("browser cannot run without a verified mounted volume")
    assert not lifecycle.detach_calls and not any(parent.iterdir())


def test_ambiguous_attachment_does_not_detach_any_device(host):
    storage, parent, lifecycle = host
    lifecycle.contradictory_mount = True
    with pytest.raises(ValueError, match="cleanup"):
        with storage._scratch_volume(parent):
            pytest.fail("browser cannot run against a mismatched mount")
    assert not lifecycle.detach_calls
    assert lifecycle.image.exists()


def test_reported_detach_is_rechecked_before_deleting_backing(host):
    storage, parent, lifecycle = host
    lifecycle.stuck_detach = True
    with pytest.raises(ValueError, match="cleanup"):
        with storage._scratch_volume(parent):
            pass
    assert lifecycle.detach_calls == [("/dev/disk83",)]
    assert lifecycle.image.exists()


def test_uncontrolled_parent_never_creates_image(host):
    storage, parent, lifecycle = host
    parent.chmod(0o755)
    with pytest.raises(ValueError, match="owner-only"):
        with storage._scratch_volume(parent):
            pytest.fail("browser cannot stage files in an unapproved parent")
    assert lifecycle.image is None
