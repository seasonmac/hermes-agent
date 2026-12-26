"""An isolated real-browser repair of a model-structured, approved local candidate."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import private_mission as protocol
from private_html_smoke import CHROME, dump
from private_mission_transport import identity
from collab_runtime.repair import RepairGate
from collab_runtime.store import Rejected
from test_private_mission import RecordedGateway


class RepairGateway(RecordedGateway):
    def __init__(self, name, *, reject_first=False, weaker=False):
        super().__init__(name)
        self.reject_first = reject_first
        self.weaker = weaker
        self.submitted = []
        self.steps = [
            {"op": "click", "selector": "button"},
            {"op": "assert_text", "selector": "output", "contains": "1"},
        ]

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        phase = payload["response_contract"]
        if "--query-only" not in argv:
            self.submitted.append(packet)
        if phase == protocol.DEVELOP:
            rework = payload["approved_input"].get("rework")
            content = "<button>Increment</button><output>0</output>"
            if (rework and not self.weaker) or self.reject_first:
                content = """<button onclick="document.querySelector('output').textContent='1'">Increment</button><output>0</output>"""
            answer = dict(
                filename="index.html",
                content=content,
                announcement="Draft revision" if rework else "First draft",
                release_notes="Counter",
                steps=(
                    [self.steps[0], {"op": "assert_visible", "selector": "button"}]
                    if rework and self.weaker
                    else self.steps
                ),
            )
        elif phase == protocol.RELEASE and self.reject_first:
            first = next(
                p
                for p in self.submitted
                if p["payload"]["response_contract"] == protocol.RELEASE
            )
            initial = packet["attempt"] == first["attempt"]
            answer = dict(
                candidate_sha256=payload["release_candidate"],
                verdict="HOLD" if initial else "PASS",
                reason="Revise the draft" if initial else "Updated draft",
            )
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
                turns=[dict(turn_id=native_id, response=text)],
            )
        ).encode()


@unittest.skipUnless(Path(CHROME).is_file(), "requires local Chrome")
class RealBrowserRepairTest(unittest.TestCase):
    def exercise(self, hold):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            config = dict(
                nodes={"mac": {}, "ubuntu": {}}, slots=10, browser_python=sys.executable
            )
            run = protocol.Run(state, config)
            run.routes = run.closed_routes = {
                n: RepairGateway(n, reject_first=hold) for n in config["nodes"]
            }
            assignment = dict(owner="mac", objective="Build a counter")
            got = run.project("counter", assignment)
            self.assertEqual(got["development_starts"], 2)
            self.assertEqual(got["release_acceptance"]["verdict"], "PASS")
            prior = got["prior_development"]
            self.assertNotEqual(
                prior["candidate"]["sha256"], got["candidate"]["sha256"]
            )
            self.assertTrue(Path(prior["candidate"]["path"]).is_file())
            if hold:
                self.assertEqual(prior["release_acceptance"]["verdict"], "HOLD")
            else:
                self.assertEqual(prior["smoke"]["status"], "failed")
                self.assertEqual(prior["smoke"]["steps"][-1]["passed"], False)
            self.assertEqual(got["smoke"]["status"], "passed")
            before = [
                p
                for p in run.routes["mac"].submitted
                if p["payload"]["response_contract"] == protocol.DEVELOP
            ]
            self.assertEqual(len(before), 2)
            self.assertEqual(
                before[1]["payload"]["approved_input"]["rework"]["original_attempt"],
                prior["build_attempt"],
            )
            self.assertEqual(
                run.project("counter", assignment)["build_attempt"],
                got["build_attempt"],
            )
            self.assertEqual(
                len(
                    [
                        p
                        for p in run.routes["mac"].submitted
                        if p["payload"]["response_contract"] == protocol.DEVELOP
                    ]
                ),
                2,
            )

            if not hold:
                proposal = next(
                    p
                    for p in run.routes["mac"].submitted
                    if p["payload"]["response_contract"] == protocol.PROPOSAL
                )
                run.gate.freeze(
                    "counter",
                    proposal["attempt"],
                    {RecordedGateway.url: b"Changed observation"},
                    expected_version=1,
                )
                with self.assertRaisesRegex(Rejected, "current_pass_required"):
                    RepairGate(run.kernel).execute(
                        "counter",
                        got["decision"]["decision_id"],
                        original_attempt=prior["build_attempt"],
                        reserve=1,
                        adapter=None,
                        artifact_root=state,
                    )

    def test_failed_revision_cannot_lower_the_original_assertion_or_request_a_third_build(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            config = dict(
                nodes={"mac": {}, "ubuntu": {}}, slots=10, browser_python=sys.executable
            )
            run = protocol.Run(state, config)
            run.routes = run.closed_routes = {
                n: RepairGateway(n, weaker=True) for n in config["nodes"]
            }
            result = run.project(
                "persistent", dict(owner="mac", objective="Build a counter")
            )
            self.assertEqual(result["development_starts"], 2)
            self.assertEqual(result["release_blocked"], "browser_smoke_failed")
            self.assertEqual(result["smoke"]["steps"][-1]["step"]["op"], "assert_text")
            self.assertFalse(result["smoke"]["steps"][-1]["passed"])
            self.assertNotIn("release_acceptance", result)
            with run.kernel.store.transaction(write=False) as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM native_review_repairs").fetchone()[
                        0
                    ],
                    1,
                )

    def test_unknown_revision_only_queries_original_repair_when_the_receipt_becomes_available(
        self,
    ):
        class DelayedRepair(RepairGateway):
            hidden = True

            def invoke(self, argv, **kwargs):
                raw = super().invoke(argv, **kwargs)
                if self.hidden and kwargs.get("input"):
                    payload = json.loads(kwargs["input"])["payload"]
                    if payload.get("approved_input", {}).get("rework"):
                        raise subprocess.CalledProcessError(1, ["fixture-lost-receipt"])
                return raw

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            config = dict(
                nodes={"mac": {}, "ubuntu": {}}, slots=10, browser_python=sys.executable
            )
            run = protocol.Run(state, config)
            worker = DelayedRepair("mac", reject_first=True)
            run.routes = run.closed_routes = {
                "mac": worker,
                "ubuntu": RepairGateway("ubuntu", reject_first=True),
            }
            assignment = dict(owner="mac", objective="Build a counter")
            with self.assertRaisesRegex(RuntimeError, "no completed receipt"):
                run.project("recovery", assignment)
            with run.kernel.store.transaction(write=False) as db:
                repair = db.execute(
                    "SELECT a.id,a.state FROM native_review_repairs r JOIN attempts a ON a.id=r.attempt"
                ).fetchone()
                self.assertEqual(repair["state"], "unknown")
            worker.hidden = False
            result = run.project("recovery", assignment)
            self.assertEqual(result["build_attempt"], repair["id"])
            self.assertEqual(result["release_acceptance"]["verdict"], "PASS")
            self.assertEqual(
                sum(p["attempt"] == repair["id"] for p in worker.submitted), 1
            )

    def test_browser_observes_failed_original_and_working_corrected_private_artifact(
        self,
    ):
        self.exercise(False)

    def test_independent_candidate_hold_can_request_one_corrected_draft(self):
        self.exercise(True)
