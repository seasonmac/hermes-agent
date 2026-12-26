"""Bind one admitted original Feishu projection to the existing Ubuntu peer."""

import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from uuid import NAMESPACE_URL, uuid5

from field_admission import _canonical, _require, _sha, load_prepared
from field_native_start import _activation_inputs, _private_config, _sender_inputs
from field_score import _pinned_bytes


_FENCE_HELPER_SOURCE = r'''
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import sys
from types import ModuleType


def private_path(path, *, directory=False):
    path = Path(path)
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not path.is_absolute() or path.resolve(strict=True) != path or not kind(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("sender requires the canonical owner-private route")
    return info.st_dev, info.st_ino


def fence_helpers(spec):
    if not isinstance(spec, dict) or spec.keys() != {
        "scope_path", "scope_sha256", "helper_path", "helper_sha256", "ready_sha256",
    } or not all(isinstance(spec[key], str) and re.fullmatch(r"[0-9a-f]{64}", spec[key])
                 and spec[key] != "0" * 64 for key in ("scope_sha256", "helper_sha256", "ready_sha256")):
        raise ValueError("controlled sender requires its sealed fence and readiness")
    scope, helper = Path(spec["scope_path"]), Path(spec["helper_path"])
    if (str(scope) != spec["scope_path"] or not scope.is_absolute() or ".." in scope.parts
            or helper.name != "field_ubuntu_sender_fence.py" or str(helper) != spec["helper_path"]):
        raise ValueError("controlled sender fence paths differ")
    private_path(helper.parent, directory=True)
    expected = private_path(helper)
    with os.fdopen(os.open(helper, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if ((info.st_dev, info.st_ino) != expected or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o400 or info.st_size > 1048576):
            raise ValueError("controlled sender needs an exact private installed fence helper")
        raw = source.read(1048577)
    if len(raw) != info.st_size or sha256(raw).hexdigest() != spec["helper_sha256"]:
        raise ValueError("installed sender fence helper differs from its independent seal")
    # The operator support directory is separately provisioned, not sent by the
    # sender wrapper. Compile the pinned helper bytes without a bytecode lookup.
    module = ModuleType("_e3_sealed_sender_fence")
    module.__file__ = str(helper)
    if module.__name__ in sys.modules:
        raise ValueError("sender fence helper is already in use")
    sys.modules[module.__name__] = module
    sys.path.insert(0, str(helper.parent))
    try:
        exec(compile(raw, str(helper), "exec"), module.__dict__)
    finally:
        sys.path.remove(str(helper.parent))
        sys.modules.pop(module.__name__, None)
    return module, (scope, spec["scope_sha256"])
'''


_CLI = _FENCE_HELPER_SOURCE + r'''
import json


def inherited_sender_lease(directory):
    spec = binding["scope"]
    helper, reference = fence_helpers(spec)
    return helper.hold_inherited_sender_fence(reference, inherited_fd=binding["fd"], journal_directory=directory,
                                            receipt_sha256=spec["ready_sha256"])


plugin = Path(sys.argv[1])
if plugin.resolve(strict=True) != plugin:
    raise ValueError("noncanonical targeted CLI")
raw = plugin.read_bytes()
if sha256(raw).hexdigest() != sys.argv[2]:
    raise ValueError("targeted CLI fingerprint changed")
binding = json.loads(sys.argv[3])
if binding is not None:
    _e3_ubuntu_sender_lease = inherited_sender_lease
__file__ = str(plugin)
sys.argv = [__file__, *sys.argv[4:]]
exec(compile(raw, __file__, "exec"))
'''


