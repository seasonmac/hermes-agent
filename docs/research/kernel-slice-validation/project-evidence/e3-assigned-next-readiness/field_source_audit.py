"""Join retained E3 source bytes, the original planner and independent release QA."""

from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from urllib.parse import urlsplit

from field_review import review_field_release
from field_score import _ledger, _pinned_bytes, _rendered_excerpt, _window_ledgers
from pair_settlement import _digest, _read, _require, _runtime


def _pin(raw):
    return sha256(raw).hexdigest()


def _request(url):
    from private_investigation_history import record_key

    parsed = urlsplit(url)
    _require(parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443),
             "invalid original primary record URL")
    key = record_key(url, stack_question=True)
    _require(re.fullmatch(r"gh:[^/:]+/[^/:]+:[0-9]+|se:softwarerecs:[0-9]+", key),
             "invalid original primary record")
    return key


def _members(raw, label):
    body = json.loads(raw)
    rows = body["items"]
    _require(isinstance(rows, list) and not body.get("incomplete_results") and len(rows) <= 6,
             "incomplete first-page source capture")
    keys = [_request(row["html_url" if label == "A" else "link"]) for row in rows]
    prefix = "gh:" if label == "A" else "se:"
    _require(all(key.startswith(prefix) for key in keys) and len(keys) == len(set(keys)),
             "wrong or duplicate source members in the first page")
    return [_pin(key.encode()) for key in keys]


def _cold(cold):
    _require(cold["authenticated_seed_count"] == cold["final_group_reply_count"] == cold["private_plan_admissions"] == 1
             and cold["operator_redrives"] == [] and cold["cold_replay"]["same_sql_dump"] is True
             and all(cold["cold_replay"][key] == 0 for key in
                     ("new_group_sends", "new_private_dispatches", "new_native_or_provider_requests")),
             "source credit requires the original cold terminal export")


def _frozen_members(original, source, frozen, index, label):
    members = source["members_sha256"]
    _require(frozen["membership_sha256"] == _digest(members)
             and frozen["members"] == len(members) == len(set(members)) == source["first_page_count"]
             == source["candidate_worker_projected_members"] == 6
             and frozen["exact_index_receipt_sha256"] == source["http_response_receipt_sha256"]
             and frozen["index_body_sha256"] == source["body_sha256"], "original first-page source seal differs")
    raw = _pinned_bytes(Path(original["frozen_index"]), source["body_sha256"])
    get = _read((original["frozen_get"], source["http_response_receipt_sha256"]))
    _require(get == {"requested_url": index, "final_url": index, "status": 200, "truncated": False,
                     "body_sha256": source["body_sha256"]}
             and len(raw) == source["bytes"] and _members(raw, label) == members,
             "exact frozen first-page HTTP response differs from the original admission")
    return set(members)


def _prior_primary(reference, preflight):
    history_path, history_pin = reference
    prior = json.loads(_pinned_bytes(Path(history_path), history_pin))
    _require(isinstance(prior, list) and all(isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin) for pin in prior)
             and len(prior) == len(set(prior)) == preflight["prior_primary_exclusions"]
             and _pin("\n".join(sorted(prior)).encode()) == preflight["prior_primary_set_sha256"],
             "prior primary identity set differs from the preflight seal")
    return set(prior)


def _scope(original, label, cold):
    deployment, launch, preflight = (_read(original[key]) for key in ("deployment", "launch", "source_preflight"))
    frozen, = (row for row in launch["windows"] if row["label"] == label)
    _require(launch["deployment_intent_sha256"] == original["deployment"][1]
             and launch["source_preflight_outcome_sha256"] == original["source_preflight"][1]
             and launch["controller_release"] == deployment["controller_release"]
             and launch["original_marked_goal_sha256"] == _pin(launch["original_marked_goal"].encode())
             and launch["order"] == ["A", "B"] and launch["maximum_starts"] == 2
             and [(row["label"], row["require_terminal_window"]) for row in launch["windows"]]
             == [("A", None), ("B", "A")]
             and preflight["provided_archived_capture_preflight_passed"] is True
             and preflight["fresh_member_non_overlap_verified"] is True
             and frozen["mission"] == cold["mission"] and frozen["template_sha256"] == original["template"][1]
             and frozen["exact_start_count"] == 1, "original field scope differs")
    release, resident = launch["controller_release"], None
    if original.get("resident_evidence") is not None:
        from resident_pair_evidence import verify_resident_pair

        release, resident = verify_resident_pair(original["resident_evidence"], launch, original["launch"][1],
                                                 deployment, original["deployment"][1])
    template = _read(original["template"])
    _runtime(_read(original["runtime"]), deployment, template, launch, release, resident)
    index, = (channel["url"] for channel in template["public_request_channels"])
    members = _frozen_members(original, preflight["windows"][label], frozen, index, label)
    return launch, template, release, members, _prior_primary(original["prior_primary"], preflight), index


def _archived(root, inventory, name):
    relative = PurePosixPath(name)
    _require(not relative.is_absolute() and ".." not in relative.parts
             and (root / relative).resolve().is_relative_to(root), "original source evidence is outside its archive")
    return _read((root / relative, inventory[name]))


