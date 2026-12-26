import unittest

from private_mission_transport import identity, validate_receipt, snapshot_sources


class TransportContract(unittest.TestCase):
    def test_receipt_cannot_move_between_members_or_payloads(self):
        packet = dict(
            mission="demo", attempt="a", binding="member", payload={"goal": "a"}
        )
        route = dict(hostname="node", sha256="abc")
        receipt = dict(
            identity(packet),
            hostname="node",
            source_sha256="abc",
            status="completed",
            native_id="real-turn",
            final_response="answer",
            turns=[{"turn_id": "real-turn", "response": "answer"}],
        )
        validate_receipt(route, packet, receipt)
        for difference in (
            {"hostname": "peer"},
            {"payload_hash": "wrong"},
            {"native_id": "another-turn"},
        ):
            with self.assertRaises(ValueError):
                validate_receipt(route, packet, {**receipt, **difference})

    def test_failed_fetch_cannot_be_used_as_positive_evidence(self):
        receipt = {
            "captures": [
                dict(
                    url="https://example.org/",
                    requested_url="https://example.org/",
                    status=404,
                )
            ]
        }
        with self.assertRaises(ValueError):
            snapshot_sources(["https://example.org/"], receipt, lambda cap: b"missing")

    def test_completed_native_format_failure_requires_its_own_final_round(self):
        from private_mission_transport import NativeTurnFailed
        receipt = dict(status="failed",error="ValueError",detail="native response contract: missing fields",
                       native_completed=True,native_exit_reason="text_response(finish_reason=stop)",native_id="last",
                       turns=[dict(turn_id="last",native_completed=True,native_exit_reason="text_response(finish_reason=stop)",
                                   response="{}",format_error="missing fields")],
                       provider_requests=[dict(round=1,http_status=200,finish_reason="stop")])
        self.assertEqual(NativeTurnFailed(receipt).native_id,"last")
        self.assertIsNone(NativeTurnFailed({**receipt,"detail":"failure after a different round"}).native_id)
