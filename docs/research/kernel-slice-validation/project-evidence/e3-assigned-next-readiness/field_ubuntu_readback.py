"""Read the frozen Ubuntu peer over its existing authenticated SSH route."""

import ast
from datetime import UTC, datetime
import json
from pathlib import PurePosixPath
import re
import shlex
import subprocess

from field_admission import _canonical
from field_native_start import _require_current_sender
from field_sender_operator import PEER


TARGET = "season@100.121.114.19"
JOURNAL_COUNTS = {"accepted_work_pending", "terminal_results_unregistered", "outbox_unrecorded"}


def _peer_witnesses():
    names = ("private_path", "process_alive", "writer_witness")
    definitions = {item.name: ast.get_source_segment(PEER, item) for item in ast.parse(PEER).body
                   if isinstance(item, ast.FunctionDef) and item.name in names}
    return "\n\n".join(definitions[name] for name in names)


_REMOTE = r'''
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
import stat
import subprocess
import sys
''' + _peer_witnesses() + r'''


def fingerprint(value):
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(body.encode()).hexdigest()


def service():
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "show", "--no-pager",
         "--property=ActiveState,SubState,MainPID,InvocationID", "hermes-gateway.service"],
        capture_output=True, text=True, timeout=5, check=True,
    )
    facts = dict(line.split("=", 1) for line in result.stdout.splitlines() if line)
    if (facts["ActiveState"] != "active" or facts["SubState"] != "running" or int(facts["MainPID"]) < 2
            or not re.fullmatch(r"[0-9a-f]{32}", facts["InvocationID"])):
        raise ValueError("no active scoped systemd gateway")
    return {"pid": int(facts["MainPID"]), "invocation_sha256": sha256(facts["InvocationID"].encode()).hexdigest()}


def worker_pins(expected_files):
    workers = {}
    for role, expected in expected_files.items():
        path = Path(expected["path"])
        try:
            path.lstat()
        except FileNotFoundError:
            if role != "prospective":
                raise
            pin = None
        else:
            private_path(path)
            pin = sha256(path.read_bytes()).hexdigest()
            if pin != expected["sha256"]:
                raise ValueError("Ubuntu worker differs from its frozen version")
        workers[role] = {"path": str(path), "sha256": pin}
    return workers


def observation(expect):
    if platform.node() != expect["hostname"]:
        raise ValueError("frozen host identity differs")
    sys.path.insert(0, expect["repo"])
    import hermes_yaml as yaml
    from gateway import status
    from hermes_constants import get_hermes_home

    profile = get_hermes_home()
    journal = profile / "plugins" / "mission-feishu-gateway"
    settings_path = journal / "gateway.json"
    database = journal / "gateway.sqlite"
    plugin_path = journal / "__init__.py"
    private_path(journal, directory=True)
    for item in (settings_path, database, plugin_path):
        private_path(item)
    settings = json.loads(settings_path.read_bytes())
    if (fingerprint([settings["app_id"], settings["chat_id"], settings["peer_open_id"]]) != expect["roster_sha256"]
            or fingerprint(settings["own_open_id"]) not in expect["allowed_self_open_id_sha256"]):
        raise ValueError("configured Ubuntu bot does not match the private roster")
    proc = service()
    runtime = status.read_runtime_status(profile / "gateway_state.json")
    feishu = runtime["platforms"]["feishu"]
    if (status.runtime_status_is_stale(runtime)
            or status.get_runtime_status_running_pid(runtime, expected_home=profile) != proc["pid"]
            or feishu["state"] != "connected" or feishu["writer_pid"] != proc["pid"]
            or feishu["writer_start_time"] != runtime["start_time"]):
        raise ValueError("Ubuntu gateway heartbeat or Feishu writer differs")

    raw_config = (profile / "config.yaml").read_bytes()
    configured_model = yaml.safe_load(raw_config)["model"]
    workers = worker_pins(expect["worker_files"])
    queries = {
        "accepted_work_pending": "SELECT count(*) FROM accepted_work WHERE state='pending'",
        "terminal_results_unregistered": "SELECT count(*) FROM turns WHERE result IS NOT NULL AND registered=0",
        "outbox_unrecorded": "SELECT count(*) FROM outbox WHERE recorded=0",
    }
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        pending = {name: db.execute(query).fetchone()[0] for name, query in queries.items()}
    plugin_pin = sha256(plugin_path.read_bytes()).hexdigest()
    if service() != proc:
        raise ValueError("Ubuntu writer changed during readback")
    proof = {
        "node": "ubuntu", "hostname": platform.node(), "roster_matches": True,
        "worker_files": workers, "provider": configured_model["provider"], "model": configured_model["default"],
        "feishu": "connected", "journal_pending": pending, "gateway": dict(proc, plugin_sha256=plugin_pin),
    }
    sender = expect.get("sender")
    if sender is not None:
        cli = {"journal_directory": str(journal), "plugin_path": str(plugin_path), "plugin_sha256": plugin_pin}
        if sender["cli"] != cli or sender["active_process"] != proc:
            raise ValueError("installed Ubuntu sender differs from the witnessed rollout")
        writer_witness(sender, profile, subprocess.run, status, process_alive)
        proof["ubuntu_sender"] = {
            "authenticated": True, "node": "ubuntu", "service": sender["service"], "cli": cli,
            "active_writers": [dict(cli, process=proc)], "retired_process": sender["previous_process"],
            "feishu": {"state": "connected", "heartbeat_current": True, "writer_pid": proc["pid"]},
        }
    return proof


if __name__ == "__main__":
    try:
        reply = observation(json.load(sys.stdin))
    except Exception:
        raise SystemExit(1) from None
    print(json.dumps(reply, separators=(",", ":")), flush=True)
'''


