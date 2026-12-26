"""Read-only Mac controller evidence for the original E3 field operations."""

from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime
from functools import partial
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import runpy
import sqlite3
from urllib.request import ProxyHandler, Request, build_opener

from activate_controller import LaunchdController
from field_admission import _canonical, _require, _sha, load_prepared
from field_admission_operator import _NoRedirect
from field_native_start import _require_current_sender, _sender_inputs
from prepare_activation import BASE, CLOSED, KIT, NEW_PUBLIC, OLD_PUBLIC, RELEASE, SERVICE, _pinned, _plain, _tree


def _private(path):
    path = Path(path)
    _plain(path, private=True)
    return path.read_bytes()


def _database(path):
    path = Path(path)
    _plain(path, private=True)
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3))


def _history_pin(db):
    rows = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        _require(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name), "unexpected controller history table")
        rows[name] = _sha(_canonical(sorted(repr(row) for row in db.execute(f'SELECT * FROM "{name}"'))))
    return _sha(_canonical(rows))


def _job_states(db):
    states = {}
    for mission, attempt, trigger, reply, retry in db.execute(
        "SELECT mission,attempt,trigger,reply_id,retry_at FROM private_group_jobs",
    ):
        replied = bool(reply) and db.execute(
            """SELECT count(*) FROM journal WHERE mission=? AND event='private_group_reply_delivered' AND subject=?
               AND json_extract(details,'$.trigger')=? AND json_extract(details,'$.message_id')=?""",
            (mission, attempt, trigger, reply),
        ).fetchone() == (1,)
        blocked = not reply and retry < 0 and db.execute(
            "SELECT 1 FROM journal WHERE mission=? AND event='private_work_blocked' AND subject=?",
            (mission, mission),
        ).fetchone() is not None
        states[mission] = {"queued": True, "replied": replied, "blocked": blocked}
    return states


def _open_reservations(db, terminal):
    active = {}
    for mission, units in db.execute(
        """SELECT a.mission, CASE WHEN a.coverage_complete THEN 0
                  ELSE max(a.reserve-COALESCE(SUM(u.amount),0),0) END
           FROM attempts a LEFT JOIN usage u ON u.attempt=a.id
           WHERE a.disposed=0 AND a.state IN ('pending','claimed','running','unknown') GROUP BY a.id""",
    ):
        if mission not in terminal:
            active[mission] = active.get(mission, 0) + units
    return active


def _ledger(config, policy, windows):
    with _database(config["database"]) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        scope = [config["lead"], {name: {k: v for k, v in node.items() if k != "token"}
                                  for name, node in config["nodes"].items()}]
        _require(db.execute("SELECT scope FROM feishu_binding").fetchall() == [(_canonical(scope).decode(),)],
                 "controller database belongs to a different private route")
        states = _job_states(db)
        terminal = {mid for mid, fact in states.items() if fact["replied"] or fact["blocked"]}
        reserved = _open_reservations(db, terminal)
        grants = db.execute(
            "SELECT count(*) FROM private_human_grants WHERE consumed_at IS NULL AND expires_at>unixepoch()",
        ).fetchone()[0]
        prefix = policy["mission_prefix"]
        pending = db.execute(
            """SELECT count(*) FROM feishu_projections WHERE platform_message IS NULL
               OR (received IS NULL AND substr(mission,1,length(?))=?)""", (prefix, prefix),
        ).fetchone()[0]
        original = _windows(db, windows, states, Path(policy["state_root"]))
        result = {"history_sha256": _history_pin(db), "unconsumed_current_human_grants": grants,
                  "inflight_controller_jobs": len((states.keys() - terminal) | reserved.keys()),
                  "active_reservations": sum(reserved.values()), "unacknowledged_projections": pending,
                  "windows": original}
        outbox = {node: [] for node in config["nodes"]}
        for pid, source, body, created in db.execute(
            """SELECT id,source,body,created_at FROM feishu_projections
               WHERE platform_message IS NULL ORDER BY created_at,id""",
        ):
            role = config["nodes"][source]
            outbox[source].append({"projection_id": pid, "uuid": pid, "chat_id": role["chat_id"],
                                   "mention_id": role["peer_mention_id"],
                                   "text": f"[MissionBridge {pid}]\n{body}", "created_at": created})
    return result, outbox


