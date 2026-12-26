"""A separate, bounded native review of a failed assertion on the exact original package."""
import base64
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from zipfile import ZipFile

from collab_runtime.native_results import goal_result
from collab_runtime.store import digest
import private_browser_replay as replay
from private_correction_archive import portable_proof
from private_mission_transport import submission_receipt_digest, validate_receipt
from private_peer_browser import _browser_case, _cases, _plan_errors

LATIN = "Latin-1 octet profile preserved; lower-case spaced hex in #dec-hex"
VECTORS = "All seven RFC 4648 §10 test vectors pass including empty string"

CONTRACT = """You authored this original independent QA plan. Review only the failed assertion expectations,
using the frozen work item and a candidate-independent standard library reference. Your single decision is either
{"hold_reason":"..."} or {"edits":[{"case":1,"step":3,"original":{original assertion object},
"replacement":{new exact assertion object},"clause":"verbatim applicable frozen acceptance condition",
"reason":"explain the byte encoding and expected standard Base64"}]}. Positions are one-based. Preserve all
actions, input values, selectors, assertion strengths, and case order. Only supported repair is an erroneous UTF-8
Base64 exact encoding expectation where the approved work item requires Latin-1 octets. Derive the expected
result yourself. Do not change a diagnostic merely because it failed, or edit any unexecuted suffix. Omitted
failures will remain blocking. No implementation, candidate output, external research, code, or publishing."""