def _absolute(value):
    path = PurePosixPath(value)
    return path.anchor == "/" and ".." not in path.parts and str(path) == value


def _pin(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _route(expected):
    if (expected["node"] != "ubuntu" or expected["ssh"] != TARGET
            or not all(_absolute(expected[key]) for key in ("python", "repo"))
            or not _pin(expected["roster_sha256"]) or not _pin(expected["release"])
            or not expected["hostname"] or not expected["allowed_self_open_id_sha256"]
            or not all(map(_pin, expected["allowed_self_open_id_sha256"]))
            or expected["worker_files"].keys() != {"public", "prospective", "closed"}
            or not all(_absolute(item["path"]) and _pin(item["sha256"]) for item in expected["worker_files"].values())):
        raise ValueError("Ubuntu inspector requires the exact frozen route")
    remote = shlex.join([expected["python"], "-I", "-B", "-c", _REMOTE])
    return ["ssh", "-T", "-x", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ControlPath=none",
            "-o", "ConnectTimeout=12", "-o", "ConnectionAttempts=1", TARGET, remote]


def _checked(expected, result):
    if (result["node"] != "ubuntu" or result["hostname"] != expected["hostname"]
            or result["roster_matches"] is not True or result["feishu"] != "connected"
            or ("ubuntu_sender" in result) != (expected.get("sender") is not None)
            or result["worker_files"].keys() != expected["worker_files"].keys()
            or result["journal_pending"].keys() != JOURNAL_COUNTS
            or any(type(count) is not int or count < 0 for count in result["journal_pending"].values())):
        raise ValueError("unbound Ubuntu runtime observation")
    for role, wanted in expected["worker_files"].items():
        got = result["worker_files"][role]
        allowable_absence = (
            expected.get("sender") is None and role == "prospective"
            and got == {"path": wanted["path"], "sha256": None}
        )
        if got != wanted and not allowable_absence:
            raise ValueError("Ubuntu observation names a different worker")
    if expected.get("models") and any(result[key] != value for key, value in expected["models"].items()):
        raise ValueError("Ubuntu observation uses a different configured model")
    for key in ("provider", "model"):
        if not isinstance(result[key], str) or not result[key]:
            raise ValueError("Ubuntu reported no configured model")
    gateway = result["gateway"]
    if type(gateway["pid"]) is not int or gateway["pid"] < 2 or not all(
        _pin(gateway[key]) for key in ("invocation_sha256", "plugin_sha256")
    ):
        raise ValueError("Ubuntu reported no identifiable live gateway")


def read_ubuntu(expected, *, run=subprocess.run):
    """Read physical workers and the current service. Sender evidence needs a prior authorized rollout."""
    try:
        command = _route(expected)
        started = datetime.now(UTC)
        completed = run(command, input=_canonical(expected), capture_output=True, timeout=30, check=False)
        if completed.returncode:
            raise ValueError("Ubuntu scoped readback failed")
        result = json.loads(completed.stdout)
        _checked(expected, result)
        observed = datetime.now(UTC)
        when = observed.isoformat()
        if expected.get("sender") is not None:
            witness = dict(result["ubuntu_sender"], checked_at_utc=when)
            _require_current_sender(witness, expected["sender"], started, observed)
            result["ubuntu_sender"] = witness
        return dict(result, checked_at_utc=when, authenticated=True)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        raise ValueError("Ubuntu scoped readback failed") from None
