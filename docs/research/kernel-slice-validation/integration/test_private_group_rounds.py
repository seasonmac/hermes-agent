import json
import sqlite3
from hashlib import sha256
from pathlib import Path

import pytest

import private_mission
from collab_runtime.store import digest
from private_feishu_service import PrivateBridge, run_private
from private_group_rounds import check_vote, limit
from private_mission_transport import identity
from test_private_feishu_service import event, human_envelope, setup
from test_private_mission_lineage import ParentGateway


class Discovery(ParentGateway):
    def __init__(self, node):
        super().__init__(node, [])
        self.stop_after_next = False

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        assert "--query-only" not in argv
        self.packets.append(packet)
        payload = packet["payload"]
        captures = []
        if "children" in payload:
            answer = {"summary": "A bounded search had no suitable record."}
        else:
            answer = {
                "rationale": "No current supporting user report.",
                "assignments": [],
            }
            if self.stop_after_next and payload.get("group_opportunity_history"):
                answer["stop_further_rounds"] = True
            captures = [
                dict(
                    url="https://software.example.org/questions/15?page=2",
                    status=200,
                    sha256=sha256(b"example source").hexdigest(),
                    bytes=14,
                    truncated=False,
                )
            ]
        turn = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(
            dict(
                identity(packet),
                status="completed",
                hostname=self.config["hostname"],
                source_sha256=self.config["sha256"],
                native_id=turn,
                provider_requests=[],
                usage={"total_tokens": 0},
                captures=captures,
                final_response=text,
                turns=[dict(turn_id=turn, response=text)],
            )
        ).encode()


@pytest.mark.parametrize(
    ("extra", "early_stop", "rounds", "grant"), [
        (1, False, 2, False), (2, False, 3, False), (2, True, 2, False), (1, False, 2, True),
    ]
)
def test_one_group_input_and_reply_advance_only_with_the_frozen_allowance(
    tmp_path, monkeypatch, extra, early_stop, rounds, grant
):
    cfg, policy = setup(tmp_path)
    routes = {n: Discovery(n) for n in ["mac", "ubuntu"]}
    routes["mac"].stop_after_next = early_stop
    monkeypatch.setattr(private_mission, "Route", lambda r: routes[r["hostname"]])
    template = dict(
        lead="mac",
        slots=3,
        planner_research=True,
        nodes={n: r.config for n, r in routes.items()},
        group_opportunity_rounds_v1={"additional_rounds": extra},
    )
    Path(policy["template"]).write_text(json.dumps(template))
    if grant:
        cfg["nodes"]["mac"]["operator_ids"] = []
    bridge = PrivateBridge(cfg, policy)
    goal = "Discover independently."
    mid = "private-continues"
    if grant:
        from private_human_grant import issue
        mid = issue(bridge, goal, 900)["mission"]
    callback = event(f"[Mission {mid}] {goal}")
    assert bridge.inbound("mac", callback)["action"] == "private_queued"
    sent = []

    def reply(post):
        sent.append(post)
        return "om_finished"

    bridge.process(mid, run_private, reply)
    assert len(sent) == 1 and f"{rounds} 轮调查" in sent[0]["text"]
    root = Path(policy["state_root"]) / mid
    chain = json.loads((root / "group-rounds-completed.json").read_bytes())
    assert len(chain["results"]) == rounds
    first = json.loads((root / "group-round-result.json").read_bytes())
    assert chain["results"][0]["sha256"] == digest(first)
    next_plan = next(
        p for p in routes["mac"].packets if "group_opportunity_history" in p["payload"]
    )
    (previous,) = next_plan["payload"]["group_opportunity_history"]["previous_rounds"]
    assert (
        previous == first
        and previous["sources"][0]["url"]
        == "https://software.example.org/questions/15?page=2"
    )
    for r in routes.values():
        monkeypatch.setattr(
            r, "invoke", lambda *a, **k: pytest.fail("replayed settled discovery")
        )
    assert (
        run_private(root, json.loads((root / "contract.json").read_bytes()))["body"]
        == sent[0]["text"]
    )
    reopened = PrivateBridge(cfg, policy)
    assert reopened.inbound("mac", callback)["action"] == "ignore"
    reopened.process(
        mid,
        lambda *_: pytest.fail("dispatched twice"),
        lambda *_: pytest.fail("duplicate reply"),
    )

    from private_feishu_observation import export as export_group

    gateway = tmp_path / "gateway.sqlite"
    envelope = human_envelope(callback)
    with sqlite3.connect(gateway) as db:
        db.execute("CREATE TABLE observed(trigger, packet, nonce, ready, envelope)")
        db.execute(
            "INSERT INTO observed VALUES(?,?,?,?,?)",
            (
                callback["message_id"],
                json.dumps(callback),
                callback["delivery_nonce"],
                1,
                json.dumps(envelope),
            ),
        )
    proof = export_group(cfg, policy, gateway, mid)
    assert (
        len(proof["group_rounds"]["results"]) == rounds
        and len(proof["ledgers"]) == rounds
    )
    assert proof["cold_replay"]["same_sql_dump"]
    assert proof["seed_origin"] == "human_operator"
    assert proof["human_authorization"] == ("single_goal_grant" if grant else "allowlisted_operator")
    assert proof["human_sender_sha256"] == digest(callback["sender_id"])
    if grant:
        with bridge.kernel.store.transaction() as db:
            db.execute("UPDATE private_human_grants SET sender='different-human'")
        with pytest.raises(ValueError, match="single-goal grant"):
            export_group(cfg, policy, gateway, mid)
        with bridge.kernel.store.transaction() as db:
            db.execute("UPDATE private_human_grants SET sender=?", (callback["sender_id"],))
    altered = human_envelope(callback)
    altered["event"]["sender"]["sender_id"]["open_id"] = "another-group-member"
    with sqlite3.connect(gateway) as db:
        db.execute("UPDATE observed SET envelope=?", (json.dumps(altered),))
    with pytest.raises(ValueError, match="human group start"):
        export_group(cfg, policy, gateway, mid)
    with sqlite3.connect(gateway) as db:
        db.execute("UPDATE observed SET envelope=?", (json.dumps(envelope),))
    path = root / "opportunity-round-1" / "group-round-input.json"
    original = json.loads(path.read_bytes())
    path.write_text(json.dumps({**original, "predecessors": []}))
    with pytest.raises(ValueError, match="does not extend"):
        export_group(cfg, policy, gateway, mid)


