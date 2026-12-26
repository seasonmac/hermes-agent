"""Bind a native reviewer's requester-level claim to a falsifiable, pre-build browser challenge."""
import json
import re
from pathlib import Path
from unicodedata import normalize

from collab_runtime.native_review import _raw_source
from collab_runtime.store import digest
from private_acceptance_coverage import _ordered_actions
from private_investigation_history import material
from private_primary_evidence_identity import verified
from private_review_evidence_handoff import question_passages

FLAG = "group_demand_alignment_v1"
FILE_FLAG = "private_file_acceptance_v1"
OFFICE_FLAG = "private_office_acceptance_v1"
MISSING = "缺少独立评审对请求者所需能力与冻结工作范围的核验"
QUOTE = "未能从冻结的一手需求和工作范围核对独立评审的引文"
SCOPE = "拟交付的能力范围未覆盖请求者所需的能力"
CHALLENGE = "缺少能够独立验证请求者核心任务的验收用例"
HISTORY = "同一需求此前被搁置，尚无可核验的新材料回应原有缺口"
UNPROVEN = "私有浏览器证据未证实独立评审事先选定的核心任务"
CONTRACT = """Independently identify the capability in the requester's own words. Compare that capability with
the actual proposed mechanism and scope. A useful subset must perform the requested task on its intended domain.
Disclosing a substituted task or deferring the core capability does not substantiate it. For PASS add
demand_alignment={request_quote,requested_scope,work_scope,scope_quote,rationale,challenge,prior_resolutions}.
Copy request_quote from the primary title/body, choosing the passage that states the task itself, and scope_quote
from work_item.scope or work_item.task describing its mechanism. Classify each scope independently as variable_inputs
(apply a capability to the user's own new data), or bounded_workflow (a finite catalog or fixed workflow).
If a bounded workflow is proposed, the requester must actually ask for that bounded use. Explain the fit in rationale.
Design a positive challenge independently BEFORE development: challenge={actions:[{op,value?},...],expected,oracle}.
Use selector-free browser actions; expected is the entire literal visible text or field value on success. Explain
in oracle how you derived it independently of the developer. For variable inputs choose an ordinary new input
outside the proposed examples. A fallback, empty/error response, mere echoed input or navigation label does not
demonstrate the core capability. For bounded_workflow also supply boundary_quote (a separate literal primary passage
specifying the limited workflow), bound (a concrete named choice or outcome shared with scope_quote), and a challenge
exercising that choice. Choose a success outside frozen examples where possible. If the user explicitly specifies
a finite input/output pair or a click-only outcome, supply requester_case_quote containing the literal choice(s)
and expected outcome from the primary request as an independent oracle for that otherwise non-held-out case. If a meaningful
independent challenge is infeasible, HOLD. For each prior same-request HOLD, prior_resolutions must include
{record_sha256,source_sha256,quote,reason}: use materially new firsthand title/body evidence from the verified primary requester and explain
how it resolves that exact earlier finding. Another visit, repackaging the same examples or a new vote is insufficient.
Use [] if no prior HOLD. A HOLD needs only its genuine reason and usual review fields."""
PEER = """Include the separately frozen demand_challenge as one fresh browser case. Execute its actions in order
with real selectors, and assert the entire expected result. Keep the outcome and inputs as supplied. If it cannot
be exercised on this package, return HOLD or let the assertion fail."""
FINAL = """For PASS add demand_assertion (case.step ID of the independently executed demand_challenge) and
demand_reason (how the observed positive outcome meets the requester's need). Return HOLD if this candidate's
evidence only demonstrates the developer's examples, fallback behavior or a narrower substitute."""

