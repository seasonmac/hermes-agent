"""Offline controller contracts, using real ledger transitions and original terminal envelopes."""

from hashlib import sha256
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pytest

import private_mission as mission
from private_mission_transport import Route, identity


@pytest.mark.parametrize("flags", [
    {"group_proposer_selector_coordinates_v1": True},
    {"group_proposer_selector_coordinates_v1": False, "group_proposer_selector_repair_v1": True},
])
def test_citation_coordinates_require_opt_in_and_existing_selector_repair(tmp_path, flags):
    with pytest.raises(ValueError, match="group_proposer_selector_coordinates_v1"):
        mission.run_contract(tmp_path / "unfrozen", flags)
    assert not (tmp_path / "unfrozen" / "contract.json").exists()


class RecordedGateway(Route):
    url = "https://public.example/observation"
    raw = b"An original observation."

    def __init__(self, name, fail=None, malformed=False):
        super().__init__(
            {
                "hostname": name,
                "sha256": "fixed-worker",
                "python": "python",
                "worker": "/worker",
                "repo": "/repo",
                "state": "/state",
            }
        )
        self.fail = fail
        self.malformed = malformed
        self.calls = []

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return b"fixed-worker"
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        contract = payload["response_contract"]
        self.calls.append((contract, "--query-only" not in argv))
        key = "native-" + packet["attempt"]
        receipt = dict(
            identity(packet),
            status="completed",
            hostname=self.config["hostname"],
            source_sha256="fixed-worker",
            native_id=key,
            captures=[],
            usage={},
        )
        if self.fail:
            receipt.update(status="failed", error="SDKError", turns=[])
            if self.fail == "unidentified":
                del receipt["native_id"]
            else:
                receipt["turns"].append(
                    dict(turn_id=key, response="Recorded native answer")
                )
                if self.fail == "identified":
                    receipt["final_response"] = "Recorded native answer"
            return json.dumps(receipt).encode()
        if contract == mission.PROPOSAL:
            answer = {
                "proposal": "Index observations",
                "criteria": "The resource has an observation",
                "sources": [self.url],
                "work_item": {"task": "Index the local observation"},
            }
            receipt["captures"] = [
                dict(
                    url=self.url,
                    status=200,
                    truncated=False,
                    bytes=len(self.raw),
                    sha256=sha256(self.raw).hexdigest(),
                )
            ]
        elif contract == mission.REVIEW:
            answer = {
                "revision": payload["review_packet"]["revision"],
                "verdict": "PASS",
                "reason": "Observed",
            }
        elif contract == mission.DEVELOP:
            answer = {
                "filename": "index.html",
                "content": "<button>Read</button>",
                "announcement": "Draft",
                "release_notes": "Local build",
                "steps": [
                    {"op": "click", "selector": "button"},
                    {"op": "assert_visible", "selector": "button"},
                ],
            }
            if self.malformed:
                del answer["release_notes"]
        elif contract == mission.RELEASE:
            answer = {
                "candidate_sha256": payload["release_candidate"],
                "verdict": "PASS",
                "reason": "Checked",
            }
        else:
            raise AssertionError(contract)
        receipt.update(
            final_response=json.dumps(answer),
            turns=[{"turn_id": key, "response": json.dumps(answer)}],
        )
        return json.dumps(receipt).encode()

    def capture(self, packet, source):
        return self.raw


def failed_browser(argv, *, input, **kwargs):
    evidence = Path(argv[argv.index("--evidence") + 1]).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    receipt = dict(
        status="failed",
        artifact_sha256=argv[argv.index("--sha256") + 1],
        source_sha256=sha256(Path(argv[argv.index("--artifact")-1]).read_bytes()).hexdigest(),
        plan_sha256=sha256(input.encode()).hexdigest(),
        hostname=platform.node(),
        screenshots=[],
        steps=[],
        error="expected button unavailable",
    )
    raw = json.dumps(receipt).encode()
    checksum = sha256(raw).hexdigest()
    path = evidence / (checksum + ".json")
    path.write_bytes(raw)
    return subprocess.CompletedProcess(
        argv,
        1,
        stdout=json.dumps(
            dict(receipt, receipt_path=str(path), receipt_sha256=checksum)
        ),
        stderr="",
    )


class PrivateControllerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.run = mission.Run(
            self.state,
            {
                "nodes": {"mac": {}, "ubuntu": {}},
                "slots": 10,
                "browser_python": sys.executable,
            },
        )
        self.run.routes = {name: RecordedGateway(name) for name in ("mac", "ubuntu")}
        self.run.closed_routes = self.run.routes
        self.assignment = {
            "owner": "mac",
            "objective": "Create a local observation index.",
        }

    def test_verified_worker_failure_or_missing_identity_keeps_durable_diagnosis(self):
        for failure, state in (
            ("identified", "failed"),
            ("unidentified", "unknown"),
            ("prior-turn-only", "unknown"),
        ):
            route = self.run.routes["mac"] = RecordedGateway("mac", fail=failure)
            with self.assertRaises(RuntimeError):
                self.run.turn(
                    failure, "plan", "mac", {"response_contract": mission.PLANNING}
                )
            attempts = self.run.kernel.status(failure)["attempts"]
            self.assertEqual(
                [(a["state"], bool(a["native_id"])) for a in attempts],
                [(state, state == "failed")],
            )
            paths = list((self.state / "receipts").glob("*.json"))
            self.assertTrue(
                any(json.loads(p.read_text()).get("error") == "SDKError" for p in paths)
            )
            with self.assertRaises(RuntimeError):
                self.run.turn(
                    failure, "plan", "mac", {"response_contract": mission.PLANNING}
                )
            self.assertEqual(sum(submit for _, submit in route.calls), 1)

    def test_malformed_completed_development_is_terminal_and_creates_no_artifact(self):
        self.run.routes["mac"].malformed = True
        result = self.run.project("malformed", self.assignment)
        self.assertEqual(
            (result["development_starts"], result["build_state"]), (1, "failed")
        )
        self.assertFalse((self.state / "artifacts").exists())
        self.assertFalse((self.state / "packages").exists())

    def test_cached_summary_must_match_the_browser_receipt_before_review(self):
        with patch.object(mission.subprocess, "run", side_effect=failed_browser):
            self.run.project("cached", self.assignment)
            cached = next(self.state.glob("artifacts/*/smoke.json"))
            summary = json.loads(cached.read_text())
            cached.write_text(json.dumps({**summary, "status": "passed"}))
            with self.assertRaisesRegex(ValueError, "browser evidence"):
                self.run.project("cached", self.assignment)
        self.assertNotIn(
            mission.RELEASE, [c for c, _ in self.run.routes["ubuntu"].calls]
        )

    def test_failing_browser_never_reaches_release_acceptance_even_if_model_would_pass(
        self,
    ):
        with patch.object(mission.subprocess, "run", side_effect=failed_browser):
            summary = self.run.project("smoke", self.assignment)
            self.assertEqual(summary["smoke"]["status"], "failed")
            self.assertEqual(summary["release_blocked"], "browser_smoke_failed")
            self.assertNotIn(
                mission.RELEASE, [c for c, _ in self.run.routes["ubuntu"].calls]
            )
            with self.run.kernel.store.transaction(write=False) as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM release_acceptance").fetchone()[0],
                    0,
                )
            self.assertEqual(
                self.run.project("smoke", self.assignment)["release_blocked"],
                "browser_smoke_failed",
            )
