"""Follow a single synthetic group goal through an evidence supplement and a private browser check."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import sqlite3
from contextlib import closing

import pytest
from collab_runtime.store import digest
import private_mission
from private_feishu_service import run_private
from private_html_smoke import CHROME
from private_mission_portfolio import audit
from private_mission_transport import identity
from test_private_group_source_supplement import ResearchStation, setup_routes
from test_private_peer_browser import PeerRoute


class Station(PeerRoute):
    primary = ResearchStation.source
    index = ResearchStation.index
    quote = "I need to read this saved observation offline."
    primary_mime = "text/plain"
    index_presentation = None

    def __init__(self, node, approve):
        super().__init__(node)
        self.primary_web = self.primary
        self.approve = approve
        self.submitted = []

    def capture(self, packet, source):
        if source["url"] == self.index:
            return json.dumps({"items": [{"link": self.primary, "body": self.quote}]}).encode()
        assert source["url"] == self.primary
        return self.quote.encode()

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        p = packet["payload"]
        if "--query-only" not in argv:
            self.submitted.append(p)
        reads = []
        if "public_request_channels" in p:
            reads = [self.index]
            answer = dict(rationale="Investigate the firsthand record.", assignments=[
                dict(owner="ubuntu", objective="Check the user request in the source index.")])
        elif p.get("revision_reason"):
            assert p["numbered_index_urls"] == [self.primary]
            reads = [self.primary]
            answer = dict(proposal_sha256=p["proposal_sha256"], observations=[dict(url=self.primary, quote=self.quote)],
                          counterevidence=[], unresolved=[])
        elif "parent_source_evidence" in p:
            answer = dict(proposal="Read the saved observation offline", criteria="Read a saved observation",
                          work_item=dict(task="Index the local observation"), sources=[self.primary],
                          primary_request_url=self.primary_web, evidence_gap="Does the original user ask for offline reading?")
        elif "review_packet" in p:
            if self.primary != self.primary_web:
                assert p["primary_request_evidence"] == dict(primary_request_url=self.primary_web, source_url=self.primary,
                                                            sha256=sha256(self.capture(packet, {"url": self.primary})).hexdigest())
                assert p["review_packet"]["proposal"]["primary_request_url"] == self.primary_web
            evidence = p["proposer_evidence_handoff"]
            assert evidence["observations"] == [dict(url=self.primary, quote=self.quote)]
            assert evidence["proposal_sha256"] == digest(p["review_packet"]["proposal"])
            answer = dict(revision=p["review_packet"]["revision"], request_quote=self.quote, verdict="PASS" if self.approve else "HOLD",
                          reason="The record supports this limited private build." if self.approve else "[INSUFFICIENT] Only one account.")
        elif "children" in p:
            answer = dict(summary="Summarized the audited outcome.")
        else:
            return super().invoke(argv, **kwargs)
        captures = []
        for url in reads:
            raw = self.capture(packet, {"url": url})
            captures.append(dict(requested_url=url, url=url, status=200, bytes=len(raw), sha256=sha256(raw).hexdigest(),
                                 truncated=False, mime=self.primary_mime if url == self.primary else "application/json"))
            if url == self.index and self.index_presentation:
                captures[-1]["presentation"] = self.index_presentation
        native_id = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(dict(identity(packet), hostname=self.config["hostname"], source_sha256=self.config["sha256"],
                               status="completed", native_id=native_id, captures=captures, final_response=text,
                               turns=[dict(turn_id=native_id, response=text)])).encode()


class GitHubStation(Station):
    index = "https://api.github.com/search/issues?q=is%3Aissue"
    primary_mime = "application/json"
    primary = "https://api.github.com/repos/example/reader/issues/37"

    def __init__(self, node, approve):
        super().__init__(node, approve)
        self.primary_web = "https://github.com/example/reader/issues/37"

    def capture(self, packet, source):
        record = dict(number=37, url=self.primary, html_url=self.primary_web, body=self.quote)
        if source["url"] == self.index:
            return json.dumps(dict(items=[record])).encode()
        if source["url"] == self.primary:
            return json.dumps(record).encode()
        return super().capture(packet, source)


class StackQuestionStation(Station):
    index = "https://api.stackexchange.com/2.3/questions?site=softwarerecs&filter=withbody"
    primary = "https://api.stackexchange.com/2.3/questions/37?site=softwarerecs&filter=withbody"
    index_presentation = "stackexchange_question_index"
    primary_mime = "application/json"

    def __init__(self, node, approve):
        super().__init__(node, approve)
        self.primary_web = "https://softwarerecs.stackexchange.com/questions/37/offline-reading"

    def capture(self, packet, source):
        assert source["url"] in (self.index, self.primary)
        item = dict(question_id=37, link=self.primary_web, title="Read a saved observation", body=self.quote)
        return json.dumps(dict(items=[item], has_more=False)).encode()


@pytest.mark.parametrize(("approve", "station"), [
    (False, Station), (True, Station), (True, GitHubStation),
    (True, StackQuestionStation), (False, StackQuestionStation),
])
@pytest.mark.skipif(not Path(CHROME).is_file(), reason="local Chrome required for private browser QA")
def test_original_evidence_passes_to_an_independent_vote_before_any_build(tmp_path, monkeypatch, approve, station):
    _, config = setup_routes(monkeypatch, "index")
    routes = {n: station(n, approve) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config.update(group_evidence_handoff_v1=True, browser_python=sys.executable, public_request_channels=[{"url": station.index}])
    if station is StackQuestionStation:
        config["group_stack_question_identity_v1"] = True
    if station in (GitHubStation, StackQuestionStation):
        config["group_primary_evidence_identity_v1"] = True
    report = run_private(tmp_path, config)
    if station is StackQuestionStation:
        research = [p for p in routes["ubuntu"].submitted if "parent_source_evidence" in p or p.get("revision_of")]
        reviews = [p for p in routes["mac"].submitted if "review_packet" in p]
        assert research and all(p.get("parent_goal") == config["goal"] for p in research)
        assert len(research) == 2 and len(reviews) == 1 and reviews[0]["parent_goal"] == config["goal"]
    child, = audit(tmp_path)["children"]
    assert (child["owner"], child.get("reviewer")) == ("ubuntu", "mac"), report["body"]
    assert child["starts"] == int(approve) and bool(child["release_pass"]) == approve
    reviews = [p for p in routes["mac"].submitted if "review_packet" in p]
    builds = [p for p in routes["ubuntu"].submitted if "approved_input" in p]
    peer_checks = [p for p in routes["mac"].submitted if "qa_candidate" in p]
    from private_feishu_observation import audited_review_handoff
    with closing(sqlite3.connect((tmp_path / "mission.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        trace = audited_review_handoff(db, tmp_path, child["child"], reviews[0])
        assert trace["original_proposal_attempt"] == reviews[0]["review_packet"]["proposal_attempt"]
        assert trace["observations"] == 1
        forged = dict(reviews[0]["proposer_evidence_handoff"], unresolved=["An unrelated question."])
        with pytest.raises(ValueError, match="handoff"):
            audited_review_handoff(db, tmp_path, child["child"], dict(reviews[0], proposer_evidence_handoff=forged))
    assert len(reviews) == 1 and len(builds) == len(peer_checks) == int(approve)
    if approve:
        assert builds[0]["approved_input"]["revision"] == reviews[0]["review_packet"]["revision"]
        assert "私有发布前验收通过" in report["body"]
    else:
        assert "已有资料不足以证明该需求仍未解决" in report["body"]
    for route in routes.values():
        monkeypatch.setattr(route, "invoke", lambda *a, **kw: pytest.fail("cold replay contacted a worker"))
        monkeypatch.setattr(route, "capture", lambda *a, **kw: pytest.fail("cold replay fetched sources"))
    assert run_private(tmp_path, config) == report
