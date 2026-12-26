"""Local entry for a separately authorized C4-only sealed native worker.

Receive the original Router packet on stdin. Supply the exact owner-private
authority document and its digest through the trusted controller, never in
model-visible input. Readback returns the worker's original receipt shape.
This process-level Python guard requires independent host containment and a
provider/counter contract before it can be used as a production boundary.
"""

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
import io
from ipaddress import ip_address
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit


SCRIPT = Path(__file__).resolve()
SEALED_WORKER = "80943596402b721aaa33a8e1366440ea5d8600b9778605f0ffbf3f033ae48d36"
SCHEMA = "hermes-c4-advisory-worker-authority-v1"
MAX_BYTES = 512 * 1024
OUTPUT_KEYS = ["request_id", "recipient", "reason"]
RESPONSE_CONTRACT = ("Return only request_id, recipient and reason. Use the supplied request_id and choose only one "
                     "candidate_members entry or null. Give a short reason. Make no other action or commitment.")
PROCESS_EVENTS = {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork", "os.forkpty"}


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _digest(value):
    return sha256(_canonical(value)).hexdigest()


def _safe_path(value, *, directory=False, private=False):
    path = Path(value)
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not path.is_absolute() or path.resolve() != path or not kind(info.st_mode)
            or private and (info.st_mode & 0o077 or info.st_uid != os.getuid())):
        raise ValueError("invalid advisory authority file or directory")
    return path


def _pinned(ref, *, private=False):
    path = _safe_path(ref["path"], private=private)
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or sha256(raw).hexdigest() != ref["sha256"]:
        raise ValueError("advisory authority file differs from its seal")
    return path, raw


def _active(scope):
    expires = datetime.fromisoformat(scope["expires_at_utc"])
    if expires.utcoffset() != UTC.utcoffset(None) or datetime.now(UTC) >= expires:
        raise ValueError("original advisory authority expired")


def _authority(path, pin):
    path, raw = _pinned({"path": path, "sha256": pin}, private=True)
    scope = json.loads(raw)
    if (scope["schema"] != SCHEMA or scope["worker"]["sha256"] != SEALED_WORKER
            or not re.fullmatch(r"[0-9a-f]{64}", scope["packet_sha256"]) or scope["hostname"] != platform.node()):
        raise ValueError("advisory authority is not bound to this sealed worker and node")
    state = _safe_path(scope["state"], directory=True, private=True)
    return path, scope, state


def _stage(packet, scope):
    if (set(packet) != {"mission", "attempt", "binding", "payload"} or _digest(packet) != scope["packet_sha256"]
            or not all(isinstance(packet[key], str) and 0 < len(packet[key]) <= 512
                       for key in ("mission", "attempt", "binding"))):
        raise ValueError("original advisory packet differs from its authorization")
    body = packet["payload"]
    candidates = body["candidate_members"]
    if (body.keys() != {"action", "request_id", "body", "candidate_members", "messages"}
            or body["action"] != "suggest_request_recipient" or body["messages"] != []
            or not isinstance(candidates, list) or not candidates
            or not all(isinstance(candidate, str) and candidate for candidate in candidates)
            or candidates != sorted(set(candidates))
            or not all(isinstance(body[key], str) and body[key].strip() for key in ("body", "request_id"))):
        raise ValueError("original packet is not one advisory request")
    return dict(packet, payload=dict(body, worker_limits={"max_turns": 1, "max_reads": 0, "final_shapes": [OUTPUT_KEYS]},
                                     response_contract=RESPONSE_CONTRACT))


def _module(name, source):
    path, raw = source
    module = ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    exec(compile(raw, path, "exec"), module.__dict__)
    return module


def _provider_inputs(scope):
    profile = _safe_path(scope["profile"], directory=True, private=True)
    _safe_path(scope["repo"], directory=True)
    path, raw = _pinned(scope["credential"], private=True)
    config = json.loads(raw)
    policy = scope["policy"]
    if (path != profile / "provider.json" or config.keys() != {"api_key", "api_mode", "model", "provider", "base_url"}
            or any(not isinstance(value, str) or not value.strip() for value in config.values())
            or config["api_mode"] != "chat_completions" or config["provider"] != scope["provider"]
            or config["model"] != policy["model"]
            or config["base_url"].rstrip("/") + "/chat/completions" != policy["endpoint"]):
        raise ValueError("dedicated advisory provider differs from its authorization")
    sources = {key: _pinned(scope[key], private=key == "counter") for key in ("wire", "boundary", "counter")}
    return config, sources


