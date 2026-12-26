import copy
import json
from pathlib import Path

import pytest
import private_mission
from collab_runtime.store import digest
from private_feishu_service import PrivateBridge, run_private
from private_group_reference import resolve
from private_group_rounds import check_vote, round_contract
from test_private_feishu_service import setup, event
from test_private_group_rounds import RepeatGateway


def test_joined_prior_archive_is_verified_and_received_by_both_nodes(
    tmp_path, monkeypatch
):
    cfg, policy = setup(tmp_path)
    routes = {n: RepeatGateway(n, []) for n in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda r: routes[r["hostname"]])
    template = dict(
        lead="mac",
        slots=5,
        nodes={n: r.config for n, r in routes.items()},
        group_opportunity_rounds_v1={"additional_rounds": 1},
    )
    path = Path(policy["template"])
    path.write_text(json.dumps(template))
    first = PrivateBridge(cfg, policy)
    first.inbound("mac", event("[Mission private-old] Discover a record."))
    first.process("private-old", run_private, lambda post: "om_oldreply")
    state = Path(policy["state_root"]) / "private-old"
    ref = dict(
        state=str(state),
        conclusion_sha256=digest(
            json.loads((state / "group-rounds-completed.json").read_bytes())
        ),
    )
    with first.kernel.store.transaction(write=False) as db:
        with pytest.raises(ValueError, match="settled conclusion"):
            resolve(db, dict(ref, conclusion_sha256="a" * 64))
        with pytest.raises(ValueError, match="settled registered"):
            resolve(db, dict(ref, state=str(tmp_path)))
        history = resolve(db, ref)
    assert len(history["previous_rounds"]) == 2
    candidates = [r["proposals"][0] for r in history["previous_rounds"]]
    assert candidates[0]["independent_opinion"]["verdict"] == "HOLD"
    assert all(
        c["sources"][0]["excerpt"] and c["work_item"] and c["revision"]
        for c in candidates
    )
    template["previous_group_ref"] = ref
    path.write_text(json.dumps(template))
    second = PrivateBridge(cfg, policy)
    second.inbound(
        "mac",
        event(
            "[Mission private-new] Reconsider all earlier results.",
            message_id="om_new",
            delivery_nonce="bbbb1111dddd2222",
        ),
    )
    second.process("private-new", run_private, lambda post: "om_newreply")
    new_state = state.with_name("private-new")
    contract = json.loads((new_state / "contract.json").read_bytes())
    assert contract["group_opportunity_history_v1"] == history
    next_cfg, _ = round_contract(contract, [{"proposals": []}])
    assert next_cfg["group_opportunity_history_v1"]["previous_rounds"] == [
        *history["previous_rounds"],
        {"proposals": []},
    ]
    for folder in (new_state, new_state / "opportunity-round-1"):
        import sqlite3

        with sqlite3.connect(folder / "mission.sqlite") as db:
            rows = db.execute(
                "SELECT b.node,a.payload FROM attempts a JOIN bindings b ON b.id=a.binding"
            ).fetchall()
        assert {
            node
            for node, raw in rows
            if json.loads(raw)
            .get("group_opportunity_history", {})
            .get("previous_group")
            == history["previous_group"]
        } == {"mac", "ubuntu"}
    with first.kernel.store.transaction(write=False) as db:
        assert resolve(db, ref) == history


def test_only_attributed_material_revision_can_reuse_prior_evidence():
    old = {
        "acceptance_conditions": [dict(condition="Show value", input="a", expected="A")]
    }
    ref = {
        "revision": "b" * 64,
        "work_sha256": digest(old),
        "work_item": old,
        "sources": [{"url": "https://example.org/record", "sha256": "a" * 64}],
        "proposal": "Original",
    }
    history = {
        "previous_group": {"conclusion_sha256": "e" * 64},
        "previous_rounds": [{"proposals": [ref]}],
    }
    packet = {
        "proposal": {"proposal": "Revised", "work_item": copy.deepcopy(old)},
        "sources": ref["sources"],
    }
    vote = dict(
        verdict="PASS",
        novelty="material_revision",
        prior_revision=ref["revision"],
        difference="Bounded input-output check.",
        coverage=[
            dict(
                condition=1,
                supported=True,
                method="Fill then read output",
                action=dict(op="fill", value="z"),
                assertion=dict(op="assert_value", value="Z"),
            )
        ],
    )
    packet["proposal"]["work_item"]["acceptance_conditions"][0]["condition"] = (
        "Rephrased"
    )
    with pytest.raises(ValueError, match="unchanged executable"):
        check_vote(history, packet, vote)
    packet["proposal"]["work_item"]["acceptance_conditions"][0].update(
        input="z", expected="Z"
    )
    check_vote(history, packet, vote)
    for change in (
        {"coverage": []},
        {"prior_revision": "unknown"},
        {"difference": " "},
    ):
        with pytest.raises(ValueError):
            check_vote(history, packet, dict(vote, **change))
    with pytest.raises(ValueError, match="original verified"):
        check_vote(history, dict(packet, sources=[]), vote)
    prior_source = ref["sources"][0]
    refreshed = dict(packet, sources=[dict(prior_source, sha256="c" * 64)])
    old_identity = "d" * 64
    with pytest.raises(ValueError, match="original verified"):
        check_vote(history, refreshed, vote, {prior_source["url"]: old_identity})
    prior_source["public_record_sha256"] = old_identity
    check_vote(history, refreshed, vote, {prior_source["url"]: old_identity})
    with pytest.raises(ValueError, match="original verified"):
        check_vote(history, refreshed, vote, {prior_source["url"]: "e" * 64})

