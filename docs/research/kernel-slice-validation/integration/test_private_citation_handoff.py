"""A researcher's selection binds shown source text separately from its interpretation."""
from hashlib import sha256
import json

import pytest
from collab_runtime.store import digest
from private_evidence_handoff import EvidenceGap
from test_private_stack_question_identity import API, WEB, document, item


def inputs():
    other = API.replace("42?", "42/answers?")
    source = document(item(title="Record all my measurements", body="<p>Please save each entry.</p>"))
    answers = b'{ "items" : [], "has_more": false, "quota_remaining": 5 }'
    sources = {url:(raw,dict(url=url,sha256=sha256(raw).hexdigest(),bytes=len(raw),mime="application/json"))
               for url,raw in [(API,source),(other,answers)]}
    proposal = {"sources":list(sources),"primary_request_url":WEB}
    answer = dict(proposal_sha256=digest(proposal),counterevidence=[],unresolved=[], observations=[
        dict(url=API, select={"field":["items",0,"title"]}, interpretation="The user wants to keep readings."),
        dict(url=other, select={"field":["items"]}, interpretation="There were no answers in this response.")])
    return proposal,answer,sources,{"attempt":"selection"}


def test_one_native_selection_per_role_separates_raw_fields_from_conclusions():
    from private_citation_handoff import resolve
    proposal,answer,sources,receipt=inputs()
    evidence=resolve(proposal, answer, sources, receipt)
    primary,support=evidence["observations"]
    assert (primary["quote"], primary["role"]) == ("Record all my measurements", "primary_request")
    assert support["role"] == "supporting" and support["quote"] == '"items" : []'
    assert support["source_sha256"] == sources[support["url"]][1]["sha256"]
    assert support["interpretation"] == answer["observations"][1]["interpretation"]
    answer["observations"][0]["select"] = {"literal":"Please save each entry."}
    assert resolve(proposal,answer,sources,receipt)["observations"][0]["quote"] == "Please save each entry."


def test_spliced_quotes_structural_metadata_and_fields_outside_the_shown_view_stay_blocked():
    from private_citation_handoff import resolve
    proposal,answer,sources,receipt=inputs()
    for bad in ({"literal":"Please save ... each entry."},{"literal":"Record all my measurements — user confirms"},
                {"field":["items",0,"question_id"]}):
        answer["observations"][0]["select"]=bad
        with pytest.raises(EvidenceGap):
            resolve(proposal,answer,sources,receipt)
    answer["observations"][0]["select"]={"field":["items",0,"title"]}
    other=proposal["sources"][1]
    raw=json.dumps({"early":"copied","padding":"x"*3000,"late":"copied"}).encode()
    sources[other]=raw,dict(sources[other][1],sha256=sha256(raw).hexdigest(),bytes=len(raw))
    answer["observations"][1]["select"]={"field":["late"]}
    with pytest.raises(EvidenceGap):
        resolve(proposal,answer,sources,receipt)


def test_correction_pinpoints_a_duplicate_and_the_invisible_field_in_the_other_citation():
    from private_citation_handoff import repair_payload, resolve_repair

    proposal, answer, sources, receipt = inputs()
    primary, supporting = answer["observations"]
    malformed = dict(answer, observations=[primary, primary, dict(supporting, select={"field":["items", 3]})])
    repair = repair_payload(proposal, malformed, sources, receipt, objective="Check the source", parent_goal="Find a need")
    assert repair["citation_errors"] == [
        dict(url=primary["url"], expected=1, received=2),
        dict(url=supporting["url"], expected=1, received=1,
             error="observation field was not completely displayed at that path"),
    ]
    assert not repair["unchanged_observations"]
    receipt_of_correction = {"attempt":"repair", "captures":[]}
    correction = dict(proposal_sha256=answer["proposal_sha256"], observations=[primary, supporting])
    evidence = resolve_repair(proposal, malformed, sources, receipt, correction, receipt_of_correction)
    assert [row["quote"] for row in evidence["observations"]] == ["Record all my measurements", '"items" : []']
    with pytest.raises(EvidenceGap, match="unexpected recheck GET"):
        resolve_repair(proposal, malformed, sources, receipt, correction,
                       dict(receipt_of_correction, captures=[{"requested_url":primary["url"]}]))


