"""Activate one approved E3 controller preview and restore its predecessor on failure."""

from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import runpy
import shutil
import stat
import subprocess
import tempfile
from time import monotonic, sleep

from prepare_activation import (
    BASE, BASE_FILES, CLOSED, KIT, NEW_PUBLIC, PUBLIC_FILE, RELEASE, _baseline, _launch, _pin,
    _pinned, _plain, _tree,
)


class LaunchdController:
    """Control the one user LaunchAgent authorized by the activation plan."""

    def __init__(self, lock_directory, plist):
        self.lock_directory = Path(lock_directory)
        self.plist = Path(plist)

    @contextmanager
    def exclusive(self, service):
        _plain(self.lock_directory, directory=True, private=True)
        label = service.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[A-Za-z0-9._-]+", label) or label in {".", ".."}:
            raise ValueError("invalid controller service label")
        path = self.lock_directory / (label + ".switch.lock")
        fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise ValueError("expected an owner-private controller switch lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _call(*args):
        return subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, text=True, timeout=20, check=False,
        )

    def _status(self, service):
        result = self._call("print", service)
        if result.returncode:
            if "Could not find service" in result.stderr:
                return None
            raise RuntimeError("unable to read the controller launchd registration")
        block = re.search(r"(?ms)^[ \t]*arguments = \{\n(.*?)^[ \t]*\}", result.stdout)
        state = re.search(r"(?m)^[ \t]*state = ([^\r\n]+)$", result.stdout)
        source = re.search(r"(?m)^[ \t]*path = ([^\r\n]+)$", result.stdout)
        if not block or not state or not source or Path(source[1]) != self.plist:
            raise ValueError("launchd registration does not point at the approved controller plist")
        expected = plistlib.loads(self.plist.read_bytes()).get("EnvironmentVariables", {})
        declared = re.search(r"(?ms)^[ \t]*environment = \{\n(.*?)^[ \t]*\}", result.stdout)
        if expected and (not declared or not {
            f"{name} => {value}" for name, value in expected.items()
        }.issubset(line.strip() for line in declared[1].splitlines())):
            raise ValueError("launchd environment differs from the approved controller plist")
        return state[1], [line.strip() for line in block[1].splitlines()]

    def read(self, service):
        loaded = self._status(service)
        return loaded[1] if loaded else None

    def stop(self, service, expected):
        if self.read(service) != list(expected):
            raise RuntimeError("refusing to stop a different launchd controller")
        if self._call("bootout", service).returncode:
            raise RuntimeError("controller launchd stop failed")

    def wait_stopped(self, service):
        _wait(lambda: self._status(service) is None, "controller did not stop")

    def start(self, domain, plist, expected):
        if plist != self.plist:
            raise ValueError("refusing to start a different controller plist")
        label = plistlib.loads(plist.read_bytes())["Label"]
        if self._call("bootstrap", domain, str(plist)).returncode:
            raise RuntimeError("controller launchd start failed")
        _wait(
            lambda: self._status(f"{domain}/{label}") == ("running", list(expected)),
            "controller did not load the approved command",
        )


def _wait(predicate, reason):
    end = monotonic() + 30
    while not predicate():
        if monotonic() >= end:
            raise TimeoutError(reason)
        sleep(0.2)


def _activation(stage, plan_pin, approval):
    _plain(stage, directory=True, private=True)
    plan = json.loads(_pinned(stage / "activation-plan.json", plan_pin, private=True))
    path, pin = approval
    authorization = json.loads(_pinned(Path(path), pin, private=True))
    if authorization != {
        "operation": "activate_e3_mac_controller", "approved": True,
        "activation_plan_sha256": plan_pin, "release": RELEASE,
    } or authorization["approved"] is not True:
        raise ValueError("no approval for the exact controller activation plan")
    if (plan["schema"] != "hermes-e3-4f21-activation-preparation-v1"
            or plan["activation_ready"] is not False or plan["candidate_release"] != RELEASE
            or plan["baseline"]["controller_release"] != BASE or plan["worker_sha256"] != NEW_PUBLIC):
        raise ValueError("unexpected controller activation plan")
    required = (
        "activation.plist", "prospective-policy.json", "prospective-template.json",
        "rollback.plist", "rollback-policy.json", "rollback-template.json",
    )
    artifacts = {name: _pinned(stage / name, plan["artifacts"][name], private=True)
                 for name in required}
    return plan, artifacts


