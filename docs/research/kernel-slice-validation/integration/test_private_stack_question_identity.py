"""The original proposal can cite an exact question API response for its public question page."""
import json
from hashlib import sha256

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import check_vote
from private_primary_evidence_identity import verified
from test_private_group_evidence_preflight import Station
from test_private_group_source_supplement import setup_routes


WEB = "https://diy.stackexchange.com/questions/42/how-to-record-a-measurement"
API = "https://api.stackexchange.com/2.3/questions/42?filter=withbody&site=diy"
QUOTE = "I need to record each measurement without copying it twice."


def item(**changes):
    return dict({"question_id":42, "link":WEB, "title":"Record measurements", "body":QUOTE}, **changes)


def document(*rows, **meta):
    return json.dumps(dict({"items":list(rows),"has_more":False}, **meta)).encode()


class QuestionStation(Station):
    primary = API
    index = "https://api.stackexchange.com/test-request-index"
    quote = QUOTE

    def __init__(self, node, raw):
        super().__init__(node, False)
        self.primary_web = WEB
        self.raw = raw

    def capture(self, packet, source):
        return self.raw if source["url"] == API else super().capture(packet, source)


@pytest.mark.parametrize(("enabled","raw","reviewed"), [
    (False, document(item()), False), (True, document(item()), True),
    (True, document(item(link=WEB+"-different")), False),
])
def test_round_keeps_original_question_url_and_validates_the_assigned_recheck(tmp_path, monkeypatch, enabled, raw, reviewed):
    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n:QuestionStation(n, raw) for n in ("ubuntu","mac")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg.update(nodes={n:r.config for n,r in routes.items()}, group_evidence_handoff_v1=True,
               group_primary_evidence_identity_v1=True, public_request_channels=[{"url":QuestionStation.index}])
    if enabled:
        cfg["group_stack_question_identity_v1"] = True
    completion = run_private(tmp_path, cfg)
    child, = json.loads((tmp_path/"observation.json").read_bytes())["projects"]
    assert (child.get("decision", {}).get("verdict") == "HOLD") == reviewed
    assert child["development_starts"] == 0
    reviews = [p for p in routes["mac"].submitted if "review_packet" in p]
    assert len(reviews) == int(reviewed)
    checks = [p for p in routes["ubuntu"].submitted if p.get("revision_of")]
    assert len(checks) == int(enabled)
    if reviewed:
        review, = reviews
        assert review["review_packet"]["proposal"]["primary_request_url"] == WEB
        assert review["review_packet"]["proposal"]["sources"] == [API]
        assert review["primary_request_evidence"] == {
            "primary_request_url":WEB, "source_url":API, "sha256":sha256(raw).hexdigest()}
    else:
        assert child["release_blocked"] == "unverified_proposer_sources"
        if enabled:
            assert "原始 API 响应无法核实所引用问题的站点、题号和链接" in completion["body"]
    assert run_private(tmp_path, cfg) == completion


def vote(web, api, raw, *, old=False, quote=QUOTE, captured=None):
    context = dict(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                   group_stack_question_identity_v1=True, discovery_indexes=[], previous_rounds=[])
    if old:
        context["previous_rounds"] = [{"proposals":[{
            "work_sha256":"old work", "result_sha256":"old return", "sources":[],
            "investigation":{"primary_record":"se:diy:42", "captures":[]}}]}]
    proposal = dict(primary_request_url=web, proposal="Research measurements", work_item={"label":"measure"}, sources=[api])
    packet = dict(proposal=proposal, sources=[dict(url=api, length=len(raw), sha256=sha256(raw).hexdigest())])
    check_vote(context, packet, dict(verdict="PASS", novelty="different_need", difference="Another request",
                                     request_quote=quote), source_bytes={api:raw if captured is None else captured})


@pytest.mark.parametrize(("host","site"), [("diy.stackexchange.com","diy"), ("superuser.com","superuser"),
                                         ("stackoverflow.com","stackoverflow"), ("mathoverflow.net","mathoverflow")])
def test_site_scoped_authoritative_question_identifies_web_and_api_primary(host, site):
    web = WEB.replace("diy.stackexchange.com", host)
    api = API.replace("site=diy", "site="+site)
    raw = document(item(link=web))
    vote(web, api, raw)
    vote(api, api, raw)
    with pytest.raises(ValueError):
        vote(web, api, raw, quote=web)


def test_same_question_in_later_round_keeps_its_site_scoped_identity():
    raw = document(item(), quota_remaining=100)
    for primary in (WEB, API):
        with pytest.raises(ValueError, match="repeated primary request"):
            vote(primary, API, raw, old=True)
    with pytest.raises(ValueError):
        vote(WEB, API, raw, captured=document(item(body="altered")))


@pytest.mark.parametrize(("web","api","raw"), [
    (WEB, API+"\n", document(item())),
    (WEB, API, document()), (WEB, API, document(item(),item())), (WEB, API, document(item(question_id="42"))),
    (WEB, API, document(item(question_id=41))), (WEB, API, document(item(answer_id=43))),
    (WEB, API, document(item(link=WEB+"-other"))), (WEB, API, document(item(link=WEB.replace("diy.", "travel.")))),
    (WEB, API.replace("site=diy","site=travel"), document(item())),
    (WEB, API+"&site=", document(item())), (WEB, API+"&site=diy", document(item())),
    (WEB, API.replace("42?", "42/answers?"), document(item())),
    (WEB, API.replace("42?", "42;43?"), document(item())),
    (WEB, API.replace("/questions/42?", "/search?"), document(item())),
    (WEB, API.replace("api.stackexchange.com","api.stackexchange.com.example"), document(item())),
    (WEB.replace(".com/", ".com.example/"), API, document(item(link=WEB.replace(".com/", ".com.example/")))),
    (WEB.replace("https:", "http:"), API, document(item(link=WEB.replace("https:", "http:")))),
    (WEB, API.replace("https:", "http:"), document(item())),
    (WEB, API, json.dumps([item()]).encode()), (WEB, API, document(item(), has_more=True)),
])
def test_indexes_other_sites_nonquestion_documents_and_untrusted_urls_never_bind_a_question(web,api,raw):
    with pytest.raises(ValueError):
        vote(web, api, raw)


def test_authors_read_must_be_exact_successful_complete_bytes():
    raw = document(item())
    prop = dict(primary_request_url=WEB, sources=[API])
    cap = dict(url=API, requested_url=API, status=200, bytes=len(raw), sha256=sha256(raw).hexdigest(), truncated=False)
    for change in ({"requested_url":WEB},{"status":206},{"truncated":True},{"bytes":len(raw)+1},{"sha256":"0"*64}):
        with pytest.raises(ValueError):
            verified(prop, {API:raw}, receipts=[{"captures":[dict(cap, **change)]}], stack_question=True)


@pytest.mark.parametrize("endpoint", [API.replace("42?", "no-answers?"), API.replace("42?", "42;43?"),
                                      API.replace("42?", "42/answers?"), API.replace("&site=diy", ""),
                                      API+"&site=diy", API.replace("/questions/42?", "/search?")])
def test_directly_citing_an_api_collection_does_not_turn_it_into_a_single_question(endpoint):
    with pytest.raises(ValueError):
        vote(endpoint, endpoint, document(item()))
