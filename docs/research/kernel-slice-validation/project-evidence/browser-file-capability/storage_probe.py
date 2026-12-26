"""Prove a disposable Mac image's byte and file-count limits, then detach it."""

import errno
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time


HDIUTIL = "/usr/bin/hdiutil"
VOLUME_BYTES = 16 * 1024 * 1024
BLOCK_BYTES = 64 * 1024
EMPTY_FILE_LIMIT = 180_000
EMPTY_FILE_SECONDS = 15


def _hdi(*args):
    return subprocess.run(
        [HDIUTIL, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=35,
        check=True,
    ).stdout


def _attached(image):
    images = plistlib.loads(_hdi("info", "-plist"))["images"]
    return [item for item in images if item.get("image-path") == str(image)]


def _entity(attachment, mountpoint, *, mounted):
    entries = attachment["system-entities"]
    disks = [
        entry
        for entry in entries
        if re.fullmatch(r"/dev/disk\d+", entry.get("dev-entry", ""))
    ]
    if len(disks) != 1:
        raise RuntimeError(
            "expected exactly one whole device for the partition-free image"
        )
    entity = disks[0]
    reported = entity.get("mount-point")
    if reported != str(mountpoint) and (reported is not None or mounted):
        raise RuntimeError("image attachment reports an unexpected mountpoint")
    return entity["dev-entry"]


def _prove_mount(image, mountpoint, result, host_device):
    (record,) = _attached(image)
    device = _entity(record, mountpoint, mounted=True)
    if device != _entity(result, mountpoint, mounted=True):
        raise RuntimeError("attach receipt and backing-image identity disagree")
    info = os.stat(device)
    mounted_device = mountpoint.stat().st_dev
    if (
        not stat.S_ISBLK(info.st_mode)
        or mounted_device != info.st_rdev
        or mounted_device == host_device
    ):
        raise RuntimeError("scratch mount does not match its image device")
    row = next(
        (
            line
            for line in subprocess.check_output(["/sbin/mount"], text=True).splitlines()
            if line.startswith(f"{device} on {mountpoint} (hfs,")
        ),
        None,
    )
    if not row or "nobrowse" not in row:
        raise RuntimeError("expected the private HFS+ mount")
    return device


def _sizes(image):
    info = image.stat()
    return {"logical": info.st_size, "allocated": info.st_blocks * 512}


def _write_bytes(work):
    written = 0
    block = b"x" * BLOCK_BYTES
    try:
        with (work / "plain-fill").open("xb", buffering=0) as file:
            for _ in range(VOLUME_BYTES // BLOCK_BYTES + 1):
                written += file.write(block)
            os.fsync(file.fileno())
    except OSError as error:
        if error.errno != errno.ENOSPC:
            raise
        return {"outcome": "ENOSPC", "written": written}
    raise RuntimeError("image permitted writes beyond the expected capacity")


def _write_empty_files(work):
    deadline = time.monotonic() + EMPTY_FILE_SECONDS
    for count in range(EMPTY_FILE_LIMIT):
        try:
            fd = os.open(
                work / f"f{count:06}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
        except OSError as error:
            if error.errno != errno.ENOSPC:
                raise
            return {"outcome": "ENOSPC", "created": count}
        os.close(fd)
        if time.monotonic() >= deadline:
            return {"outcome": "time_bound_reached", "created": count + 1}
    return {"outcome": "count_bound_reached", "created": EMPTY_FILE_LIMIT}


def _cleanup(root, image, mountpoint, host_device, *, attachment_attempted):
    if attachment_attempted:
        records = _attached(image)
        if records:
            (record,) = records
            device = _entity(record, mountpoint, mounted=False)
            if mountpoint.exists() and mountpoint.stat().st_dev not in (
                host_device,
                os.stat(device).st_rdev,
            ):
                raise RuntimeError(
                    "scratch path no longer belongs to the confirmed device"
                )
            _hdi("detach", device)
        if _attached(image):
            raise RuntimeError("scratch image is still attached")
    if mountpoint.exists():
        if mountpoint.stat().st_dev != host_device:
            raise RuntimeError("scratch mount still has a foreign device")
        mountpoint.rmdir()
    image.unlink(missing_ok=True)
    root.rmdir()


def main():
    if sys.platform != "darwin" or os.geteuid() == 0:
        raise RuntimeError("this probe requires an unprivileged macOS user")
    root = Path(tempfile.mkdtemp(prefix="hermes-file-storage-", dir="/private/tmp"))
    mountpoint = root / "mount"
    mountpoint.mkdir(mode=0o700)
    image = root / "bound.dmg"
    work = mountpoint / "owner-only"
    host_device = root.stat().st_dev
    started_attachment = False
    stage = "create"
    report = {"image_virtual_bytes": VOLUME_BYTES, "cleanup": False}
    try:
        _hdi(
            "create",
            "-size",
            "16m",
            "-type",
            "UDIF",
            "-fs",
            "HFS+",
            "-layout",
            "NONE",
            "-volname",
            "Temporary Hermes File Storage Proof",
            "-nospotlight",
            str(image),
        )
        image.chmod(0o600)
        report["backing_before"] = _sizes(image)
        stage = "attach"
        started_attachment = True
        attached = plistlib.loads(
            _hdi(
                "attach",
                str(image),
                "-mount",
                "required",
                "-mountpoint",
                str(mountpoint),
                "-nobrowse",
                "-noautoopen",
                "-plist",
            )
        )
        stage = "identity"
        report["image_device"] = _prove_mount(image, mountpoint, attached, host_device)
        work.mkdir(mode=0o700)
        custody = work.stat()
        if custody.st_uid != os.getuid() or stat.S_IMODE(custody.st_mode) != 0o700:
            raise RuntimeError("scratch custody directory is not owner-only")
        volume = os.statvfs(work)
        report["filesystem_bytes"] = volume.f_blocks * volume.f_frsize
        if not 0 < report["filesystem_bytes"] <= VOLUME_BYTES:
            raise RuntimeError("mounted filesystem is outside its declared capacity")
        stage = "bytes"
        report["byte_probe"] = _write_bytes(work)
        (work / "plain-fill").unlink()
        stage = "empty_files"
        report["object_probe"] = _write_empty_files(work)
        report["backing_after_writes"] = _sizes(image)
        report["outcome"] = "measured"
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
        RuntimeError,
        ValueError,
    ) as error:
        report.update(
            outcome="stopped",
            stage=stage,
            detail=str(error).replace(str(root), "<scratch>"),
        )
        if isinstance(error, subprocess.CalledProcessError):
            report["stderr"] = error.stderr.decode(errors="replace").replace(
                str(root), "<scratch>"
            )
    finally:
        try:
            _cleanup(
                root,
                image,
                mountpoint,
                host_device,
                attachment_attempted=started_attachment,
            )
        except (subprocess.SubprocessError, OSError, RuntimeError, ValueError) as error:
            report.update(cleanup_error=str(error), scratch=str(root))
        else:
            report["cleanup"] = not root.exists()
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["outcome"] == "measured" and report["cleanup"] else 1


if __name__ == "__main__":
    sys.exit(main())
