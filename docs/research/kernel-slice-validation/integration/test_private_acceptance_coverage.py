from private_acceptance_coverage import assess_admission, assess_release, assertion_catalog

WORK = {"acceptance_conditions": [{"condition": "Compute a sum", "input": "2+3", "expected": "5"},
                                  {"condition": "Flag malformed input", "input": "xyz", "expected": "Invalid"}]}
ADMIT = {"coverage": [{"condition": i, "supported": True, "method": "Enter the sample and read the result"}
                      for i in (1, 2)]}


def test_admission_requires_one_supported_check_for_every_condition():
    assert not assess_admission(WORK, ADMIT)["missing"]
    assert assess_admission(WORK, {"coverage": ADMIT["coverage"][:1]})["missing"] == [2]
    bad = {"coverage": [ADMIT["coverage"][0], {**ADMIT["coverage"][1], "supported": False}]}
    assert assess_admission(WORK, bad)["missing"] == [2]
    assert assess_admission({"acceptance_conditions": ["check a real sync"]}, ADMIT)["missing"]


def test_final_vote_needs_distinct_executed_peer_assertions_on_expected_outputs():
    def step(op, **params):
        return {"passed": True, "step": dict(op=op, selector="#result", **params), "observed": {"matched": True}}
    proof = {"status": "passed", "receipt_sha256": "a"*64, "steps": [step("fill", value="2+3"),
             step("assert_visible"), step("assert_text", contains="5"), step("fill", value="xyz"),
             step("assert_text", contains="Invalid")]}
    catalog = assertion_catalog({"browser_evidence": proof})
    vote = {"coverage": [{"condition": n, "assertion": ref, "reason": "Observed frozen result"}
                         for n, ref in [(1, "1.3"), (2, "1.5")]]}
    assert assess_release(WORK, vote, catalog)["missing"] == []
    for wrong_ref in ("1.2", "1.3", "1.99"):
        bad = {"coverage": [vote["coverage"][0], {**vote["coverage"][1], "assertion": wrong_ref}]}
        assert assess_release(WORK, bad, catalog)["missing"] == [2]
    assert assess_release(WORK, {"coverage": []}, catalog)["missing"] == [1, 2]
    assert assertion_catalog({"browser_evidence": {**proof, "status": "failed"}}) == {}