def _windows(db, windows, states, state_root):
    phases = {}
    for window in windows:
        mid = window["mission"]
        if mid in states:
            phases[window["id"]] = states[mid]
            continue
        prior = db.execute(
            """SELECT EXISTS(SELECT 1 FROM feishu_contracts WHERE mission=?)
                   OR EXISTS(SELECT 1 FROM feishu_projections WHERE mission=?)
                   OR EXISTS(SELECT 1 FROM missions WHERE id=?)""", (mid, mid, mid),
        ).fetchone()[0]
        phases[window["id"]] = {"queued": bool(prior) or os.path.lexists(state_root / mid),
                                "replied": False, "blocked": False}
    return phases


def _authenticate(config, outboxes, open_http):
    for node, expected in outboxes.items():
        request = Request(f"http://127.0.0.1:{config['port']}/v1/outbox", data=b"{}", headers={
            "Authorization": "Bearer " + config["nodes"][node]["token"], "Content-Type": "application/json",
        })
        try:
            with open_http(request, timeout=5) as response:
                valid = response.status == 200 and json.load(response) == {"projections": expected}
        except (OSError, ValueError):
            valid = False
        _require(valid, "authenticated controller outbox differs from the original ledger")


def _registered_pid(query_launchd, service, plist, expected):
    output = query_launchd(service)
    reader = LaunchdController(plist.parent, plist)
    reader._call = lambda *_: output
    pid = re.search(r"(?m)^[ \t]*pid = ([1-9][0-9]*)$", output.stdout)
    _require(pid and reader._status(service) == ("running", expected),
             "running controller differs from its sealed launchd registration")
    return int(pid[1])


def _paths(plan, release):
    base, destinations, artifacts = (plan[key] for key in ("baseline", "destinations", "artifacts"))
    if release == BASE:
        return (Path(base["source_controller_dir"]), Path(base["policy_path"]), base["policy_sha256"],
                Path(base["default_template_path"]), base["default_template_sha256"])
    return (Path(destinations["controller"]), Path(destinations["policy"]), artifacts["prospective-policy.json"],
            Path(destinations["template"]), artifacts["prospective-template.json"])


def _running(plan, query_launchd):
    base, artifacts = plan["baseline"], plan["artifacts"]
    plist = Path(base["launch_plist_path"])
    raw = _private(plist)
    release = {_sha256: version for _sha256, version in (
        (base["launch_plist_sha256"], BASE), (artifacts["activation.plist"], RELEASE),
    )}.get(_sha(raw))
    _require(release in (BASE, RELEASE), "running controller plist differs from the sealed switch")
    tree, policy_path, policy_pin, template_path, template_pin = _paths(plan, release)
    launch = plistlib.loads(raw)
    args = launch["ProgramArguments"]
    domain, label = f"gui/{os.getuid()}", plan["label"]
    service = f"{domain}/{label}"
    _require(plan["destinations"]["launch_plist"] == str(plist) and plist.stem == label
             and plan["launchd"]["service"] == service and plan["launchd"]["domain"] == domain
             and launch["Label"] == label and "Program" not in launch and Path(args[0]).is_absolute()
             and args[1:] == ["-B", str(tree / SERVICE), "--config", base["controller_config_path"],
                              "--private-config", str(policy_path), "serve"]
             and launch["EnvironmentVariables"]["PYTHONPATH"] == str(tree),
             "running controller command differs from its sealed paths")
    _tree(tree, release, runpy.run_path(str(KIT / "rebuild.py"))["tree_digest"], role="running")
    policy, template = (json.loads(_pinned(path, pin, private=True)) for path, pin in (
        (policy_path, policy_pin), (template_path, template_pin),
    ))
    _require(policy["template"] == str(template_path), "active policy uses a different default template")
    pid = _registered_pid(query_launchd, service, plist, args)
    return {"release": release, "pid": pid, "policy_path": str(policy_path), "policy_sha256": policy_pin,
            "default_template_sha256": template_pin, "policy": policy, "template": template}


