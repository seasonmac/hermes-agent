"""Prove a technical settlement from the original lead's empty summary turn."""

from contextlib import closing
import json

from collab_runtime.store import digest, one, record
from private_empty_review_retry import definitive_empty
from private_mission_transport import identity, validate_receipt


FLAG = "group_empty_summary_settlement_v1"
STEP = "summary"
EVENT = "empty_parent_summary_receipt"
EXIT = "summary_failure"


def enabled(config):
    if FLAG not in config:
        return False
    if config[FLAG] is not True or config.get("group_ledger_summary_v1") is not True:
        raise ValueError(f"{FLAG} requires a frozen ledger-summary grant")
    return True


def _attempt_id(mission):
    return "turn:" + digest([mission, STEP])


def _route(config, lead):
    return {**config["nodes"][lead], **config.get("closed_nodes", {}).get(lead, {})}


def _pin(db, mission, aid):
    rows = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event=?",
        (mission, aid, EVENT),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("duplicate original summary failure pins")
    return json.loads(rows[0][0]) if rows else None


def _row_packet(db, config):
    mission, lead = config["mission"], config.get("lead", "mac")
    aid = _attempt_id(mission)
    row = one(
        db,
        """SELECT a.*,b.node,b.agent,b.harness,b.authority,b.native_target,s.owner,
                  s.state AS step_state,s.result,s.result_attempt
           FROM attempts a JOIN bindings b ON a.mission=b.mission AND a.binding=b.id
           JOIN steps s ON a.mission=s.mission AND a.step=s.id WHERE a.mission=? AND a.id=?""",
        (mission, aid),
    )
    payload = json.loads(row["payload"])
    packet = dict(mission=mission, attempt=aid, binding=row["binding"], payload=payload)
    if (
        row["step"] != STEP
        or row["binding"] != "member:" + digest([mission, STEP, lead])
        or row["payload_hash"] != digest(payload)
        or payload.get("messages") != []
        or "retry_of" in payload
        or (row["owner"], row["node"], row["agent"], row["harness"])
        != (lead, lead, lead, "hermes")
        or row["authority"] != _route(config, lead)["hostname"]
        or row["native_target"] != identity(packet)["session_id"]
        or row["disposed"]
        or row["cancel_requested"]
        or row["result"] is not None
        or row["result_attempt"] is not None
        or db.execute(
            "SELECT 1 FROM private_parent_summaries WHERE parent=?", (mission,)
        ).fetchone()
        or db.execute(
            "SELECT 1 FROM attempts WHERE mission=? AND step LIKE 'summary%' AND id!=?",
            (mission, aid),
        ).fetchone()
    ):
        raise ValueError("summary failure does not belong to the original lead attempt")
    return row, packet


def _ledger_basis(state, db, config, packet):
    from private_ledger_summary import ledger_facts
    from private_mission_lineage import _plan

    mission, payload = packet["mission"], packet["payload"]
    lead, goal = config.get("lead", "mac"), config["goal"]
    plan_attempt, plan_hash = one(
        db,
        "SELECT attempt,plan_hash FROM private_parent_plans WHERE parent=?",
        (mission,),
    )
    plan = _plan(db, mission, plan_attempt, lead, goal)
    assignments = db.execute(
        "SELECT assignment,result,evidence FROM private_child_assignments WHERE parent=? ORDER BY ordinal",
        (mission,),
    ).fetchall()
    facts = ledger_facts(state, config)
    if (
        digest(plan) != plan_hash
        or [json.loads(row["assignment"]) for row in assignments] != plan["assignments"]
        or any(not row["result"] or not row["evidence"] for row in assignments)
        or payload.get("goal") != goal
        or payload.get("plan_attempt") != plan_attempt
        or payload.get("plan") != {"assignments_count": len(assignments)}
        or payload.get("children") != facts["projects"]
        or payload.get("ledger_facts") != facts
    ):
        raise ValueError(
            "summary failure differs from the frozen planning or returned ledger facts"
        )
    return facts


def _closed_empty(packet, receipt):
    if not definitive_empty(receipt):
        return False
    reply = receipt["provider_requests"][0]
    return (
        receipt.get("fingerprint") == digest([packet, "closed"])
        and type(reply["round"]) is int
        and isinstance(reply.get("body_sent"), str)
        and bool(reply["body_sent"])
        and ("receipt_replay" not in receipt or type(receipt["receipt_replay"]) is bool)
    )


def _envelope_digest(receipt):
    # A query-only return may add a transport marker to the same native envelope.
    return digest(
        {key: value for key, value in receipt.items() if key != "receipt_replay"}
    )


