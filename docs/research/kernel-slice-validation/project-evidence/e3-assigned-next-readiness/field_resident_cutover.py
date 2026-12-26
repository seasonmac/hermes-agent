"""Switch one sealed controller while retaining exact receipts and ledger identity."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import plistlib
import re
import runpy
from time import time_ns

from activate_controller import LaunchdController, _file, _fresh, _record
from field_cutover_store import CutoverStore, verify_quiet
from field_rollback_compatibility import _original_scope, verify_rollback_compatibility
from prepare_activation import KIT, SERVICE, _pinned, _plain


@dataclass(frozen=True)
class Target:
    release: str
    package: Path
    plist: bytes
    command: tuple
    policy: dict
    policy_sha256: str
    template_sha256: str
    private_prefix: str


def _read(ref):
    path, pin = ref
    path = Path(path)
    _plain(path.parent, directory=True, private=True)
    raw = _pinned(path, pin, private=True)
    if path.stat().st_mode & 0o222:
        raise ValueError("sealed switch files must be read-only")
    return raw


def _digest_tree(tree):
    if _plain(tree, directory=True, private=True) & 0o222:
        raise ValueError("controller tree must be read-only")
    files = {}
    for path in tree.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("controller tree contains a link or special file")
        if _plain(path, directory=path.is_dir(), private=True) & 0o222:
            raise ValueError("controller tree must be read-only")
        if path.is_file():
            files[path.relative_to(tree).as_posix()] = path.read_bytes()
    return runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"](files)


def _target(data, config, live_plist):
    plist = _read(data["plist"])
    launch = plistlib.loads(plist)
    policy = json.loads(_read(data["policy"]))
    json.loads(_read(data["template"]))
    command = launch["ProgramArguments"]
    script = Path(command[2])
    prefix = policy["mission_prefix"]
    release = data["release"]
    if ("Program" in launch or launch["Label"] != live_plist.stem or not Path(command[0]).is_absolute()
            or command[1:] != ["-B", str(script.parent / SERVICE), "--config", config,
                               "--private-config", data["policy"][0], "serve"]
            or launch["EnvironmentVariables"]["PYTHONPATH"] != str(script.parent)
            or policy["template"] != data["template"][0]
            or not isinstance(prefix, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,100}", prefix) is None
            or _digest_tree(script.parent) != release):
        raise ValueError("controller command or files differ from the sealed target")
    return Target(release, script.parent / "collab_runtime", plist, tuple(command), policy,
                  data["policy"][1], data["template"][1], prefix)


def _plan(reference, approval):
    plan = json.loads(_read(reference))
    approved = json.loads(_read(approval))
    if (approved != {"approved": True, "operation": "switch_e3_resident_controller", "plan_sha256": reference[1]}
            or approved["approved"] is not True or plan["schema"] != "hermes-e3-resident-cutover-v1"):
        raise ValueError("no approval for the exact sealed controller switch")
    live = Path(plan["live_plist"])
    _plain(live.parent, directory=True, private=True)
    _plain(live, private=True)
    if live.suffix != ".plist" or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", live.stem) is None:
        raise ValueError("invalid controller service label")
    config = json.loads(_read(plan["config"]))
    if config["database"] != plan["store"]["path"] or type(plan["recover_original"]) is not bool:
        raise ValueError("controller config and approved ledger differ")
    _original_scope(plan["field_scope"])
    return plan, live


def _lock_controller(plan, live, domain, service, supervisor):
    if "launchd" not in plan:
        if supervisor is None:
            raise ValueError("historical controller plan requires its original switch lock adapter")
        return supervisor

    launch = plistlib.loads(_read(plan["targets"]["predecessor"]["plist"]))
    directory = Path(launch["ProgramArguments"][2]).parent.parent.parent
    expected = {"domain": domain, "service": service, "plist_mode": "0600",
                "lock_directory": str(directory), "lock_file": str(directory / (live.stem + ".switch.lock"))}
    if plan["launchd"] != expected or (supervisor is not None and (
            getattr(supervisor, "lock_directory", None) != directory
            or getattr(supervisor, "plist", None) != live)):
        raise ValueError("controller supervisor differs from the approved switch lock")
    return LaunchdController(directory, live)


class _Cutover:
    def __init__(self, plan, live, pin, supervisor, history, read_runtime, route_for):
        self.plan = plan
        self.live = live
        self.domain = f"gui/{os.getuid()}"
        self.service = self.domain + "/" + live.stem
        self.lock_controller = _lock_controller(plan, live, self.domain, self.service, supervisor)
        self.supervisor = self.lock_controller if supervisor is None else supervisor
        self.history = history
        self.read_runtime = read_runtime
        self.route_for = route_for
        self.store = CutoverStore(plan["store"], live.parent / (pin + ".cutover-snapshots"))
        self.started = live.parent / (pin + ".cutover-started")
        self.settled = live.parent / (pin + ".cutover-settled")
        self.recovery = live.parent / (pin + ".cutover-result-attempted")
        self.candidate_started = live.parent / (pin + ".cutover-candidate-started")

    def exclusive(self):
        return self.lock_controller.exclusive(self.service)

    def target(self, role):
        return _target(self.plan["targets"][role], self.plan["config"][0], self.live)

    def capture(self, target):
        snapshot = self.store.capture(target.release)
        history_pin = verify_quiet(snapshot, legacy_identity=self.plan["legacy_identity"],
                                   private_prefix=target.private_prefix)
        return snapshot, history_pin

    def observed(self, target):
        for _ in range(2):
            actual = _fresh(lambda: self.read_runtime(target.release))
            if (actual.get("controller_authenticated") is not True
                    or actual.get("release") != target.release
                    or self.supervisor.read(self.service) != list(target.command)
                    or actual.get("database_identity") != self.store.identity
                    or actual.get("policy_sha256") != target.policy_sha256
                    or actual.get("default_template_sha256") != target.template_sha256):
                break
            snapshot, history_pin = self.capture(target)
            if actual.get("history_sha256") == history_pin:
                return snapshot
        raise RuntimeError("authenticated controller readback differs from the sealed switch")

    def stop(self, target):
        self.supervisor.stop(self.service, target.command)
        self.supervisor.wait_stopped(self.service)

    def start(self, role, target, other):
        self.store.check()
        _read(self.plan["config"])
        _plain(self.live, private=True)
        if self.target(role) != target or self.live.read_bytes() not in (target.plist, other.plist):
            raise ValueError("controller files or live plist changed before startup")
        _file(self.live, target.plist, replace=True)
        self.supervisor.start(self.domain, self.live, target.command)

    def classify(self, before, current):
        if self.plan["legacy_identity"] is not None:
            return self.history.classify(before, current)
        from contextlib import ExitStack
        from field_cutover_history import Classification
        from field_legacy_cutover_guard import _ledger_pin
        from field_legacy_reconciliation import _snapshot

        with ExitStack() as stack:
            pins = [_ledger_pin(_snapshot(item.reference, stack)) for item in (before, current)]
        if pins[0] != pins[1]:
            raise ValueError("unexplained controller ledger change")
        return Classification("unchanged", current, pins[1])

    def confirm(self, before, target, receipt, *, allow_delivery=True):
        current = self.observed(target)
        result = self.classify(before, current)
        if (allow_delivery and self.plan["recover_original"] and result.status == "unchanged"
                and not os.path.lexists(self.recovery)):
            from field_legacy_reconciliation import read_cutover_result

            gateway = self.history.read_original_gateway()
            if gateway is not None:
                read_cutover_result(controller=before.reference, gateway=gateway, **self.plan["legacy_identity"])
                _record(self.recovery, dict(receipt, phase=target.release, gateway_sha256=gateway[1]))
                return self.history.recover(before, current, capture_current=lambda: self.observed(target),
                                            route=self.route_for(target.release), gateway=gateway)
        if result.status == "unchanged" and os.path.lexists(self.recovery):
            raise RuntimeError("original cutover result requires reconciliation")
        return result

    def record_settlement(self, receipt, result, state):
        final = result.snapshot
        settled = dict(receipt, state=state, history=result.status, final_sha256=final.reference[1],
                       legacy_receipt_sha256=result.receipt_sha256, final_file=final.reference[0].name)
        _record(self.settled, settled)
        return settled

    def has_candidate_attempt(self, receipt):
        if not os.path.lexists(self.candidate_started):
            return False
        _plain(self.candidate_started, private=True)
        if json.loads(self.candidate_started.read_bytes()) != receipt:
            raise ValueError("candidate attempt is outside the retained cutover scope")
        return True

    def rollback(self, before, predecessor, candidate, receipt, *, allow_delivery=True):
        loaded = self.supervisor.read(self.service)
        if loaded == list(predecessor.command) and self.live.read_bytes() == predecessor.plist:
            result = self.confirm(before, predecessor, receipt, allow_delivery=False)
            return self.record_settlement(receipt, result, "rolled_back")
        if loaded is not None:
            if loaded != list(candidate.command):
                raise RuntimeError("unrecognized controller during rollback reconciliation")
            self.stop(candidate)
        else:
            self.supervisor.wait_stopped(self.service)
        if self.target("predecessor") != predecessor or self.live.read_bytes() not in (predecessor.plist, candidate.plist):
            raise RuntimeError("rollback files changed")
        phase = candidate if self.has_candidate_attempt(receipt) else predecessor
        stopped, _ = self.capture(phase)
        history = self.classify(before, stopped)
        if history.status == "unchanged" and os.path.lexists(self.recovery):
            raise RuntimeError("original cutover result remains unconfirmed")
        verify_rollback_compatibility(before=before.reference, current=stopped.reference,
                                      predecessor_release_sha256=predecessor.release,
                                      field_scope=tuple(self.plan["field_scope"]))
        self.start("predecessor", predecessor, candidate)
        result = self.confirm(before, predecessor, receipt, allow_delivery=allow_delivery)
        return self.record_settlement(receipt, result, "rolled_back")

    def targets(self):
        predecessor, candidate = (self.target(role) for role in ("predecessor", "candidate"))
        if predecessor.release == candidate.release or predecessor.command[0] != candidate.command[0]:
            raise ValueError("cutover must bind two releases of the approved controller")
        config = json.loads(_read(self.plan["config"]))
        if self.plan["legacy_identity"] is not None:
            self.history.check_binding(config, {target.release: target.package for target in (predecessor, candidate)})
        return predecessor, candidate, config

    @staticmethod
    def preflight(snapshot, candidate, config):
        from field_cutover_preflight import verify_staged_constructor

        verify_staged_constructor(snapshot, target_package_root=candidate.package.parent,
                                  python=Path(candidate.command[0]), config=config, policy=candidate.policy,
                                  template_sha256=candidate.template_sha256)

    def reconcile(self, pin, approval_pin):
        from field_cutover_history import LedgerSnapshot

        with self.exclusive():
            if os.path.lexists(self.settled):
                raise RuntimeError("controller cutover already settled")
            _plain(self.started, private=True)
            receipt = json.loads(self.started.read_bytes())
            name = receipt["before_file"]
            stamp = receipt["before_observed_at_ns"]
            if (receipt["plan_sha256"] != pin or receipt["approval_sha256"] != approval_pin
                    or re.fullmatch(r"[A-Za-z0-9_-]+\.sqlite", name) is None
                    or type(stamp) is not int or not 0 < stamp < time_ns()):
                raise ValueError("retained cutover receipt differs from the sealed scope")
            predecessor, candidate, _ = self.targets()
            original = self.store.snapshots / name
            _read((original, receipt["before_sha256"]))
            before = LedgerSnapshot((original, receipt["before_sha256"]), self.store.identity["device"],
                                    self.store.identity["inode"], predecessor.release, stamp)
            loaded = self.supervisor.read(self.service)
            phase_started = self.has_candidate_attempt(receipt)
            if loaded == list(candidate.command) and not phase_started:
                raise RuntimeError("candidate has no retained start receipt")
            if (loaded == list(candidate.command) and self.live.read_bytes() == candidate.plist
                    and phase_started):
                try:
                    outcome = self.confirm(before, candidate, receipt, allow_delivery=False)
                except (RuntimeError, ValueError):
                    return self.rollback(before, predecessor, candidate, receipt, allow_delivery=False)
                return self.record_settlement(receipt, outcome, "activated")
            return self.rollback(before, predecessor, candidate, receipt, allow_delivery=False)

    def run(self, pin, approval_pin):
        with self.exclusive():
            if os.path.lexists(self.started) or os.path.lexists(self.settled):
                raise RuntimeError("controller cutover already attempted or requires reconciliation")
            predecessor, candidate, config = self.targets()
            if self.live.read_bytes() != predecessor.plist:
                raise ValueError("running predecessor differs from the sealed cutover")
            before = self.observed(predecessor)
            self.preflight(before, candidate, config)
            receipt = {"plan_sha256": pin, "approval_sha256": approval_pin, "before_sha256": before.reference[1],
                       "before_file": before.reference[0].name, "before_observed_at_ns": before.observed_at_ns}
            _record(self.started, receipt)
            try:
                self.stop(predecessor)
                stopped, _ = self.capture(predecessor)
                if self.classify(before, stopped).status != "unchanged":
                    self.preflight(stopped, candidate, config)
                _record(self.candidate_started, receipt)
                self.start("candidate", candidate, predecessor)
                result = self.confirm(before, candidate, receipt)
            except Exception:
                try:
                    self.rollback(before, predecessor, candidate, receipt)
                except Exception as error:
                    raise RuntimeError("controller rollback requires reconciliation") from error
                raise
            return self.record_settlement(receipt, result, "activated")


def activate_resident(plan_reference, *, approval, supervisor=None, history, read_runtime, route_for=None):
    """Consume an independently approved switch through its bound operator adapters.

    The publisher stages both exact trees and binds the controller and original
    result route to the independently observed process and store before use.
    The SQLite ledger remains in place; uncertain attempts leave sealed evidence.
    """
    plan, live = _plan(plan_reference, approval)
    if (plan["legacy_identity"] != history.identity
            or plan["recover_original"] and (plan["legacy_identity"] is None or not callable(route_for))):
        raise ValueError("cutover history differs from the approved original identity")
    switch = _Cutover(plan, live, plan_reference[1], supervisor, history, read_runtime, route_for)
    return switch.run(plan_reference[1], approval[1])


def reconcile_resident(plan_reference, *, approval, supervisor=None, history, read_runtime):
    """Use retained evidence after an interrupted switch, without sending a result."""
    plan, live = _plan(plan_reference, approval)
    if plan["legacy_identity"] != history.identity:
        raise ValueError("cutover history differs from the approved original identity")
    switch = _Cutover(plan, live, plan_reference[1], supervisor, history, read_runtime, route_for=None)
    return switch.reconcile(plan_reference[1], approval[1])