def _mac_gateway(profile, config):
    from gateway.status import get_runtime_status_running_pid, read_runtime_status, runtime_status_is_stale
    from hermes_cli.config import read_user_config_raw

    directory = profile / "plugins" / "mission-feishu-gateway"
    settings = json.loads(_private(directory / "gateway.json"))
    node = config["nodes"]["mac"]
    _require(settings["endpoint"].rstrip("/") == f"http://127.0.0.1:{config['port']}"
             and all(settings[key] == node[key] for key in ("app_id", "chat_id", "token"))
             and settings["peer_open_id"] == node["peer_mention_id"] and settings["own_open_id"] in node["self_ids"],
             "Mac gateway settings differ from the authenticated controller roster")
    raw = read_runtime_status(profile / "gateway_state.json")
    pid = get_runtime_status_running_pid(raw or {}, expected_home=profile)
    feishu = (raw or {}).get("platforms", {}).get("feishu", {})
    _require(pid and not runtime_status_is_stale(raw) and feishu.get("state") == "connected"
             and feishu.get("writer_pid") == pid and feishu.get("writer_start_time") == raw["start_time"],
             "Mac gateway has no current connected native Feishu identity")
    with _database(directory / "gateway.sqlite") as db:
        db.execute("PRAGMA query_only=ON")
        pending = db.execute(
            """SELECT EXISTS(SELECT 1 FROM accepted_work WHERE state='pending')
                   OR EXISTS(SELECT 1 FROM turns WHERE result IS NOT NULL AND registered=0)
                   OR EXISTS(SELECT 1 FROM outbox WHERE recorded=0)""",
        ).fetchone()[0]
    _require(not pending, "Mac gateway has unrecorded native work")
    model = read_user_config_raw(profile / "config.yaml")["model"]
    return {"provider": model["provider"], "model": model["default"], "feishu": "connected"}


def _worker_route(plan, active, node):
    worker = plan["worker_readback"][node]
    template = active["template"]
    selected = template["nodes"][node]
    closed = template["closed_nodes"][node]
    name, pin = ("public", OLD_PUBLIC) if active["release"] == BASE else ("prospective", NEW_PUBLIC)
    _require((selected["worker"], selected["sha256"], closed["worker"], closed["sha256"])
             == (worker[name], pin, worker["closed"], CLOSED),
             "active default template differs from the sealed worker paths")
    return selected


def _ubuntu_expected(plan, active, config, model, sender):
    worker, node = plan["worker_readback"]["ubuntu"], config["nodes"]["ubuntu"]
    route = _worker_route(plan, active, "ubuntu")
    files = {"public": OLD_PUBLIC, "prospective": NEW_PUBLIC, "closed": CLOSED}
    _require(worker["ssh"] == route["ssh"] and worker["hostname"] == route["hostname"]
             and all(PurePosixPath(route[key]).anchor == "/" and ".." not in PurePosixPath(route[key]).parts
                     for key in ("python", "repo")), "Ubuntu interpreter differs from the sealed worker route")
    return {"node": "ubuntu", "release": active["release"], "ssh": route["ssh"], "hostname": route["hostname"],
            "python": route["python"], "repo": route["repo"], "sender": sender, "models": model,
            "roster_sha256": _sha(_canonical([node["app_id"], node["chat_id"], node["peer_mention_id"]])),
            "allowed_self_open_id_sha256": [_sha(_canonical(value)) for value in node["self_ids"]],
            "worker_files": {key: {"path": worker[key], "sha256": pin} for key, pin in files.items()}}


def _ubuntu(read, expected):
    start = datetime.now(UTC)
    reply = read(deepcopy(expected))
    end = datetime.now(UTC)
    try:
        observed = datetime.fromisoformat(reply["checked_at_utc"])
        journal = reply["journal_pending"]
        _require(observed.tzinfo is not None and start <= observed <= end
                 and reply["authenticated"] is True and reply["roster_matches"] is True and reply["node"] == "ubuntu"
                 and reply["hostname"] == expected["hostname"] and reply["worker_files"] == expected["worker_files"]
                 and reply["feishu"] == "connected"
                 and journal.keys() == {"accepted_work_pending", "terminal_results_unregistered", "outbox_unrecorded"}
                 and all(type(count) is int and count == 0 for count in journal.values())
                 and all(isinstance(reply[key], str) and reply[key] for key in ("provider", "model")),
                 "Ubuntu readback differs from the authenticated worker route")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("missing or drifted authenticated Ubuntu readback") from error
    if expected["sender"] is not None:
        _require_current_sender(reply.get("ubuntu_sender"), expected["sender"], start, end)
    return reply


def _local_workers(plan, active):
    _worker_route(plan, active, "mac")
    mac = plan["worker_readback"]["mac"]
    for name, pin in (("public", OLD_PUBLIC), ("closed", CLOSED)):
        _pinned(Path(mac[name]), pin, private=True)
    if active["release"] == RELEASE:
        _pinned(Path(mac["prospective"]), NEW_PUBLIC, private=True)
        return [NEW_PUBLIC, CLOSED]
    return [OLD_PUBLIC, CLOSED]


