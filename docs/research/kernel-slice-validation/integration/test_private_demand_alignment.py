"""Requester-level proof stays independent of the work item's own examples."""
from copy import deepcopy
from hashlib import sha256

from test_private_stack_question_identity import API, WEB, document, item


def fixture():
    quote = "I need to double any measurement I enter, offline."
    raw = document(item(body=quote))
    scope = "Double arbitrary decimal inputs offline."
    work = {"scope": scope, "acceptance_conditions": [
        {"condition": "Double a measurement", "input": "6", "expected": "12"}]}
    frozen = {"proposal": {"primary_request_url": WEB, "sources": [API], "proposal": scope, "work_item": work},
              "sources": [{"url": API, "sha256": sha256(raw).hexdigest(), "length": len(raw)}]}
    challenge = {"actions": [{"op": "fill", "value": "17.5"}, {"op": "click"}],
                 "expected": "35", "oracle": "Doubling 17.5 yields 35 by arithmetic."}
    claim = {"request_quote": quote, "requested_scope": "variable_inputs", "work_scope": "variable_inputs",
             "scope_quote": scope, "rationale": "The proposed calculation accepts the user's own measurements.",
             "challenge": challenge, "prior_resolutions": []}
    return frozen, {API: raw}, {"verdict": "PASS", "demand_alignment": claim}


def test_review_requires_requester_scope_and_an_independent_positive_challenge():
    from private_demand_alignment import admission_alignment
    packet, sources, vote = fixture()
    assert admission_alignment(packet, vote, sources)["verified"]
    assert not admission_alignment(packet, {"verdict": "PASS"}, sources)["verified"]
    for field, replacement in [
        ("request_quote", "quoted from a different record"),
        ("work_scope", "bounded_workflow"), ("scope_quote", "unapproved idea"),
        ("challenge", dict(vote["demand_alignment"]["challenge"], actions=[{"op":"fill","value":"6"}])),
    ]:
        changed = deepcopy(vote)
        changed["demand_alignment"][field] = replacement
        assert not admission_alignment(packet, changed, sources)["verified"], field


def test_frozen_challenge_must_act_on_and_observe_the_exact_case():
    from private_demand_alignment import admission_alignment, release_alignment
    packet, sources, vote = fixture()
    admission = admission_alignment(packet, vote, sources)
    final = {"verdict":"PASS", "demand_assertion":"1.3", "demand_reason":"The independent value was doubled."}
    steps = [{"op":"fill","value":"17.5","selector":"#measurement"}, {"op":"click","selector":"#double"},
             {"op":"assert_text","contains":"35","selector":"#output"}]
    rows = [{"step":s, "passed":True,"observed":{} } for s in steps]
    rows[-1]["observed"] = {"matched":True,"text":"35"}
    peer = {"status":"passed","cases":[{"browser_evidence":{"status":"passed","receipt_sha256":"b"*64,"steps":rows}}]}
    assert release_alignment(admission, final, peer)["verified"]
    for bad in ["6", "17.50"]:
        altered = deepcopy(peer)
        altered["cases"][0]["browser_evidence"]["steps"][0]["step"]["value"] = bad
        assert not release_alignment(admission, final, altered)["verified"]
    rows[-1]["observed"]["text"] = "No result for 35"
    assert not release_alignment(admission, final, peer)["verified"]


def test_file_demand_requires_opt_in_and_a_receipt_for_its_exact_frozen_condition():
    from private_demand_alignment import admission_alignment, release_alignment

    packet, sources, vote = fixture()
    work = packet["proposal"]["work_item"]
    work["acceptance_conditions"][0]["file_io"] = True
    assert not admission_alignment(packet, vote, sources, file_enabled=True)["verified"]
    vote["demand_alignment"]["challenge"] = {"file_condition": 1, "oracle": "Double the file's measurement."}
    assert not admission_alignment(packet, vote, sources)["verified"]
    admission = admission_alignment(packet, vote, sources, file_enabled=True)
    assert admission["verified"] and admission["challenge"]["file_condition"] == 1
    vote["demand_alignment"]["challenge"]["file_condition"] = True
    assert not admission_alignment(packet, vote, sources, file_enabled=True)["verified"]
    final = {"verdict": "PASS", "demand_assertion": "file:measure", "demand_reason": "Doubled the held-out file."}
    receipts = {"status": "passed", "cases": {"measure": {"condition": 1, "receipt_sha256": "b" * 64}}}
    assert release_alignment(admission, final, {})["verified"] is False
    assert release_alignment(admission, final, {}, file_qa=receipts)["verified"] is True
    receipts["cases"]["measure"]["condition"] = 2
    assert release_alignment(admission, final, {}, file_qa=receipts)["verified"] is False


