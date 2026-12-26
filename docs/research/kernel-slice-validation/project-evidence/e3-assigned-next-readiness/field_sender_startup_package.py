"""Build and verify the private Ubuntu sender observer startup package."""

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys


SCHEMA = "hermes-e3-sender-startup-package-v1"
SOURCE_MEMBERS = (
    "activate_controller.py", "field_admission.py", "field_legacy_cutover_guard.py",
    "field_legacy_reconciliation.py", "field_loaded_sender.py", "field_native_start.py",
    "field_resident_stage.py", "field_score.py", "field_sender_startup_observer.py",
    "field_ubuntu_activation.py", "field_ubuntu_rollout.py", "field_ubuntu_stage.py",
    "field_ubuntu_systemd.py", "prepare_activation.py",
)
MAX_BYTES = 1024 * 1024
# The launcher can reject an invalid package before it can import gateway.restart.
FATAL_CONFIG_EXIT_CODE = 78


@dataclass(frozen=True)
class StartupPackage:
    directory: Path
    manifest_sha256: str
    launch_argv: tuple[str, ...]
    runtime_uid: int


def _canonical(document):
    return (json.dumps(document, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _pin(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _absolute(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or any(ch.isspace() for ch in str(path)):
        raise ValueError("startup paths must be absolute, normalized and whitespace-free")
    return path


def _open_directory(path, uid, mode):
    if _absolute(path).resolve() != path:
        raise ValueError("startup directory must have a canonical path")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise ValueError(f"private startup directory is missing: {path}") from error
    info = os.fstat(fd)
    if info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode:
        os.close(fd)
        raise ValueError(f"startup directory differs from private owner or mode: {path}")
    return fd


def _read(name, *, directory=None, uid=None):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as error:
        raise ValueError(f"private regular file is missing: {name}") from error
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_BYTES
                or (uid is not None and (before.st_uid != uid or stat.S_IMODE(before.st_mode) != 0o400))):
            raise ValueError(f"startup member differs from expected private regular file: {name}")
        raw = stream.read(MAX_BYTES + 1)
        after = os.fstat(stream.fileno())
        if (len(raw) != before.st_size
                or (before.st_size, before.st_ctime_ns) != (after.st_size, after.st_ctime_ns)):
            raise ValueError(f"startup member changed while being read: {name}")
    return raw


def _descriptor(raw):
    return {"sha256": _sha(raw), "bytes": len(raw)}


def _verify(path, uid, *, manifest_pin=None, inventory_pin=None):
    fd = _open_directory(path, uid, 0o500)
    try:
        if set(os.listdir(fd)) != {"hermes", "manifest.json", *SOURCE_MEMBERS}:
            raise ValueError("startup package members differ from the fixed inventory")
        manifest = _read("manifest.json", directory=fd, uid=uid)
        actual_pin = _sha(manifest)
        if manifest_pin is not None and actual_pin != manifest_pin:
            raise ValueError("startup package manifest differs from its independent pin")
        try:
            envelope = json.loads(manifest)
            inventory = envelope["inventory"]
            approved = inventory["sources"]
            if (set(envelope) != {"inventory", "launcher"} or _canonical(envelope) != manifest
                    or set(inventory) != {"schema", "sources", "runtime_repo", "runtime_uid", "python", "approval_reference"}
                    or inventory["schema"] != SCHEMA or set(approved) != set(SOURCE_MEMBERS)
                    or type(inventory["runtime_uid"]) is not int or inventory["runtime_uid"] < 0):
                raise ValueError("unknown startup manifest")
            for key in ("runtime_repo", "python", "approval_reference"):
                _absolute(inventory[key])
        except (TypeError, KeyError, ValueError) as error:
            raise ValueError("startup package manifest differs from its canonical schema") from error
        if inventory_pin is not None and _sha(_canonical(inventory)) != inventory_pin:
            raise ValueError("startup package inventory differs from its launcher pin")
        descriptors = {**approved, "hermes": envelope["launcher"]}
        contents = {}
        for name, expected in descriptors.items():
            raw = _read(name, directory=fd, uid=uid)
            if _descriptor(raw) != expected:
                raise ValueError(f"startup member differs from its exact digest or size: {name}")
            contents[name] = raw
    finally:
        os.close(fd)
    return inventory, contents, actual_pin


def _approval_reference(selection, uid):
    path = _absolute(selection)
    try:
        fd = _open_directory(path.parent, uid, 0o700)
        try:
            reference = json.loads(_read(path.name, directory=fd, uid=uid))
        finally:
            os.close(fd)
        if set(reference) != {"approval_path", "approval_sha256"} or not _pin(reference["approval_sha256"]):
            raise ValueError("selection schema")
        grant = _absolute(reference["approval_path"])
    except (TypeError, KeyError, ValueError) as error:
        raise ValueError("startup approval selection is missing or invalid") from error
    return grant, reference["approval_sha256"]


class _VerifiedSource(importlib.machinery.SourceFileLoader):
    def __init__(self, name, path, raw):
        super().__init__(name, str(path))
        self.raw = raw

    def get_code(self, fullname):
        return self.source_to_code(self.raw, self.path)


class _PrivateModules(importlib.abc.MetaPathFinder):
    def __init__(self, path, contents):
        self.path = path
        self.contents = contents

    def find_spec(self, fullname, path=None, target=None):
        member = fullname + ".py"
        if member not in self.contents:
            return None
        filename = self.path / member
        loader = _VerifiedSource(fullname, filename, self.contents[member])
        return importlib.util.spec_from_file_location(fullname, filename, loader=loader)


def _prepare_launch():
    if sys.argv[1:] != ["gateway", "run"] or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise ValueError("startup package requires isolated Python -I -B and gateway run")
    script = _absolute(__file__)
    uid = os.geteuid()
    inventory, sources, _ = _verify(script.parent, uid, inventory_pin=INVENTORY_SHA256)
    if (uid != os.getuid() or inventory["runtime_uid"] != uid
            or sys.orig_argv != [inventory["python"], "-I", "-B", str(script), "gateway", "run"]):
        raise ValueError("startup service UID or exact interpreter argv differs from the package")
    reference = _approval_reference(inventory["approval_reference"], uid)
    repo = Path(inventory["runtime_repo"])
    if repo.resolve(strict=True) != repo or not (repo / "hermes_bootstrap.py").is_file():
        raise ValueError("startup runtime checkout differs from the package")
    if any(Path(name).stem in sys.modules for name in SOURCE_MEMBERS):
        raise ValueError("startup private modules already loaded")
    sys.meta_path.insert(0, _PrivateModules(script.parent, sources))
    # Preserve the managed launcher setup before importing Hermes' entry point.
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        os.environ.pop(key, None)
    sys.path.insert(0, str(repo))
    sys._hermes_pin_default_home = True
    import hermes_bootstrap  # noqa: F401
    if not os.environ.get("HERMES_HOME"):
        from hermes_constants import get_default_hermes_root
        os.environ["HERMES_HOME"] = str(get_default_hermes_root())
    from field_sender_startup_observer import approved_gateway_main
    return approved_gateway_main(reference)


def _launch():
    with ExitStack() as stack:
        try:
            main = stack.enter_context(_prepare_launch())
        except (Exception, SystemExit) as error:
            print(f"Hermes observer startup refused ({type(error).__name__}): {error}", file=sys.stderr)
            return FATAL_CONFIG_EXIT_CODE
        return main()


def _launcher(inventory):
    header = (
        '"""Run the sealed E3 sender observer with the stock gateway-only command."""\n'
        "from contextlib import ExitStack\n"
        "import hashlib\nimport importlib.abc\nimport importlib.machinery\nimport importlib.util\n"
        "import json\nimport os\nfrom pathlib import Path\nimport re\nimport stat\nimport sys\n"
        f"\nSCHEMA = {SCHEMA!r}\nSOURCE_MEMBERS = {SOURCE_MEMBERS!r}\nMAX_BYTES = {MAX_BYTES!r}\n"
        f"INVENTORY_SHA256 = {_sha(_canonical(inventory))!r}\nFATAL_CONFIG_EXIT_CODE = {FATAL_CONFIG_EXIT_CODE!r}\n"
    )
    blocks = (
        _canonical, _sha, _pin, _absolute, _open_directory, _read, _descriptor,
        _verify, _approval_reference, _VerifiedSource, _PrivateModules, _prepare_launch, _launch,
    )
    entry = '\nif __name__ == "__main__":\n    raise SystemExit(_launch())\n'
    return (header + "\n\n".join(inspect.getsource(block) for block in blocks) + entry).encode("utf-8")


def _result(directory, inventory, manifest_sha256):
    argv = (inventory["python"], "-I", "-B", str(directory / "hermes"), "gateway", "run")
    return StartupPackage(directory, manifest_sha256, argv, inventory["runtime_uid"])


def verify_startup_package(directory, manifest_sha256, *, owner_uid=None):
    """Read only. The expected manifest digest comes from outside the package."""
    if not _pin(manifest_sha256):
        raise ValueError("startup package requires an independently pinned manifest")
    directory = _absolute(directory)
    uid = os.geteuid() if owner_uid is None else owner_uid
    inventory, contents, actual = _verify(directory, uid, manifest_pin=manifest_sha256)
    if contents["hermes"] != _launcher(inventory):
        raise ValueError("startup launcher differs from the exact gateway-only entry point")
    return _result(directory, inventory, actual)


def build_startup_package(directory, *, sources, source_pins, runtime_repo, python, approval_reference, owner_uid):
    """Build a new local package; owner_uid is the target runtime user, even during local staging."""
    if set(source_pins) != set(SOURCE_MEMBERS) or not all(_pin(pin) for pin in source_pins.values()):
        raise ValueError("startup source pins must cover each exact private module")
    if type(owner_uid) is not int or owner_uid < 0:
        raise ValueError("startup runtime owner must be an explicit numeric UID")
    directory, sources = _absolute(directory), _absolute(sources)
    if directory.parent != directory.parent.resolve(strict=True):
        raise ValueError("startup package output must have a canonical parent")
    contents = {name: _read(sources / name) for name in SOURCE_MEMBERS}
    for name, raw in contents.items():
        if _sha(raw) != source_pins[name]:
            raise ValueError(f"startup source differs from its independent pin: {name}")
    inventory = {
        "schema": SCHEMA, "sources": {name: _descriptor(raw) for name, raw in contents.items()},
        "runtime_repo": str(_absolute(runtime_repo)), "runtime_uid": owner_uid,
        "python": str(_absolute(python)), "approval_reference": str(_absolute(approval_reference)),
    }
    contents["hermes"] = _launcher(inventory)
    manifest = _canonical({"inventory": inventory, "launcher": _descriptor(contents["hermes"])})
    contents["manifest.json"] = manifest
    directory.mkdir(mode=0o700)
    try:
        for name, raw in contents.items():
            path = directory / name
            with path.open("xb") as stream:
                os.fchmod(stream.fileno(), 0o400)
                stream.write(raw)
        directory.chmod(0o500)
        return verify_startup_package(directory, _sha(manifest))
    except BaseException:
        directory.chmod(0o700)
        shutil.rmtree(directory)
        raise


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build", help="build locally from an independently pinned source lock")
    build.add_argument("directory", type=Path)
    build.add_argument("--sources", type=Path, required=True)
    build.add_argument("--source-lock", type=Path, required=True)
    build.add_argument("--source-lock-sha256", required=True)
    build.add_argument("--runtime-repo", type=Path, required=True)
    build.add_argument("--python", type=Path, required=True)
    build.add_argument("--approval-reference", type=Path, required=True)
    build.add_argument("--runtime-uid", type=int, required=True)
    verify = commands.add_parser("verify", help="read a package and check its independently pinned manifest")
    verify.add_argument("directory", type=Path)
    verify.add_argument("--manifest-sha256", required=True)
    verify.add_argument("--file-owner-uid", type=int)
    options = parser.parse_args(argv)
    try:
        if options.action == "build":
            raw = _read(_absolute(options.source_lock))
            if _sha(raw) != options.source_lock_sha256:
                raise ValueError("startup source lock differs from its independent pin")
            pins = json.loads(raw)
            if not isinstance(pins, dict) or _canonical(pins) != raw:
                raise ValueError("startup source lock differs from its canonical schema")
            result = build_startup_package(
                options.directory, sources=options.sources, source_pins=pins, runtime_repo=options.runtime_repo,
                python=options.python, approval_reference=options.approval_reference, owner_uid=options.runtime_uid,
            )
        else:
            result = verify_startup_package(
                options.directory, options.manifest_sha256, owner_uid=options.file_owner_uid,
            )
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(_canonical({
        "schema": SCHEMA, "manifest_sha256": result.manifest_sha256,
        "launch_argv": result.launch_argv, "runtime_uid": result.runtime_uid,
    }).decode("ascii"), end="")


if __name__ == "__main__":
    main()