def bind_controller_readback(activation_plan, *, read_ubuntu, scratch=None, plan_sha256=None, sender_deployment=None,
                             mac_profile=None, query_launchd=None, open_http=None, read_mac_gateway=_mac_gateway):
    """Return zero-argument read_runtime and independent read_history callables.

    Supply the owner-private sealed activation plan as (path, SHA-256).
    Native intake also supplies the unchanged prepared field pair and the
    separately authorized Ubuntu sender deployment. The injected read_ubuntu
    callable authenticates the supplied exact role and reports local capture
    time, physical worker files and native state without dispatching work.
    """
    from types import SimpleNamespace

    from hermes_constants import get_hermes_home

    path, pin = activation_plan
    plan = json.loads(_pinned(Path(path), pin, private=True))
    _require(plan["schema"] == "hermes-e3-4f21-activation-preparation-v1"
             and plan["activation_ready"] is False and plan["candidate_release"] == RELEASE
             and plan["baseline"]["controller_release"] == BASE and plan["controller_files"] == 96
             and plan["worker_sha256"] == NEW_PUBLIC, "wrong sealed controller activation plan")
    base = plan["baseline"]
    windows, models, sender = (), {}, None
    if any(item is not None for item in (scratch, plan_sha256, sender_deployment)):
        field, _ = load_prepared(scratch, plan_sha256)
        _require(field["release"] == RELEASE and field["controller_roster_sha256"] == base["controller_config_sha256"]
                 and field["default_template_sha256"] == plan["artifacts"]["prospective-template.json"],
                 "prepared field route differs from the sealed activation")
        windows, models = field["windows"], field["models"]
        sender = _sender_inputs(sender_deployment, plan_sha256, pin)
    profile = Path(mac_profile) if mac_profile is not None else get_hermes_home()
    query_launchd = query_launchd or partial(LaunchdController._call, "print")
    open_http = open_http or build_opener(ProxyHandler({}), _NoRedirect()).open

    def config():
        roster = json.loads(_pinned(Path(base["controller_config_path"]), base["controller_config_sha256"], private=True))
        _require(roster["lead"] == "mac" and set(roster["nodes"]) == {"mac", "ubuntu"}
                 and roster["nodes"]["mac"]["token"] != roster["nodes"]["ubuntu"]["token"]
                 and type(roster["port"]) is int and 1 <= roster["port"] <= 65535,
                 "sealed controller roster does not identify two loopback roles")
        return roster

    def read_history():
        # The predecessor's sealed scope persists across activation, even while launchd is stopped.
        policy = json.loads(_pinned(Path(base["policy_path"]), base["policy_sha256"], private=True))
        facts, _ = _ledger(config(), policy, windows)
        return dict(facts, checked_at_utc=datetime.now(UTC).isoformat())

    def read_runtime():
        active, roster = _running(plan, query_launchd), config()
        _require(sender is None or active["release"] == RELEASE, "native field admission needs the installed candidate")
        facts, outboxes = _ledger(roster, active["policy"], windows)
        _authenticate(roster, outboxes, open_http)
        local = _local_workers(plan, active)
        mac = read_mac_gateway(profile, roster)
        remote = _ubuntu(read_ubuntu, _ubuntu_expected(plan, active, roster, models.get("ubuntu"), sender))
        _require(_running(plan, query_launchd) == active and config() == roster
                 and _ledger(roster, active["policy"], windows) == (facts, outboxes)
                 and _local_workers(plan, active) == local, "controller route or history changed during readback")
        for node, observed in (("mac", mac), ("ubuntu", remote)):
            _require(observed["feishu"] == "connected" and all(
                observed[key] == value for key, value in models.get(node, {}).items()
            ), "configured Hermes model or Feishu route differs from the original field plan")
        result = dict(facts, checked_at_utc=datetime.now(UTC).isoformat(), controller_authenticated=True,
                      release=active["release"], controller_pid=active["pid"], policy_sha256=active["policy_sha256"],
                      active_policy_path=active["policy_path"], active_policy_sha256=active["policy_sha256"],
                      default_template_sha256=active["default_template_sha256"],
                      controller_roster_sha256=base["controller_config_sha256"],
                      worker_files={"mac": local, "ubuntu": [NEW_PUBLIC, CLOSED]})
        for node, observed, workers in (("mac", mac, local), ("ubuntu", remote, [NEW_PUBLIC, CLOSED])):
            result[node] = {**{key: observed[key] for key in ("provider", "model", "feishu")}, "workers": workers}
        if sender is not None:
            result["ubuntu_sender"] = remote["ubuntu_sender"]
        return result

    return SimpleNamespace(read_runtime=read_runtime, read_history=read_history)