def _rounds(cold, archive):
    root = Path(archive["archive_root"]).resolve(strict=True)
    inventory = _read((archive["inventory_path"], archive["inventory_sha256"]))
    mission = cold["mission"]
    ledgers = _window_ledgers(root, inventory, mission)
    facts = {row["mission"]: row["ledger_facts_sha256"] for row in cold["audited_round_summaries"]}
    records = []
    for ordinal, ref in enumerate(cold["group_rounds"]["results"]):
        folder = mission if ordinal == 0 else f"{mission}/opportunity-round-{ordinal}"
        expected = mission if ordinal == 0 else f"{mission}.r{ordinal}"
        _require(f"{folder}/mission.sqlite" in ledgers, "missing original round ledger")
        record = _archived(root, inventory, f"{folder}/group-round-result.json")
        fact = _digest(record["ledger_facts"]) if "ledger_facts" in record else None
        _require(ref == {"mission": expected, "sha256": _digest(record)} and record["mission"] == expected
                 and facts.pop(expected, None) == fact, "round differs from the original audited cold export")
        records.append((folder, record))
    _require(records and not facts, "missing cold-audited round")
    return root, inventory, records


def _proposal_pins(records):
    return {
        _pin(key.encode())
        for _, record in records for project in record["proposals"]
        if (key := (project.get("investigation") or {}).get("primary_record"))
    }


def _planner_receipt(template, root, inventory, folder, record, index, stack):
    from private_mission_transport import submission_receipt_digest, validate_receipt

    lineage = record["planning_observations"]
    attempt = lineage["plan_attempt"]
    config = _archived(root, inventory, f"{folder}/contract.json")
    db = _ledger(root, f"{folder}/mission.sqlite", inventory, stack)
    (binding, payload, payload_pin, native, state, node, actor, session), = db.execute(
        """SELECT a.binding,a.payload,a.payload_hash,a.native_id,a.state,b.node,b.agent,b.native_target
           FROM attempts a JOIN bindings b ON b.id=a.binding
           WHERE a.mission=? AND a.id=? AND a.step='plan'""", (record["mission"], attempt),
    ).fetchall()
    packet = {"mission": record["mission"], "attempt": attempt, "binding": binding, "payload": json.loads(payload)}
    route = config["nodes"][node]
    receipt = _archived(root, inventory, f"{folder}/receipts/{_digest(attempt)}.json")
    validate_receipt(route, packet, receipt)
    _require(config["mission"] == lineage["mission"] == record["mission"] and config["planner_research"] is True
             and node == actor == config["lead"] and packet["payload"]["public_request_channels"] == config["public_request_channels"]
             and [channel["url"] for channel in config["public_request_channels"]] == [index]
             and route == template["nodes"][node]
             and payload_pin == _digest(packet["payload"]) and session == receipt["session_id"]
             and native == receipt["native_id"] == lineage["native_turn"]
             and state in ("completed", "failed") and state == receipt["status"]
             and receipt["mode"] == "public_research" and lineage["receipt_sha256"] == submission_receipt_digest(receipt),
             "planner read differs from its frozen native role, route or attempt")
    return lineage, route, receipt


def _planner_index(original, template, root, inventory, folder, record, index, label, stack):
    from native_mission_worker import GITHUB_FROZEN_ISSUE_INDEX, INDEX_VIEW_CHARS

    lineage, route, receipt = _planner_receipt(template, root, inventory, folder, record, index, stack)
    attempt = lineage["plan_attempt"]
    presentation = GITHUB_FROZEN_ISSUE_INDEX if label == "A" else "stackexchange_question_index"
    expected = PurePosixPath(route["state"]) / _digest([record["mission"], attempt]) / "excerpts"
    url_key = "html_url" if label == "A" else "question_url"
    keys = ("requested_url", "url", "status", "sha256", "bytes", "truncated", "error")
    native_members, projected = set(), set()
    for view, cap in zip(lineage["captures"], receipt["captures"], strict=True):
        _require(all(view.get(key) == cap.get(key) for key in keys),
                 "verified planning handoff differs from the actual source receipt")
        if not (cap.get("url") == cap.get("requested_url") == index
                and cap.get("status") == 200 and cap.get("truncated") is False):
            continue
        pin = cap["sha256"]
        _require(isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin),
                 "native discovery index has no capture digest")
        raw = _pinned_bytes(Path(original["native_indexes"]) / pin, pin)
        _require(len(raw) == cap["bytes"] and cap["presentation"] == presentation
                 and cap["path"] == str(expected.parent / "captures" / pin),
                 "native discovery index has no complete original renderer receipt")
        native_page = set(_members(raw, label))
        rendered = _rendered_excerpt(cap, Path(original["planner_excerpts"]), expected, INDEX_VIEW_CHARS, None)
        projection = json.loads(rendered)
        column = projection["columns"].index(url_key)
        visible = {_pin(_request(row[column]).encode()) for row in projection["rows"]}
        _require(visible <= native_page, "original planner projection contains an off-page identity")
        native_members.update(native_page)
        projected.update(visible)
    return native_members, projected