FILE_DISCOVERY = (
    'A bounded UTF-8 text-file transformation can also be tested using a real input file and a Blob download. '
    'For that condition add file_io=true to the frozen condition. Give visible input and expected as compact text '
    'file content examples, without filenames, URLs or paths. The independent reviewer will freeze other test cases. '
    'Binary and office formats, filesystem handles and directory access remain unavailable.'
)
FILE_REVIEW = (
    'For a file_io condition use coverage={condition,supported,method} and explain how a real UTF-8 input file and '
    'exact downloaded bytes exercise the frozen example. Do not add DOM action or assertion operands for this '
    'condition. Use HOLD if the core need or file semantics exceed the verified capability.'
)
OFFICE_DISCOVERY = (
    'The document lane accepts small DOCX and ODT with ordered paragraphs and direct bold/italic runs. '
    'For that file condition use file_io=true and office_formats=[input format, output format], each docx or odt. '
    'Use input and expected strings containing a literal JSON nested array of paragraphs and runs, for example '
    '[[{"text":"Example","bold":true,"italic":false}]]. No tables, objects, hyperlinks, layout or named styles. '
    'Choose HOLD when the original task needs unsupported semantics. Plain text file conditions omit office_formats.'
)
OFFICE_REVIEW = (
    'For an authorized office_formats condition, verify exactly the requested document formats, paragraph order, '
    'and direct bold/italic meaning. For an ordinary UTF-8 file condition, verify actual input and downloaded bytes. '
    'Use HOLD if the actual requirement needs any unsupported structure. '
    'File conditions still require coverage={condition,supported,method} without DOM operands.'
)
FILE_FINAL = (
    'For a file challenge cite file:<case_id> from independently executed file receipts as demand_assertion and '
    'explain why the sealed exact byte outcome answers the original task. For file coverage use the same form. '
    'A UI message, code inspection, or a DOM-only assertion cannot verify a required file operation.'
)
FILE_DOM_QA = (
    'The separate file QA turn will exercise held-out input files and verify download bytes. In this DOM '
    'turn inspect the controls and test applicable non-file conditions. If all conditions are file_io, supply '
    'one real browser case that checks the intended visible file and download controls. Leave file evidence to '
    'the file QA turn. A visible success label alone cannot fulfill a file condition.'
)


def expose_file_capability(step, payload, *, office_enabled=False):
    if step in ("plan", "proposal", "proposal-revision"):
        note = OFFICE_DISCOVERY if office_enabled else FILE_DISCOVERY
    elif step == "independent-review":
        note = OFFICE_REVIEW if office_enabled else FILE_REVIEW
    else:
        return payload
    capabilities = dict(payload.get("private_qa_capabilities", {}))
    if "unavailable" in capabilities:
        capabilities["unavailable"] = [
            "directory access, arbitrary OS paths, persistent file handles and state across sessions"
            if item.startswith("directory/file pickers") else item for item in capabilities["unavailable"]
        ]
    capabilities["file_roundtrip"] = "One separately sealed UTF-8 text fixture in an actual file input and verified downloaded bytes."
    if office_enabled:
        capabilities["office_roundtrip"] = "Sealed small DOCX or ODT fixtures with downloaded paragraph and direct character-style verification."
        payload = dict(payload, **{OFFICE_FLAG: True})
    return dict(payload, **{FILE_FLAG: True}, private_qa_capabilities=capabilities,
                response_contract=payload["response_contract"] + "\n" + note)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def rejected(reason):
    return {"verified": False, "reason": reason}


