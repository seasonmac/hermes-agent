"""Parent dispatch, hold reporting and bounded native summary on restart."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import private_mission as protocol
from collab_runtime.store import Rejected
from private_mission_transport import identity
from test_private_mission import RecordedGateway


class ParentGateway(RecordedGateway):
    def __init__(self, node, assignments):
        super().__init__(node)
        self.assignments = assignments
        self.packets = []

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        contract = payload["response_contract"]
        if "--query-only" not in argv:
            self.packets.append(packet)
        if contract == protocol.PLANNING:
            answer = {
                "rationale": "Collect missing information",
                "assignments": self.assignments,
            }
        elif contract == protocol.PROPOSAL and payload["objective"] == "Check first":
            answer = {"stop_reason": "No support for a bounded proposal"}
        elif contract == protocol.REVIEW:
            answer = {
                "revision": payload["review_packet"]["revision"],
                "verdict": "HOLD",
                "reason": "One source",
            }
        elif "children" in payload:
            answer = {"summary": f"Reviewed {len(payload['children'])} child results."}
        else:
            return super().invoke(argv, **kwargs)
        native_id = "native-" + packet["attempt"]
        text = json.dumps(answer)
        return json.dumps(
            dict(
                identity(packet),
                status="completed",
                hostname=self.config["hostname"],
                source_sha256="fixed-worker",
                native_id=native_id,
                final_response=text,
                captures=[],
                usage={},
                turns=[{"turn_id": native_id, "response": text}],
            )
        ).encode()


class MissionLineageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.config = dict(
            mission="root",
            goal="Assess the evidence",
            lead="ubuntu",
            nodes={"mac": {}, "ubuntu": {}},
            slots=10,
            browser_python="unused",
        )
        self.assignments = [
            {"owner": "mac", "objective": "Check first"},
            {"owner": "ubuntu", "objective": "Check second"},
        ]
        self.routes = {
            n: ParentGateway(n, self.assignments) for n in self.config["nodes"]
        }

    def controller(self):
        controller = protocol.Run(self.state, self.config)
        controller.routes = controller.closed_routes = self.routes
        return controller

    def test_resume_links_original_planner_then_summarizes_all_original_child_results_once(
        self,
    ):
        runner = self.controller()
        # A mission started by the earlier controller has its original child proposal in this ledger.
        plan_attempt, _, _ = runner.turn(
            "root",
            "plan",
            "ubuntu",
            {"goal": self.config["goal"], "response_contract": protocol.PLANNING},
        )
        runner.project("root.1", self.assignments[0])
        original = runner.project

        def interrupted(child, assignment):
            if child == "root.2":
                raise TimeoutError("host busy")
            return original(child, assignment)

        with (
            patch.object(runner, "project", side_effect=interrupted),
            self.assertRaises(RuntimeError),
        ):
            runner.run()
        document = json.loads((self.state / "observation.json").read_text())
        self.assertIn("error", document["projects"][1])
        self.assertNotIn("parent_summary", document)
        (self.state / "observation.json").write_text("{}")
        runner = self.controller()
        runner.run()
        document = json.loads((self.state / "observation.json").read_text())
        self.assertIn("parent_summary", document)
        self.assertEqual(
            document["parent_summary"]["plan_attempt"], plan_attempt.attempt_id
        )
        lead_packets = [
            p for p in self.routes["ubuntu"].packets if "children" in p["payload"]
        ]
        self.assertEqual(len(lead_packets), 1)
        returned = lead_packets[0]["payload"]["children"]
        self.assertEqual(
            [(c["mission"], c["development_starts"]) for c in returned],
            [("root.1", 0), ("root.2", 0)],
        )
        self.assertEqual(returned[1]["decision"]["verdict"], "HOLD")
        self.assertEqual(
            returned[0]["archive_reason"], "No support for a bounded proposal"
        )
        with patch.object(
            runner, "project", side_effect=AssertionError("closed child redispatched")
        ):
            runner.run()
        self.assertEqual(
            [p for p in self.routes["ubuntu"].packets if "children" in p["payload"]],
            lead_packets,
        )
        self.assertEqual(
            len([p for p in self.routes["mac"].packets if p["mission"] == "root.1"]), 1
        )
        events = runner.kernel.events("root")
        for name, expected in (
            ("child_assigned", 2),
            ("child_returned", 2),
            ("children_summarized", 1),
        ):
            self.assertEqual(sum(e["event"] == name for e in events), expected)

    def test_parent_cannot_relabel_child_that_predates_its_native_plan(self):
        runner = self.controller()
        runner.project("root.1", self.assignments[0])
        with self.assertRaisesRegex(Rejected, "child_predates_plan"):
            runner.run()
        self.assertFalse(
            any(e["event"] == "child_assigned" for e in runner.kernel.events("root"))
        )

    def test_empty_plan_still_records_a_parent_conclusion_and_no_children(self):
        self.assignments.clear()
        runner = self.controller()
        runner.run()
        document = json.loads((self.state / "observation.json").read_text())
        self.assertEqual(document["projects"], [])
        self.assertTrue(document["parent_summary"]["attempt"])