# This program runs under the frozen Ubuntu interpreter over the existing SSH route.
PEER = _FENCE_HELPER_SOURCE + f"\nCLI = {_CLI!r}\n" + r'''
from contextlib import closing, nullcontext
import json
import sqlite3
import subprocess


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def writer_witness(selector, profile, run, status, prior_alive):
    expected = selector["active_process"]
    unit = run(
        ["/usr/bin/systemctl", "--user", "show", "--no-pager",
         "--property=ActiveState,SubState,MainPID,InvocationID", selector["service"]],
        capture_output=True, timeout=5, check=True,
    )
    facts = dict(line.split("=", 1) for line in unit.stdout.decode().splitlines() if line)
    invocation = facts["InvocationID"]
    runtime = status.read_runtime_status(profile / "gateway_state.json")
    feishu = runtime["platforms"]["feishu"]
    if (facts["ActiveState"] != "active" or facts["SubState"] != "running"
            or facts["MainPID"] != str(expected["pid"]) or not re.fullmatch("[0-9a-f]{32}", invocation)
            or sha256(invocation.encode()).hexdigest() != expected["invocation_sha256"]
            or status.runtime_status_is_stale(runtime)
            or status.get_runtime_status_running_pid(runtime, expected_home=profile) != expected["pid"]
            or feishu["state"] != "connected" or feishu["writer_pid"] != expected["pid"]
            or feishu["writer_start_time"] != runtime["start_time"]
            or prior_alive(selector["previous_process"]["pid"])):
        raise ValueError("bound Ubuntu writer is absent or changed")


def read_outbox(database, projection_id):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(
            "SELECT projection,native_message,recorded FROM outbox WHERE id=?", (projection_id,),
        ).fetchone()


def invoke(request, *, run=subprocess.run, status=None, prior_alive=process_alive, credentials=None):
    selector, projection = request["selector"], request["projection"]
    mode = request.get("mode")
    if (mode not in (None, "read-original-ack", "send-with-fence")
            or ("sender_fence" in request) != (mode == "send-with-fence")):
        raise ValueError("unknown sender operation")
    cli = selector["cli"]
    journal = Path(cli["journal_directory"])
    plugin = Path(cli["plugin_path"])
    profile = journal.parent.parent
    database = journal / "gateway.sqlite"
    if (selector["node"] != "ubuntu" or selector["service"] != "hermes-gateway.service"
            or plugin != journal / "__init__.py" or journal != profile / "plugins" / "mission-feishu-gateway"):
        raise ValueError("sender selector differs from the bound Ubuntu CLI")

    def route_identity():
        files = tuple(private_path(path, directory=path == journal)
                      for path in (journal, plugin, database))
        if sha256(plugin.read_bytes()).hexdigest() != cli["plugin_sha256"]:
            raise ValueError("targeted CLI fingerprint changed")
        return files

    original_route = route_identity()
    config, env_file = journal / "gateway.json", profile / ".env"
    private_path(config)
    settings_raw = config.read_bytes()
    settings = json.loads(settings_raw)
    projection_id = projection["projection_id"]
    if (projection["uuid"] != projection_id or projection["chat_id"] != settings["chat_id"]
            or projection["mention_id"] != settings["peer_open_id"]
            or not projection["text"].startswith(f"[MissionBridge {projection_id}]\n【测试】")):
        raise ValueError("sender projection differs from the original")
    if status is None:
        sys.path.insert(0, request["repo"])
        from gateway import status
    if mode == "read-original-ack":
        if settings["app_id"] != request["receiving_app_id"]:
            raise ValueError("sender app differs from the authorized route")
        writer_witness(selector, profile, run, status, prior_alive)
        row = read_outbox(database, projection_id)
        writer_witness(selector, profile, run, status, prior_alive)
        if route_identity() != original_route:
            raise ValueError("targeted CLI or private journal changed")
        if (row is None or json.loads(row[0]) != projection or not isinstance(row[1], str)
                or not re.fullmatch(r"om_[a-zA-Z0-9]+", row[1]) or row[2] != 1
                or read_outbox(database, projection_id) != row):
            raise ValueError("original recorded sender ACK is unavailable")
        return {"projection_id": projection_id, "native_message": row[1], "recorded": 1}
    guard = nullcontext()
    if mode == "send-with-fence":
        spec = request["sender_fence"]
        helper, reference = fence_helpers(spec)
        bound = helper.read_sender_fence(reference)
        if (bound["scope_sha256"] != spec["scope_sha256"] or bound["uid"] != os.geteuid()
                or bound["profile"] != str(profile) or bound["journal_path"] != str(database)
                or bound["journal_identity"] != list(original_route[-1])
                or bound["config_sha256"] != sha256(settings_raw).hexdigest()
                or settings["app_id"] != request["receiving_app_id"]
                or bound["app_sha256"] != sha256(settings["app_id"].encode()).hexdigest()):
            raise ValueError("sender fence differs from the sealed projection writer or journal")
        guard = helper.hold_sender_fence(reference, mode="sender")
    with guard as lease:
        options = {}
        binding = None
        if lease is not None:
            lease.require_sender_ready(spec["ready_sha256"])
            options["pass_fds"] = (lease.fd,)
            binding = {"fd": lease.fd, "scope": spec}
        if read_outbox(database, projection_id) is not None:
            raise ValueError("sender projection differs from the unattempted original")
        private_path(env_file)
        if credentials is None:
            from dotenv import dotenv_values
            credentials = lambda path: dotenv_values(path, interpolate=False)
        creds = credentials(env_file)
        if creds.get("FEISHU_APP_ID") != settings["app_id"] or not (creds.get("FEISHU_APP_SECRET") or "").strip():
            raise ValueError("sender credentials do not match the configured app")
        env = {**os.environ, **{key: creds[key] for key in ("FEISHU_APP_ID", "FEISHU_APP_SECRET")}}
        writer_witness(selector, profile, run, status, prior_alive)
        if route_identity() != original_route:
            raise ValueError("targeted CLI or private journal changed")
        if lease is not None:
            lease.require_current()
        body = json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        command = [sys.executable, "-I", "-B", "-c", CLI, str(plugin), cli["plugin_sha256"],
                   json.dumps(binding, separators=(",", ":")), "project-prepared", "/dev/stdin"]
        try:
            result = run(command, input=body, env=env, capture_output=True, timeout=45, check=True, **options)
        finally:
            writer_witness(selector, profile, run, status, prior_alive)
            if route_identity() != original_route:
                raise ValueError("targeted CLI or private journal changed")
            if lease is not None:
                lease.require_current()
        ack = json.loads(result.stdout)
        row = read_outbox(database, projection_id)
        native = ack.get("native_message") if isinstance(ack, dict) else None
        if (row is None or not isinstance(native, str) or not re.fullmatch(r"om_[a-zA-Z0-9]+", native)
                or ack.get("projection_id") != projection_id or type(ack.get("recorded")) is not int
                or ack["recorded"] != 1 or ack.keys() != {"projection_id", "native_message", "recorded"}
                or json.loads(row[0]) != projection or row[1:] != (native, 1)):
            raise ValueError("targeted ACK differs from the original private outbox row")
        return ack


if __name__ == "__main__":
    try:
        reply = invoke(json.load(sys.stdin))
    except Exception:
        raise SystemExit(1) from None
    print(json.dumps(reply, separators=(",", ":")), flush=True)
'''