def test_same_size_reply_with_a_bad_duplicate_offers_missing_citation_correction():
    from private_citation_handoff import repair_payload, resolve

    proposal, answer, sources, receipt = inputs()
    primary, supporting = answer["observations"]
    duplicate = dict(primary, select={"field":["items", 3, "title"]})
    malformed = dict(answer, observations=[primary, duplicate])
    with pytest.raises(EvidenceGap, match="field was not completely displayed"):
        resolve(proposal, malformed, sources, receipt)
    repair = repair_payload(proposal, malformed, sources, receipt, objective="Check the source", parent_goal="Find a need")
    assert repair["citation_errors"] == [
        dict(url=primary["url"], expected=1, received=2),
        dict(url=supporting["url"], expected=1, received=0),
    ]
    bad_url = dict(duplicate, url="https://example.org/additional")
    with pytest.raises(EvidenceGap):
        repair_payload(proposal, dict(answer, observations=[primary, duplicate, bad_url]), sources, receipt,
                       objective="Check the source", parent_goal="Find a need")


@pytest.mark.parametrize("path", [["rows"], ["rows", 0, "body_excerpt"]])
def test_selector_correction_preserves_valid_rows_and_checks_the_original_view(path):
    from private_citation_handoff import repair_payload, resolve_repair

    proposal, answer, sources, receipt = inputs()
    primary, _ = answer["observations"]
    url = "https://api.github.com/repos/example/reader/issues/37/comments?per_page=10&page=1"
    raw = b"[]"
    captures = {primary["url"]: sources[primary["url"]],
                url: (raw, dict(url=url, sha256=sha256(raw).hexdigest(), bytes=len(raw),
                                mime="application/json", presentation="github_discussion"))}
    proposal["sources"] = list(captures)
    invalid = dict(url=url, select={"field": path}, interpretation="The response shows no comments.")
    answer.update(proposal_sha256=digest(proposal), observations=[primary, invalid])
    repair = repair_payload(proposal, answer, captures, receipt, objective="Check the source",
                            parent_goal="Find a need", allow_selector_repair=True)
    error, = repair["citation_errors"]
    assert error["url"] == url and error["received"] == error["expected"] == 1
    assert repair["unchanged_observations"] == [primary]
    corrected = dict(invalid, select={"literal": "[]"})
    correction = dict(proposal_sha256=answer["proposal_sha256"], observations=[primary, corrected])
    correction_receipt = {"attempt": "repair", "captures": []}
    verified = resolve_repair(proposal, answer, captures, receipt, correction, correction_receipt,
                              allow_selector_repair=True)
    assert [row["quote"] for row in verified["observations"]] == ["Record all my measurements", "[]"]
    with pytest.raises(EvidenceGap, match="changed a row"):
        resolve_repair(proposal, answer, captures, receipt,
                       dict(correction, observations=[dict(primary, interpretation="Edited."), corrected]),
                       correction_receipt, allow_selector_repair=True)
    with pytest.raises(EvidenceGap, match="absent from the verified source"):
        resolve_repair(proposal, answer, captures, receipt,
                       dict(correction, observations=[primary, dict(corrected, select={"literal": "github_issue_comments"})]),
                       correction_receipt, allow_selector_repair=True)


def test_selector_coordinates_bind_complete_fields_and_ranges_to_the_frozen_display():
    from private_citation_handoff import repair_payload, resolve_repair

    proposal, answer, captures, receipt = inputs()
    primary, supporting = answer["observations"]
    old_selection = dict(primary, select={"literal": "The user would love to save the entries!"})
    failed = dict(answer, observations=[old_selection, supporting])
    options = dict(allow_selector_repair=True, allow_selector_coordinates=True)
    repaired = repair_payload(proposal, failed, captures, receipt, objective="Check the source",
                              parent_goal="Find a need", **options)
    affected, = repaired["citation_errors"]
    assert affected["displayed_fields"] == [["items", 0, "title"], ["items", 0, "body"]]
    assert repaired["unchanged_observations"] == [supporting]
    view = repaired["prior_firsthand_sources"][0]["excerpt"]
    assert affected["displayed_sha256"] == sha256(view.encode()).hexdigest()
    assert repaired["worker_limits"]["max_reads"] == 0
    assert repaired["worker_limits"]["max_turns"] == 1

    closed = {"attempt": "coordinate-repair", "captures": []}
    title = "Record all my measurements"
    start = view.index(title)
    for selection in ({"field": ["items", 0, "title"]}, {"displayed_range": [start, start + len(title)]}):
        correction = dict(proposal_sha256=answer["proposal_sha256"],
                          observations=[dict(primary, select=selection), supporting])
        verified = resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)
        assert verified["observations"][0]["quote"] == title
        assert verified["observations"][0]["select"] == selection
    for selection in ({"literal": title}, {"field": ["items", 0, "question_id"]},
                      {"displayed_range": [start, len(view) + 1]}, {"displayed_range": [False, 5]}):
        correction = dict(proposal_sha256=answer["proposal_sha256"],
                          observations=[dict(primary, select=selection), supporting])
        with pytest.raises(EvidenceGap):
            resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)
    correction["observations"] = [primary, dict(supporting, interpretation="Edited.")]
    with pytest.raises(EvidenceGap, match="changed a row"):
        resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)


