"""Read the Ubuntu Gateway's stock restart obligations under witnessed service identity."""

from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


_SCOPE = {
    "launch_home", "served_profiles", "cron_homes", "delivery_ledger_enabled", "delivery_targets",
    "home_restart_notice_targets", "unreviewed_startup_hooks", "kanban_boards", "auto_resume_homes",
    "resume_freshness_seconds", "horizon_seconds", "source_identity_sha256",
}
_IDENTITY = {"pid", "invocation_sha256", "process_start_sha256"}
_WITNESS = _IDENTITY | {"active", "active_work", "cgroup_empty", "retired_process_gone", "scope_sha256"}
_LIFECYCLE = (
    ".restart_notify.json", ".restart_pending.json", ".update_pending.json", ".update_pending.claimed.json",
)
_RESUME_REASONS = {"restart_timeout", "shutdown_timeout", "restart_interrupted"}
_ACTIONABLE = (
    "live_work", "home_restart_notice_targets", "unreviewed_startup_hooks", "lifecycle_markers",
    "delivery_replays", "legacy_resumes", "crash_turn_candidates", "queued_session_admissions",
    "delegation_completions", "delegation_recovery", "delegation_resume", "bot_delivery_candidates",
    "background_process_candidates", "scheduled_heartbeats", "scheduled_loops", "pending_handoffs",
    "hosted_room_candidates", "cron_due", "cron_pending_delivery", "cron_executions", "kanban_ready",
)
_PRESERVED = (
    "delivery_held_or_expired", "started_session_admissions", "unknown_session_admissions",
    "paused_queued_session_admissions", "pending_transcript_files", "manual_transcript_files",
    "cron_delivery_unknown_on_owner_exit", "drain_marker_present",
)


def _pin(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) and value != "0" * 64


def _nonnegative(value):
    return type(value) is int and value >= 0


