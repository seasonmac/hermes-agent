"""A successor owns a new budget and inherits only the verified earlier work item."""

import json
from pathlib import Path
import sys
import shutil
from hashlib import sha256

import pytest

from collab_runtime.store import digest
from private_mission import RELEASE, Run
from test_private_mission_repair import RepairGateway


def held_archive(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    routes = {n: RepairGateway(n, reject_first=True) for n in ("ubuntu", "mac")}
    config = dict(nodes={n: r.config for n, r in routes.items()}, slots=6)
    run = Run(old, config)
    run.routes = run.closed_routes = routes
    run.assess_build = lambda m, s, w, b, o, n: b
    build = run.project("old", dict(owner="ubuntu", objective="count"))
    aid = build["attempt_id"]
    package = run.release.package(
        "old", aid, artifact_root=old, output_dir=old / "packages"
    )
    checksum = package["sha256"]
    packet = dict(
        response_contract=RELEASE,
        release_candidate=checksum,
        input_evidence_sha256={},
        independent_findings={"failed": "counter froze"},
        implementation=(old / build["result"]["artifact"]).read_text(),
    )
    turn, receipt, _ = run.turn("old", "review", "mac", packet)
    run.release.accept("old", checksum, turn.attempt_id)
    (old / "delivery").mkdir()
    shutil.copyfile(package["path"], old / "delivery/candidate.zip")
    shutil.copyfile(old / "mission.sqlite", old / "ledger.sqlite")
    ledger_sha = sha256((old / "ledger.sqlite").read_bytes()).hexdigest()
    origin = dict(
        mission="old",
        package_sha256=checksum,
        ledger_sha256=ledger_sha,
        hold_native_id=receipt["native_id"],
    )
    return old, origin, packet, config


def test_held_package_is_bound_to_native_work_without_reopening_parent(tmp_path):
    from private_correction_stage import inherit, read_parent

    old, origin, packet, config = held_archive(tmp_path)
    checksum, ledger_sha = origin["package_sha256"], origin["ledger_sha256"]
    before = read_parent(old, origin)
    assert (
        before["developer"] == "ubuntu" and before["hold"]["reviewer"]["agent"] == "mac"
    )
    assert before["findings"] == packet["independent_findings"]
    assert before["implementation"] == packet["implementation"]
    state = tmp_path / "new"
    state.mkdir()
    successor = Run(state, config)
    first = inherit(successor, "new", before)
    assert first == inherit(successor, "new", before)
    assert first["proposal"] == before["frozen"]["proposal"]
    assert first["inherited_from"]["candidate_sha256"] == checksum
    assert first["revision"] != before["frozen"]["revision"]
    with successor.kernel.store.transaction(write=False) as db:
        assert (
            db.execute("SELECT count(*) FROM native_review_decisions").fetchone()[0]
            == 0
        )
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    assert sha256((old / "ledger.sqlite").read_bytes()).hexdigest() == ledger_sha
    (old / "delivery/candidate.zip").write_bytes(b"substitution")
    with pytest.raises(ValueError, match="package"):
        read_parent(old, origin)


def test_failing_frozen_replay_cannot_be_overridden_by_native_pass(tmp_path):
    import private_correction_stage as stage
    from private_html_smoke import CHROME
    from test_private_peer_browser import PeerRoute

    assert hasattr(stage, "assess_candidate"), (
        "missing independent private release gate"
    )
    if not Path(CHROME).is_file():
        pytest.skip("requires Chrome")
    archive, origin, _, config = held_archive(tmp_path)
    parent = stage.read_parent(archive, origin)
    routes = {n: PeerRoute(n) for n in ("ubuntu", "mac")}
    cfg = dict(
        config,
        mission="successor",
        slots=9,
        browser_python=sys.executable,
        peer_browser_revision_v1={"required_acceptance": ["counter"]},
    )
    (tmp_path / "new").mkdir()
    run = Run(tmp_path / "new", cfg)
    run.routes = run.closed_routes = routes
    decision, build, _ = stage.start_build(run, parent)
    assert decision["verdict"] == "PASS" and build["state"] == "completed"
    proof = {
        "passed": False,
        "receipt_sha256": "2" * 64,
        "suite_sha256": "1" * 64,
        "artifact_sha256": build["result"]["sha256"],
        "checks": [{"passed": False, "actual": "old defect"}],
    }
    result = stage.assess_candidate(
        run, parent, decision, build, 1, lambda html, sha, directory: proof
    )
    assert result["native_release"]["verdict"] == "PASS"
    assert result["release_blocked"] == "frozen_regression_failed"
    assert not result["private_ready"]
    with run.kernel.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM release_acceptance").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM release_intents").fetchone()[0] == 0


