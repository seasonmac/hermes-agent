"""Map every frozen private work-item condition to independently executed Chrome assertions."""
import re

CAPABILITIES = {
    "artifact": "One self-contained responsive index.html with inline JS/CSS. Offline private Chrome, fresh profile per case.",
    "actions": ["fill a text field", "select a value", "click a visible control", "check a checkbox/radio"],
    "evidence": ["rendered text after an interaction", "input value after an interaction"],
    "unavailable": ["network and external services/credentials", "network reconnect or multi-device sync",
                    "directory/file pickers, real filesystem handles or persistent state across sessions",
                    "worker/service worker, media playback, file-size/bitrate or device measurements"],
    "scope": "An offline text/DOM simulation proves only that simulation. Source code or a label cannot prove an external effect.",
}
LEGACY_PROPOSE = """Choose a small useful first slice supported by the observed need and by private_qa_capabilities.
If only an unverifiable integration would solve the need, stop. Explicitly name the selected slice and deferred
features. In work_item.acceptance_conditions give one object per condition, each with condition (specific
behavior), input (literal fill/select value, or 'click'/'check' for a button/checkbox), expected (literal
visible result text or field value following that input). Keep examples compact and meaningful."""
LITERAL_EXAMPLE = """Put human instructions in condition. Use the actual browser operand strings in input and
expected. An unrelated serialization example is {"condition":"Show a label in uppercase","input":"qz","expected":"QZ"}.
The browser types the two characters qz and checks QZ. A full sentence is valid when it is itself the actual input/output.
For a click-only or check-only action, input is exactly "click" or "check". Choose your own real examples."""
PROPOSE = LEGACY_PROPOSE + "\n" + LITERAL_EXAMPLE
WITNESS = """For each supported condition, independently translate the frozen example into an executable witness
without selectors. Add action and assertion to its coverage object. Example:
{"condition":1,"supported":true,"method":"Fill the label and check the transformed field",
"action":{"op":"fill","value":"qz"},"assertion":{"op":"assert_value","value":"QZ"}}.
Allowed actions: fill/select with value, click/check without value. Assertions: assert_text with contains or
assert_value with value. The action operand and assertion operand must literally match the frozen input and expected.
If only prose describes either operand, report supported:false and HOLD; do not use the whole instruction as text
unless the user would actually type it or see it verbatim. Keep original work items immutable."""
ORDERED_INPUTS = """For a multi-action condition, replace the single input field with inputs, an ordered JSON array
of concrete browser actions in one case. Each action specifies op (fill/select with value, click/check without);
an optional selector fixes a specific control. Preserve duplicates and include intervening actions. Describe the
expected result as a literal showing the entire relevant outcome. When order matters, choose input records in an
order different from the expected output so that leaving the records unchanged would fail the assertion.
Unrelated serialization example: {"condition":"Keep entry order","inputs":[{"op":"fill","value":"B"},
{"op":"click"},{"op":"fill","value":"A"},{"op":"click"}],"expected":"B, A"}."""
ORDERED_REVIEW = """For each condition using inputs, emit actions (the same ordered list) instead of action.
Ensure the chosen inputs and final assertion distinguish the required behavior. No other state-changing
action may intervene between that sequence and its assertion; independent cases do not share browser state."""
ADMISSION = """Also return coverage: one {condition:1-based integer, supported:boolean, method:string}
for each frozen acceptance condition. Check the actual user benefit, required dependencies and whether the
example and expected value exercise the requirement using only private_qa_capabilities. If conditions
are missing, or a required outcome is only a UI simulation of an unavailable effect, choose HOLD. Keep method concise."""
PEER = """Design independent cases covering every frozen acceptance condition. For each, actually exercise
its input and assert exactly its expected literal via assert_text/contains or assert_value/value (or
assert_text_exact if supported). Inspect implementation only to find controls. Include boundary checks."""
FINAL = """Also return coverage: one {condition:1-based integer, assertion:string, reason:string} per frozen
condition. Cite an assertion ID from observed_peer_assertions whose preceding inputs, measured result and
semantics actually verify that condition. A missing observation or a simulated external effect is unverified:
use assertion 'unverified', explain why and return HOLD. Keep reason per condition short."""


