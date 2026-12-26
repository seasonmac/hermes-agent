"""Authorize one redrive of an existing blocked group attempt without changing its contract."""

from contextlib import closing
import fcntl
import json
from pathlib import Path
import sqlite3

from collab_runtime.store import digest, one, record


def inputs(shared, mission):
    job = one(shared, "SELECT * FROM private_group_jobs WHERE mission=?", (mission,))
    location = one(
        shared,
        "SELECT directory FROM private_group_storage WHERE mission=?",
        (mission,),
    )
    state = Path(location[0])
    contract = json.loads(job["contract"])
    if (
        contract != json.loads((state / "contract.json").read_bytes())
        or contract["mission"] != mission
    ):
        raise ValueError(
            "private runner contract differs from original group admission"
        )
    symptoms = []
    outstanding = []
    # Private rounds may have an independently budgeted sibling stop-review ledger.
    databases = list(state.rglob("mission.sqlite"))
    peer = state.with_name(state.name + ".stop-review") / "mission.sqlite"
    if peer.is_file():
        databases.append(peer)
    for path in sorted(databases):
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            outstanding.extend(
                row[0]
                for row in db.execute(
                    "SELECT id FROM attempts WHERE state IN ('pending','claimed','running','unknown')"
                )
            )
        observation = path.parent / "observation.json"
        if observation.is_file():
            for child in json.loads(observation.read_bytes()).get("projects", []):
                if child.get("error"):
                    symptoms.append(
                        {
                            "mission": child["mission"],
                            "error": child["error"],
                            "reason": child.get("reason"),
                        }
                    )
    blocked = shared.execute(
        "SELECT seq,subject,details FROM journal WHERE mission=? AND event='private_work_blocked' ORDER BY seq DESC LIMIT 1",
        (mission,),
    ).fetchone()
    used = shared.execute(
        "SELECT 1 FROM journal WHERE mission=? AND event='private_operator_redrive'",
        (mission,),
    ).fetchone()
    turn = one(
        shared,
        "SELECT result_hash FROM feishu_turns WHERE attempt=?",
        (job["attempt"],),
    )
    fingerprint = dict(
        attempt=job["attempt"],
        failures=job["failures"],
        error=job["last_error"],
        block_event=list(blocked) if blocked else None,
        symptoms=symptoms,
    )
    completed = bool(
        job["completion"] or job["reply_id"] or job["first_send"] is not None or turn[0]
    )
    return dict(
        mission=mission,
        attempt=job["attempt"],
        last_error=job["last_error"],
        contract_sha256=digest(contract),
        failure_sha256=digest(fingerprint),
        failures=job["failures"],
        blocked=job["retry_at"] < 0 and blocked is not None,
        technical_failure=bool(job["last_error"] and (symptoms or blocked)),
        finished=completed,
        redrive_used=bool(used),
        in_flight_private_attempts=len(outstanding),
    )


def inspect_file(database, mission):
    with closing(
        sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return inputs(db, mission)


def inspect(bridge, mission):
    with bridge.kernel.store.transaction(write=False) as db:
        return inputs(db, mission)


def resume(bridge, mission, expected_error, contract_pin, failure_pin):
    with bridge.kernel.store.transaction(write=False) as db:
        path = Path(
            one(
                db,
                "SELECT directory FROM private_group_storage WHERE mission=?",
                (mission,),
            )[0]
        )
    with (path / "feishu-dispatch.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with bridge.kernel.store.transaction() as db:
            current = inputs(db, mission)
            if (
                current["finished"]
                or not current["blocked"]
                or not current["technical_failure"]
            ):
                raise ValueError("only an undelivered technical block is eligible")
            if current["in_flight_private_attempts"] or current["redrive_used"]:
                raise ValueError(
                    "pending native work or an existing operator redrive requires reconciliation"
                )
            if (expected_error, contract_pin, failure_pin) != (
                current["last_error"],
                current["contract_sha256"],
                current["failure_sha256"],
            ):
                raise ValueError("original blocked fingerprint or contract changed")
            record(
                db,
                mission,
                "private_operator_redrive",
                current["attempt"],
                contract_sha256=contract_pin,
                previous_failure_sha256=failure_pin,
                previous_error=expected_error,
                previous_failures=current["failures"],
            )
            db.execute(
                "UPDATE private_group_jobs SET retry_at=0 WHERE mission=?", (mission,)
            )
    bridge.wake.set()
    return dict(
        mission=mission,
        scheduled=True,
        attempt=current["attempt"],
        contract_sha256=contract_pin,
    )