def test_repeated_hold_requires_novel_material_that_addresses_the_actual_prior_gap():
    from collab_runtime.store import digest
    from private_demand_alignment import admission_alignment
    from private_investigation_history import material
    packet, sources, vote = fixture()
    old = {"record_sha256": "f"*64, "verdict":"HOLD","source_material_sha256":[digest(material(API, sources[API]))]}
    proof = vote["demand_alignment"]
    proof["prior_resolutions"] = [{"record_sha256":old["record_sha256"], "source_sha256":packet["sources"][0]["sha256"],
                                    "quote":proof["request_quote"], "reason":"The public document clarifies arbitrary input."}]
    assert not admission_alignment(packet, vote, sources, [old], previously_observed=lambda *_: False)["verified"]
    old["source_material_sha256"] = ["b"*64]
    assert not admission_alignment(packet, vote, sources, [old], previously_observed=lambda *_: True)["verified"]
    assert admission_alignment(packet, vote, sources, [old], previously_observed=lambda *_: False)["verified"]


def test_private_package_needs_the_hidden_challenge_even_after_frozen_example_passes(tmp_path, monkeypatch):
    import json
    import sys

    import private_mission
    from private_feishu_service import run_private
    from private_mission_portfolio import audit
    from private_mission_transport import identity
    from test_private_group_evidence_preflight import StackQuestionStation
    from test_private_group_source_supplement import setup_routes

    _, _, vote = fixture()
    claim = vote["demand_alignment"]
    challenge = claim["challenge"]

    class Station(StackQuestionStation):
        quote = claim["request_quote"]

        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            p = packet["payload"]
            if "approved_input" in p:
                assert challenge["actions"][0]["value"] not in json.dumps(p)
                output = ("String(Number(m.value)*2)" if mode == "complete" else "'12'")
                html = '<input id="m"><button onclick="out.textContent=' + output + '">Double</button><output id="out"></output>'
                answer = dict(filename="index.html", content=html, release_notes="Private.", announcement="Private.",
                              steps=[{"op":"click","selector":"button"},{"op":"assert_visible","selector":"#out"}])
            elif "qa_candidate" in p:
                assert p["demand_challenge"]["challenge"] == challenge
                cases = [[{"op":"fill","selector":"#m","value":v},{"op":"click","selector":"button"},
                          {"op":"assert_text","selector":"#out","contains":answer}] for v, answer in [
                              ("6","12"), ("17.5","35")]]
                if mode == "samples_only":
                    cases = cases[:1]
                answer = dict(reason="Exercise the admitted example and challenge.", cases=[{"steps":x} for x in cases])
            elif "release_candidate" in p:
                answer = dict(candidate_sha256=p["release_candidate"], verdict="PASS", reason="Observed.",
                              coverage=[{"condition":1,"assertion":"1.3","reason":"Frozen operand passed."}],
                              demand_assertion="1.3" if mode == "samples_only" else "2.3",
                              demand_reason="Doubled a held-out measurement.")
            else:
                raw = super().invoke(argv, **kwargs)
                receipt = json.loads(raw)
                answer = json.loads(receipt["final_response"])
                if "proposal" in answer:
                    answer.update(proposal=claim["scope_quote"], work_item=fixture()[0]["proposal"]["work_item"])
                elif "review_packet" in p:
                    assert p["prior_demand_findings"] == []
                    answer.update(coverage=[dict(condition=1,supported=True,method="Double in the browser",
                                                 action={"op":"fill","value":"6"},assertion={"op":"assert_text","contains":"12"})])
                    if mode != "legacy_vote":
                        answer["demand_alignment"] = claim
                else:
                    return raw
                receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(answer)
                return json.dumps(receipt).encode()
            native = "native-" + packet["attempt"]
            return json.dumps(dict(identity(packet), hostname=self.config["hostname"], source_sha256=self.config["sha256"],
                                   status="completed", native_id=native, captures=[], final_response=json.dumps(answer),
                                   turns=[dict(turn_id=native, response=json.dumps(answer))])).encode()

    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n:Station(n, True) for n in ("mac","ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda spec:routes[spec["hostname"]])
    cfg.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True, group_stack_question_identity_v1=True,
               group_review_quote_repair_v1=True, group_review_evidence_handoff_v2=True, group_ledger_summary_v1=True,
               private_acceptance_coverage_v1=True, group_demand_alignment_v1=True,
               browser_python=sys.executable, peer_browser_revision_v1={"required_acceptance":["Verify both outcomes"]},
               nodes={n:r.config for n,r in routes.items()}, public_request_channels=[{"url":Station.index}])
    for mode in ("legacy_vote", "samples_only", "wrong_behavior", "complete"):
        directory = tmp_path/mode
        report = run_private(directory, cfg)
        project, = json.loads((directory/"observation.json").read_bytes())["projects"]
        if mode == "legacy_vote":
            assert project["development_starts"] == 0 and "decision" not in project
        elif mode == "samples_only":
            assert project["development_starts"] == 1 and "release_acceptance" not in project
            assert project["release_coverage"]["missing"] == []
            assert project["release_coverage"]["demand_alignment"]["verified"] is False
        elif mode == "wrong_behavior":
            assert project["development_starts"] == 1 and "release_acceptance" not in project
            assert project["release_blocked"] == "independent_browser_failed"
            sample, held_out = project["independent_browser"]["cases"]
            assert sample["browser_evidence"]["status"] == "passed"
            assert held_out["browser_evidence"]["steps"][-1]["observed"]["text"] == "12"
        else:
            assert project["release_acceptance"]["verdict"] == "PASS"
        assert audit(directory)["children"][0]["release_pass"] is (mode == "complete")
        assert run_private(directory, cfg) == report


