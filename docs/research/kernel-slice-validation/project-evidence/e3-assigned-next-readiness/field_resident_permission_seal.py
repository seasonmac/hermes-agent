"""Seal the registered predecessor without changing its source or controller ledger."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import runpy
import stat

from activate_controller import LaunchdController, _record
from field_controller_readback import _registered_pid
from field_resident_cutover import _read
from field_resident_stage import _store
from prepare_activation import BASE, KIT, SERVICE, _pinned, _plain


@dataclass(frozen=True)
class _Member:
    path: Path
    fd: int
    identity: os.stat_result
    directory: bool

    @property
    def initial_mode(self):
        return stat.S_IMODE(self.identity.st_mode)

    def raw(self):
        with os.fdopen(os.dup(self.fd), "rb") as file:
            file.seek(0)
            return file.read()


def _open_member(stack, path, *, directory, may_seal):
    mode = _plain(path, directory=directory, private=True)
    if (mode not in ({0o500, 0o700} if directory else {0o400, 0o500, 0o600, 0o700})
            or not may_seal and mode & 0o200):
        raise ValueError("predecessor permissions are outside the approved seal scope")
    observed = path.lstat()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags | (os.O_DIRECTORY if directory else 0))
    stack.callback(os.close, fd)
    current = os.fstat(fd)
    if (not os.path.samestat(observed, current) or stat.S_IMODE(current.st_mode) != mode
            or not directory and current.st_nlink != 1):
        raise ValueError("predecessor source or setting changed identity")
    return _Member(path, fd, current, directory)


def _confirm_member(member, mode):
    current = member.path.lstat()
    if (not os.path.samestat(current, member.identity) or current.st_uid != os.getuid()
            or not member.directory and current.st_nlink != 1
            or stat.S_IMODE(current.st_mode) != mode):
        raise ValueError("predecessor source or setting changed during permission seal")


def _sealed_inventory(members):
    identities = [(str(item.path), item.identity.st_dev, item.identity.st_ino, item.initial_mode & ~0o200)
                  for item in sorted(members, key=lambda member: member.path)]
    return sha256(json.dumps(identities, separators=(",", ":")).encode()).hexdigest()


def _sealed_plan(reference, approval):
    plan = json.loads(_read(reference))
    grant = json.loads(_read(approval))
    if (grant != {"operation": "seal_e3_predecessor_permissions", "approved": True, "plan_sha256": reference[1]}
            or grant["approved"] is not True or plan["schema"] != "hermes-e3-resident-cutover-v1"
            or plan.get("activation_ready") is not False):
        raise ValueError("no separate approval for the exact predecessor permission seal")
    old = plan["targets"]["predecessor"]
    plist = _read(old["plist"])
    launch = plistlib.loads(plist)
    command = launch["ProgramArguments"]
    live = Path(plan["live_plist"])
    script = Path(command[2])
    tree = script.parent
    lock = tree.parent.parent
    domain = f"gui/{os.getuid()}"
    name = live.stem
    service = domain + "/" + name
    if (old["release"] != BASE or live.suffix != ".plist" or "Program" in launch or launch["Label"] != name
            or not Path(command[0]).is_absolute() or tree.name != BASE
            or command[1:] != ["-B", str(tree / SERVICE), "--config", plan["config"][0],
                               "--private-config", old["policy"][0], "serve"]
            or launch["EnvironmentVariables"]["PYTHONPATH"] != str(tree)
            or plan["launchd"] != {"service": service, "domain": domain, "plist_mode": "0600",
                                  "lock_directory": str(lock), "lock_file": str(lock / (name + ".switch.lock"))}):
        raise ValueError("predecessor launch registration differs from the sealed plan")
    return plan, live, plist, command, tree, lock, service


def _open_scope(stack, plan, tree, live):
    approved = plan["predecessor_permission_seal"]
    old = plan["targets"]["predecessor"]
    expected = {Path(path): pin for path, pin in (plan["config"], old["policy"], old["template"])}
    requested = {Path(path) for path in approved["settings"]}
    store = Path(plan["store"]["path"])
    if (approved["controller_tree"] not in (None, str(tree)) or set(approved) != {"controller_tree", "settings"}
            or not requested <= expected.keys() or len(expected) != 3
            or any(item.is_relative_to(tree) or item in {live, store} for item in expected)):
        raise ValueError("predecessor permission plan exceeds the source and settings scope")
    members = [_open_member(stack, tree, directory=True, may_seal=bool(approved["controller_tree"]))]
    inventory = set(tree.rglob("*"))
    may_seal = bool(approved["controller_tree"])
    for path in sorted(inventory):
        members.append(_open_member(stack, path, directory=path.is_dir(), may_seal=may_seal))
    settings = [_open_member(stack, path, directory=False, may_seal=path in requested) for path in expected]
    return members, settings, expected, inventory


def _check_contents(tree, members, settings, expected, inventory):
    if set(tree.rglob("*")) != inventory:
        raise ValueError("predecessor source inventory changed during permission seal")
    paths = [item.path for item in members if not item.directory]
    directories = {parent for path in paths for parent in path.parents if parent.is_relative_to(tree)}
    if directories != {item.path for item in members if item.directory}:
        raise ValueError("predecessor includes directories outside the sealed inventory")
    files = {item.path.relative_to(tree).as_posix(): item.raw() for item in members if not item.directory}
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    if len(files) != 96 or tree_digest(files) != BASE:
        raise ValueError("source files do not reproduce the exact predecessor")
    if any(sha256(item.raw()).hexdigest() != expected[item.path] for item in settings):
        raise ValueError("predecessor settings no longer match the sealed digests")
    return len(files)


def _change_mode(fd, mode):
    os.fchmod(fd, mode)


def seal_predecessor_permissions(reference, *, approval, supervisor=None, query_launchd=None):
    """Remove owner write permission under a separate, exact owner approval."""
    plan, live, plist, command, tree, lock, service = _sealed_plan(reference, approval)
    supervisor = supervisor or LaunchdController(lock, live)
    if supervisor.lock_directory != lock or supervisor.plist != live:
        raise ValueError("predecessor permission seal must use the original service switch lock")
    marker = live.parent / (reference[1] + ".permission-sealed")
    query = query_launchd or (lambda name: LaunchdController._call("print", name))
    config_path, config_pin = plan["config"]
    config = json.loads(_pinned(Path(config_path), config_pin, private=True))

    with supervisor.exclusive(service), ExitStack() as stack:
        if _sealed_plan(reference, approval) != (plan, live, plist, command, tree, lock, service):
            raise ValueError("predecessor permission plan changed before locking")
        if any(os.path.lexists(live.parent / (reference[1] + suffix))
               for suffix in (".cutover-started", ".cutover-candidate-started", ".cutover-settled")):
            raise ValueError("resident cutover was already attempted")
        registered = _open_member(stack, live, directory=False, may_seal=True)
        store = Path(plan["store"]["path"])
        store_mode = _plain(store, private=True)

        def check_active():
            info = live.lstat()
            if (registered.initial_mode != 0o600 or stat.S_IMODE(info.st_mode) != 0o600
                    or not os.path.samestat(info, registered.identity) or info.st_nlink != 1
                    or registered.raw() != plist):
                raise ValueError("running predecessor differs from the approved registration")
            if _plain(store, private=True) != store_mode:
                raise ValueError("predecessor ledger permissions changed during seal")
            _store(plan["store"], config)
            return _registered_pid(query, service, live, command)

        predecessor_pid = check_active()
        members, settings, expected, inventory = _open_scope(stack, plan, tree, live)
        all_members = members + settings
        for item in all_members:
            _confirm_member(item, item.initial_mode)
        count = _check_contents(tree, members, settings, expected, inventory)
        receipt = {"state": "sealed", "plan_sha256": reference[1], "approval_sha256": approval[1],
                   "predecessor_release_sha256": BASE, "source_files": count,
                   "source_directories": len(members) - count, "settings": len(settings),
                   "sealed_inventory_sha256": _sealed_inventory(all_members)}
        if os.path.lexists(marker):
            _plain(marker, private=True)
            if json.loads(marker.read_bytes()) != receipt or any(item.initial_mode & 0o200 for item in all_members):
                raise ValueError("retained permission seal does not describe the current predecessor")
            return receipt
        changed = []
        try:
            for item in sorted(all_members, key=lambda member: len(member.path.parts), reverse=True):
                new_mode = item.initial_mode & ~0o200
                if new_mode != item.initial_mode:
                    _confirm_member(item, item.initial_mode)
                    changed.append(item)
                    _change_mode(item.fd, new_mode)
            if check_active() != predecessor_pid:
                raise ValueError("running predecessor changed during permission seal")
            for item in all_members:
                _confirm_member(item, item.initial_mode & ~0o200)
            _check_contents(tree, members, settings, expected, inventory)
            _record(marker, receipt)
        except BaseException:
            if not os.path.lexists(marker):
                for item in reversed(changed):
                    os.fchmod(item.fd, item.initial_mode)
            raise
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", nargs=2, metavar=("PATH", "SHA256"), required=True)
    parser.add_argument("--approval", nargs=2, metavar=("PATH", "SHA256"), required=True)
    args = parser.parse_args()
    print(json.dumps(seal_predecessor_permissions(args.plan, approval=args.approval), sort_keys=True))


if __name__ == "__main__":
    main()