def test_native_planning_successor_keeps_held_vote_and_exact_acceptance(tmp_path):
    import private_correction_stage as stage
    from private_mission import REVIEW
    from test_private_mission import RecordedGateway

    assert hasattr(stage, "CORRECTIVE_PROPOSAL"), (
        "no native non-development proposal successor"
    )
    archive, origin, _, config = held_archive(tmp_path)
    parent = stage.read_parent(archive, origin)

    class PlanningRoute(RecordedGateway):
        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            payload = packet["payload"]
            phase = payload["response_contract"]
            if phase == stage.CORRECTIVE_PROPOSAL:
                from private_mission_transport import identity

                answer = {
                    "prior_revision": payload["prior_revision"],
                    "work_item_sha256": payload["work_item_sha256"],
                    "changes": [
                        {
                            "receipt_sha256": next(
                                iter(payload["failure_receipts"].values())
                            ),
                            "source_observation": "Button handler never updates the result",
                            "proposed_change": "Update upon a successful click",
                            "expected_observation": "Click produces 1 in output",
                        }
                    ],
                    "disqualifier": "The count remains zero",
                }
                text = json.dumps(answer)
                native = "native-" + packet["attempt"]
                return json.dumps(
                    dict(
                        identity(packet),
                        status="completed",
                        native_id=native,
                        source_sha256=self.config["sha256"],
                        hostname=self.config["hostname"],
                        captures=[],
                        final_response=text,
                        turns=[{"turn_id": native, "response": text}],
                    )
                ).encode()
            original = super().invoke(argv, **kwargs)
            if (
                phase == REVIEW
                and "corrective_proposal" not in payload["review_packet"]
            ):
                reply = json.loads(original)
                vote = json.loads(reply["final_response"])
                vote.update(
                    verdict="HOLD", reason="Need a concrete proposal from the author"
                )
                reply["final_response"] = reply["turns"][0]["response"] = json.dumps(
                    vote
                )
                return json.dumps(reply).encode()
            return original

    (tmp_path / "next").mkdir()
    run = Run(tmp_path / "next", dict(config, slots=9, mission="planning-successor"))
    run.routes = run.closed_routes = {n: PlanningRoute(n) for n in config["nodes"]}
    parent["evidence"] = {"click": "1" * 64}
    decision, build, _ = stage.start_build(run, parent)
    assert decision["verdict"] == "PASS" and build["state"] == "completed"
    replayed, build_again, _ = stage.start_build(run, parent)
    assert replayed == decision and build == build_again
    with run.kernel.store.transaction(write=False) as db:
        assert [
            json.loads(r[0])["verdict"]
            for r in db.execute(
                "SELECT body FROM native_review_decisions ORDER BY version"
            )
        ] == ["HOLD", "PASS"]
        frozen = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT packet FROM native_review_revisions ORDER BY version"
            )
        ]
        assert (
            frozen[0]["proposal"]
            == frozen[1]["proposal"]
            == parent["frozen"]["proposal"]
        )
        assert len(list(db.execute("SELECT id FROM attempts"))) == 4


def test_temporary_lost_development_receipt_is_reconciled_without_resubmitting(
    tmp_path,
):
    import subprocess
    import private_correction_stage as stage
    from private_mission import DEVELOP
    from test_private_mission import RecordedGateway

    archive, origin, _, config = held_archive(tmp_path)
    parent = stage.read_parent(archive, origin)

    class LostReceipt(RecordedGateway):
        unavailable = True

        def invoke(self, argv, **kwargs):
            if (
                self.unavailable
                and "--query-only" in argv
                and json.loads(kwargs["input"])["payload"]["response_contract"]
                == DEVELOP
            ):
                self.unavailable = False
                raise subprocess.CalledProcessError(1, argv)
            return super().invoke(argv, **kwargs)

    (tmp_path / "successor").mkdir()
    run = Run(tmp_path / "successor", dict(config, slots=9, mission="reconcile"))
    run.routes = run.closed_routes = {n: LostReceipt(n) for n in config["nodes"]}
    _, build, _ = stage.start_build(run, parent)
    assert build["state"] == "completed"
    assert run.routes["ubuntu"].calls.count((DEVELOP, True)) == 1
