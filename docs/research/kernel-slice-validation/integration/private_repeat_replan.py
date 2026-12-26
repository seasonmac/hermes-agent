"""Keep unchanged repeat assignments inside the original group's planning budget."""

from contextlib import closing
import json
import re
from urllib.parse import urlsplit

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest, one
from private_evidence_handoff import EvidenceGap, capture_set
from private_investigation_history import archived_material, new_passage, record_key
from private_mission_transport import submission_receipt_digest, validate_receipt


FLAG = "group_repeat_replan_v1"
STOP = "repeat_planning_stop"
URL = re.compile(r"https://[^\s<>\"`]+")


def enabled(config):
    if FLAG not in config:
        return False
    if (not all(config.get(key) is True for key in (FLAG, "group_evidence_handoff_v1", "planner_research"))
            or not config.get("public_request_channels") or "group_opportunity_rounds_v1" not in config):
        raise ValueError(f"{FLAG} requires public group planning, evidence handoff and bounded opportunity rounds")
    return True


def _prior(history):
    rounds = history["previous_rounds"]
    if "round_number" in history:
        current = history["round_number"] - 1
        rounds = rounds[-current:] if current else []
    return [candidate for r in rounds for candidate in r["proposals"]
            if candidate.get("investigation", {}).get("primary_record")]


def _reference(candidate):
    investigation = candidate["investigation"]
    return dict(primary_record=investigation["primary_record"], primary_request_url=investigation["primary_request_url"],
                prior_investigation=candidate["result_sha256"], gaps=investigation["gaps"])


def guidance(history):
    """Give the original planner the latest attributed gap for each local candidate."""
    by_record = {candidate["investigation"]["primary_record"]: _reference(candidate)
                 for candidate in _prior(history)}
    return list(by_record.values())