def test_generic_request_quote_cannot_turn_broad_translation_into_a_bounded_phrasebook():
    from private_demand_alignment import admission_alignment
    packet, sources, vote = fixture()
    question = "Can translate sentences from French to English;"
    offline = "Works in Windows 10."
    raw = document(item(body=f"<p>{question}</p><p>{offline}</p>"))
    sources[API] = raw
    packet["sources"][0].update(sha256=sha256(raw).hexdigest(),length=len(raw))
    scope = "A phrasebook for Windows 10 with Bonjour returning Hello."
    packet["proposal"]["work_item"] = dict(scope=scope,acceptance_conditions=[{"input":"Bonjour","expected":"Hello"}])
    claim = vote["demand_alignment"]
    claim.update(requested_scope="bounded_workflow",work_scope="bounded_workflow",request_quote=question,scope_quote=scope,
                 challenge={"actions":[{"op":"fill","value":"Bonjour"}],"expected":"Hello","oracle":"Basic greeting."})
    assert not admission_alignment(packet,vote,sources)["verified"]
    claim.update(boundary_quote=offline, bound="Windows 10", requester_case_quote=offline)
    assert not admission_alignment(packet,vote,sources)["verified"]
    bounded = "For this fixed phrasebook I only need Bonjour to return Hello."
    sources[API] = document(item(body=f"<p>Provide a pocket phrasebook.</p><p>{bounded}</p>"))
    packet["sources"][0].update(sha256=sha256(sources[API]).hexdigest(),length=len(sources[API]))
    claim.update(request_quote="Provide a pocket phrasebook.",boundary_quote=bounded,bound="Bonjour",
                 requester_case_quote=bounded)
    assert admission_alignment(packet,vote,sources)["verified"]


def test_echoing_a_heldout_operand_or_reviewing_an_incomplete_history_is_insufficient():
    from private_demand_alignment import admission_alignment
    packet, sources, vote = fixture()
    old = {"record_sha256":"a"*64,"verdict":"PASS","history_incomplete":{"total":9}}
    assert not admission_alignment(packet, vote, sources, [old])["verified"]
    vote["demand_alignment"]["challenge"]["expected"] = "17.5"
    assert not admission_alignment(packet, vote, sources)["verified"]


def test_novel_unrelated_record_cannot_overrule_primary_requester():
    from private_demand_alignment import admission_alignment
    packet, sources, vote = fixture()
    url = "https://unrelated.example/new-request"
    raw = b"I only need one canned example."
    pin = sha256(raw).hexdigest()
    packet["sources"].append({"url":url, "length":len(raw), "sha256":pin})
    sources[url] = raw
    finding = {"record_sha256":"a"*64, "verdict":"HOLD","source_material_sha256":["b"*64]}
    vote["demand_alignment"]["prior_resolutions"] = [
        {"record_sha256":finding["record_sha256"],"quote":raw.decode(),"source_sha256":pin,
         "reason":"This user accepts a single fixed example."}]
    assert not admission_alignment(packet, vote, sources, [finding], previously_observed=lambda *_:False)["verified"]