def _normalized(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def _frozen_operands(work):
    result = set()
    for condition in work.get("acceptance_conditions", []):
        if not isinstance(condition, dict):
            continue
        if isinstance(condition.get("input"), str):
            result.add(_normalized(condition["input"]))
        actions = condition.get("inputs")
        if isinstance(actions, list):
            result.update(_normalized(s["value"]) for s in actions if
                          isinstance(s, dict) and isinstance(s.get("value"), str))
    return result


def _bounded_case(claim, passages, operands, fresh):
    boundary, bound = claim.get("boundary_quote"), claim.get("bound")
    if not text(boundary) or not text(bound) or not any(boundary in p for p in passages):
        return False
    request = claim["request_quote"]
    if boundary in request or request in boundary or bound not in boundary or bound not in claim["scope_quote"]:
        return False
    expected = claim["challenge"]["expected"]
    if bound not in (operands or [expected]):
        return False
    if fresh:
        return True
    case = claim.get("requester_case_quote")
    return (text(case) and any(case in p for p in passages)
            and all(v in case for v in [*operands, expected]))


def _challenge(claim, proposal, passages, *, file_enabled):
    work = proposal["work_item"]
    challenge = claim.get("challenge")
    file_conditions = {
        i for i, item in enumerate(work.get("acceptance_conditions") or (), 1)
        if isinstance(item, dict) and item.get("file_io") is True
    }
    if file_conditions or isinstance(challenge, dict) and "file_condition" in challenge:
        return bool(
            file_enabled and claim["requested_scope"] == "variable_inputs" and isinstance(challenge, dict)
            and set(challenge) == {"file_condition", "oracle"} and type(challenge["file_condition"]) is int
            and challenge["file_condition"] in file_conditions and text(challenge["oracle"])
        )
    if not isinstance(challenge, dict) or not all(text(challenge.get(k)) for k in ("oracle", "expected")):
        return False
    steps = challenge.get("actions")
    if not _ordered_actions(steps) or any("selector" in step for step in steps) or len(challenge["expected"]) > 350:
        return False
    operands = [s["value"] for s in steps if s["op"] in ("fill", "select") and text(s["value"])]
    if _normalized(challenge["expected"]) in {_normalized(v) for v in operands}:
        return False
    frozen = _frozen_operands(work)
    fresh = any(_normalized(v) not in frozen for v in operands)
    if claim["requested_scope"] == "bounded_workflow":
        return _bounded_case(claim, passages, operands, fresh)
    # A proposed lookup table can list extra entries in the prose scope outside acceptance_conditions.
    given = _normalized(json.dumps(proposal, ensure_ascii=False))
    return any(_normalized(v) not in frozen and not re.search(
        r"(?<!\w)" + re.escape(_normalized(v)) + r"(?!\w)", given) for v in operands)


def _resolve(prior, resolutions, primary, primary_pin, sources, passages, previously_observed):
    holds = {r["record_sha256"]:r for r in prior if r["verdict"] == "HOLD"}
    if any("history_incomplete" in r for r in prior) or not isinstance(resolutions, list) or len(resolutions) != len(holds):
        return False
    for row in resolutions:
        if not isinstance(row, dict) or not all(text(row.get(k)) for k in ("record_sha256","quote","source_sha256","reason")):
            return False
        finding = holds.pop(row["record_sha256"], None)
        if not finding or row["source_sha256"] != primary_pin:
            return False
        if (digest(material(primary, sources[primary])) in finding["source_material_sha256"]
                or not any(row["quote"] in p for p in passages)
                or previously_observed is None or previously_observed(finding, row["quote"])):
            return False
    return True


def admission_alignment(packet, vote, source_bytes, prior=(), *, previously_observed=None, file_enabled=False):
    """Assess immutable native inputs. The caller authenticates the reviewer, revision and source bytes."""
    claim = vote.get("demand_alignment")
    if vote.get("verdict") != "PASS" or not isinstance(claim, dict) or not text(claim.get("rationale")):
        return rejected(MISSING)
    proposal = packet["proposal"]
    work = proposal["work_item"]
    binding = verified(proposal, source_bytes, frozen_sources=packet["sources"], stack_question=True)
    if not binding:
        return rejected(QUOTE)
    primary = binding["source_url"]
    if primary not in source_bytes:
        return rejected(QUOTE)
    passages = question_passages(binding, source_bytes) or material(primary, source_bytes[primary])
    scopes = [work.get("scope"), work.get("task")]
    if (not text(claim.get("request_quote")) or not any(claim["request_quote"] in p for p in passages)
            or not text(claim.get("scope_quote")) or not any(claim["scope_quote"] in p for p in scopes if text(p))):
        return rejected(QUOTE)
    if (claim.get("requested_scope") not in ("bounded_workflow","variable_inputs")
            or claim.get("work_scope") != claim["requested_scope"]):
        return rejected(SCOPE)
    if not _challenge(claim, proposal, passages, file_enabled=file_enabled):
        return rejected(CHALLENGE)
    primary_pin = next(s["sha256"] for s in packet["sources"] if s["url"] == primary)
    if not _resolve(prior, claim.get("prior_resolutions"), primary, primary_pin, source_bytes, passages, previously_observed):
        return rejected(HISTORY)
    return dict(verified=True, reason=claim["rationale"], request_quote=claim["request_quote"],
                scope_quote=claim["scope_quote"], challenge=dict(claim["challenge"]), work_sha256=digest(work),
                primary_source_sha256=primary_pin, requested_scope=claim["requested_scope"],
                **{k:claim[k] for k in ("boundary_quote","bound","requester_case_quote") if k in claim},
                prior_resolutions=claim["prior_resolutions"])


def release_alignment(admission_proof, vote, peer, *, file_qa=None):
    if not admission_proof.get("verified") or vote.get("verdict") != "PASS" or not text(vote.get("demand_reason")):
        return rejected(UNPROVEN)
    challenge = admission_proof["challenge"]
    if "file_condition" in challenge:
        ref = vote.get("demand_assertion")
        if not file_qa or file_qa.get("status") != "passed" or not isinstance(ref, str) or not ref.startswith("file:"):
            return rejected(UNPROVEN)
        row = file_qa["cases"].get(ref[5:], {})
        pin = row.get("receipt_sha256", "")
        if type(row.get("condition")) is not int or row["condition"] != challenge["file_condition"] or not re.fullmatch("[0-9a-f]{64}", pin):
            return rejected(UNPROVEN)
        return dict(verified=True, reason=vote["demand_reason"], assertion=ref,
                    receipt_sha256=pin, admission_sha256=digest(admission_proof))
    for i, case in enumerate(peer.get("cases", [peer]), 1):
        proof = case["browser_evidence"]
        ref = f"{i}.{len(proof['steps'])}"
        if (peer.get("status") != "passed" or ref != vote.get("demand_assertion") or proof["status"] != "passed"
                or not re.fullmatch("[0-9a-f]{64}", proof["receipt_sha256"]) or not proof["steps"]
                or not all(r["passed"] is True for r in proof["steps"])):
            continue
        *actions, result = proof["steps"]
        if [{k:v for k,v in row["step"].items() if k != "selector"} for row in actions] != challenge["actions"]:
            continue
        assertion = result["step"]
        op = assertion["op"]
        field = "value" if op == "assert_value" else "text"
        if (op in ("assert_text","assert_text_exact","assert_value") and result["observed"].get("matched") is True
                and assertion.get("contains", assertion.get("value")) == challenge["expected"]
                and result["observed"].get(field) == challenge["expected"]):
            return dict(verified=True, reason=vote["demand_reason"], assertion=ref,
                        receipt_sha256=proof["receipt_sha256"], admission_sha256=digest(admission_proof))
    return rejected(UNPROVEN)


def with_shape(payload, *extra):
    limits = payload["worker_limits"]
    # Workers accept a final object matching a required-key subset. HOLD is still possible without the extra fields.
    shapes = limits["final_shapes"]
    return dict(payload, worker_limits=dict(limits, final_shapes=[s + list(extra) for s in shapes] + shapes))


def review_input(config, packet, payload):
    from private_prior_demand import selected_history
    prior = selected_history(config, packet, payload.get("primary_request_evidence"))
    instruction = CONTRACT
    if payload.get(FILE_FLAG) is True:
        instruction += (
            " For an authorized work item with file_io conditions, instead identify the original variable-input "
            "file requirement by challenge={file_condition,oracle}. file_condition is the 1-based frozen condition. "
            "Explain a reproducible byte-level oracle. The separate reviewer-only turn will commit the hidden cases. "
            "A DOM display or snapshot cannot establish the file behavior. HOLD for an unsupported format, "
            "a fixed example or a simulated operation."
        )
        if payload.get(OFFICE_FLAG) is True:
            instruction += " For office_formats use independently verifiable document structure as the oracle."
    return dict(with_shape(payload, "demand_alignment"), group_demand_alignment_v1=True, prior_demand_findings=prior,
                response_contract=payload["response_contract"] + "\n" + instruction)


def native_reply(db, mission, attempt, vote):
    from collab_runtime.native_results import goal_result
    from private_review_quote_repair import _receipt
    receipt = _receipt(db, mission, attempt)
    if receipt["status"] != "completed" or receipt["captures"] or goal_result(
            dict(receipt, wire_format="json-or-single-fence"), "hermes") != vote:
        raise ValueError("demand review differs from its native closed receipt")


def recorded_admission(db, mission, packet, payload, vote, attempt):
    native_reply(db, mission, attempt, vote)
    from private_prior_demand import previously_observed, selected_history
    config = json.loads((Path(db.execute("PRAGMA database_list").fetchone()[2]).parent/"contract.json").read_bytes())
    sources = {s["url"]: _raw_source(db, s) for s in packet["sources"]}
    primary = verified(packet["proposal"], sources, frozen_sources=packet["sources"], stack_question=True)
    if payload.get("primary_request_evidence") != primary:
        raise ValueError("review differs from the frozen primary source")
    prior = selected_history(config, packet, primary)
    if payload.get(FLAG) is not True or prior != payload.get("prior_demand_findings"):
        raise ValueError("review differs from frozen same-request history")
    if (payload.get(FILE_FLAG) is True) != (config.get(FILE_FLAG) is True):
        raise ValueError("review differs from its frozen file acceptance authorization")
    if (payload.get(OFFICE_FLAG) is True) != (config.get(OFFICE_FLAG) is True):
        raise ValueError("review differs from its frozen office acceptance authorization")
    return admission_alignment(packet, vote, sources, prior,
                               previously_observed=lambda finding, quote: previously_observed(config, finding, quote),
                               file_enabled=config.get(FILE_FLAG) is True)


def enrolled(db, mission, revision):
    return db.execute("SELECT 1 FROM journal WHERE mission=? AND event=? AND subject=?",
                      (mission, FLAG, revision)).fetchone() is not None


def admitted_challenge(db, mission, revision):
    from private_acceptance_coverage import _coverage_evidence
    if not enrolled(db, mission, revision):
        return None
    row = db.execute("SELECT json_extract(body,'$.review_attempt') FROM native_review_decisions "
                     "WHERE mission=? AND revision=?", (mission, revision)).fetchone()
    _, _, admission = _coverage_evidence(db, mission, revision, row[0])
    proof = admission["demand_alignment"]
    if not proof["verified"]:
        raise ValueError("candidate has no independently verified requester-level challenge")
    return proof


def assess_native_release(db, mission, revision, attempt, payload, vote, peer, assessment, *, file_qa=None):
    admission = admitted_challenge(db, mission, revision)
    if admission is None:
        return
    from collab_runtime.native_review import _terminal
    _, peer_vote, peer_input = _terminal(db, mission, peer["attempt"])
    native_reply(db, mission, attempt, vote)
    native_reply(db, mission, peer["attempt"], peer_vote)
    if admission != payload.get("demand_challenge") or admission != peer_input.get("demand_challenge"):
        raise ValueError("peer QA or release review differs from the frozen independent challenge")
    assessment["demand_alignment"] = release_alignment(admission, vote, peer, file_qa=file_qa)