def _paths(plan, artifacts, predecessor):
    paths = {name: Path(raw) for name, raw in plan["destinations"].items()}
    launch = plan["launchd"]
    domain = f"gui/{os.getuid()}"
    baseline = plan["baseline"]
    tree = Path(baseline["source_controller_dir"])
    launch_file = Path(baseline["launch_plist_path"])
    policy_dir = tree.parent.parent / f"private-e3-{RELEASE[:8]}-policy"
    if (paths["launch_plist"] != launch_file or paths["controller"] != tree.with_name(RELEASE)
            or paths["policy"] != policy_dir / "private.json" or paths["template"] != policy_dir / "template.json"
            or launch["domain"] != domain or launch["service"] != f"{domain}/{launch_file.stem}"):
        raise ValueError("controller destinations differ from the sealed predecessor")
    plist, policy, _ = _launch(baseline, predecessor, paths["controller"], paths["policy"], paths["template"])
    if (plist != artifacts["activation.plist"] or policy != artifacts["prospective-policy.json"]
            or any(predecessor[key] != artifacts[f"rollback{suffix}"] for key, suffix in (
                ("launch_plist", ".plist"), ("policy", "-policy.json"), ("default_template", "-template.json"),
            ))):
        raise ValueError("activation and rollback bytes differ from the predecessor")
    return paths


def _runtime(read_runtime, plan, release, policy_pin, template_pin):
    actual = _fresh(read_runtime)
    worker_files = {
        node: [NEW_PUBLIC if release == RELEASE or node == "ubuntu" else worker["public_sha256"], CLOSED]
        for node, worker in plan["worker_readback"].items()
    }
    if (actual.get("controller_authenticated") is not True or actual.get("release") != release
            or actual.get("policy_sha256") != policy_pin or actual.get("default_template_sha256") != template_pin
            or actual.get("worker_files") != worker_files
            or not _quiet(actual)
            or not re.fullmatch(r"[0-9a-f]{64}", str(actual.get("history_sha256")))):
        raise RuntimeError("authenticated controller, worker or quiescence readback differs")
    return actual["history_sha256"]


def _quiet(readback):
    return all(
        type(readback.get(key)) is int and readback[key] == 0
        for key in ("inflight_controller_jobs", "unconsumed_current_human_grants", "unacknowledged_projections")
    )


def _fresh(reader):
    started = datetime.now(UTC)
    observed = reader()
    finished = datetime.now(UTC)
    try:
        when = datetime.fromisoformat(observed["checked_at_utc"])
        if when.tzinfo is not None and started <= when <= finished:
            return observed
    except (KeyError, TypeError, ValueError):
        pass
    raise RuntimeError("controller readback is not from this observation")


