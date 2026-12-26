"""Check the complete release and loaded module origins in a clean replay venv."""

import argparse
import hashlib
import importlib
import importlib.metadata
import json
from pathlib import Path
import platform
import sqlite3
import sys
import sysconfig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--lock", type=Path, default=Path(__file__).with_name("source-lock.json"))
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    venv = Path(sys.prefix).resolve()
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    if not sys.flags.isolated or not sys.dont_write_bytecode or sys.prefix == sys.base_prefix:
        raise ValueError("run with a clean venv interpreter and -I -B")
    # Each invocation must exercise the same release, including SQL and browser history.
    lock = json.loads(args.lock.read_bytes())
    expected = {entry["package_path"]: entry["sha256"] for entry in lock["files"].values()}
    actual = {}
    modules = {}
    for entry in bundle.rglob("*"):
        if entry.is_symlink():
            raise ValueError(f"symlink in package: {entry}")
        if entry.is_file():
            name = entry.relative_to(bundle).as_posix()
            actual[name] = hashlib.sha256(entry.read_bytes()).hexdigest()
            if name.endswith(".py"):
                module = name[:-3].replace("/", ".").removesuffix(".__init__")
                modules[module] = entry
    digest = hashlib.sha256()
    for name, checksum in sorted(actual.items()):
        digest.update(name.encode() + b"\0" + bytes.fromhex(checksum))
    if expected != actual or digest.hexdigest() != lock["release_tree_sha256"]:
        raise ValueError("release inventory or tree digest differs")
    sys.path.insert(0, str(bundle))
    for name, entry in sorted(modules.items()):
        if Path(importlib.import_module(name).__file__).resolve() != entry:
            raise ValueError(f"module {name} loaded from another package")
    # Exercise the native cryptography module that authenticates private release records.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    private = Ed25519PrivateKey.generate()
    private.public_key().verify(private.sign(b"isolated-key-check"), b"isolated-key-check")
    for mod in tuple(sys.modules.values()):
        origin = getattr(mod, "__file__", None)
        if not origin:
            continue
        path = Path(origin).resolve()
        if path == Path(__file__).resolve() or path.is_relative_to(bundle) or path.is_relative_to(venv):
            continue
        if path.is_relative_to(stdlib) and "site-packages" not in path.relative_to(stdlib).parts:
            continue
        raise ValueError(f"import origin outside the bundle, venv and stdlib: {path}")
    installed = {dist.metadata["Name"]: dist.version for dist in importlib.metadata.distributions()}
    print(json.dumps({"tree_sha256": digest.hexdigest(), "files": len(actual),
                      "python_modules_imported": len(modules), "all_local_import_origins_verified": True,
                      "ed25519_sign_verify": True, "venv_distributions": installed,
                      "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                      "os": platform.system(), "machine": platform.machine()}, sort_keys=True))


if __name__ == "__main__":
    main()