def test_normal_project_enforces_independent_admission_and_final_coverage(tmp_path):
    import json
    import sys
    from pathlib import Path
    import pytest
    import private_mission as mission
    from private_html_smoke import CHROME
    from private_mission_portfolio import bundle_check
    from private_mission_transport import identity
    from test_private_peer_browser import PeerRoute

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")

    pair = [{"op": "click", "selector": "button"}] * 2

    class CoverageRoute(PeerRoute):
        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            payload = packet["payload"]
            if "children" in payload or "goal" in payload:
                answer = ({"summary": "Returned the received blocked result."} if "children" in payload
                          else {"rationale": "Check coverage", "assignments": [{"owner": "ubuntu", "objective": "read"}]})
                turn = "native-" + packet["attempt"]
                text = json.dumps(answer)
                return json.dumps(dict(identity(packet), status="completed", hostname=self.config["hostname"],
                                       source_sha256="fixed-worker", native_id=turn, final_response=text,
                                       captures=[], usage={}, turns=[{"turn_id": turn, "response": text}])).encode()
            if "private_qa_capabilities" not in payload:
                return super().invoke(argv, **kwargs)
            assert "directory/file pickers" in str(payload["private_qa_capabilities"]["unavailable"])
            contract = payload["response_contract"]
            # The pre-existing synthetic transport selects its native reply by the baseline contract.
            plain = {**packet, "payload": dict(payload)}
            plain["payload"]["response_contract"] = next(
                (x for x in (mission.PROPOSAL, mission.REVIEW, mission.RELEASE) if contract.startswith(x)), contract)
            response = json.loads(super().invoke(argv, **{**kwargs, "input": json.dumps(plain).encode()}))
            answer = json.loads(response["final_response"])
            if "proposal" in answer:
                answer["work_item"]["acceptance_conditions"] = [
                    {"condition": "Read a clicked control label", "input": "click", "expected": "Read"}]
                if mode == "ordered":
                    condition, = answer["work_item"]["acceptance_conditions"]
                    del condition["input"]
                    condition["inputs"] = pair
            elif "revision" in answer:
                answer["coverage"] = [] if mode == "admission-missing" else [
                    {"condition": 1, "supported": True, "method": "Click the button and check its visible text",
                     "action": {"op": "click"}, "assertion": {"op": "assert_text", "value": "Read"}}]
                if mode == "ordered":
                    row, = answer["coverage"]
                    del row["action"]
                    row["actions"] = pair
            elif "candidate_sha256" in answer:
                ref = "1.3" if mode == "ordered" else "1.2"
                observed = payload["observed_peer_assertions"][ref]
                assert observed["assertion"]["contains"] == "Read"
                if mode == "ordered":
                    assert observed["ordered_actions"] == pair
                answer["coverage"] = [{"condition": 1, "assertion": ref if mode in ("complete","ordered") else "1.99",
                                       "reason": "Verified label after click"}]
            response.update(identity(packet), final_response=json.dumps(answer))
            response["turns"][-1]["response"] = response["final_response"]
            return json.dumps(response).encode()

    for mode in ("admission-missing", "release-missing", "complete", "ordered"):
        directory = tmp_path / mode
        directory.mkdir()
        routes = {n: CoverageRoute(n) for n in ("mac", "ubuntu")}
        config = dict(nodes={n: r.config for n, r in routes.items()}, slots=8, mission="private-parent",
                      goal="Check frozen coverage", lead="mac", independent_browser_qa=True,
                      private_acceptance_coverage_v1=True, browser_python=sys.executable)
        if mode == "ordered":
            config["private_ordered_inputs_v1"] = True
            for route in routes.values():
                route.alternate_steps = [*pair, {"op":"assert_text","selector":"button","contains":"Read"}]
        run = mission.Run(directory, config)
        run.routes = run.closed_routes = routes
        if mode == "admission-missing":
            from unittest.mock import patch
            from private_mission_portfolio import audit
            with patch.object(mission, "Route", side_effect=lambda cfg: routes[cfg["hostname"]]):
                observation = mission.run_contract(directory, config)
                assert mission.run_contract(directory, config) == observation
            result, = observation["projects"]
            child, = audit(directory)["children"]
            assert child["release_blocked"] == "unverified_development_conditions" and child["starts"] == 0
        else:
            result = run.project("private", {"owner": "ubuntu", "objective": "Check coverage contract"})
        if mode == "admission-missing":
            from collab_runtime.kernel import Rejected
            from collab_runtime.native_review import NativeReviewGate, _terminal
            from collab_runtime.store import digest
            import sqlite3
            assert result["raw_review"]["vote"]["verdict"] == "PASS" and "decision" not in result
            alternate = NativeReviewGate(run.kernel)
            child = result["mission"]
            aid = result["raw_review"]["attempt"]
            with run.kernel.store.transaction(write=False) as db:
                actor, vote, _ = _terminal(db, child, aid)
            # Reconstruct the exact deterministic PASS identifier the previous gate would have issued.
            old_id = digest(dict(mission=child, revision=result["revision"], evidence_version=1, decision_version=1,
                                 reviewer=actor["agent"], review_attempt=aid, reviewer_binding=actor,
                                 verdict=vote["verdict"], reason=vote["reason"]))
            run.kernel.bind(child, "spare-build", "ubuntu", "reviewed-local", "ubuntu")
            with pytest.raises(sqlite3.IntegrityError, match="coverage"):
                alternate.decide(child, aid)
            with pytest.raises(Rejected, match="current_pass_required"):
                alternate.admit(child, old_id, binding="spare-build", reserve=1)
            with run.kernel.store.transaction(write=False) as db:
                assert db.execute("SELECT count(*) FROM native_review_decisions").fetchone()[0] == 0
                assert db.execute("SELECT count(*) FROM native_review_starts").fetchone()[0] == 0
        else:
            assert result["decision"]["verdict"] == "PASS"
        if mode in ("complete", "ordered"):
            assert result["release_acceptance"]["verdict"] == "PASS" and result["release_coverage"]["missing"] == []
            with run.kernel.store.transaction(write=False) as db:
                assert bundle_check(directory, db, "private", result, require_peer=True)
                with pytest.raises(ValueError, match="release coverage"):
                    bundle_check(directory, db, "private", {**result, "release_coverage": {}}, require_peer=True)
        else:
            assert "release_acceptance" not in result
            expected = "unverified_development_conditions" if mode == "admission-missing" else "unverified_release_conditions"
            assert result["release_blocked"] == expected
            assert result["development_starts"] == (0 if mode == "admission-missing" else 1)
            if mode == "release-missing":
                import sqlite3
                from collab_runtime.release_gate import ReleaseGate
                with run.kernel.store.transaction(write=False) as db:
                    aid = db.execute("SELECT id FROM attempts WHERE step='release-review'").fetchone()[0]
                other = ReleaseGate(run.kernel)
                with pytest.raises(sqlite3.IntegrityError, match="coverage"):
                    other.accept("private", result["candidate"]["sha256"], aid)
            with run.kernel.store.transaction(write=False) as db:
                assert db.execute("SELECT count(*) FROM release_acceptance").fetchone()[0] == 0


