"""Measure the candidate browser storage lease using disposable ordinary files."""

import errno
import json
import os
from pathlib import Path
import sys
import tempfile

from storage_probe import _sizes, _write_empty_files

INTEGRATION = Path(__file__).resolve().parents[2] / "integration"


def _fill_volume(work, capacity):
    block = b"x" * (64 * 1024)
    written = 0
    try:
        with (work / "plain-fill").open("xb", buffering=0) as handle:
            for _ in range(capacity // len(block) + 1):
                written += handle.write(block)
            os.fsync(handle.fileno())
    except OSError as error:
        if error.errno == errno.ENOSPC:
            return written
        raise
    raise RuntimeError("the volume did not reject writes at its declared capacity")


def main():
    sys.path.insert(0, str(INTEGRATION))
    from private_browser_file_storage import CAPACITY_BYTES, bounded_browser_storage

    holder = Path(tempfile.mkdtemp(prefix="hermes-browser-proof-", dir="/private/tmp"))
    report = {"outcome": "stopped", "cleanup": False}
    try:
        with bounded_browser_storage(holder) as work:
            host_device = holder.stat().st_dev
            filesystem = os.statvfs(work)
            image = work.parents[1] / "bounded.dmg"
            report.update(
                mounted_on_distinct_device=work.stat().st_dev != host_device,
                filesystem_bytes=filesystem.f_blocks * filesystem.f_frsize,
                backing_before=_sizes(image),
                owner_mode=oct(work.stat().st_mode & 0o777),
            )
            report["byte_probe"] = {
                "outcome": "ENOSPC",
                "written": _fill_volume(work, CAPACITY_BYTES),
            }
            (work / "plain-fill").unlink()
            report["object_probe"] = _write_empty_files(work)
            report["backing_after_writes"] = _sizes(image)
        report["outcome"] = "measured"
    except (OSError, RuntimeError, ValueError) as error:
        report["detail"] = str(error).replace(str(holder), "<scratch>")
    finally:
        if not any(holder.iterdir()):
            holder.rmdir()
            report["cleanup"] = True
        else:
            report["retained_scratch"] = str(holder)
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["outcome"] == "measured" and report["cleanup"] else 1


if __name__ == "__main__":
    sys.exit(main())
