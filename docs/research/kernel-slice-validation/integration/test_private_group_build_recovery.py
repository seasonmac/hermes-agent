import copy

import pytest

from collab_runtime.store import digest
from private_group_rounds import check_vote


def test_recovery_reopens_only_pinned_verified_length_for_a_new_independent_witness():
    old = dict(
        scope="one formatter", acceptance_conditions=["Uppercase the entered text"]
    )
    new = dict(
        scope="one formatter",
        acceptance_conditions=[
            dict(condition="Uppercase the entered text", input="qz", expected="QZ")
        ],
    )
    source = dict(url="https://example.org/q", sha256="a" * 64)
    original = dict(
        child="old.1",
        revision="b" * 64,
        work_item=old,
        work_sha256=digest(old),
        sources=[source],
        verdict="PASS",
        development_recovery=dict(
            build_attempt="development:old",
            receipt_sha256="c" * 64,
            decision_id="d" * 64,
        ),
    )
    ctx = dict(
        previous_group={"mission": "old"}, previous_rounds=[{"proposals": [original]}]
    )
    packet = dict(
        proposal=dict(proposal="same application", work_item=new), sources=[source]
    )
    vote = dict(
        verdict="PASS",
        novelty="resume_development",
        prior_revision=original["revision"],
        difference="Resume length-limited private build",
        coverage=[
            dict(
                condition=1,
                supported=True,
                method="Fill text and inspect",
                action=dict(op="fill", value="qz"),
                assertion=dict(op="assert_value", value="QZ"),
            )
        ],
    )
    check_vote(ctx, packet, vote)
    for field in ("development_recovery", "revision"):
        c = copy.deepcopy(ctx)
        c["previous_rounds"][0]["proposals"][0].pop(field)
        with pytest.raises(ValueError):
            check_vote(c, packet, vote)
    with pytest.raises(ValueError):
        check_vote(ctx, packet, dict(vote, coverage=[]))
    for change in (dict(scope="another app"), dict(acceptance_conditions=[])):
        wrong = copy.deepcopy(packet)
        wrong["proposal"]["work_item"].update(change)
        with pytest.raises(ValueError):
            check_vote(ctx, wrong, vote)