def test_literal_witness_accepts_sentence_content_but_rejects_instructions_as_operands():
    work = {"acceptance_conditions": [{"condition": "Transform a sentence", "input": "Hello, world!", "expected": "HELLO, WORLD!"}]}
    concrete = {"condition": 1, "supported": True, "method": "Enter the exact text",
                "action": {"op": "fill", "value": "Hello, world!"},
                "assertion": {"op": "assert_value", "value": "HELLO, WORLD!"}}
    assert assess_admission(work, {"coverage": [concrete]}, literal_examples=True)["missing"] == []
    prose = {"acceptance_conditions": [{"condition": "Transform a sentence", "input": "Enter Hello, world!",
                                         "expected": "Show HELLO, WORLD! as the result"}]}
    assert assess_admission(prose, {"coverage": [concrete]}, literal_examples=True)["missing"] == [1]
    assert assess_admission(work, ADMIT, literal_examples=True)["missing"] == [1]
    malformed = {**concrete, "action": {"op": "click", "value": "Hello, world!"}}
    assert assess_admission(work, {"coverage": [malformed]}, literal_examples=True)["missing"] == [1]
    old = {"coverage": [{"condition": 1, "supported": True, "method": "Read the visible result"}]}
    assert assess_admission(work, old)["missing"] == []


