"""Join the two originally observed field deliveries without sending or retrieving evidence."""

from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

import field_review
from field_review import review_field_release
import field_score
from field_score import _ledger, _pinned_bytes


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _read(evidence):
    path, pin = evidence
    result = json.loads(_pinned_bytes(Path(path), pin))
    if not isinstance(result, dict):
        raise ValueError("expected an independently retained field evidence object")
    return result


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _runtime(health, deployment, template, plan, release, resident):
    _require(health["controller_authenticated"] is True and health["release"] == release,
             "observed controller differs from the frozen field deployment")
    if resident is not None:
        expected, models, _ = resident
        _require(all(health[key] == value for key, value in expected.items())
                 and all(health[node][key] == value for node, model in models.items() for key, value in model.items()),
                 "window readback differs from the approved resident controller, store or model route")
    for node in ("mac", "ubuntu"):
        route = deployment["local_and_single_remote_public_worker"][node]
        public, closed = route["source_sha256"], route["closed_worker_sha256_unchanged"]
        _require(health[node]["workers"] == [public, closed] and health[node]["feishu"] == "connected"
                 and template["nodes"][node]["sha256"] == public == plan["assigned_worker_sha256"]
                 and template["closed_nodes"][node]["sha256"] == closed,
                 "observed worker routes differ from the frozen field deployment")


def _original(shared, cold, mac, ubuntu, contract, mission):
    job, = shared["private_group_jobs"]
    start, = (item for item in shared["feishu_projections"] if item["kind"] == "start")
    trigger, reply = job["trigger"], job["reply_id"]
    _require(job["mission"] == start["mission"] == mission and trigger and reply and trigger != reply
             and start["platform_message"] == start["received"] == trigger
             and json.loads(job["contract"]) == contract,
             "original group start differs from its admitted Mission contract")
    done = json.loads(job["completion"])
    events = shared["journal"]
    _require(all(row["mission"] == mission and row["event"] != "private_operator_redrive" for row in events),
             "original group journal contains an operator redrive")

    queued, = (row for row in events if row["event"] == "private_work_queued")
    returned, = (row for row in events if row["event"] == "private_work_returned")
    delivered, = (row for row in events if row["event"] == "private_group_reply_delivered")
    _require(queued["seq"] < returned["seq"] < delivered["seq"]
             and json.loads(queued["details"]) == {"trigger": trigger, "contract_sha256": _digest(contract)}
             and json.loads(returned["details"])["evidence_sha256"] == done["evidence_sha256"]
             and json.loads(delivered["details"]) == {"trigger": trigger, "message_id": reply},
             "original group return is out of order or does not bind the native reply")
    trigger_pin, reply_pin = _digest(trigger), _digest(reply)
    _require(cold["mission"] == mission and cold["contract_sha256"] == _digest(contract)
             and cold["group_trigger_sha256"] == trigger_pin and cold["final_group_reply_sha256"] == reply_pin
             and cold["verified_group_result"] == done["body"]
             and cold["result_evidence_sha256"] == done["evidence_sha256"]
             and cold["authenticated_seed_count"] == cold["final_group_reply_count"] == cold["private_plan_admissions"] == 1
             and cold["operator_redrives"] == [] and cold["cold_replay"]["same_sql_dump"] is True
             and all(cold["cold_replay"][key] == 0 for key in
                     ("new_group_sends", "new_private_dispatches", "new_native_or_provider_requests")),
             "cold replay does not verify the exact original terminal group result")
    body_pin = sha256(done["body"].encode()).hexdigest()
    _require(mac["mission"] == ubuntu["mission"] == mission
             and mac["trigger_sha256"] == trigger_pin and mac["reply_sha256"] == reply_pin
             and mac["reply_body_sha256"] == ubuntu["body_hash"] == body_pin
             and mac["authenticated_start_projection_count"] == mac["original_reply_id_count"] == 1
             and mac["operator_redrives"] == 0 and ubuntu["ubuntu_native_reads"] == 2
             and ubuntu["ubuntu_gateway_start_ack"] == 1
             and all(mac[key] is True for key in ("native_parent_matches", "exact_test_goal_verified",
                     "exact_reply_body_verified", "sender_ubuntu_app_verified", "replying_mac_app_verified", "group_matches"))
             and ubuntu["native_parent_verified"] is True and ubuntu["ubuntu_native_start_and_reply_verified"] is True,
             "dual native readbacks do not bind the same original group start and reply")
    return trigger_pin, reply_pin, queued["seq"], delivered["seq"]