def test_primary_range_must_locate_title_or_body_even_when_metadata_contains_same_text():
    from private_citation_handoff import repair_payload, resolve_repair

    proposal, answer, captures, receipt = inputs()
    primary, supporting = answer["observations"]
    raw = document(item(title="Record all 42 measurements", body="<p>Please save each entry ☃ and 2603.</p>"))
    raw_url = primary["url"]
    captures[raw_url] = raw, dict(captures[raw_url][1], bytes=len(raw), sha256=sha256(raw).hexdigest())
    failed = dict(answer, observations=[dict(primary, select={"field": ["items", 0, "question_id"]}), supporting])
    options = dict(allow_selector_repair=True, allow_selector_coordinates=True)
    plan = repair_payload(proposal, failed, captures, receipt, objective="Check the source",
                          parent_goal="Find a need", **options)
    visible = plan["prior_firsthand_sources"][0]["excerpt"]
    metadata_offset = visible.index("42")
    escape_offset = visible.index(r"\u2603") + 2
    title_offset = visible.index("all 42") + len("all ")
    closed = {"attempt": "coordinate-repair", "captures": []}
    correction = dict(proposal_sha256=answer["proposal_sha256"], observations=[
        dict(primary, select={"displayed_range": [metadata_offset, metadata_offset + 2]}), supporting,
    ])
    with pytest.raises(EvidenceGap, match="range must be inside"):
        resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)
    correction["observations"][0]["select"] = {"displayed_range": [escape_offset, escape_offset + 4]}
    with pytest.raises(EvidenceGap, match="range must be inside"):
        resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)
    correction["observations"][0]["select"] = {"displayed_range": [title_offset, title_offset + 2]}
    result = resolve_repair(proposal, failed, captures, receipt, correction, closed, **options)
    assert result["observations"][0]["quote"] == "42"


@pytest.mark.parametrize("repair", [None, "duplicate", "changes_scope", "without_opt_in",
                                    "selector", "selector_without_opt_in", "selector_bad_notes",
                                    "selector_coordinates", "assigned_reads"])