class SenderAmbiguity(RuntimeError):
    """The one native attempt must be reconciled against the original Feishu receipt."""


def _checked_ack(raw, projection_id):
    ack = json.loads(raw)
    _require(isinstance(ack, dict) and ack.keys() == {"projection_id", "native_message", "recorded"}
             and ack["projection_id"] == projection_id and isinstance(ack["native_message"], str)
             and re.fullmatch(r"om_[a-zA-Z0-9]+", ack["native_message"]) is not None
             and type(ack["recorded"]) is int and ack["recorded"] == 1,
             "Ubuntu original sender returned no exact ACK")
    return ack


def _remote_absolute_path(value):
    if not isinstance(value, str):
        return False
    path = PurePosixPath(value)
    return path.anchor == "/" and str(path) == value and ".." not in path.parts


def _deployed_sender_fence(deployment, *, required):
    if not ({"sender_fence", "sender_fence_sha256"} & deployment.keys()) and not required:
        return None
    fence = deployment.get("sender_fence")
    _require(isinstance(fence, dict) and fence.keys() == {
        "scope_path", "scope_sha256", "helper_path", "helper_sha256", "ready_sha256",
    } and all(isinstance(fence[key], str) and re.fullmatch(r"[0-9a-f]{64}", fence[key])
              and fence[key] != "0" * 64 for key in ("scope_sha256", "helper_sha256", "ready_sha256"))
             and all(_remote_absolute_path(fence[key]) for key in ("scope_path", "helper_path"))
             and PurePosixPath(fence["helper_path"]).name == "field_ubuntu_sender_fence.py",
             "controlled Ubuntu sender needs a complete sealed sender fence and readiness")
    _require(fence["scope_sha256"] == deployment.get("sender_fence_sha256"),
             "controlled Ubuntu sender fence differs from the sealed maintenance receipt")
    return fence