def _conditions(work):
    value = work.get("acceptance_conditions")
    return value if isinstance(value, list) and value else [None]


def _nonempty(text):
    return isinstance(text, str) and bool(text.strip())


def _ordered_actions(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 29:
        return False
    for step in value:
        if not isinstance(step, dict):
            return False
        op = step.get("op")
        fields = {"op"}
        if "selector" in step:
            if not _nonempty(step["selector"]) or len(step["selector"]) > 240:
                return False
            fields.add("selector")
        if op in ("fill", "select"):
            fields.add("value")
            if not isinstance(step.get("value"), str) or len(step["value"]) > 1024:
                return False
        elif op not in ("click", "check"):
            return False
        if set(step) != fields:
            return False
    return True


def _valid_condition(item, *, ordered_inputs=False):
    if not isinstance(item, dict) or not all(_nonempty(item.get(k)) for k in ("condition", "expected")):
        return False
    if ordered_inputs and "inputs" in item:
        return "input" not in item and _ordered_actions(item["inputs"])
    return _nonempty(item.get("input"))


def _responses(vote):
    indexed = {}
    rows = vote.get("coverage")
    for answer in rows if isinstance(rows, list) else []:
        if isinstance(answer, dict) and type(answer.get("condition")) is int:
            i = answer["condition"]
            indexed[i] = answer if i not in indexed else {}
    return indexed


def witness_assertion(assertion, *, text_alias):
    """Decode the optional preflight spelling without altering the recorded native vote or browser DSL."""
    if text_alias and isinstance(assertion, dict) and assertion.get("op") == "assert_text":
        if set(assertion) == {"op", "value"} or (
                set(assertion) == {"op", "contains", "value"} and assertion["contains"] == assertion["value"]):
            return {"op": "assert_text", "contains": assertion["value"]}
    return assertion


def _literal_witness(item, row, *, text_alias, ordered_inputs):
    action = row.get("action")
    assertion = witness_assertion(row.get("assertion"), text_alias=text_alias)
    if not isinstance(assertion, dict):
        return False
    if ordered_inputs and "inputs" in item:
        input_ok = "action" not in row and row.get("actions") == item["inputs"]
    elif isinstance(action, dict):
        op = action.get("op")
        if op in ("fill", "select"):
            input_ok = set(action) == {"op", "value"} and action["value"] == item["input"]
        else:
            input_ok = op in ("click", "check") and set(action) == {"op"} and op == item["input"]
        if ordered_inputs and "actions" in row:
            input_ok = False
    else:
        return False
    check = assertion.get("op")
    field = "contains" if check == "assert_text" else "value"
    return (input_ok and check in ("assert_text", "assert_value") and set(assertion) == {"op", field}
            and assertion[field] == item["expected"])


def assess_admission(work, vote, *, literal_examples=False, text_alias=False, ordered_inputs=False,
                     file_enabled=False, office_enabled=False, office_tools=None):
    indexed = _responses(vote)
    missing = []
    for i, item in enumerate(_conditions(work), 1):
        row = indexed.get(i, {})
        if isinstance(item, dict) and (item.get("file_io") is True or (office_enabled and "office_formats" in item)):
            examples_valid = isinstance(item.get("input"), str) and item["input"] != "" and isinstance(item.get("expected"), str)
            if "office_formats" in item:
                examples_valid = False
                if office_enabled:
                    from private_office_acceptance import examples
                    try:
                        examples_valid = bool(examples(item, tools=office_tools))
                    except (ValueError, RecursionError):
                        pass
            if not (
                file_enabled and _nonempty(item.get("condition"))
                and examples_valid and row.get("supported") is True
                and _nonempty(row.get("method")) and set(row) == {"condition", "supported", "method"}
            ):
                missing.append(i)
            continue
        if not (_valid_condition(item, ordered_inputs=ordered_inputs) and row.get("supported") is True and _nonempty(row.get("method"))
                and (not literal_examples or _literal_witness(item, row, text_alias=text_alias, ordered_inputs=ordered_inputs))):
            missing.append(i)
    return {"coverage": vote.get("coverage"), "missing": missing}


def assertion_catalog(peer, *, literal_examples=False, ordered_inputs=False):
    catalog = {}
    for i, case in enumerate(peer.get("cases", [peer]), 1):
        proof = case["browser_evidence"]
        if proof["status"] != "passed" or not re.fullmatch("[0-9a-f]{64}", proof["receipt_sha256"]):
            continue
        inputs = []
        actions = []
        executed = []
        for j, row in enumerate(proof["steps"], 1):
            if row["passed"] is not True:
                break
            step = row["step"]
            op = step["op"]
            if op in ("fill", "select", "click", "check"):
                inputs.append(step.get("value", op))
                actions.append({k:v for k,v in step.items() if k != "selector"})
                if ordered_inputs:
                    executed.append(step)
            elif op in ("assert_value", "assert_text", "assert_text_exact") and inputs and row["observed"].get("matched") is True:
                catalog[f"{i}.{j}"] = {"inputs": list(dict.fromkeys(inputs)), "assertion": step,
                                      "receipt_sha256": proof["receipt_sha256"]}
                if literal_examples:
                    catalog[f"{i}.{j}"]["actions"] = list(actions)
                if ordered_inputs:
                    catalog[f"{i}.{j}"]["ordered_actions"] = list(executed)
    return catalog


def assess_release(work, vote, catalog, *, examples=None, file_qa=None, file_enabled=False):
    indexed = _responses(vote)
    missing = []
    used = set()
    for i, item in enumerate(_conditions(work), 1):
        row = indexed.get(i, {})
        ref = row.get("assertion")
        if isinstance(item, dict) and item.get("file_io") is True:
            from private_file_acceptance import qualified_case

            if (
                not file_enabled or not isinstance(ref, str) or not ref.startswith("file:")
                or not qualified_case(file_qa, ref.removeprefix("file:"), i)
                or ref in used or not _nonempty(row.get("reason"))
            ):
                missing.append(i)
            else:
                used.add(ref)
            continue
        observed = catalog.get(ref, {}) if isinstance(ref, str) else {}
        step = observed.get("assertion", {})
        witness = examples.get(str(i), {}) if examples is not None else {}
        ordered = "actions" in witness
        if ordered:
            needed = witness["actions"]
            actual = observed.get("ordered_actions", [])
            matches_input = (_valid_condition(item, ordered_inputs=True) and item.get("inputs") == needed
                             and len(actual) >= len(needed) and all(
                                 all(actual_step.get(k) == v for k, v in required.items())
                                 for required, actual_step in zip(needed, actual[-len(needed):])
                             ))
        else:
            matches_input = (_valid_condition(item) and item["input"] in observed.get("inputs", []) and
                             (examples is None or witness.get("action") in observed.get("actions", [])))
        matches_assertion = examples is None or witness.get("assertion") == {k:v for k,v in step.items() if k != "selector"}
        if (not matches_input or not matches_assertion or not observed or ref in used or not _nonempty(row.get("reason"))
                or item["expected"] != step.get("contains", step.get("value"))):
            missing.append(i)
        else:
            used.add(ref)
    return {"coverage": vote.get("coverage"), "missing": missing}


def enhance(step, payload, *, literal_examples=True, text_alias=True, ordered_inputs=False, selector_contract=False):
    if step in ("plan", "proposal", "proposal-revision"):
        instruction = (PROPOSE if literal_examples else LEGACY_PROPOSE) if step != "plan" else (
            "The research worker may propose a useful independently testable first slice within private_qa_capabilities.")
    elif step == "independent-review":
        single_witness = WITNESS
        if selector_contract and ordered_inputs:
            single_witness = WITNESS.replace("without selectors.", "without selectors for single-input conditions.")
        instruction = ADMISSION + ("\n" + single_witness if literal_examples else "")
        if literal_examples and text_alias:
            instruction += (
                " In this admission witness only, assert_text accepts value as an alias for contains; use contains "
                "in executed browser steps. For a requirement that changes state, explain what observable differs "
                "before and after the action. An unchanged identifier or title alone cannot show that its status "
                "changed. Mark an indistinguishable outcome unsupported and return HOLD."
            )
    elif step.startswith("peer-browser-"):
        instruction = PEER
        if "admission_examples" in payload:
            instruction += " Use the approved action and assertion operations and their literal operands in admission_examples."
    elif step.startswith("release-review"):
        instruction = FINAL
    else:
        return payload
    if ordered_inputs and step in ("proposal", "proposal-revision", "independent-review"):
        instruction += "\n" + (ORDERED_REVIEW if step == "independent-review" else ORDERED_INPUTS)
    if ordered_inputs and step.startswith("peer-browser-"):
        instruction += " For an actions list execute every action in the admitted order, including duplicates, in a single case."
    packet = dict(payload, private_qa_capabilities=CAPABILITIES,
                  response_contract=payload["response_contract"] + "\n" + instruction)
    if literal_examples and step in ("proposal", "proposal-revision", "independent-review"):
        packet["private_literal_examples_v1"] = True
    if ordered_inputs and step == "independent-review":
        packet["private_ordered_inputs_v1"] = True
        if selector_contract:
            work = payload["review_packet"]["proposal"]["work_item"]
            packet["frozen_ordered_actions"] = {
                str(i): item["inputs"] for i, item in enumerate(_conditions(work), 1)
                if isinstance(item, dict) and "inputs" in item
            }
            packet["response_contract"] += (
                " For each supported condition in frozen_ordered_actions, copy that exact array into actions, "
                "including every selector and repeated action. The single-input rule applies only to action. "
                "Determine independently whether the sequence actually proves the condition; return HOLD otherwise."
            )
    if step == "independent-review" and literal_examples and text_alias:
        packet["private_text_witness_alias_v1"] = True
    if step == "independent-review" or step.startswith("release-review"):
        key = "revision" if step == "independent-review" else "candidate_sha256"
        packet["worker_limits"] = dict(max_reads=0, max_turns=2, final_shapes=[[key, "verdict", "reason", "coverage"]])
    return packet


def enroll_revision(kernel, mission, revision, *, demand_alignment=False):
    """Protect this revision in the shared ledger before any reviewer can issue a decision."""
    with kernel.store.transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS private_admission_checks (
                   revision TEXT PRIMARY KEY REFERENCES native_review_revisions(revision),
                   mission TEXT NOT NULL REFERENCES missions(id), attempt TEXT REFERENCES attempts(id),
                   outcome TEXT NOT NULL CHECK(outcome IN ('pending','verified','blocked')))""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS private_require_coverage_to_decide
                   BEFORE INSERT ON native_review_decisions
                   WHEN json_extract(NEW.body,'$.verdict')='PASS' AND EXISTS (
                     SELECT 1 FROM private_admission_checks WHERE revision=NEW.revision AND
                       (outcome!='verified' OR attempt IS NOT json_extract(NEW.body,'$.review_attempt')))
                   BEGIN SELECT RAISE(ABORT,'private admission coverage required'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS private_require_coverage_to_start
                   BEFORE INSERT ON native_review_starts WHEN EXISTS (
                     SELECT 1 FROM native_review_decisions d JOIN private_admission_checks c ON c.revision=d.revision
                     WHERE d.decision_id=NEW.decision_id AND
                       (c.outcome!='verified' OR c.attempt IS NOT json_extract(d.body,'$.review_attempt')))
                   BEGIN SELECT RAISE(ABORT,'private admission coverage required'); END""")
        db.execute("""CREATE TABLE IF NOT EXISTS private_release_checks (
                   candidate TEXT PRIMARY KEY REFERENCES release_candidates(sha256),
                   attempt TEXT NOT NULL REFERENCES attempts(id), outcome TEXT NOT NULL CHECK(outcome IN ('verified','blocked')))""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS private_require_coverage_to_accept
                   BEFORE INSERT ON release_acceptance WHEN json_extract(NEW.decision,'$.verdict')='PASS'
                   AND EXISTS (SELECT 1 FROM release_candidates c JOIN private_admission_checks a ON a.revision=c.revision
                               WHERE c.sha256=NEW.candidate)
                   AND NOT EXISTS (SELECT 1 FROM private_release_checks WHERE candidate=NEW.candidate
                                   AND attempt=NEW.attempt AND outcome='verified')
                   BEGIN SELECT RAISE(ABORT,'private release coverage required'); END""")
        if demand_alignment:
            from collab_runtime.store import record
            from private_demand_alignment import FLAG, enrolled
            if not enrolled(db, mission, revision):
                record(db, mission, FLAG, revision)
        db.execute("INSERT OR IGNORE INTO private_admission_checks VALUES (?,?,NULL,'pending')", (revision, mission))


def _coverage_evidence(db, mission, revision, attempt, *, initial=False):
    import json
    from collab_runtime.native_review import _terminal

    row = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=? AND "
                     "version=(SELECT max(version) FROM native_review_revisions WHERE mission=?)",
                     (mission, revision, mission)).fetchone()
    from private_empty_review_retry import verify_vote_source
    verify_vote_source(db, mission, attempt)
    actor, vote, payload = _terminal(db, mission, attempt)
    if not row:
        raise ValueError("current frozen private revision required")
    frozen = json.loads(row[0])
    if (not isinstance(payload.get("private_qa_capabilities"), dict) or payload.get("review_packet") != frozen
            or actor["agent"] == frozen["author"]["agent"]
            or (actor["authority"], actor["session"]) == (frozen["author"]["authority"], frozen["author"]["session"])
            or vote.get("revision") != revision
            or vote.get("verdict") != "PASS" or not _nonempty(vote.get("reason"))):
        raise ValueError("independent native coverage vote does not match its frozen input")
    from private_demand_alignment import enrolled, recorded_admission
    demand = recorded_admission(db, mission, frozen, payload, vote, attempt) if enrolled(db, mission, revision) else None
    work = frozen["proposal"]["work_item"]
    office_enabled = payload.get("private_office_acceptance_v1") is True
    tools = None
    if office_enabled:
        from private_file_acceptance import office_admission_tools
        tools = office_admission_tools(db, mission, revision, attempt, work, payload, initial=initial)
    proof = assess_admission(work, vote, literal_examples=payload.get("private_literal_examples_v1") is True,
                             text_alias=payload.get("private_text_witness_alias_v1") is True,
                             ordered_inputs=payload.get("private_ordered_inputs_v1") is True,
                             file_enabled=payload.get("private_file_acceptance_v1") is True,
                             office_enabled=office_enabled, office_tools=tools)
    if demand is not None:
        proof["demand_alignment"] = demand
    return frozen, {"attempt": attempt, "reviewer": actor["agent"], "native_id": actor["native_id"], "vote": vote}, proof


def incomplete(proof):
    return bool(proof["missing"]) or proof.get("demand_alignment", {}).get("verified") is False


def blocked_admission(db, mission, revision):
    """Reconstruct a blocked return directly from the frozen revision and completed native review."""
    row = db.execute("SELECT attempt FROM private_admission_checks WHERE mission=? AND revision=? AND outcome='blocked'",
                     (mission, revision)).fetchone()
    if not row:
        raise ValueError("missing recorded private coverage block")
    packet, raw, proof = _coverage_evidence(db, mission, revision, row[0])
    if (not incomplete(proof) or db.execute("SELECT 1 FROM native_review_decisions WHERE revision=?", (revision,)).fetchone()
            or db.execute("SELECT 1 FROM native_development_attempts WHERE mission=?", (mission,)).fetchone()):
        raise ValueError("coverage block conflicts with a decision, development, or native evidence")
    proposal = packet["proposal"]
    return dict(mission=mission, proposal=proposal["proposal"], criteria=proposal["criteria"], sources=packet["sources"],
                revision=revision, raw_review=raw, admission_coverage=proof, development_starts=0,
                release_blocked="unverified_development_conditions")


def check_native_admission(kernel, mission, revision, attempt):
    from collab_runtime.store import record
    with kernel.store.transaction() as db:
        old = db.execute("SELECT attempt,outcome FROM private_admission_checks WHERE mission=? AND revision=?",
                         (mission, revision)).fetchone()
        if not old or (old[1] != "pending" and old[0] != attempt):
            raise ValueError("private coverage check changed after recording")
        _, _, proof = _coverage_evidence(db, mission, revision, attempt, initial=old[1] == "pending")
        outcome = "blocked" if incomplete(proof) else "verified"
        if old[1] != "pending" and old[1] != outcome:
            raise ValueError("private coverage check changed after recording")
        if old[1] == "pending":
            db.execute("UPDATE private_admission_checks SET attempt=?,outcome=? WHERE revision=?", (attempt, outcome, revision))
            record(db, mission, "private_development_coverage_checked", attempt,
                   revision=revision, outcome=outcome, missing=proof["missing"])
        return proof, blocked_admission(db, mission, revision) if incomplete(proof) else None


def frozen_examples(db, mission, revision):
    from collab_runtime.native_review import _terminal
    row = db.execute("SELECT json_extract(body,'$.review_attempt') FROM native_review_decisions "
                     "WHERE mission=? AND revision=?", (mission, revision)).fetchone()
    if not row:
        raise ValueError("missing frozen development decision")
    _, vote, payload = _terminal(db, mission, row[0])
    if payload.get("private_literal_examples_v1") is not True:
        return None
    alias = payload.get("private_text_witness_alias_v1") is True
    examples = {}
    file_ids = []
    if payload.get("private_file_acceptance_v1") is True:
        from private_file_acceptance import condition_ids
        file_ids = condition_ids(payload["review_packet"]["proposal"]["work_item"])
    for i, r in _responses(vote).items():
        if i in file_ids:
            continue
        field = "actions" if payload.get("private_ordered_inputs_v1") is True and "actions" in r else "action"
        examples[str(i)] = {field: r[field], "assertion": witness_assertion(r["assertion"], text_alias=alias)}
    return examples


def observed_assertions(peer, examples):
    ordered = any("actions" in witness for witness in (examples or {}).values())
    return assertion_catalog(peer, literal_examples=examples is not None, ordered_inputs=ordered)


def release_evidence(state, db, mission, checksum, attempt):
    import json
    from collab_runtime.native_review import _terminal
    from private_peer_browser import verify_peer_pass
    candidate = db.execute("SELECT * FROM release_candidates WHERE mission=? AND sha256=?", (mission, checksum)).fetchone()
    actor, vote, payload = _terminal(db, mission, attempt)
    row = db.execute("SELECT packet FROM native_review_revisions WHERE mission=? AND revision=?",
                     (mission, candidate["revision"])).fetchone()
    work = json.loads(row[0])["proposal"]["work_item"]
    peer = payload["independent_browser"]
    examples = frozen_examples(db, mission, candidate["revision"])
    catalog = observed_assertions(peer, examples)
    if (payload.get("admission_examples") != examples or actor["agent"] == candidate["developer"] or payload["work_item"] != work
            or vote.get("verdict") != "PASS" or vote.get("candidate_sha256") != checksum
            or payload["release_candidate"] != checksum or payload["observed_peer_assertions"] != catalog):
        raise ValueError("independent release vote must match the frozen candidate and executed checks")
    build = db.execute("SELECT result FROM steps WHERE mission=? AND result_attempt=?",
                       (mission, candidate["attempt"])).fetchone()
    verify_peer_pass(state, db, mission, candidate, peer, json.loads(build[0])["sha256"])
    from private_demand_alignment import assess_native_release
    from private_file_acceptance import is_enrolled, verify_release

    file_enrolled = is_enrolled(db, mission, candidate["revision"])
    file_qa = verify_release(db, mission, checksum, attempt) if file_enrolled else None
    assessment = assess_release(work, vote, catalog, examples=examples, file_qa=file_qa, file_enabled=file_enrolled)
    if file_qa is not None:
        assessment["file_evidence"] = file_qa
    assess_native_release(db, mission, candidate["revision"], attempt, payload, vote, peer, assessment, file_qa=file_qa)
    return assessment


def check_native_release(run, mission, checksum, attempt):
    from collab_runtime.store import record
    with run.kernel.store.transaction() as db:
        assessment = release_evidence(run.state, db, mission, checksum, attempt)
        outcome = "blocked" if incomplete(assessment) else "verified"
        old = db.execute("SELECT attempt,outcome FROM private_release_checks WHERE candidate=?", (checksum,)).fetchone()
        if old and tuple(old) != (attempt, outcome):
            raise ValueError("private release coverage changed after recording")
        if not old:
            db.execute("INSERT INTO private_release_checks VALUES (?,?,?)", (checksum, attempt, outcome))
            record(db, mission, "private_release_coverage_checked", attempt,
                   candidate=checksum, outcome=outcome, missing=assessment["missing"])
        if outcome == "verified" and "file_evidence" in assessment:
            from private_file_acceptance import record_release
            record_release(db, checksum, attempt, assessment["file_evidence"])
        return assessment
