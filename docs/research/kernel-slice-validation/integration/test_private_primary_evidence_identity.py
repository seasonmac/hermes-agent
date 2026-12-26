"""A public issue's two URLs require the author's full, self-identifying API capture."""
import json
from hashlib import sha256

import pytest

import private_mission
from private_feishu_service import run_private
from private_group_rounds import check_vote
from test_private_group_evidence_preflight import Station
from test_private_group_source_supplement import setup_routes


WEB = "https://github.com/example/notebook/issues/42"
API = "https://api.github.com/repos/example/notebook/issues/42"
QUOTE = "Please let me read this notebook offline."


def issue(**changes):
    return json.dumps(dict({"url":API, "html_url":WEB, "number":42, "title":"Offline access",
                            "body":QUOTE}, **changes)).encode()


class GithubStation(Station):
    primary = API
    index = "https://api.github.com/test-request-index"
    quote = QUOTE

    def __init__(self, node, response):
        super().__init__(node, False)
        self.primary_web = WEB
        self.response = response

    def capture(self, packet, source):
        if source["url"] == API:
            return self.response
        return super().capture(packet, source)


@pytest.mark.parametrize(("enabled","response","expected"), [
    (False, issue(), "blocked"), (True, issue(), "HOLD"),
    (True, issue(html_url=WEB.replace("/example/", "/different/")), "blocked"),
])
def test_missing_issue_flows_through_exact_authorized_native_supplement_before_independent_review(
        tmp_path, monkeypatch, enabled, response, expected):
    _, cfg = setup_routes(monkeypatch, "index")
    routes = {n:GithubStation(n, response) for n in ("ubuntu","mac")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg.update(nodes={n:r.config for n,r in routes.items()}, group_evidence_handoff_v1=True,
               public_request_channels=[{"url":GithubStation.index}])
    if enabled:
        cfg["group_primary_evidence_identity_v1"] = True
    done = run_private(tmp_path, cfg)
    child, = json.loads((tmp_path/"observation.json").read_bytes())["projects"]
    assert child.get("decision", {}).get("verdict", "blocked") == expected
    checks = [p for p in routes["ubuntu"].submitted if "revision_of" in p]
    assert len(checks) == int(enabled)
    reviews = [p for p in routes["mac"].submitted if "review_packet" in p]
    if expected == "HOLD":
        review, = reviews
        primary = review["review_packet"]["proposal"]
        assert primary["primary_request_url"] == WEB and primary["sources"] == [API]
        assert review["primary_request_evidence"] == {
            "primary_request_url":WEB, "source_url":API, "sha256":sha256(response).hexdigest()}
        assert review["proposer_evidence_handoff"]["recheck_attempt"]
    else:
        assert not reviews and child["release_blocked"] == "unverified_proposer_sources"
        if enabled:
            assert child["recheck_receipt_sha256"]
    assert run_private(tmp_path, cfg) == done


def vote_on(primary, api, raw, *, previous=(), quote=QUOTE, evidence_bytes=None):
    source = dict(url=api, length=len(raw), sha256=sha256(raw).hexdigest())
    context = dict(group_evidence_handoff_v1=True, group_primary_evidence_identity_v1=True,
                   previous_rounds=[{"proposals":list(previous)}] if previous else [], discovery_indexes=[])
    packet = dict(proposal=dict(primary_request_url=primary, proposal="Reading offline",
                                work_item={"task":"view saved text"}, sources=[api]), sources=[source])
    check_vote(context, packet, dict(verdict="PASS", novelty="different_need", difference="New user",
                                     request_quote=quote), source_bytes={api:raw if evidence_bytes is None else evidence_bytes})


def test_first_and_later_votes_use_api_title_and_body_then_the_same_request_key():
    prior = dict(work_sha256="old work", sources=[], result_sha256="old return",
                 investigation=dict(primary_record="gh:example/notebook:42", captures=[]))
    for primary in (WEB, API):
        vote_on(primary, API, issue())
        with pytest.raises(ValueError, match="firsthand request"):
            vote_on(primary, API, issue(), quote=WEB)
        with pytest.raises(ValueError, match="repeated primary request"):
            vote_on(primary, API, issue(), previous=[prior])


@pytest.mark.parametrize(("web","api","raw"), [
    (WEB, API, issue(url=API+"/comments")),
    (WEB, API, issue(number="42")),
    (WEB, API, issue(repository_url="https://api.github.com/repos/other/notebook")),
    (WEB, API, issue(number=43)),
    (WEB, API, issue(pull_request={})),
    (WEB, API, issue(html_url=WEB+"/")),
    (WEB, API, json.dumps([json.loads(issue())]).encode()),
    (WEB, API, json.dumps({"items":[json.loads(issue())]}).encode()),
    (WEB, API+"/comments", issue()),
    (WEB, API.replace("github.com", "github.com.example"), issue()),
    (WEB.replace("github.com", "github.com.example"), API, issue()),
    (WEB, API.replace("/example/", "/different/"), issue()),
    (WEB, API+"?filter=all", issue()),
])
def test_other_records_searches_comments_and_lookalike_hosts_never_prove_identity(web,api,raw):
    with pytest.raises(ValueError):
        vote_on(web, api, raw)


def test_api_identity_is_bound_to_the_bytes_of_the_frozen_source():
    with pytest.raises(ValueError):
        vote_on(WEB, API, issue(body="Other record"), evidence_bytes=issue())


def test_collector_or_redirect_cannot_supply_a_missing_native_issue_read():
    from private_primary_evidence_identity import verified
    proposal = {"primary_request_url":WEB,"sources":[API]}
    raw = issue()
    cap = dict(url=API, requested_url=API, status=200, truncated=False, bytes=len(raw),
               sha256=sha256(raw).hexdigest())
    for change in ({"requested_url": WEB}, {"bytes": len(raw)+1}, {"sha256":"0"*64}, {"status":206}, {"truncated":True}):
        with pytest.raises(ValueError):
            verified(proposal, {API:raw}, receipts=[{"captures":[dict(cap,**change)]}])
    with pytest.raises(ValueError):
        verified(proposal, {API:raw}, receipts=[{"captures":[]}])
