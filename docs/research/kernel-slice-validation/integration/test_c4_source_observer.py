"""Exercise the owner-local C4 source command through its subprocess entry."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from collab_runtime.store import canonical, digest
from private_mission_transport import identity
from test_c4_sealed_source_connector import URL, accepted_basis, capture, dump, make_ledger


SCRIPT = Path(__file__).with_name("c4_source_observer.py")
WORKER = "8" * 64


def write(path, body):
    path.write_bytes(body if isinstance(body, bytes) else canonical(body).encode())
    path.chmod(0o600)
    return sha256(path.read_bytes()).hexdigest()


def archive(state, label, *, at, title):
    packet = {"mission": "research", "attempt": label, "binding": "worker", "payload": {}}
    folder = state / digest(["research", label])
    folder.mkdir(mode=0o700)
    captures = folder / "captures"
    captures.mkdir(mode=0o700)
    evidence, raw = capture(at=at, display=title)
    cap = json.loads(evidence)["captures"][0]
    raw_path = captures / cap["sha256"]
    cap["path"] = str(raw_path)
    write(raw_path, raw)
    response = '{"action":"stop","reason":"captured"}'
    receipt = {
        **identity(packet), "mode": "public_research", "status": "completed",
        "fingerprint": digest([packet, "public_research"]), "hostname": "pinned-node",
        "source_sha256": WORKER, "native_id": "native-" + label, "final_response": response,
        "turns": [{"turn_id": "native-" + label, "response": response}],
        "captures": [cap],
    }
    packet_pin = write(folder / "packet.json", packet)
    receipt_pin = write(folder / "progress.json", receipt)
    return folder, raw_path, packet_pin, receipt_pin


def grant(label, archive_entry, *, action, version):
    now = int(time.time())
    return {
        "principal": "reviewed-collector",
        "scope": {
            "mission": "mission", "collaboration": "group", "collaboration_version": 1,
            "source_url": URL, "accepted_attempt": "accepted-source", "action": action,
            "event_id": label, "expected_version": version,
        },
        "valid_from": now - 10, "expires_at": now + 300,
        "original_mission": "research", "original_attempt": label,
        "native_id": "native-" + label,
        "packet_sha256": archive_entry[2], "receipt_sha256": archive_entry[3],
    }


@pytest.fixture
def observer(tmp_path):
    home = tmp_path.resolve() / "home"
    home.mkdir(mode=0o700)
    root = home / "c4-source-observer"
    root.mkdir(mode=0o700)
    state = root / "worker"
    state.mkdir(mode=0o700)
    first = archive(state, "bind", at="2026-11-22T10:00:00+00:00", title="First")
    second = archive(state, "observe", at="2026-11-22T11:00:00+00:00", title="Revised")
    manifest = {
        "schema": 1,
        "grants": {
            "bind": grant("bind", first, action="bind", version=0),
            "observe": grant("observe", second, action="observe", version=1),
        },
    }
    controller = tmp_path.resolve() / "ordinary-controller"
    controller.mkdir(mode=0o700)
    ledger = controller / "ordinary.sqlite"
    policy = {
        "schema": 1,
        "database": str(ledger),
        "route": {"state": str(state), "hostname": "pinned-node", "sha256": WORKER},
    }
    kernel = make_ledger(ledger, accepted_basis(
        URL, (first[0] / "progress.json").read_bytes(), first[1].read_bytes()
    ))
    ledger.chmod(0o600)
    kernel.admit("mission", "dependent", "pending-child", "reviewer-slot", {}, reserve=3)

    def seal():
        policy["manifest_sha256"] = write(root / "manifest.json", manifest)
        write(root / "policy.json", policy)

    seal()

    def run(event):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), event],
            env={
                **os.environ,
                "HERMES_HOME": str(home),
                "PYTHONPATH": str(SCRIPT.resolve().parents[4]),
            },
            capture_output=True, text=True, check=False,
        )

    return run, seal, kernel, first, second, manifest, policy, root


def test_native_archive_bind_changed_version_and_cold_replay(observer):
    run, _, kernel, first, second, _, _, _ = observer
    original = [p.read_bytes() for p in (first[0] / "progress.json", second[1])]
    initial = run("bind")
    assert initial.returncode == 0, initial.stderr
    assert json.loads(initial.stdout)["version"] == 1
    changed = run("observe")
    assert changed.returncode == 0, changed.stderr
    assert json.loads(changed.stdout)["version"] == 2
    assert json.loads(changed.stdout)["unsubmitted_attempts"] == ["pending-child"]
    assert "Revised" not in changed.stdout
    before_replay = dump(kernel)
    assert run("observe").stdout == changed.stdout
    assert dump(kernel) == before_replay
    assert [p.read_bytes() for p in (first[0] / "progress.json", second[1])] == original


@pytest.mark.parametrize(
    "case,reason",
    [
        ("unsealed", "manifest differs"),
        ("expired", "grant expired"),
        ("remote", "local native route"),
        ("worker", "native receipt differs"),
        ("packet", "original packet"),
        ("native", "terminal response"),
        ("duplicate_json", "exact frozen primary request"),
        ("duplicate_source", "one exact original source"),
        ("foreign_capture_path", "capture outside bound worker state"),
        ("legacy_database", "existing v6"),
        ("ledger_symlink", "owner-private"),
        ("private_target", "ordinary collaboration"),
        ("wrong_accepted_attempt", "unverified_source_attempt"),
        ("raw", "capture bytes"),
        ("symlink", "owner-private"),
        ("foreign_event", "unknown source event"),
    ],
)
def test_native_archive_refusal_leaves_ledger_untouched(observer, case, reason):
    run, seal, kernel, first, _, manifest, policy, root = observer
    approved = manifest["grants"]["bind"]
    folder, raw = first[:2]
    if case == "unsealed":
        approved["principal"] = "another"
        write(root / "manifest.json", manifest)
    elif case == "expired":
        approved.update(valid_from=1, expires_at=2)
        seal()
    elif case == "remote":
        policy["route"]["ssh"] = "forbidden"
        seal()
    elif case == "worker":
        policy["route"]["sha256"] = "9" * 64
        seal()
    elif case == "packet":
        packet = json.loads((folder / "packet.json").read_bytes())
        packet["attempt"] = "foreign"
        approved["packet_sha256"] = write(folder / "packet.json", packet)
        seal()
    elif case == "native":
        receipt = json.loads((folder / "progress.json").read_bytes())
        receipt["turns"][0]["turn_id"] = "foreign"
        approved["receipt_sha256"] = write(folder / "progress.json", receipt)
        seal()
    elif case == "duplicate_json":
        receipt = (folder / "progress.json").read_bytes()
        approved["receipt_sha256"] = write(
            folder / "progress.json", b'{"status":"completed",' + receipt[1:]
        )
        seal()
    elif case in {"duplicate_source", "foreign_capture_path"}:
        receipt = json.loads((folder / "progress.json").read_bytes())
        if case == "duplicate_source":
            receipt["captures"].append(receipt["captures"][0])
        else:
            receipt["captures"][0]["path"] = str(folder / "outside")
        approved["receipt_sha256"] = write(folder / "progress.json", receipt)
        seal()
    elif case == "legacy_database":
        with closing(sqlite3.connect(kernel.store.path)) as db:
            db.execute("PRAGMA user_version=5")
    elif case == "ledger_symlink":
        alias = kernel.store.path.with_name("alias.sqlite")
        alias.symlink_to(kernel.store.path)
        policy["database"] = str(alias)
        seal()
    elif case == "private_target":
        with closing(sqlite3.connect(kernel.store.path)) as db, db:
            db.execute("CREATE TABLE private_group_jobs(mission TEXT PRIMARY KEY)")
            db.execute("INSERT INTO private_group_jobs VALUES ('mission')")
    elif case == "wrong_accepted_attempt":
        approved["scope"]["accepted_attempt"] = "missing-attempt"
        seal()
    elif case == "raw":
        value = raw.read_bytes()
        write(raw, b"!" + value[1:])
    elif case == "symlink":
        target = folder / "copy"
        write(target, raw.read_bytes())
        raw.unlink()
        raw.symlink_to(target)
    before = dump(kernel)
    blocked = run("missing" if case == "foreign_event" else "bind")
    assert blocked.returncode != 0 and reason in blocked.stderr, blocked.stderr
    assert not blocked.stdout
    assert dump(kernel) == before


def test_invalidation_commits_to_authoritative_wal_with_an_existing_reader(observer):
    run, _, kernel, _, _, _, _, _ = observer
    assert run("bind").returncode == 0
    with (
        closing(sqlite3.connect(kernel.store.path)) as writer,
        closing(sqlite3.connect(kernel.store.path)) as reader,
    ):
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        reader.execute("BEGIN")
        version = "SELECT version FROM source_freshness"
        assert reader.execute(version).fetchone() == (1,)
        changed = run("observe")
        assert changed.returncode == 0, changed.stderr
        assert json.loads(changed.stdout)["unsubmitted_attempts"] == ["pending-child"]
        assert writer.execute(version).fetchone() == (2,)
        assert reader.execute(version).fetchone() == (1,)
        reader.commit()
        assert reader.execute(version).fetchone() == (2,)
    assert kernel.step_state("mission", "dependent") == "blocked"


def test_receipt_failure_rolls_back_source_invalidation_in_outer_transaction(observer):
    run, _, kernel, _, _, _, _, _ = observer
    assert run("bind").returncode == 0
    with closing(sqlite3.connect(kernel.store.path)) as db, db:
        db.execute(
            """CREATE TRIGGER refuse_source_receipt BEFORE INSERT ON journal
               WHEN NEW.event='c4_sealed_source_applied'
               BEGIN SELECT RAISE(ABORT,'test receipt failure'); END"""
        )
    before = dump(kernel)
    blocked = run("observe")
    assert blocked.returncode != 0 and "test receipt failure" in blocked.stderr
    assert not blocked.stdout
    assert dump(kernel) == before


def test_non_json_constant_in_pinned_observation_is_rejected(observer):
    run, seal, kernel, _, second, manifest, _, _ = observer
    assert run("bind").returncode == 0
    progress = second[0] / "progress.json"
    receipt = progress.read_bytes()
    manifest["grants"]["observe"]["receipt_sha256"] = write(
        progress, b'{"unrecognized":NaN,' + receipt[1:]
    )
    seal()
    before = dump(kernel)
    blocked = run("observe")
    assert blocked.returncode != 0 and "invalid JSON constant" in blocked.stderr
    assert not blocked.stdout
    assert dump(kernel) == before


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
def test_identity_drift_before_commit_rolls_back(observer, monkeypatch, suffix):
    from c4_source_observer import _ledger

    _, _, kernel, _, _, _, _, _ = observer
    path = kernel.store.path
    member = path.with_name(path.name + suffix)
    lstat = Path.lstat
    drift = False

    def changed_metadata(candidate):
        info = lstat(candidate)
        if drift and candidate == member:
            return SimpleNamespace(
                st_mode=info.st_mode, st_uid=info.st_uid, st_nlink=info.st_nlink,
                st_dev=info.st_dev, st_ino=info.st_ino + 1,
            )
        return info

    with closing(sqlite3.connect(path)) as reader, reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        reader.execute("CREATE TABLE observed_write(value TEXT)")
        monkeypatch.setattr(Path, "lstat", changed_metadata)
        with pytest.raises(ValueError, match="ledger changed"), _ledger(path) as db:
            db.execute("INSERT INTO observed_write VALUES('staged')")
            drift = True
        assert reader.execute("SELECT * FROM observed_write").fetchall() == []


def test_revoked_grant_before_commit_rolls_back(observer, monkeypatch):
    import c4_source_observer

    _, seal, kernel, _, _, manifest, _, root = observer
    monkeypatch.setenv("HERMES_HOME", str(root.parent))
    apply = c4_source_observer.apply_sealed_capture

    def capture_then_revoke(*args, **kwargs):
        output = apply(*args, **kwargs)
        del manifest["grants"]["bind"]
        seal()
        return output

    before = dump(kernel)
    monkeypatch.setattr(c4_source_observer, "apply_sealed_capture", capture_then_revoke)
    with pytest.raises(ValueError, match="unknown source event"):
        c4_source_observer.observe_event("bind")
    assert dump(kernel) == before
