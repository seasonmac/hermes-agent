"""The reviewer and the gate quote the same visible, pinned Stack Exchange question."""
from hashlib import sha256
import json

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import check_vote
from test_private_group_source_supplement import setup_routes
from test_private_review_quote_repair import Reviewer
from test_private_stack_question_identity import API, WEB, document, item


QUESTION = "Can I keep a snapshot of the page & read it later?"
RAW = document(item(title="Static page", body=(
    '<p>Can I keep a <strong>snap</strong>shot of the page &amp; read it later?</p>'
    '<p><a href="https://example.org/metadata">Another paragraph.</a></p>'
    '<script>Script content.</script><p hidden>Hidden content.</p><template>Template content.</template>'
    '<p>' + 'z' * 7000 + ' Beyond the visible budget.</p>'
)))
FLAG = "group_review_evidence_handoff_v2"


class MarkedQuestion(Reviewer):
    primary = API
    index = "https://api.stackexchange.com/test-request-index"
    primary_mime = "application/json"
    quote = "Static page"

    def __init__(self, node, scenario):
        super().__init__(node, scenario)
        self.primary_web = WEB

    def capture(self, packet, source):
        if source["url"] == API:
            return RAW
        return super().capture(packet, source)

    def invoke(self, argv, **kwargs):
        raw = super().invoke(argv, **kwargs)
        if "-c" in argv:
            return raw
        payload = json.loads(kwargs["input"])["payload"]
        if "review_packet" not in payload or ("original_review_attempt" not in payload and self.scenario == "repair"):
            return raw
        receipt = json.loads(raw)
        vote = json.loads(receipt["final_response"])
        vote["request_quote"] = QUESTION
        receipt["final_response"] = receipt["turns"][-1]["response"] = json.dumps(vote)
        return json.dumps(receipt).encode()


@pytest.mark.parametrize("scenario", ["direct", "repair", "legacy"])
def test_direct_and_missing_quote_use_the_same_bounded_question_and_retain_coverage_gate(tmp_path, monkeypatch, scenario):
    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n: MarkedQuestion(n, scenario) for n in ("ubuntu", "mac")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg.update(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
               group_stack_question_identity_v1=True, group_review_quote_repair_v1=True,
               private_acceptance_coverage_v1=True, nodes={n: r.config for n, r in routes.items()},
               public_request_channels=[{"url": MarkedQuestion.index}])
    if scenario != "legacy":
        cfg[FLAG] = True
        cfg["group_ledger_summary_v1"] = True
    report = run_private(tmp_path, cfg)
    child, = json.loads((tmp_path / "observation.json").read_bytes())["projects"]
    assert child["development_starts"] == 0
    review, = [p for p in routes["mac"].submitted if "review_packet" in p and "original_review_attempt" not in p]
    repairs = [p for p in routes["mac"].submitted if "original_review_attempt" in p]
    assert len(repairs) == int(scenario == "repair")
    if scenario == "legacy":
        assert child["release_blocked"] == "unverified_new_opportunity"
        assert "primary_request_passages" not in review
    else:
        assert child["release_blocked"] == "unverified_development_conditions", child
        passages = review["primary_request_passages"]
        assert passages[:3] == ["Static page", QUESTION, "Another paragraph."]
        assert "Beyond the visible budget" not in "".join(passages)
        if repairs:
            assert repairs[0]["primary_source"]["passages"] == passages
    assert run_private(tmp_path, cfg) == report


@pytest.mark.parametrize("quote", [
    "Static page Can I", "later? Another paragraph", "Script content.", "Template content.", "Hidden content.",
    "https://example.org/metadata", "<strong>snap</strong>shot", "Beyond the visible budget.",
    "Can I keep a copy of the page?", "an unrelated answer",
])
def test_only_a_literal_in_one_displayed_passage_from_the_verified_question_can_pass(quote):
    other = API.replace("42?", "42/answers?")
    sources = {API: RAW, other: b"an unrelated answer"}
    packet = dict(proposal=dict(primary_request_url=WEB, proposal="Keep a snapshot",
                                work_item={"task": "read later"}, sources=list(sources)),
                  sources=[dict(url=u, length=len(b), sha256=sha256(b).hexdigest()) for u,b in sources.items()])
    context = {FLAG: True, "group_evidence_handoff_v1": True, "group_primary_evidence_identity_v1": True,
               "group_stack_question_identity_v1": True, "previous_rounds": [], "discovery_indexes": []}
    with pytest.raises(ValueError, match="firsthand request"):
        check_vote(context, packet, {"verdict": "PASS", "request_quote": quote}, source_bytes=sources)
