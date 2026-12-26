import unittest
from private_stop_challenge import authorize
from collab_runtime.kernel import Kernel
from pathlib import Path
from tempfile import TemporaryDirectory


class StopChallengeTest(unittest.TestCase):
    def test_standalone_challenge_keeps_parent_decision_and_frozen_routes(self):
        from unittest.mock import patch
        import private_stop_challenge as challenge

        base = {"mission": "m", "lead": "ubuntu", "nodes": {"mac": {}, "ubuntu": {}},
                "closed_nodes": {"mac": {}, "ubuntu": {}}, "parent_source_handoff": True,
                "public_request_channels": ["https://example.org/requests"], "planner_research": True}
        observed = {"mission": "m", "summary_turn": "receipt", "summary": "stop", "children": []}
        plan = {"assignments": [], "native_turn": "plan", "rationale": "unresolved", "public_reads": []}
        with (TemporaryDirectory() as tmp, patch.object(challenge, "load", return_value=base),
              patch.object(challenge, "audit", return_value=observed),
              patch.object(challenge, "report", return_value={"planning": plan})):
            root = Path(tmp)
            self.assertEqual(challenge.check_parent(root, standalone=True)[2]["parent_plan_turn"], "plan")
            with self.assertRaisesRegex(ValueError, "identical frozen parent routes"):
                challenge.run(root / "parent", root / "peer", {"nodes": {}}, "Check the evidence")
            observed["children"].append({"child": "m.1"})
            with self.assertRaisesRegex(ValueError, "zero assignments"):
                challenge.check_parent(root, standalone=True)

    def test_one_challenger_contract_and_exactly_once_parent_journal_link(self):
        with TemporaryDirectory() as tmp:
            k = Kernel(Path(tmp) / "db")
            k.bootstrap("parent", "pair", ["mac", "ubuntu"], 6)
            contract = {
                "child": "parent.1",
                "challenger": "mac",
                "lead": "ubuntu",
                "prior_summary": "known",
                "routes_sha256": "v8",
            }
            authorize(k, "parent", contract)
            authorize(k, "parent", contract)
            with self.assertRaises(ValueError):
                authorize(k, "parent", {**contract, "routes_sha256": "other"})
            with k.store.transaction(write=False) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM journal WHERE event='independent_stop_challenge_authorized'"
                    ).fetchone()[0],
                    1,
                )


class TerminalFailureTests(unittest.TestCase):
    def test_empty_visible_stop_on_the_bound_last_turn_is_a_technical_failure_only(
        self,
    ):
        from private_stop_challenge import empty_correction
        from hashlib import sha256

        turn = {"turn_id": "one", "native_completed": True, "response": "narrative"}
        last = {
            "turn_id": "two",
            "native_completed": False,
            "native_exit_reason": "unspecified",
            "response": None,
        }
        req = {
            "http_status": 200,
            "finish_reason": "stop",
            "round": 1,
            "provider_response_id": "r1",
            "visible_bytes": 9,
            "visible_sha256": sha256(b"narrative").hexdigest(),
            "body_sent": "yes",
        }
        wire = {
            **req,
            "round": 2,
            "provider_response_id": "r2",
            "visible_bytes": 0,
            "visible_sha256": sha256(b"").hexdigest(),
        }
        obj = {
            "native_id": "two",
            "status": "failed",
            "detail": "native turn unspecified",
            "native_completed": False,
            "native_exit_reason": "unspecified",
            "turns": [turn, last],
            "provider_requests": [req, wire],
            "captures": [],
        }
        self.assertTrue(empty_correction(obj))
        self.assertFalse(empty_correction({**obj, "native_id": "one"}))
        self.assertFalse(
            empty_correction(
                {**obj, "provider_requests": [req, {**wire, "visible_bytes": 3}]}
            )
        )