def _original(source, mission, checksum, aid):
    with closing(sqlite3.connect((source.state/"mission.sqlite").resolve(strict=True).as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""SELECT a.*,s.owner,s.result,b.authority,c.developer,c.bundle,c.filename,r.packet
                       FROM attempts a JOIN steps s ON s.result_attempt=a.id AND s.mission=a.mission
                       JOIN bindings b ON b.id=a.binding AND b.mission=a.mission
                       JOIN release_candidates c ON c.mission=a.mission AND c.sha256=?
                       AND c.attempt=json_extract(a.payload,'$.build_attempt')
                       JOIN native_review_revisions r ON r.mission=c.mission AND r.revision=c.revision
                       WHERE a.mission=? AND a.id=? AND a.state='completed'""",
                         (checksum, mission, aid)).fetchone()
        if not row or row["step"] not in ("peer-browser-"+checksum,"peer-browser-"+checksum+"-revision-1"):
            raise ValueError("original peer review and candidate required")
        if db.execute("SELECT 1 FROM release_qa_failures WHERE candidate=?", (checksum,)).fetchone():
            raise ValueError("source candidate invalidated")
        packet, terminal = json.loads(row["payload"]), json.loads(row["result"])
        work = json.loads(row["packet"])["proposal"]["work_item"]
        receipt = json.loads((source.state/"receipts"/(digest(aid)+".json")).read_bytes())
        owner = row["owner"]
        route = next((r for r in [source.closed_routes[owner],source.recovery_closed_routes.get(owner)]
                      if r and r.config["sha256"] == receipt["source_sha256"]), None)
        if (not route or owner == row["developer"] or route.config["hostname"] != row["authority"]
                or digest(packet) != row["payload_hash"] or packet["qa_candidate"] != checksum
                or packet["work_item"] != work or receipt["status"] != "completed"
                or receipt["native_id"] != row["native_id"] or receipt["final_response"] != terminal["final_response"]
                or digest(["completed",terminal,None]) != row["terminal_fingerprint"]
                or sha256(row["bundle"]).hexdigest() != checksum):
            raise ValueError("original QA provenance mismatch")
        validate_receipt(route.config, dict(mission=mission, attempt=aid, binding=row["binding"], payload=packet), receipt)
        with ZipFile(BytesIO(row["bundle"])) as package:
            html = package.read(row["filename"])
        if packet["implementation"].encode() != html:
            raise ValueError("original QA implementation differs from packaged bytes")
        original = goal_result(terminal, "hermes")
        cases = _cases(original)
        if not cases or _plan_errors(original, cases):
            raise ValueError("original plan was not executable")
        artifact = sha256(html).hexdigest()
        proofs, failures = [], []
        for i, case in enumerate(cases, 1):
            subject = f"{aid}:case:{i}"
            path = source.state/"peer-browser"/digest(subject)/"index.html"
            pin = replay.receipt_pin(db, mission, subject)
            if pin is None:
                raise ValueError("original browser case has no journal receipt")
            driver = replay.bound_driver(db, source.state, mission, subject, path.parent/"browser", pin)
            proof = portable_proof(path.parent/"browser", pin, {})
            if (proof["artifact_sha256"] != artifact or proof["plan_sha256"] != digest(case)
                    or proof["source_sha256"] != sha256(driver.read_bytes()).hexdigest()
                    or path.read_bytes() != html or proof["status"] not in ("passed", "failed")):
                raise ValueError("original browser proof differs from the packaged candidate or plan")
            if proof["status"] == "passed" and ([r["step"] for r in proof["steps"]] != case["steps"]
                                                or not all(r["passed"] is True for r in proof["steps"])):
                raise ValueError("incomplete original browser pass")
            proofs.append(dict(case=i, status=proof["status"], receipt_sha256=pin, driver_sha256=proof["source_sha256"]))
            if proof["status"] == "failed":
                seen = proof["steps"]
                if [r["step"] for r in seen] != case["steps"][:len(seen)]:
                    raise ValueError("original failure differs from native plan")
                # A browser/transport error is retained as an unresolved failure.
                mismatch = (seen and all(r["passed"] is True for r in seen[:-1]) and seen[-1]["passed"] is False
                            and seen[-1]["observed"].get("ready") is True and seen[-1]["observed"].get("matched") is False)
                failures.append(dict(case=i, step=len(seen), assertion=seen[-1]["step"] if seen else None,
                                     ready_mismatch=bool(mismatch)))
        if not failures:
            raise ValueError("original peer plan has no failed case")
    origin = dict(mission=mission, candidate_sha256=checksum, artifact_sha256=artifact, build_attempt=packet["build_attempt"],
                  peer_attempt=aid, reviewer=owner, native_id=receipt["native_id"], authority=receipt["hostname"],
                  worker_sha256=receipt["source_sha256"], receipt_digest=digest(receipt), payload_sha256=digest(packet),
                  work_item_sha256=digest(work), plan_sha256=digest(cases), browser_receipts=proofs)
    return origin, work, cases, failures, html


def freeze_origin(source, mission, candidate_sha, peer_attempt):
    return _original(source, mission, candidate_sha, peer_attempt)[0]


def verify_edits(edits, failures, cases, work):
    if not isinstance(edits, list) or not edits or len(edits) > len(failures):
        raise ValueError("expected one or more edits to distinct observed failures")
    observed = {(f["case"],f["step"]): f for f in failures}
    result = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"case","step","original","replacement","clause","reason"}:
            raise ValueError("invalid native edit shape")
        i, j = edit["case"], edit["step"]
        if type(i) is not int or type(j) is not int or (i,j) not in observed:
            raise ValueError("edit outside original observed failures")
        failure = observed.pop((i,j))
        steps = cases[i-1]["steps"]
        old = steps[j-1]
        criteria = work.get("acceptance_conditions", [])
        if (not failure["ready_mismatch"] or j < 3 or failure["assertion"] != old or old != edit["original"]
                or old.get("op") != "assert_text_exact" or old.get("selector") != "#enc-out"
                or steps[j-2] != {"op":"click","selector":"#enc-btn"} or steps[j-3].get("op") != "fill"
                or steps[j-3].get("selector") != "#enc-input" or edit["clause"] != LATIN
                or LATIN not in criteria or VECTORS not in criteria or not isinstance(edit["reason"],str)
                or not edit["reason"].strip()):
            raise ValueError("edit lacks an applicable frozen Latin-1 encoder reference")
        sample = steps[j-3]["value"]
        try:
            octets = sample.encode("latin-1")
        except UnicodeEncodeError as error:
            raise ValueError("sample is outside the Latin-1 reference domain") from error
        expected = base64.b64encode(octets).decode("ascii")
        utf8 = base64.b64encode(sample.encode("utf-8")).decode("ascii")
        if old["value"] != utf8 or expected == utf8 or edit["replacement"] != dict(old, value=expected):
            raise ValueError("edit does not match the independent Latin-1 Base64 reference")
        result.append(dict(edit, reference="stdlib base64.b64encode(input.encode('latin-1'))",
                           reference_value=expected, input_octets_hex=octets.hex()))
    return result


def review_expectation(qa, qa_mission, source, frozen):
    origin, work, cases, failures, html = _original(source, frozen["mission"], frozen["candidate_sha256"], frozen["peer_attempt"])
    if (qa.state.resolve() == source.state.resolve() or qa_mission == origin["mission"]
            or frozen != origin or qa.config.get("peer_expectation_v1") != origin):
        raise ValueError("new QA-only contract must pin the exact original review")
    route = qa.closed_routes[origin["reviewer"]]
    if (route.config["hostname"],route.config["sha256"]) != (origin["authority"],origin["worker_sha256"]):
        raise ValueError("expected original QA author and worker")
    payload = dict(response_contract=CONTRACT, origin=origin, work_item=work, original_cases=cases,
                   failed_assertions=failures, worker_limits=dict(max_turns=1,max_reads=0,
                                                                  final_shapes=[["edits"],["hold_reason"]]))
    attempt, receipt, reply = qa.turn(qa_mission, "correct-peer-expectation", origin["reviewer"], payload, route=route)
    result = dict(original=origin, attempt=attempt.attempt_id, native_id=receipt["native_id"],
                  receipt_digest=submission_receipt_digest(receipt), original_failed_assertions=failures)
    if set(reply) == {"hold_reason"} and isinstance(reply["hold_reason"],str) and reply["hold_reason"].strip():
        return dict(result, status="hold", reason=reply["hold_reason"])
    try:
        if set(reply) != {"edits"}:
            raise ValueError("unexpected native edit response")
        edits = verify_edits(reply["edits"], failures, cases, work)
    except ValueError as error:
        return dict(result, status="invalid", reason=str(error))
    revised = deepcopy(cases)
    positions = set()
    for edit in edits:
        i, j = edit["case"], edit["step"]
        revised[i-1]["steps"][j-1] = edit["replacement"]
        positions.add((i,j))
    unresolved = [f for f in failures if (f["case"],f["step"]) not in positions]
    for i, case in enumerate(revised,1):
        driver = replay.driver_file(source.state, origin["browser_receipts"][i-1]["driver_sha256"])
        proof = _browser_case(qa, qa_mission, f"{attempt.attempt_id}:case:{i}", case["steps"], html, driver=driver)
        case["browser_evidence"] = proof
    passed = not unresolved and all(c["browser_evidence"]["status"] == "passed" for c in revised)
    return dict(result, status="passed" if passed else "failed", edits=edits, unresolved=unresolved, cases=revised)
