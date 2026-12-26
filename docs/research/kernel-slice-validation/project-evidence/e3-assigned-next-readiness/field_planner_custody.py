"""Seal an original planner's retained index and display bytes on its own host."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile

from field_score import _ledger, _private_annex
from field_source_audit import _archived, _cold, _pin, _planner_receipt, _rounds
from pair_settlement import _digest, _read, _require


def _captured_index(lineage, receipt, index):
    keys = ("requested_url", "url", "status", "sha256", "bytes", "truncated", "error")
    selected = []
    for observed, capture in zip(lineage["captures"], receipt["captures"], strict=True):
        _require(all(observed.get(key) == capture.get(key) for key in keys),
                 "original planner observation differs from its terminal receipt")
        if (capture.get("requested_url") == capture.get("url") == index
                and capture.get("status") == 200 and capture.get("truncated") is False):
            selected.append(capture)
    _require(len(selected) == 1, "expected one complete original index capture")
    return selected[0]


def _destination(output, roots):
    output = Path(output)
    _require(output.is_absolute() and output.resolve(strict=True) == output,
             "planner evidence needs a canonical owner-private output directory")
    _private_annex(output)
    for root in roots:
        protected = Path(root).resolve(strict=True)
        _require(not output.is_relative_to(protected) and not protected.is_relative_to(output),
                 "planner evidence must be written outside the original worker and runtime")
    return output


def _verify_file(path, raw, mode):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == mode
             and info.st_size == len(raw) and path.read_bytes() == raw, "existing planner artifact differs from its seal")


def _seal(path, raw):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _private_annex(path.parent)
    if os.path.lexists(path):
        _verify_file(path, raw, 0o400)
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        pending = Path(temporary.name)
        try:
            temporary.write(raw)
            temporary.flush()
            os.fchmod(temporary.fileno(), 0o400)
            os.fsync(temporary.fileno())
            try:
                os.link(pending, path)
            except FileExistsError:
                _verify_file(path, raw, 0o400)
        finally:
            pending.unlink()
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _original_planner(cold, archive_root, inventory, round_mission):
    terminal = _read(cold)
    _cold(terminal)
    archived, pins, records = _rounds(terminal, dict(
        archive_root=archive_root, inventory_path=inventory[0], inventory_sha256=inventory[1],
    ))
    contract = _archived(archived, pins, f"{terminal['mission']}/contract.json")
    _require(contract["mission"] == terminal["mission"] and _digest(contract) == terminal["contract_sha256"],
             "original planning contract differs from the terminal field scope")
    selected = [(folder, record) for folder, record in records if record["mission"] == round_mission]
    _require(len(selected) == 1, "round is outside the original cold terminal export")
    (folder, record), = selected
    index, = (channel["url"] for channel in contract["public_request_channels"])
    with ExitStack() as stack:
        lineage, expected_route, receipt = _planner_receipt(contract, archived, pins, folder, record, index, stack)
        db = _ledger(archived, f"{folder}/mission.sqlite", pins, stack)
        binding, payload = db.execute("SELECT binding,payload FROM attempts WHERE mission=? AND id=?",
                                      (round_mission, lineage["plan_attempt"])).fetchone()
    packet = dict(mission=round_mission, attempt=lineage["plan_attempt"], binding=binding, payload=json.loads(payload))
    return archived, expected_route, packet, receipt, _captured_index(lineage, receipt, index)


def _read_original_files(route, packet, receipt, capture):
    pin = capture["sha256"]
    _require(isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin)
             and type(capture["bytes"]) is int and capture["bytes"] > 0, "invalid original HTTP body witness")
    path = Path(route.capture_path(packet, capture))
    info = path.lstat()
    _require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
             and not info.st_mode & 0o077 and info.st_size == capture["bytes"],
             "HTTP body differs from the original private capture")
    raw = route.capture(packet, capture)
    _require(len(raw) == capture["bytes"] and _pin(raw) == pin, "HTTP body differs from the original receipt")
    excerpt = route.capture_excerpt(packet, capture, receipt=receipt)
    return raw, excerpt


def collect_planner_sources(*, cold, archive_root, inventory, round_mission, route, runtime_root, output):
    """Collect two retained planner files through a separately authorized local Route.

    `cold` and `inventory` are independently pinned (path, SHA-256) pairs.
    `runtime_root` is the owner-observed original controller runtime directory.
    `output` is an existing, disjoint owner-private directory on the original
    worker's host. The returned paths can be passed directly to source audit.
    """
    from private_mission_transport import Route

    try:
        archived, expected_route, packet, receipt, capture = _original_planner(
            cold, archive_root, inventory, round_mission,
        )
        _require(type(route) is Route and route.config == expected_route and not route.config.get("ssh"),
                 "planner evidence requires the original local route")
        protected = [archived, runtime_root, expected_route["state"], expected_route["repo"]]
        if expected_route.get("worker"):
            protected.append(Path(expected_route["worker"]).parent)
        destination = _destination(output, protected)
        raw, excerpt = _read_original_files(route, packet, receipt, capture)
        raw_root, excerpt_root = destination / "native-indexes", destination / "planner-excerpts"
        _seal(raw_root / capture["sha256"], raw)
        _seal(excerpt_root / capture["rendered_excerpt"]["sha256"], excerpt)
        return {"native_indexes": raw_root, "planner_excerpts": excerpt_root}
    except (OSError, sqlite3.Error, TypeError, AttributeError, KeyError) as error:
        raise ValueError("original planner custody is missing or unreadable") from error