def _firsthand(root, inventory, release, proof, stack):
    db = _ledger(root, release["candidate_ledger"], inventory, stack)
    (saved,), = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
                          (proof["child"], proof["revision"])).fetchall()
    packet = json.loads(saved)
    primary = _request(packet["proposal"]["primary_request_url"])
    sources = []
    for source in packet["sources"]:
        try:
            if _request(source["url"]) == primary:
                sources.append(source)
        except ValueError:
            continue  # Supporting sources can use other endpoints.
    _require(bool(sources), "verified revision has no original firsthand source")
    for source in sources:
        pin = source["sha256"]
        blob = db.execute("SELECT bytes FROM native_review_sources WHERE sha256=?", (pin,)).fetchone()
        _require(blob and isinstance(blob[0], bytes) and _pin(blob[0]) == pin,
                 "original firsthand source differs from its reviewed bytes")
    return primary, _pin(primary.encode())


def _release_in_round(terminal, release, records):
    proof = review_field_release(**dict(release, window_mission=terminal["mission"], authorized_routes={}))
    _require(proof["verified"] is True and proof["package_sha256"] == release["package_sha256"]
             and re.fullmatch(r"[0-9a-f]{64}", proof["browser_receipt_sha256"]),
             "original demand did not independently verify the package")
    child = proof["child"]
    native, = (project for project in terminal["independently_audited_projects"] if project["mission"] == child)
    _require(native["private_preflight"] is True and (native["revision"], native["author"], native["reviewer"])
             == (proof["revision"], proof["developer"], proof["reviewer"]),
             "private release differs from the independent native project")
    match, = ((pos, project) for pos, (_, record) in enumerate(records)
              for project in record["proposals"] if project["child"] == child)
    selected, project = match
    return proof, selected, project


def audit_source_window(*, label, cold, original=None):
    """Produce pair-settlement input using retained evidence only.

    One exact signed release is scored per call. Positive credit needs the
    private cold export, original archive and offline release-review arguments,
    prior primary digest set, frozen GET bytes, and receipt-addressed annexes
    for the extra planner bodies and model-visible excerpts. B also consumes
    A's independent original cold export and role archive to rule out repeats.
    """
    try:
        terminal = _read(cold)
        _require(label in {"A", "B"}, "invalid original field window")
        _cold(terminal)
        result = dict(window=label, mission=terminal["mission"], trigger_sha256=terminal["group_trigger_sha256"],
                      reply_sha256=terminal["final_group_reply_sha256"], credited_packages=[], rounds=[])
        projects = terminal["independently_audited_projects"]
        if original is None and not any(p["private_preflight"] is True for p in projects):
            return dict(result, scope="no_native_private_preflight")
        _require(original is not None, "positive credit requires sealed original field source evidence")
        launch, template, running, members, prior, index = _scope(original, label, terminal)
        release = original["release"]
        root, inventory, records = _rounds(terminal, release)
        contract = _archived(root, inventory, f"{terminal['mission']}/contract.json")
        scoped = dict(contract)
        scoped.pop("prior_demand_snapshot_v1", None)
        _require(scoped == dict(template, mission=terminal["mission"], goal=launch["original_marked_goal"])
                 and _digest(contract) == terminal["contract_sha256"],
                 "original source contract differs from the frozen window")
        if label == "B":
            previous = original["previous_window"]
            prior_cold = _read(previous["cold"])
            _cold(prior_cold)
            a, = (row for row in launch["windows"] if row["label"] == "A")
            _require(prior_cold["mission"] == a["mission"], "B is missing the previous original A window")
            prior.update(_proposal_pins(_rounds(prior_cold, previous)[2]))
        proof, selected, project = _release_in_round(terminal, release, records)
        prior.update(_proposal_pins(records[:selected]))
        folder, record = records[selected]
        with ExitStack() as stack:
            primary, request = _firsthand(root, inventory, release, proof, stack)
            native_members, projection = _planner_index(
                original, template, root, inventory, folder, record, index, label, stack,
            )
        ledger = project["ledger"]
        _require((project.get("investigation") or {}).get("primary_record") == primary
                 and proof["package_sha256"] in ledger["package_sha256"] and ledger["private_preflight"] == "passed"
                 and "ledger_facts" in record, "original primary record or package differs from its audited round")
        _require(request not in prior, "original demand was previously proposed")
        _require(request in members & native_members & projection, "demand is outside the original planner projection or frozen members")
        credit = {key: proof[key] for key in ("child", "package_sha256", "browser_receipt_sha256")}
        entry = dict(child=proof["child"], request_sha256=request, identification="primary_record",
                     in_precommit_and_native=True, in_this_planner_projection=True, previously_proposed=False,
                     package_sha256=ledger["package_sha256"])
        return dict(result, release=running, credited_packages=[dict(credit, request_sha256=request)],
                    rounds=[dict(mission=record["mission"], projects=[entry])])
    except (OSError, sqlite3.Error, KeyError, TypeError, AttributeError, IndexError) as error:
        raise ValueError("missing or invalid sealed original source evidence") from error
