import copy
from hashlib import sha256
import json
import unittest

from private_planner_successor import evidence


class FailureProofTests(unittest.TestCase):
    def test_only_attested_finished_wire_responses_may_supply_unfetched_choices(self):
        text = json.dumps(
            {
                "action": "read_public",
                "rationale": "Test demand independently",
                "urls": ["https://example.org/issue/5"],
            }
        )
        turn = {
            "native_completed": True,
            "native_exit_reason": "text_response(finish_reason=stop)",
            "turn_id": "turn-2",
            "response": text,
        }
        wire = {
            "round": 1,
            "http_status": 200,
            "finish_reason": "stop",
            "visible_sha256": sha256(text.encode()).hexdigest(),
            "body_sent": True,
        }
        r = {
            "status": "failed",
            "error": "ValueError",
            "detail": "native response contract: read_public requires exactly an action and one or two HTTPS URLs",
            "captures": [],
            "native_id": "turn-2",
            "mode": "public_research",
            "native_completed": True,
            "native_exit_reason": turn["native_exit_reason"],
            "turns": [turn],
            "provider_requests": [wire],
        }
        self.assertEqual(evidence(r)["last_requested_action"], json.loads(text))
        for key, value in (
            ("status", "running"),
            ("native_id", "another"),
            ("captures", [{}]),
        ):
            with self.assertRaises(ValueError):
                evidence({**r, key: value})
        corrupted = copy.deepcopy(r)
        corrupted["turns"][-1]["response"] = "{}"
        with self.assertRaises(ValueError):
            evidence(corrupted)