def test_closed_group_length_is_audited_and_independent_recheck_runs_once(
    tmp_path, monkeypatch
):
    import json
    from pathlib import Path
    import private_mission
    from private_mission_transport import identity
    from private_feishu_service import PrivateBridge, run_private
    from private_group_reference import resolve, source_db
    from private_group_build_recovery import registered, audit_resumes
    from test_private_feishu_service import event, setup
    from test_private_group_rounds import RepeatGateway
    from hashlib import sha256

    old_work = {"scope": "Uppercase", "acceptance_conditions": ["Show uppercase"]}
    structured = {
        "scope": "Uppercase",
        "acceptance_conditions": [
            dict(condition="Show uppercase", input="q", expected="Q")
        ],
    }

    class LengthGateway(RepeatGateway):
        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            p = packet["payload"]
            if "--query-only" not in argv:
                self.packets.append(packet)
            h = p.get("group_opportunity_history")
            turn = "native-" + packet["attempt"]
            receipt = dict(
                identity(packet),
                native_id=turn,
                hostname=self.config["hostname"],
                source_sha256=self.config["sha256"],
                captures=[],
            )
            if "approved_input" in p:
                receipt.update(
                    status="failed",
                    native_completed=False,
                    native_exit_reason="provider_output_limit",
                    turns=[
                        dict(
                            turn_id=turn,
                            native_completed=False,
                            native_exit_reason="provider_output_limit",
                        )
                    ],
                    provider_requests=[
                        dict(
                            round=1,
                            http_status=200,
                            finish_reason="length",
                            provider_response_id="id",
                            visible_sha256=sha256(b"").hexdigest(),
                        )
                    ],
                )
                return json.dumps(receipt).encode()
            if "children" in p:
                out = {"summary": "Recorded the real private build outcome"}
            elif "goal" in p:
                out = {
                    "assignments": [dict(owner="ubuntu", objective="Check")],
                    "rationale": "Check scope",
                }
            elif "review_packet" in p:
                out = dict(
                    revision=p["review_packet"]["revision"],
                    verdict="PASS",
                    reason="Independently checked the private slice.",
                )
                if h:
                    out.update(
                        novelty="resume_development",
                        difference="Resume the verified output-limited build.",
                        prior_revision=h["previous_rounds"][0]["proposals"][0][
                            "revision"
                        ],
                        evidence_sha256=[],
                        coverage=[
                            dict(
                                condition=1,
                                supported=True,
                                method="Type then check",
                                action=dict(op="fill", value="q"),
                                assertion=dict(op="assert_value", value="Q"),
                            )
                        ],
                    )
            else:
                out = dict(
                    proposal="Uppercase",
                    criteria="Show uppercase",
                    work_item=structured if h else old_work,
                    sources=[self.url],
                )
                receipt["captures"] = [
                    dict(
                        url=self.url,
                        status=200,
                        truncated=False,
                        bytes=len(self.raw),
                        sha256=sha256(self.raw).hexdigest(),
                    )
                ]
            text = json.dumps(out)
            return json.dumps(
                dict(
                    receipt,
                    status="completed",
                    final_response=text,
                    turns=[dict(turn_id=turn, response=text)],
                )
            ).encode()

    routes = {n: LengthGateway(n, []) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda r: routes[r["hostname"]])
    cfg, policy = setup(tmp_path)
    template = dict(lead="mac", slots=8, nodes={n: r.config for n, r in routes.items()})
    f = Path(policy["template"])
    f.write_text(json.dumps(template))
    bridge = PrivateBridge(cfg, policy)
    bridge.inbound("mac", event("[Mission private-original] Investigate."))
    bridge.process("private-original", run_private, lambda _: "om_orig")
    root = Path(policy["state_root"])
    old = root / "private-original"
    with bridge.kernel.store.transaction(write=False) as db:
        completion = json.loads(
            db.execute(
                "SELECT completion FROM private_group_jobs WHERE mission='private-original'"
            ).fetchone()[0]
        )
        ref = dict(state=str(old), conclusion_sha256=completion["evidence_sha256"])
        history = resolve(db, ref, recover_build=True)
    candidate = history["previous_rounds"][0]["proposals"][0]
    assert candidate["development_recovery"]["receipt_sha256"]
    template.update(
        independent_browser_qa=True,
        previous_group_ref=ref,
        private_acceptance_coverage_v1=True,
        group_development_recovery_v1=True,
        group_opportunity_rounds_v1={"additional_rounds": 1},
    )
    f.write_text(json.dumps(template))
    bridge = PrivateBridge(cfg, policy)
    callback = event(
        "[Mission private-resume] Decide whether to resume.",
        message_id="om_next",
        delivery_nonce="aaaa1111dddd2222",
    )
    bridge.inbound("mac", callback)
    messages = []
    bridge.process(
        "private-resume", run_private, lambda msg: messages.append(msg) or "om_done"
    )
    current = root / "private-resume"
    with source_db(current) as db:
        links = registered(db)
        assert links == audit_resumes(db)
        assert (
            len(links) == 1 and links[0]["previous_revision"] == candidate["revision"]
        )
        assert (
            db.execute("SELECT count(*) FROM native_development_attempts").fetchone()[0]
            == 1
        )
    assert (
        sum(
            "approved_input" in p["payload"]
            for route in routes.values()
            for p in route.packets
        )
        == 2
    )
    assert bridge.inbound("mac", callback) == {"action": "ignore"}
    bridge.process(
        "private-resume",
        lambda *_: pytest.fail("ran twice"),
        lambda *_: pytest.fail("sent twice"),
    )
    assert len(messages) == 1 and candidate["revision"][:12] in messages[0]["text"]
    with source_db(current / "opportunity-round-1") as db:
        assert not registered(db)
        assert (
            db.execute("SELECT count(*) FROM native_development_attempts").fetchone()[0]
            == 0
        )
    gone = (
        old / "artifacts" / digest(candidate["development_recovery"]["build_attempt"])
    )
    gone.mkdir(parents=True)
    with bridge.kernel.store.transaction(write=False) as db:
        assert not resolve(db, ref, recover_build=True)["previous_rounds"][0][
            "proposals"
        ][0].get("development_recovery")