def test_later_vote_cannot_readmit_old_work_or_only_its_cited_records():
    work = {"task": "same work"}
    sources = [{"url": "https://example.org/old", "sha256": "a" * 64}]
    prior = {"proposal": "A", "work_sha256": digest(work), "sources": sources}
    context = {"previous_rounds": [{"proposals": [prior]}]}
    packet = {
        "proposal": {"proposal": "Renamed title", "work_item": work},
        "sources": sources,
    }
    vote = {
        "verdict": "PASS",
        "novelty": "different_need",
        "difference": "New investigation.",
    }
    with pytest.raises(ValueError, match="repeats"):
        check_vote(context, packet, vote)
    packet["proposal"]["work_item"] = {"task": "new"}
    with pytest.raises(ValueError, match="repeats"):
        check_vote(context, packet, vote)
    packet["sources"] = [{"url": "https://example.org/new", "sha256": "b" * 64}]
    check_vote(context, packet, vote)
    assert limit({}) == 0
    for count in (0, 3, True):
        with pytest.raises(ValueError):
            limit({"group_opportunity_rounds_v1": {"additional_rounds": count}})


class RepeatGateway(ParentGateway):
    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        captures = []
        if "children" in payload:
            answer = {
                "summary": "Owner and independent reviewer completed the assigned investigation."
            }
        elif "review_packet" in payload:
            later = "group_opportunity_history" in payload
            answer = dict(
                revision=payload["review_packet"]["revision"],
                verdict="PASS" if later else "HOLD",
                reason="Synthetic opinion.",
                novelty="different_need",
                difference="Renamed candidate",
            )
        elif "objective" in payload:
            answer = dict(
                proposal="Investigate one existing need",
                work_item={"task": "Frozen"},
                criteria="A test",
                sources=[self.url],
            )
            captures = [
                dict(
                    url=self.url,
                    status=200,
                    truncated=False,
                    bytes=len(self.raw),
                    sha256=sha256(self.raw).hexdigest(),
                )
            ]
        else:
            answer = {
                "assignments": [dict(owner="ubuntu", objective="Assess first case")],
                "rationale": "Investigate.",
            }
        turn = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(
            dict(
                identity(packet),
                status="completed",
                hostname=self.config["hostname"],
                source_sha256=self.config["sha256"],
                native_id=turn,
                final_response=text,
                captures=captures,
                turns=[dict(turn_id=turn, response=text)],
            )
        ).encode()

    def capture(self, packet, cap):
        return self.raw


def test_duplicate_native_pass_returns_to_origin_without_authorizing_new_build(
    tmp_path, monkeypatch
):
    from collab_runtime.kernel import Kernel
    from collab_runtime.native_review import NativeReviewGate

    routes = {n: RepeatGateway(n, []) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda cfg: routes[cfg["hostname"]])
    config = dict(
        mission="private-repeat",
        lead="mac",
        goal="Find a new record",
        slots=5,
        nodes={n: r.config for n, r in routes.items()},
        group_opportunity_rounds_v1={"additional_rounds": 1},
    )
    receipt = run_private(tmp_path, config)
    assert "研发未启动" in receipt["body"]
    second = tmp_path / "opportunity-round-1"
    outcome = json.loads((second / "observation.json").read_bytes())["projects"][0]
    assert (
        outcome["release_blocked"] == "unverified_new_opportunity"
        and outcome["raw_review"]["verdict"] == "PASS"
    )
    assert outcome["development_starts"] == 0 and "decision" not in outcome
    k = Kernel(second / "mission.sqlite")
    with pytest.raises(sqlite3.IntegrityError, match="requires new evidence"):
        NativeReviewGate(k).decide(outcome["mission"], outcome["raw_review"]["attempt"])


def test_versioned_review_shape_rejects_incomplete_pass_and_accepts_independent_hold():
    from native_mission_worker import RoundLimits
    from private_group_rounds import native_input

    payload = {"response_contract": "Review the frozen revision.", "worker_limits": {
        "max_turns": 2, "max_reads": 0, "final_shapes": [["revision", "verdict", "reason", "coverage"]]},
    }
    context = {"previous_group": {"mission": "prior"}, "previous_rounds": []}
    legacy = native_input("independent-review", payload, context)
    modern = native_input("independent-review", payload, context, review_shape_v2=True)
    vote = {"revision": "new", "verdict": "PASS", "reason": "reviewed", "coverage": []}
    assert RoundLimits(legacy["worker_limits"], True).classify(json.dumps(vote), 0, []) is None
    limits = RoundLimits(modern["worker_limits"], True)
    with pytest.raises(ValueError, match="required fields"):
        limits.classify(json.dumps(vote), 0, [])
    for verdict, novelty, previous in [("PASS", "material_revision", "old"), ("HOLD", None, None)]:
        complete = dict(vote, verdict=verdict, novelty=novelty, prior_revision=previous,
                        difference="explained" if novelty else None, evidence_sha256=[])
        assert limits.classify(json.dumps(complete), 0, []) is None
    assert native_input("independent-review", payload, context) == legacy