class _Egress:
    """Temporarily allow exact provider sockets on the guarded synchronous call."""

    def __init__(self, endpoint, approved_ips, check_active):
        parsed = urlsplit(endpoint)
        self.host, self.port = parsed.hostname, parsed.port or 443
        self.ips = frozenset(str(ip_address(item)) for item in approved_ips)
        if not self.ips or not self.host:
            raise ValueError("missing advisory provider network scope")
        self.open = ContextVar("c4_advisory_provider_transport", default=False)
        self.check_active = check_active

    def audit(self, event, args):
        if event in PROCESS_EVENTS:
            raise PermissionError("advisory worker has no process capability")
        if not event.startswith("socket."):
            return
        if event == "socket.__new__" and args[1] == socket.AF_UNIX:
            # Local socketpair allocation does not open a path or permit a connect.
            return
        if self.open.get():
            if event == "socket.__new__":
                return
            if event == "socket.getaddrinfo" and args[0] == self.host and str(args[1]) == str(self.port):
                return
            if event == "socket.connect":
                target = args[1]
                if isinstance(target, tuple) and len(target) >= 2 and target[0] in self.ips and target[1] == self.port:
                    return
        raise PermissionError("advisory socket is outside its authorized provider send")

    @contextmanager
    def permit(self):
        self.check_active()
        token = self.open.set(True)
        try:
            yield
        finally:
            self.open.reset(token)


def _bind_policy(folder, pin, *, new):
    target = folder / "c4-authority.json"
    if new:
        folder.mkdir(mode=0o700, exist_ok=True)
    _safe_path(folder, directory=True, private=True)
    expected = _canonical({"authority_sha256": pin})
    if new and not os.path.lexists(target):
        if any(os.path.lexists(folder / item) for item in ("packet.json", "progress.json", "dispatched")):
            raise ValueError("existing worker records lack the original advisory authority")
        with NamedTemporaryFile(dir=folder, delete=False) as stage:
            scratch = Path(stage.name)
            try:
                stage.write(expected)
                stage.flush()
                os.fsync(stage.fileno())
                try:
                    os.link(scratch, target)
                except FileExistsError:
                    pass
            finally:
                scratch.unlink()
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if _safe_path(target, private=True).read_bytes() != expected:
        raise ValueError("worker attempt already holds a different advisory authority")


def _bound_progress(folder, staged, scope):
    original = json.loads(_safe_path(folder / "progress.json", private=True).read_bytes())
    identity = [staged[key] for key in ("mission", "attempt", "binding")]
    expected = dict(zip(("mission", "attempt", "binding"), identity, strict=True))
    expected.update(mode="closed", status="running", hostname=scope["hostname"], source_sha256=SEALED_WORKER,
                    session_id="hm-" + _digest(identity), fingerprint=_digest([staged, "closed"]),
                    payload_hash=_digest(staged["payload"]))
    if any(original.get(key) != value for key, value in expected.items()):
        raise ValueError("advisory worker progress differs from its original sealed dispatch")


def _pin_native_agent(repo):
    sys.path.insert(0, repo)
    import run_agent

    class AdvisoryAgent(run_agent.AIAgent):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, reasoning_config={})
            self._auto_recovery_cycles = 0

    run_agent.AIAgent = AdvisoryAgent


def _isolate_child(folder):
    work = _safe_path(folder / "profile", directory=True, private=True)
    expected = {"HOME": str(work), "USERPROFILE": str(work), "HERMES_HOME": str(work / "hermes"),
                "HERMES_RUNTIME_DIR": str(work / "runtime")}
    # The macOS spawn path injects its text encoding even with a clean env.
    harmless = {"PATH", "LANG", "LC_CTYPE", "NO_COLOR", "__CF_USER_TEXT_ENCODING"}
    if (any(os.environ.get(key) != value for key, value in expected.items())
            or set(os.environ) - (set(expected) | harmless)):
        raise ValueError("advisory child is outside its native disposable environment")
    os.chdir(work)


