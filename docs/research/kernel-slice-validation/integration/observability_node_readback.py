"""Read the two authorized O1 nodes and retain the exact redacted receipt bytes.

The operator supplies the independently recorded plan and route pins. The route
names the exact controller registration and source, local profile and worker
files, and established authenticated Ubuntu transport. Only that transport
executes the Ubuntu probe. Absence or failed authentication returns no receipt.
"""

from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import runpy
import shlex
import sqlite3
import subprocess
from urllib.request import ProxyHandler, Request, build_opener


SCHEMA = "hermes-o1-node-readback-v1"
ROUTE_SCHEMA = "hermes-o1-node-route-v1"
NODES = {"mac", "ubuntu"}
SCOPE_FIELDS = ("scope", "mission", "contract_sha256", "controller_sha256")
MAX_RECEIPT_BYTES = 4096
READ_ERRORS = (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError,
               sqlite3.Error, subprocess.SubprocessError)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _digest(value):
    return sha256(_canonical(value)).hexdigest()


def _utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != UTC.utcoffset(None):
        raise ValueError("O1 node readback requires a UTC timestamp")
    return stamp


def _node_receipt(scope, node, hostname, roster_sha256, runtime, pid, started, observed, *, invocation_sha256=None):
    code = runtime.get("code_sha")
    start_time = runtime.get("start_time")
    heartbeat = _utc(runtime.get("updated_at", ""))
    if (not isinstance(code, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", code)
            or type(start_time) is not int or start_time <= 0 or type(pid) is not int or pid < 2
            or not started <= observed or heartbeat > observed):
        raise ValueError("O1 node readback lacks a live process identity, loaded source or current UTC")
    identity = _digest([node, hostname, roster_sha256])
    return dict(scope, schema=SCHEMA, node=node, authenticated=True, node_identity_sha256=identity,
                node_version=code, observed_at=observed.isoformat(), service_state="healthy",
                witness={"probe_started_at": started.isoformat(), "heartbeat_at": heartbeat.isoformat(),
                         "process_incarnation_sha256": _digest([identity, pid, start_time, invocation_sha256])})


def _validate_wire(wire, scope, node, plan, started, ended):
    try:
        if type(wire) is not bytes or not 0 < len(wire) <= MAX_RECEIPT_BYTES:
            raise ValueError("oversized or empty node response")
        receipt = json.loads(wire)
        expected = dict(scope, schema=SCHEMA, node=node, authenticated=True, service_state="healthy",
                        node_identity_sha256=plan["node_identities"][node], node_version=plan["node_versions"][node])
        witness = receipt["witness"]
        observed = _utc(receipt["observed_at"])
        native_start = _utc(witness["probe_started_at"])
        if (set(receipt) != set(expected) | {"observed_at", "witness"}
                or any(receipt[key] != value for key, value in expected.items()) or receipt["authenticated"] is not True
                or set(witness) != {"probe_started_at", "heartbeat_at", "process_incarnation_sha256"}
                or not re.fullmatch(r"[0-9a-f]{64}", witness["process_incarnation_sha256"])
                or _utc(witness["heartbeat_at"]) > observed or not started <= native_start <= observed <= ended):
            raise ValueError("unbound node receipt")
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("O1 node readback differs from the authorized plan, node or capture time") from None
    return wire


def _gateway_runtime(status, profile):
    runtime = status.read_runtime_status(profile / "gateway_state.json") or {}
    pid = status.get_runtime_status_running_pid(runtime, expected_home=profile)
    feishu = runtime.get("platforms", {}).get("feishu", {})
    if (not pid or status.runtime_status_is_stale(runtime) or feishu.get("state") != "connected"
            or feishu.get("writer_pid") != pid or feishu.get("writer_start_time") != runtime.get("start_time")):
        raise ValueError("O1 node readback has no authenticated current native writer")
    return runtime, pid


def _mac_observation(route, scope, config):
    from field_controller_readback import _private
    from gateway import status
    from prepare_activation import _pinned, _plain

    started = datetime.now(UTC)
    hostname = platform.node()
    if hostname != route["hostname"]:
        raise ValueError("O1 node readback is running on a different Mac host")
    profile = Path(route["profile"])
    _plain(profile, directory=True, private=True)
    gateway = profile / "plugins" / "mission-feishu-gateway" / "gateway.json"
    settings = json.loads(_private(gateway))
    node = config["nodes"]["mac"]
    if (settings["endpoint"].rstrip("/") != f"http://127.0.0.1:{config['port']}"
            or any(settings[key] != node[key] for key in ("app_id", "chat_id", "token"))
            or settings["peer_open_id"] != node["peer_mention_id"] or settings["own_open_id"] not in node["self_ids"]):
        raise ValueError("O1 node readback does not match the authorized Mac roster")
    runtime, pid = _gateway_runtime(status, profile)
    for expected in route["workers"].values():
        _pinned(Path(expected["path"]), expected["sha256"], private=True)
    after, current_pid = _gateway_runtime(status, profile)
    if (pid, runtime.get("start_time"), runtime.get("code_sha")) != (
            current_pid, after.get("start_time"), after.get("code_sha")):
        raise ValueError("O1 node readback changed Mac writer during capture")
    roster_pin = _digest([node["app_id"], node["chat_id"], node["peer_mention_id"]])
    return _canonical(_node_receipt(scope, "mac", hostname, roster_pin, after, pid, started, datetime.now(UTC))) + b"\n"


def _ubuntu_program():
    from field_ubuntu_readback import _REMOTE

    probe, terminator, _ = _REMOTE.rpartition('\nif __name__ == "__main__":\n')
    if not terminator:
        raise ValueError("O1 node readback requires the established Ubuntu probe")
    # Reuse the exact installed-route checks and the common receipt serializer.
    shared = "\n".join(inspect.getsource(fn) for fn in (_canonical, _digest, _utc, _node_receipt, _gateway_runtime))
    return probe + f"\nfrom datetime import UTC, datetime\nSCHEMA = {SCHEMA!r}\n" + shared + r'''
def o1_observation(request):
    started = datetime.now(UTC)
    route = request["route"]
    proof = observation(route)
    from gateway import status
    from hermes_constants import get_hermes_home

    expected_worker = route.get("active_worker_role", "public")
    if proof["worker_files"][expected_worker] != route["worker_files"][expected_worker]:
        raise ValueError("active Ubuntu worker is unavailable")
    runtime, pid = _gateway_runtime(status, get_hermes_home())
    gateway = proof["gateway"]
    if pid != gateway["pid"] or service() != {key: gateway[key] for key in ("pid", "invocation_sha256")}:
        raise ValueError("Ubuntu writer changed during O1 readback")
    return _node_receipt(request["scope"], "ubuntu", proof["hostname"], route["roster_sha256"],
                         runtime, pid, started, datetime.now(UTC), invocation_sha256=gateway["invocation_sha256"])


if __name__ == "__main__":
    try:
        receipt = o1_observation(json.load(sys.stdin))
    except Exception:
        raise SystemExit(1) from None
    sys.stdout.buffer.write(_canonical(receipt) + b"\n")
'''


def _read_ubuntu(expected, scope, probe_sha256, run):
    from field_ubuntu_readback import _route

    command = _route(expected)
    program = _ubuntu_program()
    if sha256(program.encode()).hexdigest() != probe_sha256:
        raise ValueError("O1 node readback Ubuntu probe differs from the authorized source")
    command[-1] = shlex.join([expected["python"], "-I", "-B", "-c", program])
    try:
        completed = run(command, input=_canonical({"route": expected, "scope": scope}), capture_output=True,
                        timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("O1 node readback failed on the authorized Ubuntu route") from None
    if completed.returncode or type(completed.stdout) is not bytes or not completed.stdout:
        raise ValueError("O1 node readback failed on the authorized Ubuntu route")
    return completed.stdout


def _authenticate_controller(config, open_http):
    from field_controller_readback import _database

    roles = {name: {key: value for key, value in account.items() if key != "token"}
             for name, account in config["nodes"].items()}
    with _database(config["database"]) as db:
        expected = _canonical([config["lead"], roles]).decode()
        if db.execute("SELECT scope FROM feishu_binding").fetchall() != [(expected,)]:
            raise ValueError("O1 node readback controller database differs from the authorized roster")
    for account in config["nodes"].values():
        request = Request(f"http://127.0.0.1:{config['port']}/v1/outbox", data=b"{}", headers={
            "Authorization": "Bearer " + account["token"], "Content-Type": "application/json",
        })
        try:
            with open_http(request, timeout=5) as response:
                payload = json.load(response)
                valid = (response.status == 200 and isinstance(payload, dict) and set(payload) == {"projections"}
                         and isinstance(payload["projections"], list) and all(
                             isinstance(row, dict) and row.get("chat_id") == account["chat_id"]
                             and row.get("mention_id") == account["peer_mention_id"] for row in payload["projections"]))
        except (OSError, ValueError):
            valid = False
        if not valid:
            raise ValueError("O1 node readback controller did not authenticate both loopback roles")


def _bound_controller(route, release, query_launchd, open_http):
    from field_controller_readback import _registered_pid
    from prepare_activation import KIT, SERVICE, _pinned, _plain

    loaded = {key: _pinned(Path(route[key]["path"]), route[key]["sha256"], private=True)
              for key in ("plist", "config", "policy")}
    cfg = json.loads(loaded["config"])
    if (set(cfg["nodes"]) != NODES or cfg["lead"] != "mac" or type(cfg["port"]) is not int
            or not 1 <= cfg["port"] <= 65535 or cfg["nodes"]["mac"]["token"] == cfg["nodes"]["ubuntu"]["token"]):
        raise ValueError("O1 node readback requires the authenticated two-role controller")
    tree = Path(route["tree"])
    _plain(tree, directory=True)
    members = {}
    for member in tree.rglob("*"):
        if member.is_symlink() or not (member.is_dir() or member.is_file()):
            raise ValueError("O1 node readback controller contains an unbound member")
        if member.is_file():
            members[member.relative_to(tree).as_posix()] = member.read_bytes()
    tree_digest = runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"]
    if len(members) != route["file_count"] or tree_digest(members) != release:
        raise ValueError("O1 node readback controller differs from its observation plan")

    plist_path = Path(route["plist"]["path"])
    plist = plistlib.loads(loaded["plist"])
    label, args = plist["Label"], plist["ProgramArguments"]
    if (label != plist_path.stem or "Program" in plist or not Path(args[0]).is_absolute()
            or args[1:] != ["-B", str(tree / SERVICE), "--config", route["config"]["path"],
                            "--private-config", route["policy"]["path"], "serve"]
            or plist["EnvironmentVariables"]["PYTHONPATH"] != str(tree)):
        raise ValueError("O1 node readback controller command differs from its registered source")
    service = f"gui/{os.getuid()}/{label}"
    pid = _registered_pid(query_launchd, service, plist_path, args)
    _authenticate_controller(cfg, open_http)
    if _registered_pid(query_launchd, service, plist_path, args) != pid:
        raise ValueError("O1 node readback controller changed during authentication")
    return cfg, pid


def _frozen_scope(plan_path, plan_sha256, gate, routes):
    from prepare_activation import _pinned

    plan = json.loads(_pinned(Path(plan_path), plan_sha256, private=True))
    route = json.loads(_pinned(Path(routes[0]), routes[1], private=True))
    if (plan["schema"] != "hermes-o1-observation-plan-v1" or plan["scope"] != "field"
            or plan["node_readback_receipts"] != SCHEMA or gate not in plan["maximum_gap_seconds"]
            or not all(set(plan[key]) == NODES for key in ("node_versions", "node_identities"))
            or len(set(plan["node_identities"].values())) != len(NODES)
            or route["schema"] != ROUTE_SCHEMA or route["observation_plan_sha256"] != plan_sha256
            or set(route["nodes"]) != NODES):
        raise ValueError("O1 node readback needs the exact frozen plan, gate and route authorization")
    scope = {key: plan[key] for key in SCOPE_FIELDS}
    return plan, route, dict(scope, gate=gate, observation_plan_sha256=plan_sha256)


def _authorized_ubuntu(route, config, scope):
    node = config["nodes"]["ubuntu"]
    return dict(route, node="ubuntu", release=scope["controller_sha256"], sender=None, models=None,
                roster_sha256=_digest([node["app_id"], node["chat_id"], node["peer_mention_id"]]),
                allowed_self_open_id_sha256=[_digest(value) for value in node["self_ids"]])


def bind_node_readback(plan_path, plan_sha256, gate, *, routes, query_launchd=None, open_http=None, run=subprocess.run):
    """Bind a read_node(node) callback to independently authorized local plans.

    `routes` is the owner-private JSON path and its recorded SHA-256. Its
    controller selects the plist, roster, policy, source tree and file count.
    Its two nodes select the frozen host, Mac profile and worker files, and
    Ubuntu Python, repository, worker files and exact enrolled SSH target.
    The route separately pins the generated Ubuntu program SHA-256.
    Call within the collector's own UTC tick boundaries. This adapter emits a
    healthy receipt only when authenticated live evidence is complete. An
    outage raises ValueError and yields no timestamped outage receipt.
    """
    from activate_controller import LaunchdController
    from field_admission_operator import _NoRedirect

    try:
        plan, route, scope = _frozen_scope(plan_path, plan_sha256, gate, routes)
        frozen, expires = (_utc(plan[key]) for key in ("frozen_at", "authorized_until"))
        if frozen >= expires:
            raise ValueError("invalid observation authority interval")
        controller = route["controller"]
        release = scope["controller_sha256"]
    except READ_ERRORS:
        raise ValueError("O1 node readback has invalid frozen plan or route authorization") from None
    query_launchd = query_launchd or partial(LaunchdController._call, "print")
    open_http = open_http or build_opener(ProxyHandler({}), _NoRedirect()).open

    def observe(node):
        if node not in NODES or not frozen <= datetime.now(UTC) < expires:
            raise ValueError("O1 node readback is outside the authorized node or observation time")
        config, pid = _bound_controller(controller, release, query_launchd, open_http)
        selected = route["nodes"][node]
        account = config["nodes"][node]
        roster = _digest([account["app_id"], account["chat_id"], account["peer_mention_id"]])
        if _digest([node, selected["hostname"], roster]) != plan["node_identities"][node]:
            raise ValueError("O1 node readback route is outside the frozen node identity")
        started = datetime.now(UTC)
        if not frozen <= started < expires:
            raise ValueError("O1 node readback is outside the authorized observation time")
        wire = (_mac_observation(selected, scope, config) if node == "mac" else _read_ubuntu(
            _authorized_ubuntu(selected, config, scope), scope, route["ubuntu_probe_sha256"], run,
        ))
        ended = datetime.now(UTC)
        if ended >= expires or _bound_controller(controller, release, query_launchd, open_http) != (config, pid):
            raise ValueError("O1 node readback controller or authorization changed during capture")
        return _validate_wire(wire, scope, node, plan, started, ended)

    def read_node(node):
        try:
            return observe(node)
        except READ_ERRORS:
            raise ValueError("O1 node readback failed its authorized transport or evidence checks") from None

    return read_node
