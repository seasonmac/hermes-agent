"""Archive one O1 checkpoint from two trusted, independently collected node receipts."""

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile

from observability import GATES, _artifact, _observation_plan, _terminal_disposition, _utc, audit, validate_node_readback


READBACK_SCHEMA = "hermes-o1-node-readback-v1"
IDENTITY_FIELDS = ("scope", "mission", "contract_sha256", "controller_sha256", "node_versions")
LOCK = ".o1-capture.lock"


def _private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"expected an owner-private archive path: {path.name}")


@contextmanager
def _archive_lock(directory):
    fd = os.open(directory / LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise ValueError("expected an owner-private observation lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _reference(folder, raw):
    digest = sha256(raw).hexdigest()
    return {"path": f"{folder}/{digest}.json", "sha256": digest}


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, raw, *, sealed):
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(raw)
            temp.flush()
            if sealed:
                os.fchmod(temp.fileno(), 0o400)
            os.fsync(temp.fileno())
            if sealed:
                try:
                    os.link(staged, path)
                except FileExistsError:
                    _private(path, stat.S_ISREG)
                    if stat.S_IMODE(path.lstat().st_mode) != 0o400 or path.read_bytes() != raw:
                        raise ValueError("existing sealed observation artifact differs from its original bytes") from None
            else:
                os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    _sync_directory(path.parent)


def _load_plan(directory, reference, expected):
    try:
        plan = json.loads(_artifact(directory, reference))
        identity = {key: plan[key] for key in IDENTITY_FIELDS}
        _observation_plan(directory, reference, expected, identity["scope"], identity)
        if len(identity["node_versions"]) != 2 or plan.get("node_readback_receipts") != READBACK_SCHEMA:
            raise ValueError("observation plan requires two scoped node readback receipts")
        return plan, identity
    except (KeyError, OSError, TypeError) as error:
        raise ValueError("invalid or missing frozen observation plan") from error


def _capture_interval(plan, started, ended):
    if not all(isinstance(value, datetime) and value.utcoffset() == timedelta(0) for value in (started, ended)):
        raise ValueError("capture requires trusted UTC clock bounds")
    frozen, deadline = (_utc(plan[key]) for key in ("frozen_at", "authorized_until"))
    if not frozen <= started <= ended <= deadline or frozen >= deadline:
        raise ValueError("capture is outside the approved observation interval")
    return started.astimezone(UTC), ended.astimezone(UTC)


def _checkpoint(identity, receipts, gate, started, ended, terminal):
    if receipts.keys() != identity["node_identities"].keys() or not all(isinstance(raw, bytes) for raw in receipts.values()):
        raise ValueError("capture requires both original node receipt byte strings")
    reads = {node: validate_node_readback(raw, node=node, gate=gate, identity=identity, started=started, ended=ended)
             for node, raw in receipts.items()}
    observed = max(utc for _, utc in reads.values())
    references = {node: _reference("node-receipts", raw) for node, raw in receipts.items()}
    payload = dict(identity, observed_at=observed.isoformat(), capture_started_at=started.isoformat(),
                   capture_ended_at=ended.isoformat(), node_receipts=references)
    if terminal is not None:
        final = dict(_terminal_disposition(terminal, gate))
        if final["status"] == "completed" and any(read["service_state"] != "healthy" for read, _ in reads.values()):
            raise ValueError("both nodes must report healthy to complete an observation gate")
        payload["terminal"] = final
    return payload, observed


def _completed(window):
    return (window["terminal_status"] == "completed" and window["exit_reason"] is None
            and window["elapsed_seconds"] >= GATES[window["gate"]]
            and window["max_checkpoint_gap_seconds"] <= window["declared_max_gap_seconds"])


def _open_gate(report, gate, started):
    windows = report["windows"]
    latest = windows[-1] if windows else None
    same_gate = latest is not None and latest["gate"] == gate
    prior = windows[:-1] if same_gate else windows
    order = tuple(GATES)
    index = len(prior)
    if (index >= len(order) or gate != order[index]
            or tuple(window["gate"] for window in prior) != order[:index]
            or not all(map(_completed, prior))):
        raise ValueError("the exact previous gate must complete before advancing")
    if same_gate and latest["terminal_status"] is not None:
        raise ValueError("observation gate already has a sealed terminal checkpoint")
    if latest and started < _utc(latest["capture_ended_at"]):
        raise ValueError("observation capture interval overlaps the prior checkpoint")
    return latest if same_gate else None


def _append(manifest, report, gate, cadence, started, observed, terminal, reference):
    windows = manifest["windows"]
    latest = _open_gate(report, gate, started)
    if latest is not None:
        if observed <= _utc(latest["ended_at"]):
            raise ValueError("observation checkpoint must advance the latest UTC timestamp")
        opened = _utc(latest["started_at"])
        gap = max(latest["max_checkpoint_gap_seconds"], (observed - _utc(latest["ended_at"])).total_seconds())
    else:
        opened, gap = observed, 0
        windows.append({"gate": gate, "max_gap_seconds": cadence, "checkpoints": []})
    if terminal and terminal["status"] == "completed":
        if (observed - opened).total_seconds() < GATES[gate]:
            raise ValueError("observation has not reached the required duration")
        if gap > cadence:
            raise ValueError("observation did not meet the frozen checkpoint cadence")
    windows[-1]["checkpoints"].append(reference)


def _load_manifest(path, header, plan_reference):
    if not os.path.lexists(path):
        return dict(header, observation_plan=plan_reference, windows=[])
    _private(path, stat.S_ISREG)
    manifest = json.loads(path.read_bytes())
    if any(manifest.get(key) != header[key] for key in header) or manifest.get("observation_plan") != plan_reference:
        raise ValueError("manifest differs from its frozen observation scope")
    return manifest


def preflight_capture(manifest_path, gate, *, header, plan_reference, expected_plan_sha256, started):
    """Check gate and retained archive before the operator calls either node."""
    with _archive_lock(manifest_path.parent):
        manifest = _load_manifest(manifest_path, header, plan_reference)
        report = audit(manifest, manifest_path.parent, as_of=started, expected_plan_sha256=expected_plan_sha256)
        _open_gate(report, gate, started)


def capture_checkpoint(manifest_path, gate, *, plan_reference, expected_plan_sha256, receipts, started_at, as_of,
                       terminal=None):
    """Commit one paired observation and return its relative path and SHA-256.

    ``receipts`` contains the exact byte strings from two trusted node adapters.
    JSON authentication fields preserve their custody assertions. The collector
    performs no reads against a node and grants no field authorization. Supply
    the trusted UTC boundaries of this capture and the independently retained
    plan pin. Repeating the original capture parameters is idempotent.
    """
    path = Path(manifest_path)
    root = path.parent.resolve(strict=True)
    path = root / path.name
    _private(root, stat.S_ISDIR)
    if path.name in {LOCK, "checkpoints", "node-receipts"}:
        raise ValueError("manifest path is reserved for observation artifacts")
    plan, header = _load_plan(root, plan_reference, expected_plan_sha256)
    if (root / plan_reference["path"]).resolve() == path:
        raise ValueError("manifest cannot replace the frozen observation plan")
    cadence = plan["maximum_gap_seconds"].get(gate)
    if cadence is None:
        raise ValueError("observation gate is outside the frozen plan")
    started, ended = _capture_interval(plan, started_at, as_of)
    if not isinstance(receipts, Mapping):
        raise ValueError("capture requires both original node receipt byte strings")
    receipts = dict(receipts)
    identity = dict(header, node_identities=plan["node_identities"], observation_plan_sha256=expected_plan_sha256)
    payload, observed = _checkpoint(identity, receipts, gate, started, ended, terminal)
    raw = _bytes(payload)
    reference = _reference("checkpoints", raw)
    with _archive_lock(root):
        manifest = _load_manifest(path, header, plan_reference)
        duplicate = any(window["gate"] == gate and reference in window["checkpoints"] for window in manifest["windows"])
        # A delayed exact retry may be older than other already published checkpoints.
        audit_at = max(ended, datetime.now(UTC)) if duplicate else ended
        readback_pins = set()
        report = audit(manifest, root, as_of=audit_at, expected_plan_sha256=expected_plan_sha256, readback_pins=readback_pins)
        if duplicate:
            return reference
        if readback_pins.intersection(ref["sha256"] for ref in payload["node_receipts"].values()):
            raise ValueError("original node receipt is already archived in a different checkpoint")
        _append(manifest, report, gate, cadence, started, observed, payload.get("terminal"), reference)
        for folder in ("node-receipts", "checkpoints"):
            directory = root / folder
            directory.mkdir(mode=0o700, exist_ok=True)
            _private(directory, stat.S_ISDIR)
        for node, witness in payload["node_receipts"].items():
            _write(root / witness["path"], receipts[node], sealed=True)
        _write(root / reference["path"], raw, sealed=True)
        _sync_directory(root)
        _write(path, _bytes(manifest), sealed=False)
    return reference
