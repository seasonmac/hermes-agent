import json
from pathlib import Path
import tempfile
import unittest

from collab_runtime.store import Rejected, digest
import private_mission as mission
from private_mission_transport import NativeTurnFailed, Route, identity


def interrupted(receipt):
    turn = {
        "turn_id": "native-failed",
        "response": None,
        "native_completed": False,
        "native_exit_reason": "interrupted_during_api_call",
    }
    return {
        **receipt,
        "status": "failed",
        "native_id": "native-failed",
        "native_completed": False,
        "native_exit_reason": turn["native_exit_reason"],
        "turns": [turn],
        "provider_requests": [
            {"round": 1, "http_status": 200, "finish_reason": "length"}
        ],
    }


class Research(Route):
    def __init__(self, kind):
        super().__init__({"hostname": "same-node", "sha256": "pinned"})
        self.kind = kind
        self.calls = []
        self.raw = b'{"items":[{"title":"An inconvenient step","body":"I repeat it daily","metadata_url":"do-not-repeat"}]}'
        import hashlib

        self.cap = {
            "requested_url": "https://example.org/list",
            "url": "https://example.org/list",
            "mime": "application/json",
            "truncated": False,
            "status": 200,
            "bytes": len(self.raw),
            "sha256": hashlib.sha256(self.raw).hexdigest(),
        }

    def query_terminal(self, packet, *, mode):
        return self.receipt(packet, submit=False)

    def capture(self, packet, cap):
        return self.raw

    def receipt(self, packet, *, submit):
        self.calls.append((packet, submit))
        base = {
            **identity(packet),
            "hostname": "same-node",
            "source_sha256": "pinned",
            "captures": [],
        }
        if self.kind == "interrupted":
            raise NativeTurnFailed(interrupted({**base, "captures": [self.cap]}))
        if self.kind == "ambiguous":
            f = interrupted(base)
            f["provider_requests"][-1]["finish_reason"] = "stop"
            raise NativeTurnFailed(f)
        body = (
            'research prose {"action":"read_public"}'
            if self.kind == "mixed"
            else '{"stop_reason":"Insufficient evidence"}'
        )
        return {
            **base,
            "status": "completed",
            "native_id": "native-" + packet["attempt"],
            "final_response": body,
            "turns": [{"turn_id": "native-" + packet["attempt"], "response": body}],
        }


class RecoveryTests(unittest.TestCase):
    def test_identified_interrupted_turn_needs_matching_wire_and_last_turn(self):
        r = interrupted({})
        self.assertEqual(NativeTurnFailed(r).native_id, "native-failed")
        for changes in (
            {"native_id": "earlier"},
            {"native_completed": True},
            {"provider_requests": []},
            {
                "turns": [*r["turns"], *r["turns"]],
                "provider_requests": [
                    *r["provider_requests"],
                    {**r["provider_requests"][0], "round": 2},
                ],
            },
            {
                "provider_requests": [
                    {"round": 2, "http_status": 200, "finish_reason": "length"}
                ]
            },
        ):
            self.assertIsNone(NativeTurnFailed({**r, **changes}).native_id)

    def test_one_revision_reuses_original_bytes_or_researches_on_same_node(self):
        for kind in ("interrupted", "mixed", "ambiguous"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                run = mission.Run(
                    Path(folder), {"nodes": {"mac": {}, "ubuntu": {}}, "slots": 6}
                )
                original = Research(kind)
                closed = Research("stop")
                research = Research("stop")
                run.routes["mac"] = original
                run.recovery_routes = {"mac": research}
                run.recovery_closed_routes = {"mac": closed}
                assignment = {"owner": "mac", "objective": "Examine a daily task."}
                # Start the original separately; all later calls can only query it.
                with self.assertRaises(Rejected if kind == "mixed" else NativeTurnFailed):
                    run.turn(
                        "root.1",
                        "proposal",
                        "mac",
                        {
                            "objective": assignment["objective"],
                            "response_contract": mission.PROPOSAL,
                        },
                    )
                if kind == "ambiguous":
                    with self.assertRaises(NativeTurnFailed):
                        run.project("root.1", assignment)
                    self.assertFalse(research.calls or closed.calls)
                    continue
                from private_mission_lineage import MissionLineage

                MissionLineage(run.kernel)
                for _ in range(2):
                    result = run.project("root.1", assignment)
                    self.assertEqual(result["archive_reason"], "Insufficient evidence")
                chosen = closed if kind == "interrupted" else research
                self.assertEqual(sum(submit for _, submit in original.calls), 1)
                self.assertEqual(sum(submit for _, submit in chosen.calls), 1)
                self.assertFalse((research if kind == "interrupted" else closed).calls)
                payload = chosen.calls[0][0]["payload"]
                self.assertEqual(payload["objective"], assignment["objective"])
                self.assertEqual(
                    payload["revision_of"], "turn:" + digest(["root.1", "proposal"])
                )
                self.assertEqual(
                    payload["worker_limits"]["max_reads"],
                    0 if kind == "interrupted" else 3,
                )
                if kind == "interrupted":
                    self.assertIn(
                        "I repeat it daily", json.dumps(payload["prior_sources"])
                    )
                    self.assertNotIn(
                        "do-not-repeat", json.dumps(payload["prior_sources"])
                    )
                self.assertEqual(
                    len(list((Path(folder) / "receipts").glob("*.json"))), 2
                )


class OriginalReceiptTests(unittest.TestCase):
    def test_original_packet_and_ledger_binding_are_required_to_read_terminal_without_worker(
        self,
    ):
        with tempfile.TemporaryDirectory() as f:
            root = Path(f)
            p = {
                "mission": "m",
                "attempt": "a",
                "binding": "b",
                "payload": {"objective": "private"},
            }
            route = Route(
                dict(
                    state=f,
                    worker=str(root / "missing.py"),
                    sha256="pinned",
                    hostname="host",
                )
            )
            folder = root / digest(["m", "a"])
            folder.mkdir()
            (folder / "packet.json").write_text(json.dumps(p))
            reply = {
                **identity(p),
                "source_sha256": "pinned",
                "hostname": "host",
                "mode": "public_research",
                "fingerprint": digest([p, "public_research"]),
                "status": "completed",
                "final_response": "x",
                "turns": [{"turn_id": "native", "response": "x"}],
                "native_id": "native",
            }
            (folder / "progress.json").write_text(json.dumps(reply))
            self.assertEqual(
                route.query_terminal(p, mode="public_research")["native_id"], "native"
            )
            (folder / "packet.json").write_text(json.dumps({**p, "payload": {}}))
            with self.assertRaises(ValueError):
                route.query_terminal(p, mode="public_research")
