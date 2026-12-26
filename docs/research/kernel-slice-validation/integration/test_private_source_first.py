import unittest
from private_source_first import discovery, distinct_investigators


class SourceFirstTests(unittest.TestCase):
    def test_fresh_mission_delivers_frozen_channels_to_public_lead(self):
        from private_source_first import fresh_discovery

        config = {"planner_research": True, "public_request_channels": [{"url": "https://example.org/requests"}]}
        plan = fresh_discovery(config, {"goal": "Investigate a request"})
        self.assertEqual(plan["public_request_channels"], config["public_request_channels"])
        self.assertEqual(plan["concluded_plans"], [])
        self.assertEqual(plan["worker_limits"]["max_reads"], 4)
        with self.assertRaisesRegex(ValueError, "public planning reads"):
            fresh_discovery({**config, "planner_research": False}, {"goal": "Investigate a request"})

    def test_four_public_reads_and_independent_parallel_research(self):
        payload = discovery(
            {"prior_planning": [{"rationale": "No firsthand requests"}]},
            {"goal": "A private application", "worker_limits": {}},
        )
        self.assertEqual(payload["worker_limits"]["max_reads"], 4)
        self.assertEqual(payload["goal"], "A private application")
        self.assertEqual(
            payload["concluded_plans"][0]["rationale"], "No firsthand requests"
        )
        self.assertTrue(distinct_investigators([{"owner": "mac"}, {"owner": "ubuntu"}]))
        self.assertTrue(distinct_investigators([]))
        self.assertFalse(
            distinct_investigators([{"owner": "ubuntu"}, {"owner": "ubuntu"}])
        )


class SummaryRepairTests(unittest.TestCase):
    def test_repair_carries_every_actual_child_and_binds_exact_failed_summary(self):
        from private_source_first import summary_repair

        payload = {
            "goal": "Original objective",
            "plan_attempt": "p",
            "plan": {"rationale": "Investigate", "assignments": []},
            "children": [
                {
                    "mission": "m.1",
                    "archive_reason": "Insufficient source",
                    "development_starts": 0,
                    "result_sha256": "h",
                }
            ],
        }
        repair = summary_repair(payload, "s", "sha")
        self.assertEqual(repair["children"], payload["children"])
        self.assertEqual(repair["revision_of"], "s")
        self.assertEqual(repair["failed_receipt_sha256"], "sha")
        self.assertEqual(repair["worker_limits"]["max_reads"], 0)


class SourceFirstLedgerTests(unittest.TestCase):
    def test_closed_format_revision_requires_its_exact_journaled_input(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from collab_runtime.store import Rejected, digest, record
        from private_mission import Run, PLANNING
        from private_mission_lineage import MissionLineage
        from test_private_mission_lineage import ParentGateway

        with TemporaryDirectory() as tmp:
            runner = Run(Path(tmp), dict(nodes={"mac": {}, "ubuntu": {}}, mission="m", goal="g", slots=4))
            runner.closed_routes["mac"] = ParentGateway("mac", [])
            parent = "turn:" + digest(["m", "plan"])
            payload = dict(goal="g", response_contract=PLANNING, revision_of=parent)
            attempt, _, _ = runner.turn("m", "plan-revision", "mac", payload)
            lineage = MissionLineage(runner.kernel)
            with runner.kernel.store.transaction() as db:
                record(db, "m", "plan_format_revision_authorized", parent, owner="mac", input_sha256=digest({}))
            with self.assertRaisesRegex(Rejected, "parent_planning_source_mismatch"):
                lineage.assign("m", attempt.attempt_id, "mac", "g")

    def test_completed_native_plan_cannot_admit_two_investigations_to_same_source_first_owner(
        self,
    ):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from collab_runtime.store import Rejected
        from private_mission import PLANNING, Run
        from private_mission_lineage import MissionLineage
        from test_private_mission_lineage import ParentGateway

        with TemporaryDirectory() as temp:
            cfg = {
                "nodes": {"mac": {}, "ubuntu": {}},
                "mission": "root",
                "goal": "Find a private app",
                "slots": 6,
            }
            run = Run(Path(temp), cfg)
            run.closed_routes["ubuntu"] = ParentGateway(
                "ubuntu",
                [
                    {"owner": "mac", "objective": "A"},
                    {"owner": "mac", "objective": "B"},
                ],
            )
            a, _, _ = run.turn(
                "root",
                "plan",
                "ubuntu",
                {
                    "goal": cfg["goal"],
                    "response_contract": PLANNING,
                    "source_first": True,
                },
            )
            lineage = MissionLineage(run.kernel)
            with self.assertRaisesRegex(Rejected, "distinct_investigators_required"):
                lineage.assign("root", a.attempt_id, "ubuntu", cfg["goal"])
            self.assertEqual(lineage.children("root"), [])