def _sync(path, *, directory=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(path, flags | os.O_DIRECTORY if directory else flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _file(path, content, *, replace=False, accept_matching=True):
    _plain(path.parent, directory=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as pending:
            pending.write(content)
            pending.flush()
            os.fsync(pending.fileno())
        if replace:
            os.replace(name, path)
        else:
            try:
                os.link(name, path)
            except FileExistsError:
                if not accept_matching:
                    raise
                _pinned(path, _pin(content), private=True)
        _sync(path.parent, directory=True)
    finally:
        Path(name).unlink(missing_ok=True)


def _publish(stage, plan, artifacts, paths, tree_digest):
    candidate = stage / "controller" / RELEASE
    files = _tree(candidate, RELEASE, tree_digest, role="staged")
    _tree(Path(plan["baseline"]["source_controller_dir"]), BASE, tree_digest, role="predecessor")
    routes = plan["worker_readback"]
    current = json.loads(artifacts["rollback-template.json"])
    proposed = json.loads(artifacts["prospective-template.json"])
    if routes.keys() != {"mac", "ubuntu"}:
        raise ValueError("expected two approved worker routes")
    for node, worker in routes.items():
        old, new = (Path(worker[name]) for name in ("public", "prospective"))
        closed = Path(worker["closed"])
        if (current["nodes"][node]["worker"] != str(old) or proposed["nodes"][node]["worker"] != str(new)
                or current["closed_nodes"][node]["worker"] != str(closed)
                or worker["prospective_sha256"] != NEW_PUBLIC or worker["closed_sha256"] != CLOSED
                or new != old.parent.with_name(NEW_PUBLIC) / PUBLIC_FILE):
            raise ValueError("publication paths differ from the approved worker routes")
        if node == "mac":
            _pinned(old, worker["public_sha256"], private=True)
            _pinned(closed, CLOSED, private=True)
    _plain(paths["controller"].parent, directory=True)
    if not os.path.lexists(paths["controller"]):
        with tempfile.TemporaryDirectory(dir=paths["controller"].parent) as scratch:
            copied = Path(scratch) / RELEASE
            shutil.copytree(candidate, copied)
            _tree(copied, RELEASE, tree_digest, role="copied")
            copied.chmod(0o700)
            copied.rename(paths["controller"])
    _tree(paths["controller"], RELEASE, tree_digest, role="published")
    paths["controller"].chmod(0o500)
    for member in sorted(paths["controller"].rglob("*"), key=lambda item: len(item.parts), reverse=True):
        _sync(member, directory=member.is_dir())
    _sync(paths["controller"], directory=True)
    _sync(paths["controller"].parent, directory=True)
    _plain(paths["policy"].parent.parent, directory=True)
    paths["policy"].parent.mkdir(mode=0o700, exist_ok=True)
    _plain(paths["policy"].parent, directory=True, private=True)
    _file(paths["template"], artifacts["prospective-template.json"])
    _file(paths["policy"], artifacts["prospective-policy.json"])
    _sync(paths["policy"].parent.parent, directory=True)
    worker_file = Path(routes["mac"]["prospective"])
    _plain(worker_file.parent.parent, directory=True)
    worker_file.parent.mkdir(mode=0o700, exist_ok=True)
    _plain(worker_file.parent, directory=True, private=True)
    _file(worker_file, files[PUBLIC_FILE])
    _pinned(worker_file, NEW_PUBLIC, private=True)
    _sync(worker_file.parent.parent, directory=True)


def _restore(supervisor, domain, service, plist, old, new, rollback, replacement):
    _plain(plist, private=True)
    if plist.read_bytes() not in (rollback, replacement):
        raise RuntimeError("unrecognized controller plist during rollback")
    loaded = supervisor.read(service)
    if loaded is not None and loaded != old:
        if loaded != new:
            raise RuntimeError("unrecognized controller registration during rollback")
        supervisor.stop(service, new)
        loaded = None
    if loaded is None:
        supervisor.wait_stopped(service)
        _file(plist, rollback, replace=True)
        supervisor.start(domain, plist, old)
    elif plist.read_bytes() != rollback:
        raise RuntimeError("predecessor running with mismatched plist")


def _marker_paths(baseline, pin):
    parent = Path(baseline["source_controller_dir"]).parent.parent
    _plain(parent, directory=True)
    if parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o022:
        raise ValueError("controller service directory can be written by another account")
    return parent / (pin + ".activation-started"), parent / (pin + ".activation-settled")


def _record(path, value):
    _file(path, json.dumps(value, sort_keys=True).encode(), accept_matching=False)


def activate(stage, plan_sha256, *, approval, supervisor, read_runtime, read_history):
    """Consume a separately approved plan through its bound supervisor and readback.

    read_runtime authenticates the controller and checks both physical worker
    files, queue counts and the unchanged sealed history in one observation.
    read_history independently reads the same durable ledger without contacting
    the service. Both readers stamp their observation with local UTC time.
    The Ubuntu candidate worker must already be staged by its authorized operator.
    """
    stage = Path(stage)
    plan, artifacts = _activation(stage, plan_sha256, approval)
    service, domain = (plan["launchd"][key] for key in ("service", "domain"))
    baseline = plan["baseline"]
    old_pins = (baseline["policy_sha256"], baseline["default_template_sha256"])
    new_pins = tuple(_pin(artifacts[file]) for file in ("prospective-policy.json", "prospective-template.json"))
    old = plistlib.loads(artifacts["rollback.plist"])["ProgramArguments"]
    new = plistlib.loads(artifacts["activation.plist"])["ProgramArguments"]
    marker, settled = _marker_paths(baseline, plan_sha256)
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    with supervisor.exclusive(service):
        if os.path.lexists(marker) or os.path.lexists(settled):
            raise RuntimeError("a previous activation is settled or unresolved; inspect its retained receipt")
        before = _baseline(baseline)
        paths = _paths(plan, artifacts, before)
        if supervisor.read(service) != old:
            raise RuntimeError("the running controller is not the sealed predecessor")
        history = _runtime(read_runtime, plan, BASE, *old_pins)
        _publish(stage, plan, artifacts, paths, tree_digest)
        if _baseline(baseline) != before or _runtime(read_runtime, plan, BASE, *old_pins) != history:
            raise RuntimeError("the predecessor changed before activation")
        plist = paths["launch_plist"]
        result = {"release": RELEASE, "history_sha256": history, "activation_plan_sha256": plan_sha256,
                  "approval_sha256": approval[1]}
        _record(marker, result)
        try:
            supervisor.stop(service, old)
            supervisor.wait_stopped(service)
            _file(plist, artifacts["activation.plist"], replace=True)
            supervisor.start(domain, plist, new)
            if _runtime(read_runtime, plan, RELEASE, *new_pins) != history:
                raise RuntimeError("controller history changed during activation")
        except BaseException:
            try:
                _require_quiet_history(read_history, history)
            except Exception as unverifiable:
                raise RuntimeError("controller rollback requires reconciliation") from unverifiable
            _restore(supervisor, domain, service, plist, old, new,
                     artifacts["rollback.plist"], artifacts["activation.plist"])
            if _runtime(read_runtime, plan, BASE, *old_pins) == history:
                _record(settled, dict(result, state="rolled_back"))
            raise
        _record(settled, dict(result, state="activated"))
    return result


def recover_predecessor(stage, plan_sha256, *, approval, supervisor, read_runtime, read_history):
    """Restore one unresolved switch after proving that its original ledger is quiescent."""
    plan, artifacts = _activation(Path(stage), plan_sha256, approval)
    service, domain = (plan["launchd"][key] for key in ("service", "domain"))
    baseline = plan["baseline"]
    marker, settled = _marker_paths(baseline, plan_sha256)
    with supervisor.exclusive(service):
        if os.path.lexists(settled):
            raise RuntimeError("controller activation already settled")
        _plain(marker, private=True)
        result = json.loads(marker.read_bytes())
        history = result["history_sha256"]
        if (result["activation_plan_sha256"] != plan_sha256 or result["approval_sha256"] != approval[1]
                or result["release"] != RELEASE or not re.fullmatch(r"[0-9a-f]{64}", history)):
            raise ValueError("unresolved receipt differs from the approved controller switch")
        prior = {
            key: _pinned(Path(baseline[key + "_path"]), baseline[key + "_sha256"], private=True)
            for key in BASE_FILES if key != "launch_plist"
        }
        prior["launch_plist"] = artifacts["rollback.plist"]
        paths = _paths(plan, artifacts, prior)
        _require_quiet_history(read_history, history)
        commands = [plistlib.loads(artifacts[name])["ProgramArguments"]
                    for name in ("rollback.plist", "activation.plist")]
        _restore(supervisor, domain, service, paths["launch_plist"], *commands,
                 artifacts["rollback.plist"], artifacts["activation.plist"])
        restored = _runtime(read_runtime, plan, BASE, baseline["policy_sha256"], baseline["default_template_sha256"])
        if restored != history:
            raise RuntimeError("restored controller history differs from the unresolved receipt")
        outcome = dict(result, state="rolled_back")
        _record(settled, outcome)
    return outcome


def _require_quiet_history(read_history, history):
    snapshot = _fresh(read_history)
    if snapshot.get("history_sha256") != history or not _quiet(snapshot):
        raise RuntimeError("controller history or pending work requires reconciliation")
