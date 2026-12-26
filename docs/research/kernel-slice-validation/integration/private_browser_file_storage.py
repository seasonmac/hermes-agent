"""Lease a fixed-storage macOS volume for a single private browser file check."""

from contextlib import contextmanager
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile


CAPACITY_BYTES = 64 * 1024 * 1024


def _hdi(*args):
    return subprocess.run(
        ["/usr/bin/hdiutil", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=35,
        check=True,
    ).stdout


def _attachments(image):
    records = plistlib.loads(_hdi("info", "-plist"))["images"]
    return [record for record in records if record.get("image-path") == str(image)]


def _device(record, mountpoint, *, mounted):
    (entity,) = record["system-entities"]
    device = entity.get("dev-entry", "")
    if not re.fullmatch(r"/dev/disk\d+", device):
        raise ValueError("the partition-free image requires exactly one whole device")
    reported_mount = entity.get("mount-point")
    if reported_mount != str(mountpoint) and (reported_mount is not None or mounted):
        raise ValueError("the image reports an unexpected mountpoint")
    return device


def _check_backing(image):
    info = image.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size != CAPACITY_BYTES
        or info.st_blocks * 512 != CAPACITY_BYTES
    ):
        raise ValueError("expected a private fixed-size preallocated backing image")


def _check_mount(mountpoint, device, host_device):
    info = os.stat(device)
    mounted_device = mountpoint.lstat().st_dev
    if (
        not stat.S_ISBLK(info.st_mode)
        or mounted_device != info.st_rdev
        or mounted_device == host_device
    ):
        raise ValueError("the mount does not match its backing device")
    mounts = subprocess.check_output(["/sbin/mount"], text=True, timeout=5)
    expected = f"{device} on {mountpoint} (hfs, "
    if not any(
        row.startswith(expected) and "nobrowse" in row[len(expected):-1].split(", ")
        for row in mounts.splitlines()
    ):
        raise ValueError("expected a hidden HFS+ mount")


def _capacity(path):
    volume = os.statvfs(path)
    return volume.f_blocks * volume.f_frsize


def _prepare_image(image):
    _hdi(
        "create", "-size", "64m", "-type", "UDIF", "-fs", "HFS+", "-layout", "NONE",
        "-volname", "Private Hermes Browser Storage", "-nospotlight", str(image),
    )
    image.chmod(0o600)
    _check_backing(image)


def _attach(image, mountpoint, host_device):
    receipt = plistlib.loads(
        _hdi(
            "attach", str(image), "-mount", "required", "-mountpoint", str(mountpoint),
            "-nobrowse", "-noautoopen", "-plist",
        )
    )
    (record,) = _attachments(image)
    device = _device(record, mountpoint, mounted=True)
    if device != _device(receipt, mountpoint, mounted=True):
        raise ValueError("the attach receipt and backing identity disagree")
    _check_mount(mountpoint, device, host_device)
    work = mountpoint / "private"
    work.mkdir(mode=0o700)
    info = work.lstat()
    if (
        info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or info.st_dev != mountpoint.stat().st_dev
        or _capacity(work) != CAPACITY_BYTES
    ):
        raise ValueError("the mounted work directory has unexpected custody or capacity")
    return work


def _cleanup(root, image, mountpoint, host_device, attempted):
    if attempted:
        records = _attachments(image)
        if records:
            (record,) = records
            device = _device(record, mountpoint, mounted=False)
            if mountpoint.lstat().st_dev != host_device:
                _check_mount(mountpoint, device, host_device)
            _hdi("detach", device)
        if _attachments(image):
            raise ValueError("the image remains attached after detach")
    if mountpoint.exists():
        if mountpoint.lstat().st_dev != host_device:
            raise ValueError("the mountpoint still belongs to another device")
        mountpoint.rmdir()
    image.unlink(missing_ok=True)
    root.rmdir()


def _owner_parent(parent):
    path = Path(parent)
    info = path.lstat()
    if (
        not path.is_absolute()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("bounded browser storage requires an absolute owner-only parent")
    return path.resolve(strict=True)


@contextmanager
def _scratch_volume(parent):
    root = None
    attempted = False
    try:
        try:
            parent = _owner_parent(parent)
            host_device = parent.stat().st_dev
            root = Path(tempfile.mkdtemp(prefix="hermes-browser-storage-", dir=parent))
            image = root / "bounded.dmg"
            mountpoint = root / "mount"
            mountpoint.mkdir(mode=0o700)
            _prepare_image(image)
            attempted = True
            work = _attach(image, mountpoint, host_device)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            raise ValueError(f"bounded browser storage setup failed: {error}") from error
        yield work
    finally:
        if root is not None:
            try:
                _cleanup(root, image, mountpoint, host_device, attempted)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                raise ValueError(
                    f"bounded browser storage cleanup stopped at {root}: {error}"
                ) from error


def bounded_browser_storage(parent):
    """Yield a private directory on its verified macOS volume and detach on exit."""
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise ValueError("bounded browser storage requires an unprivileged macOS user")
    return _scratch_volume(parent)
