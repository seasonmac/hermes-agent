"""Controller journal anchors for executable browser bytes and the resulting evidence."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from collab_runtime.store import digest, record

ACTIVE = Path(__file__).with_name("private_html_smoke.py")
ARCHIVE = Path(__file__).with_name("browser-driver-history")
DRIVER_EVENT = "private_browser_driver_frozen"
PROOF_EVENT = "private_browser_evidence_recorded"


def _event(db, mission, build, name):
    rows = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
        (mission, build, name),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("ambiguous browser evidence journal")
    return json.loads(rows[0][0]) if rows else None


def receipt_pin(db, mission, build):
    proof = _event(db, mission, build, PROOF_EVENT)
    if proof:
        return proof["receipt_sha256"]
    # Older controllers admitted the receipt in the release-review input or in the original repair's cause.
    # Both refer to a specific build. A stand-alone export or adjacent writable cache has no such authority.
    row = db.execute(
        """SELECT a.payload,a.payload_hash,c.sha256 FROM attempts a
                     JOIN release_candidates c ON c.mission=a.mission AND c.attempt=?
                     WHERE a.mission=? AND a.step IN ('release-review','release-review-revision-1')
                     AND json_extract(a.payload,'$.release_candidate')=c.sha256""",
        (build, mission),
    ).fetchone()
    if row:
        payload = json.loads(row[0])
        if digest(payload) != row[1]:
            raise ValueError("browser evidence review input digest mismatch")
        return payload["browser_evidence"]["receipt_sha256"]
    row = db.execute(
        """SELECT r.cause,a.payload,a.payload_hash FROM native_review_repairs r
                     JOIN attempts a ON a.id=r.attempt AND a.mission=r.mission
                     WHERE r.mission=? AND r.original_attempt=?""",
        (mission, build),
    ).fetchone()
    if row:
        cause, payload = json.loads(row[0]), json.loads(row[1])
        if cause.get("kind") == "provider_output_limit":
            # A build that produced no artifact has no original browser receipt.
            return None
        if (
            digest(payload) != row[2]
            or payload["rework"]["original_attempt"] != build
            or payload["rework"]["defect"] != cause
        ):
            raise ValueError("browser evidence repair input digest mismatch")
        if cause["kind"] == "browser_failure":
            return cause["receipt_sha256"]
    return None


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid browser evidence digest")
    return value


def receipt_file(directory, pin):
    path = directory / (_hash(pin) + ".json")
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("anchored browser evidence receipt missing")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("browser evidence differs from journal pin")
    return path, json.loads(raw)


def driver_file(state, pin):
    name = _hash(pin)
    locations = (
        state / "browser-drivers" / (name + ".py"),
        ARCHIVE / (name + ".py.snapshot"),
        ACTIVE,
    )
    for path in locations:
        if not path.exists():
            continue
        if (
            not path.is_symlink()
            and not path.parent.is_symlink()
            and sha256(path.read_bytes()).hexdigest() == pin
        ):
            return path
        if path != ACTIVE:
            raise ValueError("browser evidence driver archive digest mismatch")
    raise ValueError("frozen browser driver bytes unavailable")


def bound_driver(db, state, mission, attempt, directory, receipt_sha):
    _, native = receipt_file(directory, receipt_sha)
    frozen = _event(db, mission, attempt, DRIVER_EVENT)
    pin = native["source_sha256"]
    if frozen and frozen["source_sha256"] != pin:
        raise ValueError("browser evidence source conflicts with its frozen driver")
    return driver_file(state, pin)


def _archive(state, raw):
    pin = sha256(raw).hexdigest()
    directory = state / "browser-drivers"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("browser driver archive cannot be a symlink")
    target = directory / (pin + ".py")
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    tmp = Path(f.name)
    try:
        try:
            os.link(tmp, target)
        except FileExistsError:
            pass
    finally:
        tmp.unlink()
    return driver_file(state, pin)


def prepare(run, mission, build, html, *, driver=None):
    aid = build["attempt_id"]
    expected_driver = driver
    with run.kernel.store.transaction() as db:
        driver = _event(db, mission, aid, DRIVER_EVENT)
        pin = receipt_pin(db, mission, aid)
        if expected_driver and driver and driver["source_sha256"] != sha256(expected_driver.read_bytes()).hexdigest():
            raise ValueError("expected original browser driver")
        if pin is not None:
            return bound_driver(
                db, run.state, mission, aid, html.parent / "browser", pin
            ), pin
        evidence = html.parent / "browser"
        if (html.parent / "smoke.json").exists() or (
            not driver and evidence.exists() and any(evidence.iterdir())
        ):
            raise ValueError(
                "legacy/unanchored browser evidence has no independent receipt pin"
            )
        if driver:
            return driver_file(run.state, driver["source_sha256"]), None
        path = _archive(run.state, (expected_driver or ACTIVE).read_bytes())
        record(db, mission, DRIVER_EVENT, aid, source_sha256=path.stem)
        return path, None


def seal(run, mission, build, proof):
    with run.kernel.store.transaction() as db:
        aid = build["attempt_id"]
        pin = receipt_pin(db, mission, aid)
        driver = _event(db, mission, aid, DRIVER_EVENT)
        if (
            not driver
            or driver["source_sha256"] != proof["source_sha256"]
            or (pin and pin != proof["receipt_sha256"])
        ):
            raise ValueError("browser evidence conflicts with the frozen execution")
        if not pin:
            record(
                db,
                mission,
                PROOF_EVENT,
                aid,
                source_sha256=proof["source_sha256"],
                receipt_sha256=proof["receipt_sha256"],
            )


def audit(state, mission):
    """Read existing ledger and content-addressed files without invoking a worker or browser."""
    import sqlite3
    from contextlib import closing
    from private_mission import smoke_evidence

    state = state.resolve(strict=True)
    with closing(
        sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        if not db.execute("SELECT 1 FROM missions WHERE id=?", (mission,)).fetchone():
            raise ValueError("mission is absent from the ledger")
        rows = db.execute(
            """SELECT t.result_attempt,t.result,a.terminal_fingerprint FROM steps t
                          JOIN native_development_attempts d ON d.mission=t.mission AND d.attempt=t.result_attempt
                          JOIN attempts a ON a.mission=t.mission AND a.id=d.attempt
                          WHERE t.mission=? AND a.state='completed' ORDER BY a.rowid""",
            (mission,),
        ).fetchall()
        output = []
        for attempt, data, fingerprint in rows:
            build = json.loads(data)
            if digest(["completed", build, None]) != fingerprint:
                raise ValueError("development terminal fingerprint mismatch")
            html = state / build["artifact"]
            if html.resolve() != state / "artifacts" / digest(attempt) / "index.html":
                raise ValueError("artifact outside the admitted build")
            pin = receipt_pin(db, mission, attempt)
            if pin is None:
                status = (
                    "pending/unsealed"
                    if _event(db, mission, attempt, DRIVER_EVENT)
                    else "legacy/unanchored"
                )
                output.append({"attempt": attempt, "verification": status})
                continue
            script = bound_driver(
                db, state, mission, attempt, html.parent / "browser", pin
            )
            proof = smoke_evidence(None, html, build, script=script, receipt_sha=pin)
            output.append(
                {
                    "attempt": attempt,
                    "verification": "anchored",
                    "status": proof["status"],
                    "receipt_sha256": pin,
                    "source_sha256": proof["source_sha256"],
                }
            )
        return output


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Read-only verification of private browser evidence"
    )
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--mission", required=True)
    args = parser.parse_args()
    print(json.dumps(audit(args.state, args.mission), indent=2))