def _native_created_at(gateway, cold, trigger_pin):
    observed, = gateway["observed"]
    packet, envelope = json.loads(observed["packet"]), json.loads(observed["envelope"])
    message, header = envelope["event"]["message"], envelope["header"]
    created = message["create_time"]
    _require(observed["ready"] == 1 and _digest(envelope) == cold["native_callback_sha256"]
             and packet["message_id"] == observed["trigger"] == message["message_id"]
             and _digest(message["message_id"]) == trigger_pin and packet["chat_id"] == message["chat_id"]
             and packet["receiving_app_id"] == header["app_id"] and header["event_type"] == "im.message.receive_v1"
             and isinstance(created, str) and re.fullmatch(r"[1-9][0-9]{12}", created),
             "original gateway callback does not bind its native trigger and creation time")
    return int(created) * 1_000_000


def _native_request(release_args, proof):
    from private_investigation_history import record_key

    archive = Path(release_args["archive_root"]).resolve(strict=True)
    inventory = _read((release_args["inventory_path"], release_args["inventory_sha256"]))
    with ExitStack() as stack:
        db = _ledger(archive, release_args["candidate_ledger"], inventory, stack)
        (raw,), = db.execute(
            "SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
            (proof["child"], proof["revision"]),
        ).fetchall()
    primary = record_key(json.loads(raw)["proposal"]["primary_request_url"], stack_question=True)
    _require(primary.startswith(("gh:", "se:")), "signed revision has no stable original primary request")
    return sha256(primary.encode()).hexdigest()


def _window(label, refs, source, frozen, deployment, plan, release_args, release, resident):
    _require(refs["template"][1] == frozen["template_sha256"] and frozen["exact_start_count"] == 1,
             "field template or start count differs from the frozen launch")
    members = source["members_sha256"]
    _require(frozen["members"] == len(members) == len(set(members)) == source["first_page_count"]
             == source["candidate_worker_projected_members"] and _digest(members) == frozen["membership_sha256"]
             and source["http_response_receipt_sha256"] == frozen["exact_index_receipt_sha256"]
             and source["body_sha256"] == frozen["index_body_sha256"],
             "source membership differs from the frozen original window")
    template = _read(refs["template"])
    _runtime(_read(refs["runtime"]), deployment, template, plan, release, resident)
    shared, cold = _read(refs["shared"]), _read(refs["cold"])
    job, = shared["private_group_jobs"]
    contract = json.loads(job["contract"])
    prepared = dict(contract)
    prepared.pop("prior_demand_snapshot_v1", None)
    mission = frozen["mission"]
    _require(prepared == dict(template, mission=mission, goal=plan["original_marked_goal"]),
             "original group contract differs from its frozen window template")
    trigger, reply, queued, delivered = _original(shared, cold, _read(refs["mac"]), _read(refs["ubuntu"]), contract, mission)
    created_at = _native_created_at(_read(refs["gateway"]), cold, trigger)
    reply_at, = (row["recorded_at_ns"] for row in shared["journal"] if row["event"] == "private_group_reply_delivered")
    _require(type(reply_at) is int and created_at < reply_at, "original reply delivery time is unavailable or inconsistent")
    if resident is not None:
        queued_at, = (row["recorded_at_ns"] for row in shared["journal"] if row["event"] == "private_work_queued")
        _require(type(queued_at) is int and resident[2] < queued_at,
                 "original window was queued before the approved resident cutover")
    audit = _read(refs["audit"])
    _require((audit["window"], audit["mission"], audit["release"], audit["trigger_sha256"], audit["reply_sha256"])
             == (label, mission, release, trigger, reply),
             "source audit belongs to a different launch or original group message")
    package = release_args["package_sha256"]
    credit, = (item for item in audit["credited_packages"] if item["package_sha256"] == package)
    child, request = credit["child"], credit["request_sha256"]
    project, = (p for row in audit["rounds"] for p in row["projects"] if p["child"] == child)
    _require(project["identification"] == "primary_record" and project["previously_proposed"] is False
             and project["in_precommit_and_native"] is True and project["in_this_planner_projection"] is True
             and request in members and request == project["request_sha256"] and package in project["package_sha256"],
             "signed package is outside its actual scoped original demand")
    native, = (p for p in cold["independently_audited_projects"] if p["mission"] == child)
    proof = review_field_release(**dict(release_args, window_mission=mission, authorized_routes={}))
    _require(proof["verified"] is True and native["private_preflight"] is True
             and (proof["child"], proof["package_sha256"], proof["browser_receipt_sha256"])
             == (child, package, credit["browser_receipt_sha256"])
             and (proof["revision"], proof["developer"], proof["reviewer"])
             == (native["revision"], native["author"], native["reviewer"]),
             "sealed signed release did not independently pass the original demand")
    native_request = _native_request(release_args, proof)
    _require(native_request in members and native_request == request,
             "source audit attributes the signed original revision to a different primary request")
    return {"mission_sha256": _digest(mission), "trigger_sha256": trigger, "reply_sha256": reply,
            "child_sha256": _digest(child), "request_sha256": native_request, "package_sha256": package,
            "browser_receipt_sha256": proof["browser_receipt_sha256"]}, (queued, created_at), (delivered, reply_at)