def test_old_native_packets_replay_verbatim_and_new_review_gets_the_literal_contract(tmp_path):
    import copy
    import json
    from unittest.mock import patch
    from private_acceptance_coverage import enhance
    from private_mission import Run
    from private_mission_transport import identity

    submissions = []

    class Reply:
        config = {"hostname": "local", "sha256": "fixture"}

        def receipt(self, packet, *, submit):
            if submit:
                submissions.append(copy.deepcopy(packet))
            encoded = json.dumps({"reason": "Recorded format test."})
            turn = packet["attempt"]
            return dict(identity(packet), hostname="local", source_sha256="fixture", status="completed",
                        native_id=turn, final_response=encoded, captures=[], turns=[dict(turn_id=turn, response=encoded)])

    cfg = dict(mission="archive", slots=8, nodes={"mac": {}, "ubuntu": {}}, private_acceptance_coverage_v1=True,
               independent_browser_qa=True)
    run = Run(tmp_path, cfg)
    route = Reply()
    run.routes = run.closed_routes = {"mac": route, "ubuntu": route}
    with patch("private_acceptance_coverage.enhance", side_effect=lambda s,p,**kw: enhance(s,p,literal_examples=False)):
        for step in ("plan", "proposal", "independent-review"):
            run.turn("archive", step, "mac", {"response_contract": "Original"})
    originals = copy.deepcopy(submissions)
    assert not any("private_literal_examples_v1" in p["payload"] for p in originals)
    for step in ("plan", "proposal", "independent-review"):
        run.turn("archive", step, "mac", {"response_contract": "Original"})
    assert submissions == originals
    # Preserve the intermediate on-disk protocol which used literal witnesses but accepted only contains.
    with patch("private_acceptance_coverage.enhance", side_effect=lambda s,p,**kw: enhance(s,p,literal_examples=True,text_alias=False)):
        run.turn("strict-witness", "independent-review", "mac", {"response_contract": "Original"})
    previous = copy.deepcopy(submissions)
    assert previous[-1]["payload"]["private_literal_examples_v1"] is True
    assert "private_text_witness_alias_v1" not in previous[-1]["payload"]
    run.turn("strict-witness", "independent-review", "mac", {"response_contract": "Original"})
    assert submissions == previous
    run.turn("new-round", "independent-review", "mac", {"response_contract": "Original"})
    assert submissions[-1]["payload"]["private_text_witness_alias_v1"] is True


def test_executed_browser_operations_must_match_independently_admitted_example():
    item = {"acceptance_conditions": [{"condition": "Transform", "input": "qz", "expected": "QZ"}]}
    witness = {"1": {"action": {"op": "fill", "value": "qz"}, "assertion": {"op": "assert_value", "value": "QZ"}}}
    evidence = {"1.2": {"inputs": ["qz"], "actions": [{"op": "select", "value": "qz"}],
                        "assertion": {"op": "assert_value", "selector": "#out", "value": "QZ"}}}
    vote = {"coverage": [{"condition": 1, "assertion": "1.2", "reason": "Observed"}]}
    assert assess_release(item, vote, evidence, examples=witness)["missing"] == [1]
    evidence["1.2"]["actions"] = [witness["1"]["action"]]
    assert assess_release(item, vote, evidence, examples=witness)["missing"] == []


def test_opt_in_text_alias_preserves_raw_vote_and_strict_browser_steps():
    import copy
    import pytest
    from private_acceptance_coverage import witness_assertion
    from private_html_smoke import validate_step

    item = {"acceptance_conditions": [{"condition": "Show result", "input": "click", "expected": "Ready"}]}
    for assertion, expected_missing in [
        ({"op": "assert_text", "value": "Ready"}, []),
        ({"op": "assert_text", "contains": "Ready", "value": "Ready"}, []),
        ({"op": "assert_text", "contains": "Ready", "value": "Other"}, [1]),
        ({"op": "assert_text", "value": "Ready", "ignore": True}, [1]),
        ({"op": "assert_value", "contains": "Ready"}, [1]),
    ]:
        vote = {"coverage": [{"condition": 1, "supported": True, "method": "Check visible result",
                             "action": {"op": "click"}, "assertion": assertion}]}
        snapshot = copy.deepcopy(vote)
        assert assess_admission(item, vote, literal_examples=True, text_alias=True)["missing"] == expected_missing
        assert assess_admission(item, vote, literal_examples=True)["missing"] == [1]
        assert vote == snapshot
        if not expected_missing:
            assert witness_assertion(assertion, text_alias=True) == {"op": "assert_text", "contains": "Ready"}
    with pytest.raises(ValueError, match="unsupported"):
        validate_step({"op": "assert_text", "selector": "#result", "value": "Ready"})