def bind_sender(scratch, plan_sha256, label, *, activation_plan, sender_deployment, run=subprocess.run,
                read_only=False, require_sender_fence=False):
    """Provide start_original_window's one-use project_prepared callback.

    The independently retained deployment record attests which source the
    authorized replacement loaded at startup. This operation checks that
    process identity, live Feishu state and present CLI bytes on both sides of
    the command. A current file checksum alone cannot attest a running daemon.
    The recorded action and the same private journal must be in place before
    invoking the peer. Any uncertain outcome retains the original gate's
    attempt marker for reconciliation.

    A controlled deployment includes the maintenance receipt's scope digest,
    exact installed helper and settlement readiness digest. Historical
    deployments keep their original replay path.
    """
    scratch = Path(scratch)
    plan, protocol = load_prepared(scratch, plan_sha256)
    _require(label in ("A", "B"), "unknown original field window")
    window, = (row for row in plan["windows"] if row["id"] == label)
    paths = _activation_inputs(plan, activation_plan)
    selector = _sender_inputs(sender_deployment, plan_sha256, activation_plan[1])
    fence = _deployed_sender_fence(_private_config(*sender_deployment), required=require_sender_fence)
    folder = scratch / label
    template = json.loads(_pinned_bytes(folder / "template.json", window["template_sha256"]))
    route = template["nodes"]["ubuntu"]
    _require(re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+", route["ssh"]) is not None
             and not route["ssh"].startswith("-")
             and all(PurePosixPath(route[key]).anchor == "/" and ".." not in PurePosixPath(route[key]).parts
                     for key in ("python", "repo")),
             "invalid frozen Ubuntu sender route")
    config = _private_config(*paths["roster"])
    node = config["nodes"]["ubuntu"]
    roster = [config["lead"], {name: {key: value for key, value in role.items() if key != "token"}
                              for name, role in config["nodes"].items()}]
    roster_pin = _sha(_canonical(roster))
    seed = _canonical(["feishu-mission-v1", node["app_id"], window["mission"], "start", None]).decode()
    projection_id = str(uuid5(NAMESPACE_URL, seed))
    original = {"projection_id": projection_id, "uuid": projection_id, "chat_id": node["chat_id"],
                "mention_id": node["peer_mention_id"], "text": f"[MissionBridge {projection_id}]\n{protocol['goal']}"}
    marker_pin = _sha((window["approval_scope_sha256"] + "\n").encode())
    command = shlex.join([route["python"], "-I", "-B", "-c", PEER])
    argv = ["ssh", "-T", "-x", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ControlPath=none",
            "-o", "ConnectTimeout=15", "-o", "ConnectionAttempts=1", route["ssh"], command]
    attempted = False

    def resolve_original_ack(*, projection, native_message, field_plan_sha256, roster_sha256, sender_deployment_sha256):
        from private_field_admission import OriginalSenderAck

        _require(projection == original and field_plan_sha256 == plan_sha256 and roster_sha256 == roster_pin
                 and sender_deployment_sha256 == sender_deployment[1],
                 "Ubuntu original ACK readback differs from the authorized window")
        _pinned_bytes(folder / "launch-started", marker_pin)
        payload = _canonical({"selector": selector, "projection": original, "repo": route["repo"],
                              "mode": "read-original-ack", "receiving_app_id": node["app_id"]})
        try:
            result = run(argv, input=payload, capture_output=True, timeout=30)
            _require(result.returncode == 0, "Ubuntu original ACK readback did not complete")
            ack = _checked_ack(result.stdout, projection_id)
            _require(native_message in (None, ack["native_message"]), "Ubuntu original ACK differs from the controller")
        except (OSError, ValueError, subprocess.SubprocessError):
            raise SenderAmbiguity("Ubuntu original sender requires native reconciliation") from None
        return OriginalSenderAck(projection=original, native_message=ack["native_message"], recorded=1,
                                 field_plan_sha256=plan_sha256, roster_sha256=roster_pin,
                                 sender_deployment_sha256=sender_deployment[1])

    def project_prepared(packet, *, sender):
        nonlocal attempted
        _require(sender == selector, "Ubuntu sender selector differs from the independent deployment")
        _require(packet == original, "Ubuntu sender projection differs from the original field window")
        _pinned_bytes(folder / "launch-started", marker_pin)
        if attempted:
            raise SenderAmbiguity("Ubuntu original sender requires native reconciliation")
        attempted = True
        request = {"selector": selector, "projection": original, "repo": route["repo"]}
        if fence is not None:
            request.update(mode="send-with-fence", sender_fence=fence, receiving_app_id=node["app_id"])
        payload = _canonical(request)
        try:
            result = run(argv, input=payload, capture_output=True, timeout=75)
            _require(result.returncode == 0, "Ubuntu original sender did not complete")
            return _checked_ack(result.stdout, projection_id)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise SenderAmbiguity("Ubuntu original sender requires native reconciliation") from None

    return resolve_original_ack if read_only else project_prepared