def _key(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    try:
        return record_key(url, stack_question=True) if urlsplit(url).hostname else None
    except ValueError:
        return None


def repeat_candidate(plan, history):
    """Resolve an explicit request or a single URL identity in an older objective."""
    assignments = plan.get("assignments")
    if not isinstance(assignments, list) or len(assignments) != 1 or not isinstance(assignments[0], dict):
        return None
    assignment = assignments[0]
    key = _key(assignment.get("primary_request_url"))
    if not key:
        objective = assignment.get("objective")
        keys = {_key(u.rstrip(".,;:!?')]}")) for u in URL.findall(objective)} if isinstance(objective, str) else set()
        keys.discard(None)
        if len(keys) != 1:
            return None
        key = keys.pop()
    same = [c for c in _prior(history) if _key(c["investigation"]["primary_request_url"]) == key]
    if not same:
        return None
    return dict(_reference(same[-1]), previous=same)


def prompt(payload, history):
    if history.get("round_number", 1) <= 1:
        return payload
    candidates = guidance(history)
    if not candidates:
        return payload
    return dict(payload, repeated_request_history=candidates, response_contract=payload["response_contract"] + (
        " Identify primary_request_url in the assignment. If it is a previous request, select a different "
        "primary request, or read current firsthand evidence for a prior gap. To ask the investigator to check "
        "that evidence, include new_evidence inside the assignment with prior_investigation (copy matching "
        "result hash), gap (copy exact earlier gap), url (exact current read) and quote (literal new passage). "
        "Refreshes and URL aliases do not establish changed evidence. If evidence is insufficient, stop with "
        "assignments=[] and your grounded rationale. The independent reviewer still decides development."
    ))


def _receipt(state, db, config, attempt):
    mission, lead = config["mission"], config["lead"]
    row = one(db, """SELECT a.*,b.agent,b.authority,b.native_target FROM attempts a JOIN bindings b ON b.id=a.binding
                       WHERE a.id=? AND a.mission=?""", (attempt, mission))
    payload = json.loads(row["payload"])
    packet = dict(mission=mission, attempt=attempt, binding=row["binding"], payload=payload)
    receipt = json.loads((state / "receipts" / (digest(attempt) + ".json")).read_bytes())
    route = config["nodes"][lead]
    if row["step"] != "plan":
        route = {**route, **config.get("closed_nodes", {}).get(lead, {})}
    validate_receipt(route, packet, receipt)
    if (receipt["status"], receipt["native_id"], receipt["session_id"], receipt["hostname"], row["agent"]) != (
        row["state"], row["native_id"], row["native_target"], row["authority"], lead
    ):
        raise ValueError("repeat planning receipt differs from the original lead")
    if row["state"] == "completed":
        _, result, _ = _terminal(db, mission, attempt)
        from collab_runtime.native_results import goal_result
        if result != goal_result({**receipt, "wire_format": "json-or-single-fence"}, "hermes"):
            raise ValueError("repeat planning receipt differs from the terminal response")
    return packet, receipt


def _witness(state, db, config, history, sources, plan, same, fetch):
    witness = plan["assignments"][0].get("new_evidence")
    if (not isinstance(witness, dict) or set(witness) != {"prior_investigation", "gap", "url", "quote"}
            or not all(isinstance(v, str) and v.strip() for v in witness.values())
            or witness["prior_investigation"] != same[-1]["result_sha256"]
            or witness["gap"] not in same[-1]["investigation"]["gaps"]
            or not _key(witness["url"])):
        return False, None
    packet, receipt = sources
    url = witness["url"]

    def read(cap):
        path = state / "repeat-planning-sources" / cap["sha256"]
        if path.is_file():
            return path.read_bytes()
        if fetch is None:
            raise OSError("planner evidence is absent from the offline archive")
        return fetch(packet, cap)

    try:
        raw, cap = capture_set([url], receipt, read)[url]
    except EvidenceGap:
        return False, None
    if fetch is not None:
        from private_mission import save
        path = state / "repeat-planning-sources" / cap["sha256"]
        if not path.exists():
            save(path, raw)
    observed = [s for investigation in same for s in investigation["investigation"]["captures"]]
    indexes = [r["url"] for r in config["public_request_channels"]]
    return new_passage(cap, witness["quote"], raw, observed, indexes, archived_material(db, history)), cap["sha256"]


def _decision(state, db, config, aid, plan, history, candidate, *, fetch=None):
    packet, receipt = _receipt(state, db, config, aid)
    original = packet["payload"].get("revision_of", aid)
    sources = (packet, receipt) if original == aid else _receipt(state, db, config, original)
    supported, witness = _witness(state, db, config, history, sources, plan, candidate["previous"], fetch)
    if supported:
        return None
    return dict(primary_record=candidate["primary_record"], prior_investigation=candidate["prior_investigation"],
                reason="repeated_primary_without_new_evidence", plan_attempt=aid, plan_sha256=digest(plan),
                plan_receipt_sha256=submission_receipt_digest(receipt),
                research_receipt_sha256=submission_receipt_digest(sources[1]), witness_sha256=witness)


def blocked(run, aid, plan):
    config = run.config
    history = config.get("group_opportunity_history_v1", {})
    if not enabled(config) or history.get("round_number", 1) <= 1:
        return None
    candidate = repeat_candidate(plan, history)
    if candidate is None:
        return None
    lead = config["lead"]
    with run.kernel.store.transaction(write=False) as db:
        return _decision(run.state, db, config, aid, plan, history, candidate, fetch=run.routes[lead].capture)


def stop_result(state, config):
    """Recompute the dispatch stop from the original native plan and retained receipts."""
    from private_group_reference import source_db
    from private_mission_lineage import _plan

    if not enabled(config):
        raise ValueError("repeat planning stop requires the original policy")
    mission = config["mission"]
    history = config["group_opportunity_history_v1"]
    observation = json.loads((state / "observation.json").read_bytes())
    aid = observation["plan_attempt"]
    with closing(source_db(state)) as db:
        if db.execute("SELECT 1 FROM private_parent_plans WHERE parent=?", (mission,)).fetchone():
            raise ValueError("repeat planning stop conflicts with a dispatched plan")
        plan = _plan(db, mission, aid, config["lead"], config["goal"])
        candidate = repeat_candidate(plan, history)
        fact = _decision(state, db, config, aid, plan, history, candidate) if candidate else None
        _, receipt = _receipt(state, db, config, aid)
    if (not fact or fact != observation.get(STOP) or observation["projects"] or
            observation.get("stop_challenge") or (state.with_name(state.name + ".stop-review") / "contract.json").exists()):
        raise ValueError("repeat planning stop differs from verified native evidence")
    remaining = history["remaining_additional_rounds"]
    suffix = "。由原规划者在剩余额度内重新规划" if remaining and not any(
        r.get(STOP) for r in history["previous_rounds"][-(history["round_number"] - 1):]
    ) else "。本次调查已停止"
    return dict(body=f"Mission {mission}：再次选择了同一公开请求，尚无可核验的新证据回应此前缺口{suffix}。研发启动 0 次。",
                native_session_id=receipt["session_id"], native_turn_id=receipt["native_id"],
                evidence_sha256=digest(fact), **{STOP: fact})
