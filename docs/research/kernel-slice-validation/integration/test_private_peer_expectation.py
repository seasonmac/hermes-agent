import json
from pathlib import Path
import sys

import pytest

from private_html_smoke import CHROME
from private_mission import DEVELOP, PROPOSAL, Run
from private_mission_transport import identity
from private_peer_browser import peer_browser
from test_private_mission import RecordedGateway

LATIN = "Latin-1 octet profile preserved; lower-case spaced hex in #dec-hex"
VECTOR = "All seven RFC 4648 §10 test vectors pass including empty string"
WORK = {"scope":"Offline strict Base64 encoder", "acceptance_conditions":[LATIN, VECTOR]}
OLD = {"op":"assert_text_exact", "selector":"#enc-out", "value":"w6k="}
NEW = {**OLD, "value":"6Q=="}
STEPS = [{"op":"fill", "selector":"#enc-input", "value":"é"}, {"op":"click", "selector":"#enc-btn"}, OLD,
         {"op":"fill", "selector":"#enc-input", "value":"€"}, {"op":"click", "selector":"#enc-btn"},
         {"op":"assert_text", "selector":"#enc-out", "contains":"invalid at 0"}]


class Gateway(RecordedGateway):
    def __init__(self, node):
        super().__init__(node)
        self.corrections = []
        self.answer = {"edits":[{"case":1, "step":3, "original":OLD, "replacement":NEW,
                                 "clause":LATIN, "reason":"The frozen encoding maps é to one octet E9."}]}

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        p = packet["payload"]
        if "failed_assertions" in p:
            if "--query-only" not in argv:
                self.corrections.append(p)
            answer = self.answer
        elif "qa_candidate" in p:
            answer = {"reason":"Check encoding and error.", "cases":[{"steps":STEPS}]}
        else:
            result = json.loads(super().invoke(argv, **kwargs))
            answer = json.loads(result["final_response"])
            if p["response_contract"] == PROPOSAL:
                answer["work_item"] = WORK
            elif p["response_contract"] == DEVELOP:
                answer["content"] = """<textarea id="enc-input"></textarea><button id="enc-btn" onclick="let v=document.querySelector('textarea').value;document.querySelector('output').textContent=v==='é'?btoa(v):'unsupported'">Go</button><output id="enc-out"></output>"""
            result.update(final_response=json.dumps(answer))
            result["turns"][-1]["response"] = result["final_response"]
            return json.dumps(result).encode()
        turn = "native-" + packet["attempt"]
        body = json.dumps(answer)
        return json.dumps(dict(identity(packet), status="completed", hostname=self.config["hostname"],
                               source_sha256="fixed-worker", native_id=turn, captures=[], usage={}, receipt_replay="--query-only" in argv,
                               final_response=body, turns=[dict(turn_id=turn,response=body)])).encode()


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="requires Chrome")
def test_same_candidate_expectation_correction_keeps_suffix_and_native_failure(tmp_path, monkeypatch):
    from private_peer_expectation import freeze_origin, review_expectation

    routes = {node:Gateway(node) for node in ("mac","ubuntu")}
    config = {"nodes":{n:r.config for n,r in routes.items()}, "slots":10, "browser_python":sys.executable,
              "peer_browser_revision_v1":{"required_acceptance":WORK["acceptance_conditions"]}}
    (tmp_path/"original").mkdir()
    (tmp_path/"qa").mkdir()
    source = Run(tmp_path/"original", config)
    source.routes = source.closed_routes = routes
    monkeypatch.setattr(source, "assess_build", lambda m,s,w,b,o,n:b)
    build = source.project("old", {"owner":"ubuntu","objective":"encode"})
    aid = build["attempt_id"]
    candidate = source.release.package("old", aid, artifact_root=source.state, output_dir=source.state/"zip")
    prior = peer_browser(source, "old", aid, "mac", candidate, WORK, (source.state/build["result"]["artifact"]).read_text())
    assert len(prior["cases"][0]["browser_evidence"]["steps"]) == 3
    origin = freeze_origin(source, "old", candidate["sha256"], prior["attempt"])
    qa = Run(tmp_path/"qa", {**config, "peer_expectation_v1":origin})
    qa.routes = qa.closed_routes = routes
    result = review_expectation(qa, "new", source, origin)
    assert result["status"] == "failed"
    assert result["original"] == origin
    assert result["cases"][0]["steps"] == [*STEPS[:2],NEW,*STEPS[3:]]
    rows = result["cases"][0]["browser_evidence"]["steps"]
    assert [r["passed"] for r in rows] == [True]*5+[False]
    assert result["edits"][0]["reference_value"] == "6Q=="
    assert len(routes["mac"].corrections) == 1
    assert "implementation" not in routes["mac"].corrections[0]
    assert review_expectation(qa, "new", source, origin) == result
    assert len(routes["mac"].corrections) == 1


@pytest.mark.parametrize("bad", [
    {"replacement":{**NEW,"value":"6Q"}}, {"replacement":{**NEW,"op":"assert_value"}},
    {"replacement":{**NEW,"selector":"main"}}, {"case":True}, {"step":6},
    {"clause":"model prefers Latin-1"}, {"original":NEW},
])
def test_reference_rejects_weakened_or_unfounded_edits(bad):
    from private_peer_expectation import verify_edits

    failure = {"case":1,"step":3,"assertion":OLD,"ready_mismatch":True}
    edit = {"case":1, "step":3, "original":OLD, "replacement":NEW,"clause":LATIN,"reason":"Single octet"}
    with pytest.raises(ValueError):
        verify_edits([dict(edit, **bad)], [failure], [{"steps":STEPS}], WORK)


def test_private_preflight_requires_new_vote_all_frozen_cases_and_successful_peer():
    from private_peer_preflight import preflight_passed

    suite = {"cases":[{"name":"check"}], "peer":{"segments":[{"start":0,"end":3,"status":"failed"}]}}
    proof = {"passed":True, "checks":[{"index":0,"name":"check","passed":True}],
             "peer":{"segments":[{"start":0,"end":3,"status":"passed"}]}}
    assert preflight_passed("PASS","passed",proof,suite)
    assert not preflight_passed("HOLD","passed",proof,suite)
    assert not preflight_passed("PASS","failed",proof,suite)
    assert not preflight_passed("PASS","passed",{**proof,"checks":[]},suite)
    assert not preflight_passed("PASS","passed",{**proof,"peer":{"segments":[]}},suite)