def _consume(worker, scope, state, folder, approval_pin):
    _active(scope)
    _bind_policy(folder, approval_pin, new=False)
    if os.path.lexists(folder / "dispatched"):
        return
    staged = json.loads(_safe_path(folder / "packet.json", private=True).read_bytes())
    original = dict(staged, payload={key: value for key, value in staged["payload"].items()
                                      if key not in {"worker_limits", "response_contract"}})
    if _stage(original, scope) != staged or _digest([staged["mission"], staged["attempt"]]) != folder.name:
        raise ValueError("worker journal differs from the original authorized advisory")
    _bound_progress(folder, staged, scope)
    _isolate_child(folder)

    config, sources = _provider_inputs(scope)
    egress = _Egress(scope["policy"]["endpoint"], scope["approved_transport_ips"], partial(_active, scope))
    sys.addaudithook(egress.audit)
    wire = _module("c4_advisory_wire", sources["wire"])
    boundary = _module("c4_advisory_boundary", sources["boundary"])
    counter = _module("c4_advisory_approved_counter", sources["counter"]).COUNTER
    fields = dict(scope["policy"])
    fields["reasoning_parameters"] = tuple(map(tuple, fields["reasoning_parameters"]))
    policy = wire.AdvisoryWirePolicy(**fields)
    if wire._check_policy(policy, policy.endpoint, counter) != worker.reasoning_wire(policy.model):
        raise ValueError("counter or reasoning policy differs from the sealed worker")

    # The native resolver can refresh auth and the native DNS guard probes early.
    # This route has already resolved a dedicated local credential, and the audit
    # guard stays closed to all sockets until the approved final wire call.
    worker.profile_model = lambda *_: dict(config)
    worker.restrict_to_provider = lambda _: None
    worker.output_cap = lambda *_: min(worker.DEFAULT_OUTPUT_CAP, policy.total_tokens)
    worker.ProviderEvidence = boundary.guarded_provider_evidence(worker.ProviderEvidence, policy, counter,
                                                                 permit_transport=egress.permit)
    _pin_native_agent(scope["repo"])
    _active(scope)
    sys.argv = [str(worker.SCRIPT), "--repo", scope["repo"], "--state", str(state), "--profile", scope["profile"],
                "--consume", folder.name, "--closed"]
    worker.main()


def _submit(worker, scope, state, packet, approval, approval_pin, *, query):
    staged = _stage(packet, scope)
    folder = state / _digest([staged["mission"], staged["attempt"]])
    if query and not os.path.lexists(folder):
        return {"status": "missing", "receipt_replay": False}
    if not query and not os.path.lexists(folder / "progress.json"):
        _active(scope)
        _provider_inputs(scope)
    _bind_policy(folder, approval_pin, new=not query)

    def launch(command, **kwargs):
        expected = [sys.executable, "-I", "-B", str(worker.SCRIPT), "--repo", scope["repo"], "--state", str(state),
                    "--profile", scope["profile"], "--consume", folder.name, "--closed"]
        if command != expected:
            raise ValueError("original worker child command differs from the sealed C4 route")
        argv = [sys.executable, "-I", "-B", str(SCRIPT), str(approval), approval_pin, "--consume", folder.name]
        return subprocess.Popen(argv, **kwargs)

    worker.subprocess = SimpleNamespace(Popen=launch, DEVNULL=subprocess.DEVNULL)
    worker.sys = SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(_canonical(staged))), executable=sys.executable)
    args = SimpleNamespace(repo=Path(scope["repo"]), state=state, profile=Path(scope["profile"]),
                           dependencies=None, query_only=query, closed=True)
    return worker.submit(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("authority", type=Path)
    parser.add_argument("authority_sha256")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--query-only", action="store_true")
    commands.add_argument("--consume", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        approval, scope, state = _authority(args.authority, args.authority_sha256)
        worker = _module("native_mission_worker", _pinned(scope["worker"]))
        if args.consume:
            if not re.fullmatch(r"[0-9a-f]{64}", args.consume):
                raise ValueError("invalid advisory worker child identity")
            _consume(worker, scope, state, state / args.consume, args.authority_sha256)
        else:
            raw = sys.stdin.buffer.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("advisory packet exceeds its local bound")
            receipt = _submit(worker, scope, state, json.loads(raw), approval, args.authority_sha256, query=args.query_only)
            print(worker.canonical(receipt))
    except (AttributeError, ImportError, KeyError, OSError, RuntimeError, SyntaxError, TypeError, ValueError):
        parser.exit(1, "C4 advisory worker could not verify the original authorized request\n")


if __name__ == "__main__":
    main()
