"""Freeze native reviewer-only text-file cases and bind them to independent QA."""

from hashlib import sha256
import json
from pathlib import Path
import re

import private_browser_file_case as browser
import private_browser_replay as browser_replay
import private_html_smoke

from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _terminal
from collab_runtime.store import Rejected, digest, one, record
from private_mission_transport import NativeTurnFailed, submission_receipt_digest
from private_review_quote_repair import _receipt as native_receipt

FLAG = "private_file_acceptance_v1"
OFFICE_DRIVER_EVENT = "private_office_case_tools_frozen"
OFFICE_CUSTODY = "office_fixture_custody_v1"
OFFICE_INPUTS = "private_office_case_inputs"
MIME = "text/plain"
MAX_TEXT_BYTES = 4096
DRIVER_EVENT = "private_file_qa_drivers_frozen"
BLOCKED = "private_file_cases_unverified"
BLOCKED_EVENT = "private_file_cases_blocked"
SOURCE_PATHS = {
    "source_sha256": Path(browser.__file__),
    "base_driver_sha256": Path(private_html_smoke.__file__),
    "storage_driver_sha256": Path(__file__).with_name("private_browser_file_storage.py"),
}
CASE_FORMAT = {
    "case_id": "case-a", "fixture_id": "fixture-a", "condition": 1,
    "input": "exact input text", "expected": "exact output text",
}
CASES_PROMPT = """Create held-out file checks for the specified conditions in the approved frozen work item.
For every listed condition supply exactly two UTF-8 plain-text input files that differ and require different
exact output files, excluding the advertised examples and echoing the input. Choose concrete inputs and derive the expected output from the original requirement.
Return {"file_cases":[{"case_id":"case-a","fixture_id":"fixture-a","condition":1,"input":"text","expected":"text"}]}.
Use unique opaque IDs. Preserve significant whitespace with JSON escapes. A result may be empty if the
requirement permits it. Use no paths, binary encodings, tools or network. Keep the fixtures private.
If no valid cases can test a condition, return {"hold_reason":"why the original condition cannot be tested"}."""
OFFICE_CASES_PROMPT = """Create exactly two independent held-out file cases for each listed condition.
Return {"file_cases":[{"case_id":"case-a","fixture_id":"fixture-a","condition":1,"input":VALUE,"expected":VALUE}]}.
For numbered office_file_formats conditions, each VALUE is an exact JSON array of paragraphs, each a list of runs
{"text":"literal","bold":true,"italic":false}. Input and expected values describe the assigned source and output
formats. The controller creates the actual fixture and checks the independently predicted output structure.
For other conditions use literal UTF-8 strings. Use different input documents and different expected outputs
in the two cases, outside all author-visible examples. For same-format transforms the expected structure must
differ from input. Preserve important features, including Unicode and direct styles. No binary encodings, tools,
paths or network. Keep fixtures private. Return {"hold_reason":"why"} if any original condition is untestable."""
QA_PROMPT = """Plan file upload and download for every named case of this exact package. Use only the private
case and fixture IDs supplied, plus one visible native input[type=file] selector and one visible enabled
download control selector from the provided implementation. The controller retains all test bytes.
Return {"file_plans":[{"case_id":"case-a","fixture_id":"fixture-a","upload_selector":"#upload",
"download_selector":"#download"}]}. Provide exactly one plan per case. No paths, generated fixture content,
browsing, extra actions or code. If any action cannot be represented, return {"hold_reason":"why"}."""
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS private_file_acceptance_revisions (
       revision TEXT PRIMARY KEY REFERENCES native_review_revisions(revision),
       mission TEXT NOT NULL REFERENCES missions(id),
       admission_attempt TEXT REFERENCES attempts(id),
       case_attempt TEXT REFERENCES attempts(id),
       commitment TEXT)""",
    """CREATE TRIGGER IF NOT EXISTS private_require_file_seal_before_deciding
       BEFORE INSERT ON native_review_decisions
       WHEN json_extract(NEW.body,'$.verdict')='PASS' AND EXISTS (
         SELECT 1 FROM private_file_acceptance_revisions r WHERE r.revision=NEW.revision AND
            (r.commitment IS NULL OR r.admission_attempt IS NOT json_extract(NEW.body,'$.review_attempt')))
       BEGIN SELECT RAISE(ABORT,'private file acceptance requires a prebuild seal'); END""",
    """CREATE TABLE IF NOT EXISTS private_file_case_receipts (
       candidate TEXT NOT NULL REFERENCES release_candidates(sha256),
       case_id TEXT NOT NULL,
       qa_attempt TEXT NOT NULL REFERENCES attempts(id),
       receipt TEXT NOT NULL,
       output BLOB NOT NULL,
       PRIMARY KEY(candidate,case_id))""",
    """CREATE TABLE IF NOT EXISTS private_file_release_checks (
       candidate TEXT PRIMARY KEY REFERENCES release_candidates(sha256),
       attempt TEXT NOT NULL REFERENCES attempts(id),
       proof_sha256 TEXT NOT NULL)""",
    """CREATE TRIGGER IF NOT EXISTS private_require_file_proof_before_release
       BEFORE INSERT ON release_acceptance
       WHEN json_extract(NEW.decision,'$.verdict')='PASS' AND EXISTS (
          SELECT 1 FROM release_candidates c JOIN private_file_acceptance_revisions r
          ON c.revision=r.revision WHERE c.sha256=NEW.candidate)
       AND NOT EXISTS (SELECT 1 FROM private_file_release_checks
                       WHERE candidate=NEW.candidate AND attempt=NEW.attempt)
       BEGIN SELECT RAISE(ABORT,'private file acceptance requires verified independent receipts'); END""",
)


def _pin(raw):
    return sha256(raw).hexdigest()


def _txt(value):
    if not isinstance(value, str):
        raise ValueError("private file case must contain literal UTF-8 text")
    try:
        raw = value.encode()
    except UnicodeError:
        raise ValueError("private file case must contain literal UTF-8 text") from None
    if len(raw) > MAX_TEXT_BYTES or b"\0" in raw:
        raise ValueError("private file case is outside the UTF-8 text bounds")
    return raw


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value) is not None


def condition_ids(work):
    return [n for n, item in enumerate(work.get("acceptance_conditions") or [], 1)
            if isinstance(item, dict) and item.get("file_io") is True]


def case_step(revision):
    return "private-file-cases-" + revision


def _packet(db, mission, revision):
    return json.loads(one(
        db,
        """SELECT packet FROM native_review_revisions WHERE mission=? AND revision=? AND
           version=(SELECT MAX(version) FROM native_review_revisions WHERE mission=?)""",
        (mission, revision, mission),
    )[0])


def _started(db, revision):
    return db.execute("""SELECT 1 FROM native_development_attempts d JOIN native_review_decisions n
                         ON n.decision_id=d.decision_id WHERE n.revision=?""", (revision,)).fetchone()


def enroll(kernel, mission, revision):
    """Protect just the opted-in revisions containing a typed file condition."""
    with kernel.store.transaction() as db:
        work = _packet(db, mission, revision)["proposal"]["work_item"]
        conditions = condition_ids(work)
        if not conditions:
            return []
        for statement in SCHEMA:
            db.execute(statement)
        if not db.execute("SELECT 1 FROM private_file_acceptance_revisions WHERE revision=?", (revision,)).fetchone():
            if _started(db, revision) or db.execute(
                "SELECT 1 FROM native_review_decisions WHERE revision=?", (revision,)
            ).fetchone():
                raise ValueError("private file acceptance must be enrolled before development and decision")
            db.execute("INSERT INTO private_file_acceptance_revisions (revision,mission) VALUES (?,?)",
                       (revision, mission))
        return conditions


def _admission(db, mission, revision, attempt):
    packet = _packet(db, mission, revision)
    actor, vote, payload = _terminal(db, mission, attempt)
    author = packet["author"]
    if (
        actor["agent"] == author["agent"]
        or (actor["authority"], actor["session"]) == (author["authority"], author["session"])
        or payload.get("review_packet") != packet
        or (vote.get("verdict"), vote.get("revision")) != ("PASS", revision)
    ):
        raise ValueError("private file acceptance requires the original independent reviewer and frozen PASS")
    return actor, packet["proposal"]["work_item"], payload


def _office_conditions(work, reviewed):
    if reviewed.get("private_office_acceptance_v1") is not True:
        return {}
    if reviewed.get(FLAG) is not True:
        raise ValueError("private document cases require frozen file acceptance authorization")
    return {
        str(n): item["office_formats"] for n, item in enumerate(work.get("acceptance_conditions") or (), 1)
        if isinstance(item, dict) and "office_formats" in item
    }


def _state(db):
    return Path(db.execute("PRAGMA database_list").fetchone()[2]).parent


def _office_record(db, mission, revision, admission_attempt):
    item = browser_replay._event(db, mission, case_step(revision), OFFICE_DRIVER_EVENT)
    keys = {"revision", "admission_attempt", "pins"}
    if not item or set(item) not in (keys, keys | {OFFICE_CUSTODY}) or (
        item["revision"], item["admission_attempt"]
    ) != (revision, admission_attempt) or (OFFICE_CUSTODY in item and not isinstance(item[OFFICE_CUSTODY], dict)):
        raise ValueError("private document cases lack their frozen original toolchain")
    return item


def office_admission_tools(db, mission, revision, admission_attempt, work, reviewed, *, initial):
    if not _office_conditions(work, reviewed):
        return None
    from private_office_acceptance import freeze_examples, freeze_tools, load_tools

    if initial and not browser_replay._event(db, mission, case_step(revision), OFFICE_DRIVER_EVENT):
        if db.execute("SELECT 1 FROM attempts WHERE mission=? AND step=?", (mission, case_step(revision))).fetchone():
            raise ValueError("private document tools must be archived before the reviewer case attempt")
        pins = freeze_tools(_state(db))
        tools = load_tools(_state(db), pins)
        record(db, mission, OFFICE_DRIVER_EVENT, case_step(revision), revision=revision,
               admission_attempt=admission_attempt, pins=pins, **{OFFICE_CUSTODY: freeze_examples(work, tools)})
    frozen = _office_record(db, mission, revision, admission_attempt)
    return load_tools(_state(db), frozen["pins"])._replace(example_pins=frozen.get(OFFICE_CUSTODY))


def _file_case_request(db, mission, revision, admission_attempt):
    actor, work, reviewed = _admission(db, mission, revision, admission_attempt)
    request = {
        "response_contract": CASES_PROMPT,
        "file_acceptance_revision": revision,
        "admission_attempt": admission_attempt,
        "admission_native_id": actor["native_id"],
        "work_item": work,
        "file_conditions": condition_ids(work),
        "worker_limits": {"max_reads": 0, "max_turns": 1, "final_shapes": [["file_cases"], ["hold_reason"]]},
    }
    formats = _office_conditions(work, reviewed)
    if formats:
        frozen = _office_record(db, mission, revision, admission_attempt)
        request.update(response_contract=OFFICE_CASES_PROMPT,
                       office_file_formats=formats, office_driver_pins=frozen["pins"])
        if OFFICE_CUSTODY in frozen:
            request[OFFICE_CUSTODY] = frozen[OFFICE_CUSTODY]
    return request


def _case_tools(db, request):
    if "office_driver_pins" not in request:
        return None
    from private_office_acceptance import load_tools
    return load_tools(_state(db), request["office_driver_pins"])._replace(example_pins=request.get(OFFICE_CUSTODY))


def case_request(db, mission, revision, admission_attempt):
    request = _file_case_request(db, mission, revision, admission_attempt)
    _case_tools(db, request)
    return request


def _actor_boundary(actor):
    return tuple(actor[key] for key in ("agent", "authority", "node", "harness"))


class UnverifiedFileCases(ValueError):
    """The authenticated reviewer returned no usable held-out fixtures."""


def _closed_receipt(db, mission, attempt):
    receipt = native_receipt(db, mission, attempt)
    turns = receipt.get("turns")
    if (
        receipt.get("mode") != "closed" or receipt.get("captures") != []
        or type(receipt.get("max_turns")) is not int or receipt["max_turns"] != 1
        or type(receipt.get("max_reads")) is not int or receipt["max_reads"] != 0
        or not isinstance(turns, list) or len(turns) != 1 or not isinstance(turns[0], dict)
        or turns[0].get("turn_id") != receipt["native_id"]
    ):
        raise ValueError("private file evidence differs from its closed native receipt")
    return receipt


def _closed_native_pin(db, mission, attempt, vote):
    receipt = _closed_receipt(db, mission, attempt)
    if (
        receipt.get("status") != "completed" or not isinstance(receipt.get("final_response"), str)
        or receipt["turns"][0].get("response") != receipt["final_response"]
        or goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes") != vote
    ):
        raise ValueError("private file evidence differs from its closed native receipt")
    return submission_receipt_digest(receipt)


def _case_binding(db, mission, revision, admission_attempt, case_attempt):
    expected = _file_case_request(db, mission, revision, admission_attempt)
    reviewer, _, _ = _terminal(db, mission, admission_attempt)
    row = one(db, """SELECT a.*,b.agent,b.authority,b.node,b.harness FROM attempts a JOIN bindings b
                    ON a.binding=b.id WHERE a.mission=? AND a.id=?""", (mission, case_attempt))
    if _actor_boundary(row) != _actor_boundary(reviewer):
        raise ValueError("private file cases must come from the same independent reviewer")
    payload = json.loads(row["payload"])
    if (row["step"] != case_step(revision) or payload != {**expected, "messages": []}
            or digest(payload) != row["payload_hash"] or row["disposed"] or row["cancel_requested"]):
        raise ValueError("private file case turn differs from its frozen reviewer-only request")
    return row, expected


def _fixture_authorities(expected, vote, *, tools=None, archived_inputs=None):
    rows = vote.get("file_cases")
    if set(vote) != {"file_cases"} or not isinstance(rows, list) or len(rows) != 2 * len(expected["file_conditions"]):
        raise ValueError("private file acceptance requires two cases for each frozen condition")
    per_condition = {n: [] for n in expected["file_conditions"]}
    cases, used_fixtures, used_archives = {}, set(), set()
    advertised = {
        item[key] for item in expected["work_item"]["acceptance_conditions"]
        if isinstance(item, dict) for key in ("input", "expected") if isinstance(item.get(key), str)
    }
    office_formats = expected.get("office_file_formats", {})
    if office_formats:
        from private_office_acceptance import examples, fixture_case
        office_examples = {pin for n in office_formats
                           for pin in examples(expected["work_item"]["acceptance_conditions"][int(n) - 1], tools=tools)}
    for row in rows:
        if (
            not isinstance(row, dict) or set(row) != set(CASE_FORMAT)
            or not _id(row["case_id"]) or row["case_id"] in cases
            or not _id(row["fixture_id"]) or row["fixture_id"] in used_fixtures
            or type(row["condition"]) is not int or row["condition"] not in per_condition
        ):
            raise ValueError("private file case identity or condition differs from its approved scope")
        condition = row["condition"]
        if pair := office_formats.get(str(condition)):
            case_id = row["case_id"]
            original = None
            if archived_inputs is not None:
                if case_id not in archived_inputs:
                    raise ValueError("office fixture archive lacks an original held-out input")
                original = archived_inputs[case_id]
                used_archives.add(case_id)
            raw, identity, evidence = fixture_case(row, pair, office_examples, tools=tools, original_input=original)
        else:
            raw, output = _txt(row["input"]), _txt(row["expected"])
            if not raw:
                raise ValueError("private file fixtures must contain input text")
            if row["input"] in advertised:
                raise ValueError("private file case repeats its author-visible example")
            if raw == output:
                raise ValueError("private file transform oracle may not echo the input")
            evidence = (_pin(raw), _pin(output))
            identity = {"case_id": row["case_id"], "fixture": {
                "id": row["fixture_id"], "mime": MIME, "bytes": len(raw), "sha256": evidence[0],
            }, "expected": {"bytes": len(output), "sha256": evidence[1]}}
        per_condition[condition].append(evidence)
        cases[row["case_id"]] = {"condition": condition, "authority": identity, "input": raw}
        used_fixtures.add(row["fixture_id"])
    if archived_inputs is not None and used_archives != archived_inputs.keys():
        raise ValueError("office fixture archive includes an unexpected held-out input")
    if any(len(pairs) != 2 or any(len(set(values)) != 2 for values in zip(*pairs, strict=True))
           for pairs in per_condition.values()):
        raise ValueError("private file conditions require distinct inputs and distinct exact oracles")
    return cases


def _stored_office_inputs(db, revision):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'", (OFFICE_INPUTS,)).fetchone():
        raise ValueError("office fixture archive is missing")
    inputs = {}
    for case, pin, raw in db.execute("""SELECT case_id,sha256,CASE WHEN typeof(bytes)='blob'
                                       AND length(bytes) BETWEEN 1 AND 4096 THEN bytes END
                                       FROM private_office_case_inputs WHERE revision=?""", (revision,)):
        if raw is None or _pin(raw) != pin:
            raise ValueError("office fixture archive bytes differ from their original digest or bounds")
        inputs[case] = raw
    return inputs


def _store_office_inputs(db, revision, cases):
    db.execute("""CREATE TABLE IF NOT EXISTS private_office_case_inputs (
                   revision TEXT NOT NULL REFERENCES private_file_acceptance_revisions(revision),
                   case_id TEXT NOT NULL, sha256 TEXT NOT NULL,
                   bytes BLOB NOT NULL CHECK(typeof(bytes)='blob' AND length(bytes) BETWEEN 1 AND 4096),
                   PRIMARY KEY(revision,case_id))""")
    db.executemany("INSERT INTO private_office_case_inputs VALUES (?,?,?,?)", [
        (revision, case, item["authority"]["fixture"]["sha256"], item["input"])
        for case, item in cases.items() if "format" in item["authority"]["expected"]
    ])


def _native_cases(db, mission, revision, admission_attempt, case_attempt, *, replay=False):
    _, expected = _case_binding(db, mission, revision, admission_attempt, case_attempt)
    actor, vote, _ = _terminal(db, mission, case_attempt)
    pin = _closed_native_pin(db, mission, case_attempt, vote)
    tools = _case_tools(db, expected)
    custody = OFFICE_CUSTODY in expected
    if replay and custody:
        cases = _fixture_authorities(expected, vote, tools=tools, archived_inputs=_stored_office_inputs(db, revision))
        return actor, cases, pin, custody
    try:
        cases = _fixture_authorities(expected, vote, tools=tools)
    except ValueError as error:
        raise UnverifiedFileCases(str(error)) from None
    return actor, cases, pin, custody


def _commitment(revision, admission_attempt, case_attempt, case_pin, cases):
    return digest({
        "revision": revision, "admission_attempt": admission_attempt, "case_attempt": case_attempt,
        "case_native_receipt_sha256": case_pin,
        "cases": [{"condition": item["condition"], "authority": item["authority"]} for item in cases.values()],
    })


def _check_prebuild_seal(db, mission, revision, admission_attempt, case_attempt, commitment, case_pin):
    seal = browser_replay._event(db, mission, case_attempt, "private_file_cases_sealed")
    if seal != {"revision": revision, "admission_attempt": admission_attempt, "commitment": commitment,
                "case_native_receipt_sha256": case_pin}:
        raise ValueError("private file case receipt is missing its prebuild journal seal")


def seal(kernel, mission, revision, admission_attempt, case_attempt):
    """Journal a cryptographic commitment, keeping raw fixtures out of derived payloads."""
    with kernel.store.transaction() as db:
        old = one(db, """SELECT admission_attempt,case_attempt,commitment FROM private_file_acceptance_revisions
                       WHERE mission=? AND revision=?""", (mission, revision))
        actor, cases, case_pin, custody = _native_cases(
            db, mission, revision, admission_attempt, case_attempt, replay=old["commitment"] is not None,
        )
        commitment = _commitment(revision, admission_attempt, case_attempt, case_pin, cases)
        current = (admission_attempt, case_attempt, commitment)
        if old["commitment"] is not None:
            if tuple(old) != current:
                raise ValueError("private file acceptance seal changed")
            _check_prebuild_seal(db, mission, revision, admission_attempt, case_attempt, commitment, case_pin)
        else:
            if _started(db, revision):
                raise ValueError("private file cases must be sealed before development")
            if custody:
                _store_office_inputs(db, revision, cases)
            db.execute("""UPDATE private_file_acceptance_revisions SET admission_attempt=?,case_attempt=?,commitment=?
                          WHERE revision=?""", (*current, revision))
            record(db, mission, "private_file_cases_sealed", case_attempt,
                   revision=revision, admission_attempt=admission_attempt, commitment=commitment,
                   case_native_receipt_sha256=case_pin)
        return {"commitment": commitment, "case_attempt": case_attempt,
                "reviewer": actor["agent"], "case_count": len(cases)}


def _case_failure(db, mission, attempt, row, expected, *, original_reason=None):
    tools = _case_tools(db, expected)
    if row["state"] == "completed":
        _, vote, _ = _terminal(db, mission, attempt)
        pin = _closed_native_pin(db, mission, attempt, vote)
        if set(vote) == {"hold_reason"} and isinstance(vote["hold_reason"], str) and vote["hold_reason"].strip():
            return "reviewer_declined", pin
        if original_reason is not None:
            if original_reason != "invalid_fixtures":
                raise ValueError("file case stop differs from its original native receipt")
            return original_reason, pin
        try:
            _fixture_authorities(expected, vote, tools=tools)
        except ValueError:
            return "invalid_fixtures", pin
        raise ValueError("sealed file fixtures do not support a blocked outcome")
    terminal = browser_replay._event(db, mission, attempt, "terminal")
    if (row["state"] != "failed" or not row["native_id"] or row["terminal_wait_for"] is not None
            or row["terminal_fingerprint"] != digest(["failed", None, None])
            or terminal != {"outcome": "failed", "step_state": "failed", "result": None}):
        raise ValueError("file case stop lacks a confirmed native terminal")
    receipt = _closed_receipt(db, mission, attempt)
    pin = submission_receipt_digest(receipt)
    if receipt.get("status") == "failed" and NativeTurnFailed(receipt).native_id == row["native_id"]:
        return "confirmed_native_failure", pin
    if (receipt.get("status") == "completed" and isinstance(receipt.get("final_response"), str)
            and receipt["turns"][0].get("response") == receipt["final_response"]):
        try:
            goal_result(dict(receipt, wire_format="json-or-single-fence"), "hermes")
        except Rejected as error:
            if error.code == "invalid_native_result":
                return "invalid_native_result", pin
            raise
    raise ValueError("file case stop differs from its original native failure")


def _blocked_evidence(db, mission, revision, attempt, recorded):
    enrolled = one(db, """SELECT * FROM private_file_acceptance_revisions
                         WHERE mission=? AND revision=?""", (mission, revision))
    if (enrolled["admission_attempt"] is not None or enrolled["case_attempt"] is not None
            or enrolled["commitment"] is not None
            or db.execute("SELECT 1 FROM native_review_decisions WHERE revision=?", (revision,)).fetchone()
            or db.execute("SELECT 1 FROM native_development_attempts WHERE mission=?", (mission,)).fetchone()):
        raise ValueError("file case stop conflicts with a native decision, prebuild seal or build")
    admission, = one(db, """SELECT attempt FROM private_admission_checks
                            WHERE mission=? AND revision=? AND outcome='verified'""", (mission, revision))
    row, expected = _case_binding(db, mission, revision, admission, attempt)
    custody = OFFICE_CUSTODY in expected
    original_reason = None
    if custody and recorded is not None:
        original_reason = recorded.get("office_case_disposition")
        if original_reason not in {"reviewer_declined", "invalid_fixtures", "confirmed_native_failure", "invalid_native_result"}:
            raise ValueError("file case stop lacks its original Office disposition")
    reason, receipt_pin = _case_failure(db, mission, attempt, row, expected, original_reason=original_reason)
    packet = _packet(db, mission, revision)
    failure = dict(reason=reason, attempt=attempt, native_id=row["native_id"], receipt_sha256=receipt_pin)
    result = dict(mission=mission, revision=revision, sources=packet["sources"], development_starts=0,
                  file_case_failure=failure, release_blocked=BLOCKED)
    proof = {"revision": revision, "result_sha256": digest(result)}
    if custody:
        proof["office_case_disposition"] = reason
    return result, proof


def record_blocked_cases(kernel, mission, revision):
    with kernel.store.transaction() as db:
        attempt = "turn:" + digest([mission, case_step(revision)])
        old = browser_replay._event(db, mission, attempt, BLOCKED_EVENT)
        result, proof = _blocked_evidence(db, mission, revision, attempt, old)
        if old is None:
            record(db, mission, BLOCKED_EVENT, attempt, **proof)
        elif old != proof:
            raise ValueError("file case stop differs from its original native receipt")
        return result


def blocked_cases(db, mission, revision):
    attempt = "turn:" + digest([mission, case_step(revision)])
    recorded = browser_replay._event(db, mission, attempt, BLOCKED_EVENT)
    if recorded is None:
        return None
    result, proof = _blocked_evidence(db, mission, revision, attempt, recorded)
    if recorded != proof:
        raise ValueError("file case stop differs from its original native receipt")
    return result


def qa_step(candidate):
    return "private-file-qa-" + candidate


def _sealed_cases(db, mission, revision):
    row = one(db, """SELECT admission_attempt,case_attempt,commitment FROM private_file_acceptance_revisions
                    WHERE mission=? AND revision=? AND commitment IS NOT NULL""", (mission, revision))
    actor, cases, case_pin, _ = _native_cases(db, mission, revision, row[0], row[1], replay=True)
    if _commitment(revision, row[0], row[1], case_pin, cases) != row[2]:
        raise ValueError("private file evidence differs from the prebuild seal")
    _check_prebuild_seal(db, mission, revision, row[0], row[1], row[2], case_pin)
    return actor, cases, row[2]


def is_enrolled(db, mission, revision):
    exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='private_file_acceptance_revisions'").fetchone()
    return bool(exists and db.execute(
        "SELECT 1 FROM private_file_acceptance_revisions WHERE mission=? AND revision=?", (mission, revision),
    ).fetchone())


def _candidate(db, mission, checksum):
    row = one(db, """SELECT c.*,t.result FROM release_candidates c JOIN steps t ON t.mission=c.mission
                    AND t.result_attempt=c.attempt WHERE c.mission=? AND c.sha256=?""", (mission, checksum))
    if row["filename"] != "index.html":
        raise ValueError("private file QA requires the exact candidate entry")
    artifact = json.loads(row["result"])["sha256"]
    return row, browser.sealed_candidate_html(row["bundle"], checksum, artifact).decode(), artifact


def qa_request(db, mission, checksum):
    candidate, html, _ = _candidate(db, mission, checksum)
    actor, cases, commitment = _sealed_cases(db, mission, candidate["revision"])
    if actor["agent"] == candidate["developer"]:
        raise ValueError("candidate developer cannot exercise independent file QA")
    return {
        "response_contract": QA_PROMPT,
        "file_qa_candidate": checksum,
        "file_qa_commitment": commitment,
        "build_attempt": candidate["attempt"],
        "implementation": html,
        "private_file_cases": [
            {"case_id": case_id, "fixture_id": item["authority"]["fixture"]["id"], "condition": item["condition"]}
            for case_id, item in cases.items()
        ],
        "worker_limits": {"max_reads": 0, "max_turns": 1, "final_shapes": [["file_plans"], ["hold_reason"]]},
    }


def _plan_cases(db, mission, checksum, qa_attempt):
    candidate, _, artifact = _candidate(db, mission, checksum)
    reviewer, cases, commitment = _sealed_cases(db, mission, candidate["revision"])
    actor, reply, payload = _terminal(db, mission, qa_attempt)
    step, = one(db, "SELECT step FROM attempts WHERE id=? AND mission=?", (qa_attempt, mission))
    if actor["agent"] == candidate["developer"] or _actor_boundary(actor) != _actor_boundary(reviewer):
        raise ValueError("private file QA requires the sealed independent reviewer")
    if step != qa_step(checksum) or payload != {**qa_request(db, mission, checksum), "messages": []}:
        raise ValueError("private file QA plan differs from its frozen request")
    plans, rows = {}, reply.get("file_plans")
    if set(reply) != {"file_plans"} or not isinstance(rows, list) or len(rows) != len(cases):
        raise ValueError("private file QA requires a plan for each sealed case")
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"case_id", "fixture_id", "upload_selector", "download_selector"}
                or not _id(row["case_id"]) or row["case_id"] not in cases or row["case_id"] in plans
                or row["fixture_id"] != cases[row["case_id"]]["authority"]["fixture"]["id"]):
            raise ValueError("private file QA plan changes the sealed case or fixture")
        plans[row["case_id"]] = {k: v for k, v in row.items() if k != "case_id"}
    return candidate, artifact, reviewer, commitment, cases, plans, _closed_native_pin(db, mission, qa_attempt, reply)


def _driver_paths(cases):
    if any("format" in case["authority"]["expected"] for case in cases.values()):
        from private_office_acceptance import DRIVER_PATHS
        return {**SOURCE_PATHS, **DRIVER_PATHS}
    return SOURCE_PATHS


def _pins(paths=SOURCE_PATHS):
    return {key: _pin(path.read_bytes()) for key, path in paths.items()}


def _freeze_drivers(run, mission, checksum, qa_attempt, plan_pin, paths, office_pins):
    with run.kernel.store.transaction() as db:
        old = browser_replay._event(db, mission, qa_attempt, DRIVER_EVENT)
        pins = _pins(paths)
        if office_pins and not office_pins.items() <= pins.items():
            raise ValueError("active private document tools differ from the frozen work item")
        if old is not None:
            if old != {"candidate": checksum, "plan_native_receipt_sha256": plan_pin, **pins}:
                raise ValueError("pending private file QA cannot switch its native receipt or driver")
            _bound_drivers(db, mission, checksum, qa_attempt, plan_pin, paths)
            return
        if any(browser_replay._archive(run.state, path.read_bytes()).stem != pins[key]
               for key, path in paths.items()):
            raise ValueError("private file driver changed while freezing its bytes")
        record(db, mission, DRIVER_EVENT, qa_attempt, candidate=checksum, plan_native_receipt_sha256=plan_pin, **pins)


def _bound_drivers(db, mission, checksum, qa_attempt, plan_pin, paths):
    old = browser_replay._event(db, mission, qa_attempt, DRIVER_EVENT)
    if old is None or old.get("candidate") != checksum or set(old) != {
        "candidate", "plan_native_receipt_sha256", *paths,
    }:
        raise ValueError("private file evidence lacks its frozen driver identity")
    if old["plan_native_receipt_sha256"] != plan_pin:
        raise ValueError("private file QA differs from its sealed native plan receipt")
    state = _state(db)
    driver_pins = {key: old[key] for key in paths}
    for pin in driver_pins.values():
        browser_replay.driver_file(state, pin)
    return driver_pins


def _qa_office_pins(db, mission, revision):
    row = one(db, """SELECT admission_attempt FROM private_file_acceptance_revisions
                    WHERE mission=? AND revision=?""", (mission, revision))
    return _office_record(db, mission, revision, row[0])["pins"]


def _stored_receipts(db, checksum):
    return {row["case_id"]: (row["qa_attempt"], json.loads(row["receipt"]), row["output"])
            for row in db.execute("SELECT * FROM private_file_case_receipts WHERE candidate=?", (checksum,))}


def _proof(db, mission, checksum, qa_attempt, receipts):
    candidate, artifact, actor, commitment, cases, plans, plan_pin = _plan_cases(db, mission, checksum, qa_attempt)
    if set(receipts) != set(cases):
        raise ValueError("private file QA is missing sealed case receipts")
    catalog = {}
    paths = _driver_paths(cases)
    pins = _bound_drivers(db, mission, checksum, qa_attempt, plan_pin, paths)
    if paths is not SOURCE_PATHS:
        from private_office_acceptance import load_tools
        office_pins = _qa_office_pins(db, mission, candidate["revision"])
        if not office_pins.items() <= pins.items():
            raise ValueError("private document QA tools differ from the frozen cases")
        tools = load_tools(_state(db), office_pins)
    for case_id, item in cases.items():
        recorded_attempt, receipt, output = receipts[case_id]
        if recorded_attempt != qa_attempt or not isinstance(receipt, dict) or receipt.get("case_id") != case_id:
            raise ValueError("private file receipt belongs to another case or attempt")
        expected = item["authority"]["expected"]
        document = {}
        if "format" in expected:
            if expected["parser_sha256"] != pins.get("office_parser_sha256"):
                raise ValueError("private document evidence differs from its archived parser")
            document = {"office_parser": tools.parser}
        checked = browser.validate_receipt(
            receipt, candidate_sha256=checksum, artifact_sha256=artifact, authority=item["authority"],
            qa_attempt=qa_attempt, plan=plans[case_id], output_bytes=output,
            source_sha256=pins["source_sha256"], base_driver_sha256=pins["base_driver_sha256"],
            **document,
        )
        catalog[case_id] = {"condition": item["condition"], "receipt_sha256": checked["receipt_sha256"]}
    return {"status": "passed", "candidate_sha256": checksum, "commitment": commitment,
            "qa_attempt": qa_attempt, "reviewer": actor["agent"], "cases": catalog}


def _record(run, mission, checksum, qa_attempt, receipts):
    with run.kernel.store.transaction() as db:
        summary = _proof(db, mission, checksum, qa_attempt, receipts)
        old = _stored_receipts(db, checksum)
        if old and old != receipts:
            raise ValueError("private file evidence changed after acceptance verification")
        if not old:
            db.executemany("""INSERT INTO private_file_case_receipts VALUES (?,?,?,?,?)""",
                           [(checksum, case_id, attempt, json.dumps(receipt), raw)
                            for case_id, (attempt, receipt, raw) in receipts.items()])
            record(db, mission, "private_file_cases_verified", qa_attempt,
                   candidate=checksum, proof_sha256=digest(summary))
        return summary


def run_qa(run, mission, checksum, reviewer):
    """Execute per-case bytes on the normal independent browser path; replay reads sealed evidence."""
    with run.kernel.store.transaction(write=False) as db:
        old = _stored_receipts(db, checksum)
        if old:
            attempt = next(iter(old.values()))[0]
            proof = recorded_qa(db, mission, checksum, attempt)
            if reviewer != proof["reviewer"]:
                raise ValueError("private file QA requires the sealed independent reviewer")
            return proof
        request = qa_request(db, mission, checksum)
        revision, = one(db, "SELECT revision FROM release_candidates WHERE mission=? AND sha256=?",
                        (mission, checksum))
        actor, _, _ = _sealed_cases(db, mission, revision)
        if reviewer != actor["agent"]:
            raise ValueError("private file QA requires the sealed independent reviewer")
    attempt, _, _ = run.turn(mission, qa_step(checksum), reviewer, request)
    aid = attempt.attempt_id
    with run.kernel.store.transaction(write=False) as db:
        candidate, artifact, _, _, cases, plans, plan_pin = _plan_cases(db, mission, checksum, aid)
        paths = _driver_paths(cases)
        office_pins = _qa_office_pins(db, mission, candidate["revision"]) if paths is not SOURCE_PATHS else None
    _freeze_drivers(run, mission, checksum, aid, plan_pin, paths, office_pins)
    receipts = {}
    from private_browser_file_storage import bounded_browser_storage
    with bounded_browser_storage(run.state) as protected:
        for case_id, item in cases.items():
            receipt, output = browser.verify_on_storage(
                protected, candidate["bundle"], candidate_sha256=checksum, artifact_sha256=artifact,
                authority=item["authority"], fixture_bytes=item["input"], qa_attempt=aid, plan=plans[case_id],
            )
            receipts[case_id] = (aid, receipt, output)
    return _record(run, mission, checksum, aid, receipts)


def recorded_qa(db, mission, checksum, qa_attempt):
    summary = _proof(db, mission, checksum, qa_attempt, _stored_receipts(db, checksum))
    entry = one(db, """SELECT details FROM journal WHERE mission=? AND subject=?
                        AND event='private_file_cases_verified'""", (mission, qa_attempt))
    if json.loads(entry[0]) != {"candidate": checksum, "proof_sha256": digest(summary)}:
        raise ValueError("private file receipts differ from the sealed QA evidence")
    return summary


def qualified_case(proof, case_id, condition):
    case = (proof or {}).get("cases", {}).get(case_id)
    return bool(case and proof["status"] == "passed" and case["condition"] == condition)


def verify_release(db, mission, checksum, release_attempt):
    actor, vote, payload = _terminal(db, mission, release_attempt)
    stored = payload.get("independent_file_qa")
    if not isinstance(stored, dict) or not isinstance(stored.get("qa_attempt"), str):
        raise ValueError("release vote lacks held-out native file evidence")
    proof = recorded_qa(db, mission, checksum, stored["qa_attempt"])
    reviewer, _, _ = _terminal(db, mission, proof["qa_attempt"])
    if stored != proof or _actor_boundary(actor) != _actor_boundary(reviewer) or (
        vote.get("candidate_sha256"), vote.get("verdict"), payload.get("release_candidate")
    ) != (checksum, "PASS", checksum):
        raise ValueError("release vote differs from the independent file reviewer or package")
    return proof


def record_release(db, checksum, attempt, proof):
    expected = (attempt, digest(proof))
    old = db.execute("SELECT attempt,proof_sha256 FROM private_file_release_checks WHERE candidate=?",
                     (checksum,)).fetchone()
    if old and tuple(old) != expected:
        raise ValueError("private file release verification changed after recording")
    if not old:
        db.execute("INSERT INTO private_file_release_checks VALUES (?,?,?)", (checksum, *expected))