def _proof(packet, config, receipt, facts):
    validate_receipt(_route(config, config.get("lead", "mac")), packet, receipt)
    if not _closed_empty(packet, receipt):
        raise ValueError(
            "summary receipt does not prove the original closed empty turn"
        )
    return dict(
        reason="native_summary_unavailable",
        attempt=packet["attempt"],
        native_id=receipt["native_id"],
        native_session_id=receipt["session_id"],
        receipt_sha256=_envelope_digest(receipt),
        ledger_facts_sha256=digest(facts),
        development_starts=facts["development_starts"],
        packages=facts["packages"],
        private_preflight_passes=facts["private_preflight_passes"],
    )


def _receipt_path(state, aid):
    return state / "receipts" / (digest(aid) + ".json")


def pin_receipt(run, packet, receipt, route):
    """Return the original native id only for the precise zero-output stop."""
    mission, aid = packet["mission"], packet["attempt"]
    with run.kernel.store.transaction() as db:
        existing = _pin(db, mission, aid)
        archive = _receipt_path(run.state, aid)
        if archive.exists() and _envelope_digest(
            json.loads(archive.read_bytes())
        ) != _envelope_digest(receipt):
            raise ValueError("the original summary terminal receipt changed")
        if not _closed_empty(packet, receipt):
            if existing:
                raise ValueError(
                    "summary receipt changed after its terminal proof was pinned"
                )
            return None
        row, expected = _row_packet(db, run.config)
        if (
            packet != expected
            or route.config != _route(run.config, run.config.get("lead", "mac"))
            or row["state"] not in ("claimed", "unknown", "running")
            or row["native_id"] not in (None, receipt["native_id"])
        ):
            raise ValueError(
                "summary failure differs from the running original attempt or worker"
            )
        proof = _proof(
            packet,
            run.config,
            receipt,
            _ledger_basis(run.state, db, run.config, packet),
        )
        if existing is None:
            record(db, mission, EVENT, aid, **proof)
        elif existing != proof:
            raise ValueError(
                "summary failure changed after its terminal proof was pinned"
            )
        return receipt["native_id"]


def check_completed(run, packet):
    with run.kernel.store.transaction(write=False) as db:
        if _pin(db, packet["mission"], packet["attempt"]):
            raise ValueError("a completed summary contradicts its pinned empty receipt")
    archive = _receipt_path(run.state, packet["attempt"])
    if archive.exists() and json.loads(archive.read_bytes()).get("status") == "failed":
        raise ValueError("a completed summary contradicts its archived failed receipt")


def settled(state, config, db=None):
    if not enabled(config):
        return None
    if db is None:
        from private_group_reference import source_db

        with closing(source_db(state)) as connection:
            connection.execute("BEGIN")
            return settled(state, config, connection)
    mission = config["mission"]
    pin = _pin(db, mission, _attempt_id(mission))
    if pin is None:
        return None
    row, packet = _row_packet(db, config)
    try:
        facts = _ledger_basis(state, db, config, packet)
        if row["state"] in ("claimed", "running", "unknown"):
            if pin["ledger_facts_sha256"] != digest(facts):
                raise ValueError("the pinned summary ledger changed before settlement")
            return None
        receipt = json.loads(_receipt_path(state, row["id"]).read_bytes())
        proof = _proof(packet, config, receipt, facts)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError(
            "failed summary differs from the frozen terminal evidence"
        ) from error
    if (
        (row["state"], row["step_state"]) != ("failed", "failed")
        or row["native_id"] != proof["native_id"]
        or row["terminal_fingerprint"] != digest(["failed", None, None])
        or row["terminal_wait_for"] is not None
        or pin != proof
    ):
        raise ValueError("failed summary does not match its original terminal proof")
    terminal = db.execute(
        "SELECT details FROM journal WHERE mission=? AND subject=? AND event='terminal'",
        (mission, row["id"]),
    ).fetchall()
    if [json.loads(item[0]) for item in terminal] != [
        {"outcome": "failed", "step_state": "failed", "result": None},
    ]:
        raise ValueError("failed summary lacks its unique original terminal transition")
    return proof


def group_result(config, evidence):
    proof = evidence[EXIT]
    return dict(
        body=f"Mission {config['mission']}：主理人总结回合未返回可见内容。"
        f"已核对账本：研发启动 {proof['development_starts']} 次，"
        f"已打包 {proof['packages']} 个，私有预检通过 {proof['private_preflight_passes']} 个。",
        native_session_id=proof["native_session_id"],
        native_turn_id=proof["native_id"],
        evidence_sha256=digest(dict(parent=evidence, stop_review=None)),
        **{EXIT: proof},
    )