def _name(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", value)


def _absolute(value):
    return isinstance(value, str) and Path(value).is_absolute() and str(Path(value)) == value and ".." not in Path(value).parts


def _path_list(values):
    return (isinstance(values, list) and all(_absolute(value) for value in values)
            and len(values) == len(set(values)))


def stock_scope_sha256(scope):
    """Pin inputs that the host adapter derives from observed source and effective configuration."""
    if (not isinstance(scope, dict) or scope.keys() - {"launch_sessions_dir"} != _SCOPE
            or not _absolute(scope["launch_home"])
            or "launch_sessions_dir" in scope and not _absolute(scope["launch_sessions_dir"])
            or not isinstance(scope["served_profiles"], dict)
            or not all(_name(name) and _absolute(home) for name, home in scope["served_profiles"].items())
            or not _path_list(list(scope["served_profiles"].values()))
            or scope["launch_home"] not in scope["served_profiles"].values()
            or not all(_path_list(scope[key]) for key in ("cron_homes", "auto_resume_homes", "kanban_boards"))
            or not set(scope["auto_resume_homes"]) <= set(scope["served_profiles"].values())
            or type(scope["delivery_ledger_enabled"]) is not bool or not _pin(scope["source_identity_sha256"])):
        raise ValueError("unverified stock Gateway scope")
    targets = scope["delivery_targets"]
    if (not isinstance(targets, list)
            or not all(isinstance(target, list) and len(target) == 2 and _name(target[0])
                       and (target[1] == "default" or target[1] in scope["served_profiles"] if isinstance(target[1], str)
                            else target[1] is None and len(scope["served_profiles"]) == 1)
                       for target in targets)
            or len({tuple(target) for target in targets}) != len(targets)
            or not all(_nonnegative(scope[key]) for key in ("home_restart_notice_targets", "unreviewed_startup_hooks",
                                                            "horizon_seconds"))
            or type(scope["resume_freshness_seconds"]) is not int):
        raise ValueError("unverified stock Gateway selector scope")
    raw = json.dumps(scope, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _service(read, retiring, scope_pin, phase):
    wire = read()
    if not isinstance(wire, dict) or wire.keys() != _WITNESS or wire["scope_sha256"] != scope_pin:
        raise ValueError("unbound stock Gateway service witness")
    if phase == "running":
        valid = (wire["active"] is True and wire["cgroup_empty"] is False
                 and wire["retired_process_gone"] is False and _nonnegative(wire["active_work"])
                 and all(wire[key] == retiring[key] for key in _IDENTITY))
    else:
        valid = (wire["active"] is False and _nonnegative(wire["pid"]) and wire["pid"] == 0
                 and wire["cgroup_empty"] is True and wire["retired_process_gone"] is True
                 and wire["invocation_sha256"] in (None, retiring["invocation_sha256"])
                 and wire["process_start_sha256"] is None and wire["active_work"] is None)
    if not valid:
        raise ValueError("stock Gateway service does not match the requested phase")
    return dict(wire)


def _file_identity(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    regular = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not regular or path.resolve() != path or info.st_uid != os.getuid():
        raise ValueError("untrusted stock Gateway inventory path")
    identity = (info.st_dev, info.st_ino, info.st_mode)
    return identity if directory else (*identity, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class _Files:
    """Remember exact file generations across the service observations."""

    def __init__(self):
        self.seen = {}
        self.json_inventories = {}

    def identity(self, path, *, directory=False):
        value = _file_identity(path, directory=directory)
        if self.seen.setdefault((path, directory), value) != value:
            raise ValueError("stock Gateway inventory changed during readback")
        return value

    def verify(self):
        for path, directory in self.seen:
            self.identity(path, directory=directory)
        for directory in self.json_inventories:
            self.json_files(directory)

    def _raw(self, path, *, limit=-1):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if self.identity(path)[:2] != (info.st_dev, info.st_ino):
                raise ValueError("stock Gateway file was replaced")
            raw = file.read(limit)
        return raw

    def json(self, path, default):
        return json.loads(self._raw(path).decode("utf-8-sig")) if self.identity(path) else default

    def json_files(self, directory):
        paths = tuple(sorted(path for path in directory.iterdir() if path.name.endswith(".json"))) \
            if self.identity(directory, directory=True) else ()
        if self.json_inventories.setdefault(directory, paths) != paths:
            raise ValueError("stock Gateway spool inventory changed during readback")
        return paths

    @contextmanager
    def db(self, path, *, optional=False):
        present = self.identity(path)
        wal, shm, journal = (self.identity(path.with_name(path.name + suffix))
                             for suffix in ("-wal", "-shm", "-journal"))
        if not present:
            if not optional or any((wal, shm, journal)):
                raise ValueError("stock Gateway database is missing")
            yield None
            return
        header = self._raw(path, limit=20)
        if header[:16] != b"SQLite format 3\0" or header[18:20] not in (b"\1\1", b"\2\2"):
            raise ValueError("unknown stock Gateway SQLite header")
        if header[18:20] == b"\2\2" and not (wal and shm):
            if wal or shm or journal:
                raise ValueError("incomplete stock Gateway WAL readback")
            # Without sidecars SQLite's ordinary reader could create shared memory.
            # The snapshot is usable only while the recorded sidecar absence stays true.
            mode = "?mode=ro&immutable=1"
        else:
            mode = "?mode=ro"
        with closing(sqlite3.connect(path.as_uri() + mode, uri=True, timeout=3)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db


def _count(db, query, args=()):
    return db.execute(query, args).fetchone()[0]


def _has_table(db, table):
    return bool(_count(db, "SELECT count(*) FROM sqlite_schema WHERE type='table' AND name=?", (table,)))


def _timestamp(value):
    if not isinstance(value, str) or not value:
        raise ValueError("unknown stock Gateway schedule time")
    return datetime.fromisoformat(value).timestamp()


def _delivery_replays(db, scope, retiring, epoch, owner_start, actionable, preserved):
    if not scope["delivery_ledger_enabled"] or not _has_table(db, "delivery_obligations"):
        return
    targets = {tuple(row) for row in scope["delivery_targets"]}
    rows = db.execute("""SELECT attempts,created_at,platform,adapter_profile,owner_pid,owner_started_at
                         FROM delivery_obligations WHERE state IN ('pending','attempting','failed')""")
    for attempts, created, platform, profile, pid, started in rows:
        if attempts >= 3 or epoch - created > 86400 or (platform, profile) not in targets:
            preserved["delivery_held_or_expired"] += 1
        elif pid and pid != retiring:
            live = owner_start(pid)
            if live is not None and (started is None or started == live):
                preserved["delivery_held_or_expired"] += 1
            else:
                actionable["delivery_replays"] += 1
        else:
            actionable["delivery_replays"] += 1


def _default_owner_start(pid):
    try:
        fields = (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return None
    return int(fields[19])


def _routing(files, db, session_dir, epoch, freshness, clean_exit, actionable):
    files.identity(session_dir, directory=True)
    routes = {key: json.loads(raw) for key, raw in db.execute(
        "SELECT session_key,entry_json FROM gateway_routing WHERE scope=?", (str(session_dir),)
    )}
    mirror = files.json(session_dir / "sessions.json", {})
    for key, entry in mirror.items():
        if not key.startswith("_"):
            routes.setdefault(key, entry)
    for entry in routes.values():
        if not isinstance(entry, dict):
            raise ValueError("unknown stock Gateway routing entry")
        if entry.get("suspended"):
            continue
        if entry.get("resume_pending") and entry.get("resume_reason") in _RESUME_REASONS:
            marked = _timestamp(entry.get("last_resume_marked_at") or entry.get("updated_at"))
            actionable["legacy_resumes"] += freshness <= 0 or epoch - marked <= freshness
        if not clean_exit and entry.get("active_turn_token") and entry.get("active_turn_started_at"):
            actionable["crash_turn_candidates"] += 1


def _session_state(db, home, scope, epoch, deadline, actionable, preserved):
    # An unknown admission is a fence over the lane; it can neither run itself nor release its queue.
    queued = _count(db, "SELECT count(*) FROM session_admissions WHERE status='queued'")
    runnable = _count(db, """SELECT count(*) FROM session_admissions a WHERE a.status='queued'
        AND NOT EXISTS (SELECT 1 FROM session_admissions u WHERE u.target_session_id=a.target_session_id
                        AND u.status='unknown')""")
    actionable["queued_session_admissions"] += runnable
    preserved["paused_queued_session_admissions"] += queued - runnable
    for column, status in (("started_session_admissions", "started"), ("unknown_session_admissions", "unknown")):
        preserved[column] += _count(db, "SELECT count(*) FROM session_admissions WHERE status=?", (status,))
    actionable["pending_handoffs"] += _count(db, "SELECT count(*) FROM sessions WHERE handoff_state='pending'")
    actionable["delegation_recovery"] += _count(db, "SELECT count(*) FROM async_delegations WHERE state IN ('running','finalizing')")
    actionable["delegation_completions"] += _count(db, """SELECT count(*) FROM async_delegations
        WHERE state!='running' AND delivery_state='pending' AND event_json IS NOT NULL
          AND coalesce(nullif(completed_at,0),nullif(dispatched_at,0),?)>=?""", (epoch, epoch - 48 * 3600))
    if _has_table(db, "resumable_subagents"):
        actionable["delegation_resume"] += _count(db, """SELECT count(*) FROM resumable_subagents
            WHERE state IN ('resumable','expired') AND json_extract(record_json,'$.resume_mode') IN ('AUTO_AT','AUTO_ON_BOOT')
              AND (json_extract(record_json,'$.auto_promised') AND json_extract(record_json,'$.auto_gave_up') IS NULL
                   OR (? AND state='resumable' AND NOT coalesce(json_extract(record_json,'$.auto_off'),0)
                       AND (expires_at IS NULL OR expires_at>?)
                       AND (json_extract(record_json,'$.resume_mode')='AUTO_ON_BOOT'
                            OR json_extract(record_json,'$.next_attempt_at')<=?)))""",
            (str(home) in scope["auto_resume_homes"], epoch, deadline))
    elif str(home) in scope["auto_resume_homes"]:
        raise ValueError("enabled stock delegation table is missing")


def _wakes(db, deadline, actionable):
    for key, raw in db.execute("SELECT key,value FROM state_meta WHERE key LIKE 'heartbeat:%' OR key LIKE 'loop:%'"):
        state = json.loads(raw)
        if state.get("status") not in ("active", "paused", "cleared"):
            raise ValueError("unknown stock Gateway wake state")
        if state["status"] != "active":
            continue
        if key.startswith("heartbeat:"):
            interval = int(state.get("interval_seconds") or 0)
            last = float(state.get("last_fired_at") or state.get("created_at") or 0)
            if interval > 0 and state.get("prompt"):
                actionable["scheduled_heartbeats"] += last + interval <= deadline
        else:
            actionable["scheduled_loops"] += float(state["next_due_at"]) <= deadline
    if _has_table(db, "hosted_room_driver_tasks"):
        actionable["hosted_room_candidates"] += _count(db, """SELECT count(*) FROM hosted_room_driver_tasks
            WHERE status IN ('queued','running','stopping','indeterminate')
              AND EXISTS (SELECT 1 FROM state_meta WHERE key='gateway.hosted.owner.v1:' || room_id)""")


def _profile_files(files, db, home, actionable, preserved):
    processes = files.json(home / "processes.json", [])
    if not isinstance(processes, list) or any(not isinstance(item, dict) for item in processes):
        raise ValueError("unknown stock process checkpoint")
    actionable["background_process_candidates"] += sum(
        bool(item.get("pid")) and item.get("pid_scope", "host") == "host"
        and bool(item.get("systemd_unit") or item.get("notify_on_complete") or item.get("watcher_interval"))
        for item in processes
    )
    for path in files.json_files(home / "pending_messages"):
        payload = files.json(path, None)
        key = ("manual_transcript_files" if payload.get("reason") == "shutdown-with-unpersisted-agent-history"
               else "pending_transcript_files")
        preserved[key] += 1
    for path in files.json_files(home / "runtime" / "bot_live_delivery"):
        if not re.fullmatch(r"[0-9a-f]{32,64}", path.stem):
            continue
        row = files.json(path, None)
        if row.get("profile_home") != str(home):
            raise ValueError("unknown stock Bot Chat receipt scope")
        if row.get("retry_admission_id") or (row.get("retry") or {}).get("refused"):
            continue
        admission = row.get("admission_id")
        if admission:
            actionable["bot_delivery_candidates"] += _count(db, """SELECT count(*) FROM session_admissions
                WHERE admission_id=? AND status='terminal' AND outcome='failed'""", (admission,))
        elif row.get("status") in ("queued", "claimed"):
            actionable["bot_delivery_candidates"] += 1


def _cron(files, home, deadline, actionable, preserved):
    folder = home / "cron"
    jobs = files.json(folder / "jobs.json", {"jobs": []})["jobs"]
    if not isinstance(jobs, list):
        raise ValueError("unknown stock cron job list")
    for job in jobs:
        if not job.get("enabled", True) or job.get("state") in ("paused", "completed") or job.get("paused_at"):
            continue
        dates = [value for value in (job.get("next_run_at"), (job.get("pending_slot") or {}).get("scheduled_at")) if value]
        if not dates:
            raise ValueError("enabled stock cron job needs a scheduling readback")
        actionable["cron_due"] += any(_timestamp(date) <= deadline for date in dates)
    with files.db(folder / "executions.db", optional=True) as db:
        if db is not None:
            actionable["cron_executions"] += _count(db, "SELECT count(*) FROM executions WHERE status IN ('claimed','running')")
    with files.db(folder / "deliveries.db", optional=True) as db:
        if db is not None:
            actionable["cron_pending_delivery"] += _count(db, "SELECT count(*) FROM deliveries WHERE status='pending'")
            preserved["cron_delivery_unknown_on_owner_exit"] += _count(db, "SELECT count(*) FROM deliveries WHERE status='delivering'")


def snapshot_stock_obligations(scope, *, retiring, read_service, phase, now=None, read_owner_start=None):
    """Return counters only; the caller independently authenticates unit, source and effective scope.

    The running witness must be from the exact service and live work query.
    The stopped witness must identify the inactive unit, empty cgroup and
    retired old incarnation. Positive candidate counts are for operator
    review. Unknown schemas and changing observations fail the snapshot.
    """
    scope_pin = stock_scope_sha256(scope)
    if (phase not in ("running", "stopped") or not isinstance(retiring, dict) or retiring.keys() != _IDENTITY
            or not _nonnegative(retiring["pid"]) or retiring["pid"] <= 1
            or not all(_pin(retiring[key]) for key in _IDENTITY - {"pid"}) or not callable(read_service)):
        raise ValueError("unverified stock Gateway service identity")
    before = _service(read_service, retiring, scope_pin, phase)
    observed = now if now is not None else datetime.now(UTC)
    if not isinstance(observed, datetime) or observed.utcoffset() != UTC.utcoffset(None):
        raise ValueError("stock Gateway snapshot requires UTC time")
    epoch = observed.timestamp()
    deadline = epoch + scope["horizon_seconds"]
    actionable = dict.fromkeys(_ACTIONABLE, 0)
    preserved = dict.fromkeys(_PRESERVED, 0)
    actionable.update(live_work=before["active_work"] or 0,
                      home_restart_notice_targets=scope["home_restart_notice_targets"],
                      unreviewed_startup_hooks=scope["unreviewed_startup_hooks"])
    files = _Files()
    launch = Path(scope["launch_home"])
    try:
        for home in set(scope["served_profiles"].values()) | set(scope["cron_homes"]):
            if not files.identity(Path(home), directory=True):
                raise ValueError("stock Gateway profile disappeared")
        actionable["lifecycle_markers"] = sum(files.identity(launch / leaf) is not None for leaf in _LIFECYCLE)
        preserved["drain_marker_present"] = int(files.identity(launch / ".drain_request.json") is not None)
        clean_exit = files.identity(launch / ".clean_shutdown") is not None
        for home in map(Path, scope["served_profiles"].values()):
            with files.db(home / "state.db") as db:
                if home == launch:
                    session_dir = Path(scope.get("launch_sessions_dir", launch / "sessions"))
                    _routing(files, db, session_dir, epoch, scope["resume_freshness_seconds"], clean_exit, actionable)
                    _delivery_replays(db, scope, retiring["pid"], epoch, read_owner_start or _default_owner_start,
                                      actionable, preserved)
                _session_state(db, home, scope, epoch, deadline, actionable, preserved)
                _wakes(db, deadline, actionable)
                _profile_files(files, db, home, actionable, preserved)
        for home in map(Path, scope["cron_homes"]):
            _cron(files, home, deadline, actionable, preserved)
        for path in map(Path, scope["kanban_boards"]):
            if path.name != "kanban.db":
                raise ValueError("unverified stock Kanban board path")
            with files.db(path) as db:
                actionable["kanban_ready"] += _count(db, "SELECT count(*) FROM tasks WHERE status='ready'")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
        raise ValueError("stock Gateway inventory could not be verified") from error
    if _service(read_service, retiring, scope_pin, phase) != before:
        raise ValueError("stock Gateway service changed during readback")
    files.verify()
    return {"schema": "hermes-e3-stock-obligations-v1", "phase": phase, "scope_sha256": scope_pin,
            "retiring": dict(retiring), "checked_at_utc": observed.isoformat(),
            "actionable": actionable, "preserved": preserved, "zero_actionable": not any(actionable.values())}
