"""Stage the two sealed E3 source files on Ubuntu with a separate exact-plan approval."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import shlex
import stat
import subprocess


TARGET = "season@100.121.114.19"
STAGE = "/home/season/.local/share/hermes-mission-workers/.e3-assigned-stage-20261124"
OPERATION = "stage_e3_ubuntu_sources"
WORKER = "native_mission_worker.py"
SENDER = "mission-feishu-gateway/__init__.py"
ARTIFACTS = {
    WORKER: {"sha256": "80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36",
             "size_bytes": 63590, "mode": "0600"},
    SENDER: {"sha256": "48eefdec6cb2882154d18d0de3404c0b446818984f15cc275f251c16cbf06980",
             "size_bytes": 37366, "mode": "0600"},
}


# This bounded program runs with the system Python and has no Hermes imports.
_REMOTE = r'''
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import stat
import sys


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SOURCE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def open_dir(stack, name, parent=None):
    fd = os.open(name, DIRECTORY, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def private_dir(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("non-private stage directory")


def readback(parent, filename, expected):
    fd = os.open(filename, SOURCE, dir_fd=parent)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_size != expected["size_bytes"]):
            raise ValueError("unsafe staged file")
        raw = source.read(expected["size_bytes"] + 1)
    return {"sha256": sha256(raw).hexdigest(), "size_bytes": len(raw),
            "mode": f"{stat.S_IMODE(info.st_mode):04o}"}


def write_file(parent, filename, raw):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(filename, flags, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as target:
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())


def stage_sources(path, expected, payloads):
    with ExitStack() as stack:
        parent = open_dir(stack, path.anchor)
        for part in path.parts[1:-1]:
            parent = open_dir(stack, part, parent)
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError("unsafe worker parent")

        worker, sender = expected
        package, sender_file = sender.split("/")
        fresh = False
        if payloads is not None:
            try:
                os.mkdir(path.name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            else:
                fresh = True
        stage = open_dir(stack, path.name, parent)
        private_dir(stage)
        if fresh:
            os.mkdir(package, 0o700, dir_fd=stage)
        plugin = open_dir(stack, package, stage)
        private_dir(plugin)
        destinations = {worker: (stage, worker), sender: (plugin, sender_file)}
        if fresh:
            for name, (directory, filename) in destinations.items():
                write_file(directory, filename, payloads[name])
        if set(os.listdir(stage)) != {worker, package} or os.listdir(plugin) != [sender_file]:
            raise ValueError("unexpected stage contents")
        files = {name: readback(directory, filename, expected[name])
                 for name, (directory, filename) in destinations.items()}
        if files != expected:
            raise ValueError("staged bytes or permissions differ")
        if payloads is not None:
            for directory in (plugin, stage, parent):
                os.fsync(directory)
        status = "verified" if payloads is None else ("staged" if fresh else "already_staged")
        return {"status": status, "stage": str(path),
                "directory_mode": "0700", "files": files}


def read_packet(expected):
    size = sum(item["size_bytes"] for item in expected.values())
    packet = sys.stdin.buffer.read(size + 1)
    if len(packet) != size:
        raise SystemExit(20)
    payloads = {}
    offset = 0
    for name, item in expected.items():
        end = offset + item["size_bytes"]
        payloads[name] = packet[offset:end]
        if sha256(payloads[name]).hexdigest() != item["sha256"]:
            raise SystemExit(20)
        offset = end
    return payloads


expected = json.loads(sys.argv[2])
mode = sys.argv[3]
if mode == "stage":
    payloads = read_packet(expected)
elif mode == "verify" and not sys.stdin.buffer.read(1):
    payloads = None
else:
    raise SystemExit(20)

os.umask(0o077)
try:
    result = stage_sources(PurePosixPath(sys.argv[1]), expected, payloads)
except (OSError, ValueError):
    raise SystemExit(21) from None
print(json.dumps(result), flush=True)
'''


def stage_plan():
    """Describe the sole permitted destination and exact staged inventory."""
    return {"operation": OPERATION, "target": TARGET, "stage": STAGE,
            "directory_mode": "0700", "files": {name: dict(item) for name, item in ARTIFACTS.items()}}


def _read(path, limit, *, private=False):
    path = Path(path).absolute()
    if path.resolve() != path:
        raise ValueError("staging input must have a plain path")
    if private:
        parent = path.parent.stat()
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ValueError("plan and approval must be in owner-private directories")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_size > limit
                or private and (info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1)):
            raise ValueError("unexpected staging input type, size or permissions")
        return source.read(limit + 1)


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate staging document key")
    return value


def _document(reference):
    path, pin = reference
    raw = _read(path, 4096, private=True)
    if sha256(raw).hexdigest() != pin:
        raise ValueError("staging plan or approval digest differs")
    return json.loads(raw, object_pairs_hook=_unique_object)


def _artifact(path, expected):
    raw = _read(path, expected["size_bytes"])
    if len(raw) != expected["size_bytes"] or sha256(raw).hexdigest() != expected["sha256"]:
        raise ValueError("local source bytes differ from the exact staging plan")
    return raw


def _command(files, mode):
    transport = Path(__file__).resolve().parents[2] / "integration" / "two_hermes_ssh.py"
    ssh = runpy.run_path(str(transport))["connect"](TARGET)
    remote = shlex.join(["/usr/bin/python3", "-I", "-B", "-c", _REMOTE, STAGE, json.dumps(files), mode])
    return [*ssh[:-1], "-o", "UpdateHostKeys=no", ssh[-1], remote]


def _approved_plan(plan, approval):
    expected = stage_plan()
    try:
        if _document(plan) != expected:
            raise ValueError("plan differs from the sole permitted Ubuntu stage")
        grant = _document(approval)
        if (grant != {"operation": OPERATION, "approved": True, "plan_sha256": plan[1]}
                or grant["approved"] is not True):
            raise ValueError("requires separate approval for the exact Ubuntu staging plan")
    except OSError:
        raise ValueError("could not open a sealed staging input") from None
    return expected


def _peer(expected, mode, raw, *, plan, approval, run):
    unknown = "Ubuntu staging outcome unknown. Verify using the same approved plan."
    try:
        reply = run(_command(expected["files"], mode), input=raw, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        raise ValueError(unknown) from None
    if reply.returncode == 20:
        raise ValueError("remote source packet differs from the exact staging plan")
    if reply.returncode == 21:
        raise ValueError("Ubuntu stage is inaccessible, unsafe or partial. Inspect before further action.")
    if reply.returncode or len(reply.stdout) > 4096:
        raise ValueError(unknown)
    try:
        report = json.loads(reply.stdout, object_pairs_hook=_unique_object)
    except ValueError:
        raise ValueError(unknown) from None
    facts = {key: expected[key] for key in ("stage", "directory_mode", "files")}
    accepted = ("staged", "already_staged") if mode == "stage" else ("verified",)
    if not isinstance(report, dict) or not any(report == dict(facts, status=status)
                                               for status in accepted):
        raise ValueError(unknown)
    return dict(report, target=TARGET, plan_sha256=plan[1], approval_sha256=approval[1])


def stage_ubuntu(plan, *, approval, worker, sender, run=subprocess.run):
    """Use separately retained (path, sha256) refs to stage the two exact sources."""
    expected = _approved_plan(plan, approval)
    files = expected["files"]
    try:
        raw = _artifact(worker, files[WORKER]) + _artifact(sender, files[SENDER])
    except OSError:
        raise ValueError("could not open a sealed staging source") from None
    return _peer(expected, "stage", raw, plan=plan, approval=approval, run=run)


def verify_ubuntu_stage(plan, *, approval, run=subprocess.run):
    """Read back the exact private stage without opening or transferring sources."""
    expected = _approved_plan(plan, approval)
    return _peer(expected, "verify", b"", plan=plan, approval=approval, run=run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("plan", help="Print the exact plan for independent approval")
    stage = commands.add_parser("stage", help="Apply only the sealed and separately approved plan")
    verify = commands.add_parser("verify", help="Read back the approved stage without transferring sources")
    for command in (stage, verify):
        for name in ("plan", "approval"):
            command.add_argument(f"--{name}", nargs=2, metavar=("PATH", "SHA256"), required=True)
    stage.add_argument("--worker", type=Path, required=True)
    stage.add_argument("--sender", type=Path, required=True)
    args = parser.parse_args()
    if args.operation == "plan":
        print(json.dumps(stage_plan(), sort_keys=True, separators=(",", ":")))
        return
    try:
        if args.operation == "verify":
            result = verify_ubuntu_stage(args.plan, approval=args.approval)
        else:
            result = stage_ubuntu(args.plan, approval=args.approval, worker=args.worker, sender=args.sender)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
