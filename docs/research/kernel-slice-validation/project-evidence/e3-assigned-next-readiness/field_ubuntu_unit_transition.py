"""Apply or restore the exact E3 startup-observer drop-in while the Gateway is stopped."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess

from activate_controller import _file, _sync
from field_resident_stage import _document, _sealed
from field_ubuntu_activation import _absolute, _check_system, _grant, _lock, _owner_directory, _pin, _process, _read
from field_ubuntu_systemd import SERVICE, _KEYS, _commands, _file_digest, _process_sample


SCHEMA = "hermes-e3-ubuntu-unit-transition-v1"
DROP_IN = "90-hermes-e3-sender-observer.conf"
_RELOAD = ["/usr/bin/systemctl", "--user", "daemon-reload"]
_SHOW = ["/usr/bin/systemctl", "--user", "show", "--no-pager", "--property=" + ",".join(_KEYS), SERVICE]
_KEYS_PLAN = {"schema", "system", "previous_process", "activation_plan_sha256", "fragment",
              "after_unit_sha256", "launcher", "drop_in_sha256", "operation_directory"}
_NO_AUTOMATIC_RESTART = "disable_automatic_restart"


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _pin_path(value):
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and _absolute(value[0]) and _pin(value[1]))


def _load_plan(reference, approval, activation_plan_sha256):
    _grant(approval, {"operation": "apply_e3_ubuntu_observer_unit", "plan_sha256": reference[1],
                      "manager_reload": True})
    plan = _document(_sealed(reference))
    if (type(plan) is not dict or plan.keys() not in (_KEYS_PLAN, _KEYS_PLAN | {_NO_AUTOMATIC_RESTART})
            or plan["schema"] != SCHEMA
            or (_NO_AUTOMATIC_RESTART in plan and plan[_NO_AUTOMATIC_RESTART] is not True)):
        raise ValueError("unexpected Ubuntu observer unit plan")
    system = plan["system"]
    _check_system(system)
    if (system["hostname"] != socket.gethostname() or not _process(plan["previous_process"])
            or not _pin(activation_plan_sha256) or plan["activation_plan_sha256"] != activation_plan_sha256
            or not _pin_path(plan["fragment"]) or not _pin_path(plan["launcher"])
            or not _pin(plan["after_unit_sha256"]) or not _pin(plan["drop_in_sha256"])
            or not _absolute(plan["operation_directory"])):
        raise ValueError("Ubuntu observer unit plan differs from the installed activation scope")
    fragment, launcher = (Path(plan[key][0]) for key in ("fragment", "launcher"))
    drop_in = fragment.with_name(SERVICE + ".d") / DROP_IN
    directory = Path(plan["operation_directory"])
    if (fragment.name != SERVICE or launcher.name != "hermes" or directory in drop_in.parents
            or directory.is_relative_to(drop_in.parent)
            or not all(re.fullmatch(r"/[A-Za-z0-9_./@+-]+", path) for path in (system["python"], str(launcher)))):
        raise ValueError("unexpected Ubuntu unit fragment or observer launcher path")
    command = f"{system['python']} -I -B {launcher} gateway run"
    body = f"[Service]\nExecStart=\nExecStart={command}\n".encode()
    if plan.get(_NO_AUTOMATIC_RESTART):
        body += b"Restart=no\n"
    if sha256(body).hexdigest() != plan["drop_in_sha256"]:
        raise ValueError("Ubuntu observer drop-in bytes differ from the sealed plan")
    return plan, drop_in, body, f"path={system['python']} ; argv[]={command} ; ignore_errors=no"


def _manager_facts(run):
    response = run(_SHOW.copy(), capture_output=True, text=True, timeout=8, check=True)
    rows = [row.split("=", 1) for row in response.stdout.splitlines()]
    facts = dict(rows)
    if (len(rows) != len(_KEYS) or facts.keys() != set(_KEYS) or facts["Job"]
            or facts["NeedDaemonReload"] not in {"yes", "no"}):
        raise ValueError("unexpected systemd unit properties or pending Gateway job")
    return facts


def _loaded_definition(facts, plan, drop_in, *, removed=False):
    fragment = plan["fragment"]
    paths = [facts["FragmentPath"], *shlex.split(facts["DropInPaths"])]
    if paths not in ([fragment[0]], [fragment[0], str(drop_in)]):
        raise ValueError("unapproved Gateway unit fragment or drop-in")
    if list(_file_digest(fragment[0])) != fragment:
        raise ValueError("original Gateway unit fragment changed")
    files = [fragment]
    if len(paths) == 2:
        # A removal can precede a manager reload. Use the pin only to classify
        # that old cache. The stopped witness never accepts it as restored.
        if removed and not os.path.lexists(drop_in):
            files.append([str(drop_in), plan["drop_in_sha256"]])
        else:
            files.append(_file_digest(drop_in))
    return {"files": files, "policy": [facts[key] for key in ("Restart", "KillMode", "TimeoutStopUSec")],
            "commands": [_commands(facts[key]) for key in ("ExecStart", "ExecStop", "ExecStopPost")]}


def _candidate_definition(before, plan, drop_in, command):
    policy = before["policy"]
    if plan.get(_NO_AUTOMATIC_RESTART):
        policy = ["no", *policy[1:]]
    return {"files": [*before["files"], [str(drop_in), plan["drop_in_sha256"]]],
            "policy": policy, "commands": [[command], *before["commands"][1:]]}


def _directory_identity(path):
    _owner_directory(path)
    info = path.lstat()
    return [info.st_dev, info.st_ino]


class _Transition:
    def __init__(self, plan, drop_in, body, command, binding, retiring, require_quiet, run, proc_root, cgroup_root):
        self.plan, self.drop_in, self.body, self.command = plan, drop_in, body, command
        self.directory = drop_in.parent
        self.state_path = Path(plan["operation_directory"]) / "unit-transition.json"
        self.binding = binding
        self.retiring, self.require_quiet, self.run = retiring, require_quiet, run
        self.proc_root, self.cgroup_root = proc_root, cgroup_root
        self.before = plan["system"]["unit_sha256"]
        self.after = plan["after_unit_sha256"]
        self.state = {"plan_sha256": binding, "phase": "new"}

    def save(self, phase, **values):
        state = {**self.state, **values, "phase": phase}
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        _file(self.state_path, raw, replace=self.state["phase"] != "new", accept_matching=False)
        self.state = state

    def witness(self, *, removed=False):
        def read():
            facts = _manager_facts(self.run)
            observation = _process_sample(facts, self.retiring, self.proc_root, self.cgroup_root)
            if (observation["state"] != "stopped" or not observation["cgroup_empty"]
                    or observation["retired_pids"] != sorted(old["pid"] for old in self.retiring)):
                raise ValueError("Gateway stopped, cgroup empty and process retirement were not proved")
            return facts, observation, _loaded_definition(facts, self.plan, self.drop_in, removed=removed)

        first = read()
        if self.require_quiet() is not True or first != read():
            raise ValueError("stopped Gateway or durable queue evidence changed")
        facts, _, definition = first
        return _digest(definition), facts["NeedDaemonReload"], definition

    def check_initial_config(self):
        current, freshness, before_definition = self.witness()
        if (current, freshness) != (self.before, "no") or os.path.lexists(self.drop_in):
            raise ValueError("original loaded Gateway unit or drop-in absence was not proved")
        after_definition = _candidate_definition(before_definition, self.plan, self.drop_in, self.command)
        if _digest(after_definition) != self.after:
            raise ValueError("candidate unit digest cannot be derived from the approved change")

    def check_file_custody(self):
        if (_directory_identity(self.directory) != self.state["directory_identity"]
                or _read(self.drop_in, expected=self.plan["drop_in_sha256"])[0] != self.state["file"]):
            raise ValueError("Ubuntu drop-in custody differs from this operation")

    def check_applied_disk(self):
        self.check_file_custody()
        _read(Path(self.plan["launcher"][0]), mode=0o400, expected=self.plan["launcher"][1])

    def check_restored_disk(self):
        original = self.state["original_directory"]
        current = _directory_identity(self.directory) if os.path.lexists(self.directory) else None
        if original != current or os.path.lexists(self.drop_in):
            raise ValueError("original Ubuntu drop-in absence or parent changed")

    def place(self):
        self.check_initial_config()
        _owner_directory(self.directory.parent)
        _read(Path(self.plan["launcher"][0]), mode=0o400, expected=self.plan["launcher"][1])
        directory_identity = _directory_identity(self.directory) if os.path.lexists(self.directory) else None
        self.save("placement-intent", original_directory=directory_identity)
        if directory_identity is None:
            self.directory.mkdir(mode=0o700)
            _sync(self.directory.parent, directory=True)
        installed_directory = _directory_identity(self.directory)
        _file(self.drop_in, self.body, accept_matching=False)
        self.save("placed", directory_identity=installed_directory,
                  file=_read(self.drop_in, expected=self.plan["drop_in_sha256"])[0])

    def reload(self, *, starting, target, intent, finished, removed=False):
        check_disk = self.check_restored_disk if removed else self.check_applied_disk
        check_disk()
        current, freshness, _ = self.witness(removed=removed)
        if self.state["phase"] == starting:
            if current != (self.after if removed else self.before):
                raise ValueError("Gateway cache changed before the authorized manager reload")
            check_disk()
            self.save(intent)
            try:
                self.run(_RELOAD.copy(), capture_output=True, text=True, timeout=15, check=True)
            except (OSError, subprocess.SubprocessError):
                pass  # Only a fresh loaded-definition observation can settle an uncertain reply.
            current, freshness, _ = self.witness(removed=removed)
        if (current, freshness) != (target, "no"):
            raise ValueError("Ubuntu systemd reload outcome unknown, refusing replay or Gateway start")
        check_disk()
        if self.state["phase"] != finished:
            self.save(finished)
        return {"phase": finished, "unit_sha256": target}

    def apply(self):
        if self.state["phase"] == "new":
            self.place()
        if self.state["phase"] not in {"placed", "apply-reload-intent", "applied"}:
            raise ValueError("Ubuntu drop-in placement incomplete or already in rollback")
        return self.reload(starting="placed", target=self.after, intent="apply-reload-intent", finished="applied")

    def _remove(self):
        if self.witness(removed=True)[0] != self.after:
            raise ValueError("candidate Gateway cache changed before drop-in removal")
        if os.path.lexists(self.drop_in):
            self.check_file_custody()
            self.drop_in.unlink()
        if os.path.lexists(self.directory):
            if _directory_identity(self.directory) != self.state["directory_identity"]:
                raise ValueError("Ubuntu drop-in parent custody differs from this operation")
            _sync(self.directory, directory=True)
            if self.state["original_directory"] is None:
                self.directory.rmdir()
        if self.state["original_directory"] is None:
            _sync(self.directory.parent, directory=True)
        self.check_restored_disk()
        self.save("removed")

    def restore(self, rollback_sha256):
        if self.state["phase"] == "applied":
            self.check_file_custody()
            if self.witness()[:2] != (self.after, "no"):
                raise ValueError("candidate Gateway unit not proved before rollback")
            self.save("removal-intent", rollback_sha256=rollback_sha256)
        if (self.state["phase"] not in {"removal-intent", "removed", "restore-reload-intent", "restored"}
                or self.state.get("rollback_sha256") != rollback_sha256):
            raise ValueError("Ubuntu drop-in removal incomplete or rollback grant differs")
        if self.state["phase"] == "removal-intent":
            self._remove()
        return self.reload(starting="removed", target=self.before, intent="restore-reload-intent",
                           finished="restored", removed=True)


def transition_ubuntu_unit(reference, *, approval, activation_plan_sha256, require_quiet, run,
                           rollback_approval=None, retired_candidate=None,
                           proc_root=Path("/proc"), cgroup_root=Path("/sys/fs/cgroup")):
    """Transition the stopped fixed unit and return its proved loaded phase and digest.

    Run is the host operator's systemctl transport. The caller must hold the
    activation transaction fence and independently reconcile durable work
    across all served profiles in require_quiet. This helper never stops or
    starts the Gateway. A separate grant names the exact rollback incarnation
    when the candidate has already started.
    """
    plan, drop_in, body, command = _load_plan(reference, approval, activation_plan_sha256)
    retiring = [dict(plan["previous_process"], control_group=plan["system"]["cgroup"])]
    if retired_candidate is not None:
        if (rollback_approval is None or not _process(retired_candidate)
                or retired_candidate["pid"] == plan["previous_process"]["pid"]):
            raise ValueError("unexpected Ubuntu candidate retirement")
        retiring.append(dict(retired_candidate, control_group=plan["system"]["cgroup"]))
    if rollback_approval is not None:
        _grant(rollback_approval, {"operation": "restore_e3_ubuntu_observer_unit", "plan_sha256": reference[1],
                                  "manager_reload": True, "retired_candidate": retired_candidate})
    operation = _Transition(plan, drop_in, body, command, reference[1], retiring,
                            require_quiet, run, proc_root, cgroup_root)
    try:
        with _lock(operation.state_path.parent, create=rollback_approval is None):
            if os.path.lexists(operation.state_path):
                operation.state = _document(_read(operation.state_path)[1])
            if operation.state["plan_sha256"] != reference[1]:
                raise ValueError("Ubuntu observer unit operation belongs to another approval")
            if rollback_approval is not None:
                return operation.restore(rollback_approval[1])
            return operation.apply()
    except (KeyError, OSError, subprocess.SubprocessError) as error:
        raise ValueError("could not prove the exact stopped Ubuntu observer unit transition") from error