def settle_pair(*, deployment, launch, source_preflight, windows, release_evidence, resident_evidence=None):
    """Verify retained A/B evidence using independently supplied (path, SHA-256) anchors.

    Window evidence uses the original template, authenticated runtime readback,
    shared native rows, raw native gateway rows, cold exporter, both Feishu
    readbacks, and source audit. Gateway proofs and signer continuity rely on
    the independently authenticated upstream evidence and its retained pins.
    The caller also supplies the original release-review arguments and already
    sealed annex for one exact package in each window.
    For a resident launch, supply the independent approvals, activated cutover
    receipts, original plan and source lock as retained file references.
    """
    try:
        intent, plan, source = map(_read, (deployment, launch, source_preflight))
        _require(plan["deployment_intent_sha256"] == deployment[1]
                 and plan["source_preflight_outcome_sha256"] == source_preflight[1]
                 and plan["controller_release"] == intent["controller_release"]
                 and plan["original_marked_goal_sha256"] == sha256(plan["original_marked_goal"].encode()).hexdigest()
                 and plan["order"] == ["A", "B"] and plan["maximum_starts"] == 2
                 and set(windows) == set(release_evidence) == {"A", "B"},
                 "field settlement differs from the sealed launch or deployment")
        _pinned_bytes(Path(field_review.__file__), plan["required_postterminal_observer_sha256"])
        _pinned_bytes(Path(field_score.__file__), plan["required_excerpt_scorer_sha256"])
        a, b = plan["windows"]
        _require((a["label"], b["label"], a["require_terminal_window"], b["require_terminal_window"])
                 == ("A", "B", None, "A"), "invalid frozen field window order")
        release, resident, transition_pins = plan["controller_release"], None, {}
        if resident_evidence is not None:
            from resident_pair_evidence import verify_resident_pair

            release, resident = verify_resident_pair(resident_evidence, plan, launch[1], intent, deployment[1])
            transition_pins = {"resident_transition_sha256": resident_evidence["transition"][1],
                               "cutover_settlement_sha256": resident_evidence["settled"][1]}
        results = {}
        for row in (a, b):
            label = row["label"]
            results[label] = _window(label, windows[label], source["windows"][label], row, intent, plan,
                                     release_evidence[label], release, resident)
        (first, _, reply_a), (second, start_b, _) = results["A"], results["B"]
        _require(reply_a[0] < start_b[0] and reply_a[1] < start_b[1],
                 "window B did not follow the original terminal reply in A")
        _require(all(first[key] != second[key] for key in ("mission_sha256", "child_sha256", "request_sha256",
                     "package_sha256"))
                 and len({row[key] for row in (first, second) for key in ("trigger_sha256", "reply_sha256")}) == 4,
                 "both field windows require distinct original messages, requests and signed products")
        return {"qualifying_deliveries": 2, "controller_release": release,
                "deployment_sha256": deployment[1], "launch_sha256": launch[1],
                "windows": {"A": first, "B": second}, **transition_pins}
    except (OSError, sqlite3.Error, KeyError, TypeError, AttributeError) as error:
        raise ValueError("missing or invalid independently anchored field settlement evidence") from error