def test_assigned_investigator_selects_its_own_source_before_independent_review(tmp_path,monkeypatch,repair):
    from contextlib import closing
    import private_mission
    from private_feishu_observation import audited_review_handoff
    from private_feishu_service import run_private
    from private_group_reference import source_db
    from private_mission_transport import identity
    from test_private_group_evidence_preflight import StackQuestionStation
    from test_private_group_source_supplement import setup_routes

    assigned_reads = repair == "assigned_reads"
    if assigned_reads:
        repair = None
    selector_problem = repair in ("selector", "selector_without_opt_in", "selector_bad_notes", "selector_coordinates")
    correction_expected = repair in ("duplicate", "changes_scope", "selector", "selector_coordinates")
    review_expected = repair in (None, "duplicate", "selector", "selector_coordinates")

    class Station(StackQuestionStation):
        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet=json.loads(kwargs["input"])
            p=packet["payload"]
            assert (p.get("worker_limits", {}).get("require_assigned_read_attempts") is True) == (
                assigned_reads and bool(p.get("revision_reason"))
            )
            selection = dict(url=self.primary, select={"field":["items",0,"title"]},
                             interpretation="The title limits this evidence to saved observations.")
            if "citation_errors" in p:
                assert self.config["hostname"] == "ubuntu"
                errors = ([dict(url=self.primary, expected=1, received=1,
                                error="observation field was not completely displayed at that path")]
                          if selector_problem else [dict(url=self.primary, expected=1, received=3)])
                if repair == "selector_coordinates":
                    error, = p["citation_errors"]
                    assert error["url"] == self.primary and ["items", 0, "title"] in error["displayed_fields"]
                else:
                    assert p["citation_errors"] == errors
                assert p["worker_limits"]["max_reads"] == 0
                assert p["worker_limits"]["max_turns"] == 1
                assert "numbered_index_urls" not in p
                assert [item["url"] for item in p["prior_firsthand_sources"]] == [self.primary]
                answer = dict(proposal_sha256=p["proposal_sha256"], observations=[selection])
                if repair == "changes_scope":
                    answer["proposal"] = "Build something else."
            elif "review_packet" in p:
                assert self.config["hostname"] == "mac" and review_expected
                evidence=p["proposer_evidence_handoff"]
                record,=evidence["observations"]
                assert record["field_value"] == "Read a saved observation"
                assert record["interpretation"] == "The title limits this evidence to saved observations."
                assert evidence["counterevidence"] == ["The claimed benefit might already be available."]
                assert evidence["unresolved"] == ["One record alone does not establish demand."]
                answer=dict(revision=p["review_packet"]["revision"], verdict="HOLD",
                            reason="[INSUFFICIENT] This single example does not establish the proposed benefit.")
            else:
                raw=super().invoke(argv,**kwargs)
                if p.get("revision_reason"):
                    assert p.get("group_citation_handoff_v1") is True
                    receipt=json.loads(raw)
                    answer=json.loads(receipt["final_response"])
                    if selector_problem:
                        answer["observations"] = [dict(selection, select={"field":["items", 0, "body_excerpt"]})]
                    else:
                        answer["observations"] = [selection] * (3 if repair else 1)
                    answer["counterevidence"] = ["The claimed benefit might already be available."]
                    answer["unresolved"] = ["" if repair == "selector_bad_notes"
                                            else "One record alone does not establish demand."]
                    receipt["turns"][-1]["response"]=receipt["final_response"]=json.dumps(answer)
                    return json.dumps(receipt).encode()
                return raw
            turn="reply-"+packet["attempt"]
            return json.dumps(dict(identity(packet), native_id=turn, hostname=self.config["hostname"],
                                   source_sha256=self.config["sha256"],status="completed",captures=[],
                                   final_response=json.dumps(answer),turns=[dict(turn_id=turn,response=json.dumps(answer))])).encode()

    _,cfg=setup_routes(monkeypatch,"index")
    routes={n:Station(n,False) for n in ("ubuntu","mac")}
    monkeypatch.setattr(private_mission,"Route",lambda cfg:routes[cfg["hostname"]])
    cfg.update(group_evidence_handoff_v1=True,group_primary_evidence_identity_v1=True,group_stack_question_identity_v1=True,
               group_review_quote_repair_v1=True,group_review_evidence_handoff_v2=True,group_ledger_summary_v1=True,
               private_acceptance_coverage_v1=True,group_demand_alignment_v1=True,group_citation_handoff_v1=True,
               nodes={n:r.config for n,r in routes.items()},public_request_channels=[{"url":Station.index}])
    if correction_expected or selector_problem:
        cfg["group_proposer_citation_repair_v1"] = True
    if repair in ("selector", "selector_bad_notes", "selector_coordinates"):
        cfg["group_proposer_selector_repair_v1"] = True
    if repair == "selector_coordinates":
        cfg["group_proposer_selector_coordinates_v1"] = True
    if assigned_reads:
        cfg["group_proposer_assigned_reads_v1"] = True
    report=run_private(tmp_path,cfg)
    child,=json.loads((tmp_path/"observation.json").read_bytes())["projects"]
    assert child["development_starts"] == 0
    with closing(source_db(tmp_path)) as db:
        row=db.execute("SELECT mission,payload FROM attempts WHERE step='independent-review'").fetchone()
        if not review_expected:
            assert row is None and child["release_blocked"] == "unverified_proposer_sources"
        else:
            assert child["decision"]["verdict"] == "HOLD"
            observed=audited_review_handoff(db,tmp_path,row["mission"],json.loads(row["payload"]))
            assert observed["observations"] == 1
            if repair:
                correction = db.execute("SELECT id FROM attempts WHERE step='proposal-citation-repair'").fetchone()[0]
                assert observed["citation_repair_attempt"] == correction
                receipt_path = tmp_path/"receipts"/(digest(correction) + ".json")
                native = receipt_path.read_bytes()
                receipt_path.write_text(json.dumps(dict(json.loads(native), mode="public_research")))
                try:
                    with pytest.raises(EvidenceGap, match="differs from its native result"):
                        audited_review_handoff(db,tmp_path,row["mission"],json.loads(row["payload"]))
                finally:
                    receipt_path.write_bytes(native)
        assert db.execute("SELECT count(*) FROM attempts WHERE step='proposal-citation-repair'").fetchone()[0] == correction_expected
        assert db.execute("SELECT count(*) FROM attempts WHERE step='proposal-revision'").fetchone()[0] == 1
    for node in routes.values():
        monkeypatch.setattr(node,"receipt",lambda *_a,**_kw:pytest.fail("resubmitted on replay"))
        monkeypatch.setattr(node,"capture",lambda *_a,**_kw:pytest.fail("fetched sources on replay"))
    assert run_private(tmp_path,cfg) == report


@pytest.mark.parametrize("flag", [True, False])
def test_assigned_reads_requires_the_existing_exact_citation_pipeline(tmp_path, flag):
    from private_mission import run_contract

    with pytest.raises(ValueError, match="group_proposer_assigned_reads_v1"):
        run_contract(tmp_path, {"group_proposer_assigned_reads_v1": flag})
    assert not (tmp_path / "contract.json").exists()
