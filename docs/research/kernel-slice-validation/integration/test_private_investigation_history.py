"""A native source stop still informs an independent decision on the next opportunity."""
from hashlib import sha256
import json
import sqlite3

import pytest
import private_mission
from private_feishu_service import run_private
from private_group_rounds import check_vote, verified_rounds
from test_private_group_source_supplement import ResearchStation


API = "https://api.stackexchange.com/2.3/questions/17?site=softwarerecs&filter=withbody"
REVISIT = "https://api.stackexchange.com/2.3/questions/17?filter=withbody&site=softwarerecs"
OTHER = "https://api.stackexchange.com/2.3/questions/18?site=softwarerecs&filter=withbody"
GAP = "Does the installed application retain the input after closing?"


class Investigator(ResearchStation):
    def receipt(self, packet, *, submit):
        receipt = super().receipt(packet, submit=submit)
        p = packet["payload"]
        if "objective" in p and not p.get("revision_of"):
            later = bool(p.get("group_opportunity_history"))
            u = REVISIT if later else API
            raw = self.body(u)
            receipt["captures"] = [dict(url=u, requested_url=u, status=200, bytes=len(raw),
                sha256=sha256(raw).hexdigest(), truncated=False, mime="application/json")]
            proposal = dict(proposal="New title" if later else "First title", criteria="Retain the input",
                            work_item={"task":"refined" if later else "original"}, primary_request_url=u,
                            evidence_gap=GAP, sources=[u] if later else [u, "https://elsewhere.example/missing"])
            receipt["turns"][-1]["response"] = receipt["final_response"] = json.dumps(proposal)
        if "review_packet" in p:
            vote = dict(revision=p["review_packet"]["revision"], verdict="PASS", reason="Investigated",
                        novelty="different_need", difference="The current title and quota differ.",
                        request_quote="I need an offline notebook.", evidence_sha256=[], prior_revision=None)
            receipt["turns"][-1]["response"] = receipt["final_response"] = json.dumps(vote)
        return receipt

    def body(self, url):
        if url in (API, REVISIT, OTHER):
            return json.dumps(dict(items=[dict(question_id=18 if url == OTHER else 17,
                body="I need an offline notebook." + " Prior statement." * 120, view_count=2 if url == REVISIT else 1)],
                quota_remaining=16 if url == REVISIT else 18)).encode()
        return super().body(url)


def test_source_block_hands_original_investigation_to_next_native_peer_and_rejects_renamed_revisit(tmp_path, monkeypatch):
    routes = {n: Investigator(n, "unrelated") for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg = dict(mission="private-archive", goal="Investigate public requests", lead="mac", slots=8,
               private_research_v2=True, planner_research=True, parent_source_handoff=True,
               independent_browser_qa=True, private_acceptance_coverage_v1=True, group_novelty_review_shape_v2=True,
               public_request_channels=[{"url": ResearchStation.index}], group_goal_research_v1=True,
               numbered_public_indexes_v1=True, group_source_supplement_v1=True, group_evidence_handoff_v1=True,
               group_opportunity_rounds_v1={"additional_rounds":1}, nodes={n:r.config for n,r in routes.items()},
               closed_nodes={n:{} for n in routes})
    result = run_private(tmp_path, cfg)
    first, = json.loads((tmp_path/"group-round-result.json").read_bytes())["proposals"]
    assert first.get("investigation"), "the failed native proposal lost both its request and the evidence gap"
    facts = first["investigation"]
    assert facts["primary_request_url"] == API and GAP in facts["gaps"]
    assert {c["url"] for c in facts["captures"]} == {API}
    assert facts["missing_citations"] == ["https://elsewhere.example/missing"]
    assert first["starts"] == 0 and first["release_blocked"] == "unverified_proposer_sources"
    (second,) = json.loads((tmp_path/"opportunity-round-1"/"observation.json").read_bytes())["projects"]
    assert second["release_blocked"] == "unverified_new_opportunity" and second["development_starts"] == 0
    verified_rounds(tmp_path, cfg, result)
    incoming = next(p["payload"] for p in routes["mac"].sent if "review_packet" in p["payload"])
    assert incoming["group_opportunity_history"]["previous_rounds"][0]["proposals"][0] == first
    current = incoming["review_packet"]
    legacy = dict(verdict="PASS", novelty="different_need", difference="Another requester.", request_quote="I need an offline notebook.")
    # A different request can cite the same comparison source. The refetch has a new
    # byte hash but the same material request; changing quota/view_count cannot reopen it.
    other_raw = routes["mac"].body(OTHER)
    other_src = dict(url=OTHER, length=len(other_raw), sha256=sha256(other_raw).hexdigest())
    distinct = dict(current, proposal=dict(current["proposal"], primary_request_url=OTHER, sources=[OTHER, REVISIT]),
                    sources=[other_src, *current["sources"]])
    current_raw = routes["mac"].body(REVISIT)
    hist = incoming["group_opportunity_history"]
    check_vote(hist, distinct, legacy, source_bytes={OTHER:other_raw, REVISIT:current_raw})
    vote = dict(legacy, novelty="changed_evidence", prior_investigation=first["result_sha256"], gap=GAP,
                evidence_sha256=[current["sources"][0]["sha256"]], evidence_quote="I need an offline notebook.")
    with pytest.raises(ValueError):
        check_vote(hist, current, vote, source_bytes={REVISIT:current_raw})
    mirror = "https://elsewhere.example/mirror"
    mirror_packet = dict(current, sources=[*current["sources"], dict(url=mirror,
        sha256=facts["captures"][0]["sha256"], length=len(routes["mac"].body(API)))])
    alias = dict(current, proposal=dict(current["proposal"], primary_request_url=mirror, sources=[mirror]),
                 sources=[mirror_packet["sources"][-1]])
    with pytest.raises(ValueError, match="repeated primary request"):
        check_vote(hist, alias, legacy, source_bytes={mirror:routes["mac"].body(API)})
    with pytest.raises(ValueError):
        check_vote(hist, mirror_packet, dict(vote, evidence_sha256=[facts["captures"][0]["sha256"]]),
                   source_bytes={mirror:routes["mac"].body(API), REVISIT:current_raw})
    updated = json.loads(current_raw)
    updated["items"][0]["body"] += " The installed app forgets the input on exit."
    new_raw = json.dumps(updated).encode()
    new_src = dict(current["sources"][0], sha256=sha256(new_raw).hexdigest(), length=len(new_raw))
    updated_packet = dict(current, sources=[new_src])
    valid = dict(vote, evidence_sha256=[new_src["sha256"]], evidence_quote="The installed app forgets the input on exit.")
    from private_investigation_history import archived_material
    assert facts["captures"][0]["complete_text"] is False
    with sqlite3.connect(tmp_path/"opportunity-round-1"/"mission.sqlite") as db:
        check_vote(hist, updated_packet, valid, source_bytes={REVISIT:new_raw},
                   prior_reader=archived_material(db, hist))
    (tmp_path/"investigation-sources"/facts["captures"][0]["sha256"]).write_bytes(b"altered original source")
    with pytest.raises(ValueError, match="earlier investigation public bytes changed"):
        verified_rounds(tmp_path, cfg, result)
    for change in ({"gap":"unrelated"}, {"evidence_quote":"I need an offline notebook."},
                   {"prior_investigation":"unknown"}, {"evidence_sha256":[current["sources"][0]["sha256"]]}):
        with pytest.raises(ValueError):
            check_vote(hist, updated_packet, dict(valid, **change), source_bytes={REVISIT:new_raw})


def test_first_round_cannot_admit_a_claim_on_an_unverified_primary_quote(tmp_path, monkeypatch):
    routes = {n: Investigator(n, "unrelated") for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    # The proposer submits fully captured sources immediately. The reviewer cites
    # an invented request. This must stop before invoking the build gateway.
    orig = routes["ubuntu"].receipt
    def full_proposal(packet, **kwargs):
        receipt = orig(packet, **kwargs)
        if "objective" in packet["payload"]:
            proposal = json.loads(receipt["final_response"])
            proposal["sources"] = [API]
            receipt["turns"][-1]["response"] = receipt["final_response"] = json.dumps(proposal)
        return receipt
    routes["ubuntu"].receipt = full_proposal
    original_review = routes["mac"].receipt
    def review(packet, **kwargs):
        receipt = original_review(packet, **kwargs)
        if "review_packet" in packet["payload"]:
            vote = json.loads(receipt["final_response"])
            vote["request_quote"] = "invented firsthand request"
            receipt["turns"][-1]["response"] = receipt["final_response"] = json.dumps(vote)
        return receipt
    routes["mac"].receipt = review
    cfg = dict(mission="private-first", goal="Discover independently", lead="mac", slots=8,
               private_research_v2=True, planner_research=True, parent_source_handoff=True,
               independent_browser_qa=True, private_acceptance_coverage_v1=True, group_novelty_review_shape_v2=True,
               public_request_channels=[{"url": ResearchStation.index}], group_goal_research_v1=True,
               numbered_public_indexes_v1=True, group_source_supplement_v1=True, group_evidence_handoff_v1=True,
               nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    run_private(tmp_path, cfg)
    first, = json.loads((tmp_path/"observation.json").read_bytes())["projects"]
    assert first["release_blocked"] == "unverified_new_opportunity"
    assert first["development_starts"] == 0


def test_unadmitted_stop_challenger_is_included_in_the_next_round(tmp_path, monkeypatch):
    routes = {n: Investigator(n, "challenge-fetch") for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    cfg = dict(mission="private-challenge", goal="Check public requests", lead="mac", slots=8,
               private_research_v2=True, planner_research=True, parent_source_handoff=True,
               independent_stop_review_v1={"slots":3}, group_opportunity_rounds_v1={"additional_rounds":1},
               independent_browser_qa=True, private_acceptance_coverage_v1=True, group_novelty_review_shape_v2=True,
               public_request_channels=[{"url": ResearchStation.index}], group_goal_research_v1=True,
               numbered_public_indexes_v1=True, group_source_supplement_v1=True, group_evidence_handoff_v1=True,
               nodes={n:r.config for n,r in routes.items()}, closed_nodes={n:{} for n in routes})
    state = tmp_path/"origin"
    completed = run_private(state, cfg)
    first = json.loads((state/"group-round-result.json").read_bytes())
    assert first["peer"]["status"] == "unverified_proposer_sources"
    assert first["proposals"], "a stop challenger's source failure lost the investigation"
    prior, = first["proposals"]
    assert prior["investigation"]["primary_request_url"] == API and prior["result_sha256"] == first["peer"]["result_sha256"]
    verified_rounds(state, cfg, completed)
