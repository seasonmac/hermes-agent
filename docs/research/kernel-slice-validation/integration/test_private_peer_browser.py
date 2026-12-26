import json
import tempfile
import unittest
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import private_mission
from private_peer_browser import peer_browser
from private_mission_portfolio import bundle_check
from private_mission_transport import identity
from private_html_smoke import CHROME
from test_private_mission import RecordedGateway


class PeerRoute(RecordedGateway):
    alternate_steps = None

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        if "qa_candidate" not in packet["payload"]:
            return super().invoke(argv, **kwargs)
        self.calls.append(("qa", "--query-only" not in argv))
        turn = "native-" + packet["attempt"]
        answer = {"reason": "Check the result after a real click", "steps": [
            {"op": "click", "selector": "button"},
            {"op": "assert_text", "selector": "button", "contains": "Read"}]}
        if self.alternate_steps is not None:
            answer["steps"] = self.alternate_steps
        receipt = dict(identity(packet), status="completed", hostname=self.config["hostname"],
                       source_sha256="fixed-worker", native_id=turn, captures=[], usage={},
                       final_response=json.dumps(answer), turns=[{"turn_id": turn, "response": json.dumps(answer)}])
        return json.dumps(receipt).encode()


@unittest.skipUnless(Path(CHROME).is_file(), "requires Chrome")
class PeerBrowserTests(unittest.TestCase):
    def test_project_returns_and_reverifies_the_same_independent_case_as_the_final_voter(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            routes = {node: PeerRoute(node) for node in ("mac", "ubuntu")}
            config = {"nodes": {n:r.config for n,r in routes.items()}, "slots":5,
                      "independent_browser_qa":True, "browser_python": sys.executable}
            run = private_mission.Run(state, config)
            run.routes = run.closed_routes = routes
            result = run.project("peer", {"owner":"ubuntu", "objective":"read"})
            self.assertEqual(result["release_acceptance"]["verdict"], "PASS")
            self.assertEqual(result["development_starts"], 1)
            self.assertTrue(all(outcome["state"] == "blocked" for outcome in result["external"].values()))
            submitted = sum(submit for route in routes.values() for _, submit in route.calls)
            self.assertEqual(submitted, 5)
            with patch.object(private_mission.subprocess, "run", side_effect=AssertionError("new browser")):
                self.assertEqual(run.project("peer", {"owner":"ubuntu", "objective":"read"}), result)
            self.assertEqual(sum(submit for route in routes.values() for _, submit in route.calls), submitted)
            with run.kernel.store.transaction(write=False) as db:
                payload = json.loads(db.execute(
                    "SELECT payload FROM attempts WHERE id=?",
                    (result["release_acceptance"]["review_attempt"],)).fetchone()[0])
                peer = payload["independent_browser"]
                self.assertEqual(peer["reviewer"], "mac")
                with self.subTest("project return"):
                    self.assertEqual(result.get("independent_browser"), peer)
                self.assertTrue(bundle_check(state, db, "peer", result))
                legacy = {k:v for k,v in result.items() if k != "independent_browser"}
                self.assertTrue(bundle_check(state, db, "peer", legacy))
                self.assertTrue(bundle_check(state, db, "peer", legacy, require_peer=True))
                Path(peer["browser_evidence"]["screenshots"][0]["path"]).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "screenshot"):
                    bundle_check(state, db, "peer", legacy)

    def test_independent_plan_checks_frozen_package_and_replays_same_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            routes = {node: PeerRoute(node) for node in ("mac", "ubuntu")}
            config = {"nodes": {n: r.config for n, r in routes.items()}, "slots": 8,
                      "browser_python": sys.executable}
            run = private_mission.Run(root, config)
            run.routes = run.closed_routes = routes
            with patch.object(run, "assess_build", side_effect=lambda m,s,w,b,o,n: b):
                build = run.project("peer", {"owner": "ubuntu", "objective": "read"})
            result = build["result"]
            html = (root / result["artifact"]).read_text()
            candidate = run.release.package("peer", build["attempt_id"], artifact_root=root, output_dir=root/"zip")
            args = (run, "peer", build["attempt_id"])
            work = {"task": "Index the local observation"}
            with self.assertRaises(ValueError):
                peer_browser(*args, "ubuntu", candidate, work, html)
            with self.assertRaises(ValueError):
                peer_browser(*args, "mac", candidate, work, html + "changed")
            with self.assertRaises(ValueError):
                peer_browser(*args, "mac", candidate, {"task": "swap"}, html)
            first = peer_browser(*args, "mac", candidate, work, html)
            self.assertEqual(first["status"], "passed")
            self.assertEqual(first["browser_evidence"]["artifact_sha256"], sha256(html.encode()).hexdigest())
            before = sum(submit for _, submit in routes["mac"].calls)
            second = peer_browser(*args, "mac", candidate, work, html)
            self.assertEqual(first, second)
            self.assertEqual(before, sum(submit for _, submit in routes["mac"].calls))

    def test_project_stops_before_final_vote_when_independent_plan_is_unusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes = {node: PeerRoute(node) for node in ("mac", "ubuntu")}
            routes["mac"].alternate_steps = [{"op": "click", "selector": "button"}] * 31
            config = {"nodes": {n: r.config for n, r in routes.items()}, "slots": 8,
                      "independent_browser_qa": True, "browser_python": sys.executable}
            run = private_mission.Run(Path(tmp), config)
            run.routes = run.closed_routes = routes
            result = run.project("peer-limit", {"owner": "ubuntu", "objective": "read"})
            self.assertEqual(result["release_blocked"], "invalid_independent_browser_plan")
            self.assertNotIn("release_acceptance", result)
            self.assertNotIn(private_mission.RELEASE, [contract for contract, _ in routes["mac"].calls])


class RevisingPeer(PeerRoute):
    def __init__(self, answers):
        super().__init__("mac")
        self.answers = answers
        self.payloads = []

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return self.config["sha256"].encode()
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        if "qa_candidate" not in payload:
            return super().invoke(argv, **kwargs)
        if "--query-only" not in argv:
            self.payloads.append(payload)
        answer = self.answers[int("plan_revision" in payload)]
        turn = "native-" + packet["attempt"]
        return json.dumps(dict(identity(packet), status="completed", hostname=self.config["hostname"],
                               source_sha256=self.config["sha256"], native_id=turn, captures=[], usage={}, receipt_replay="--query-only" in argv,
                               final_response=json.dumps(answer), turns=[dict(turn_id=turn, response=json.dumps(answer))])).encode()


class PeerRevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.click = {"op":"click", "selector":"button"}
        self.check = {"op":"assert_text", "selector":"button", "contains":"Read"}
        self.empty = {"op":"assert_text", "selector":"button", "contains":""}
        self.exact = {"op":"assert_text_exact", "selector":"button", "value":""}
        self.old = {"reason":"Repeated interactions and empty output", "steps":
                    [self.click, self.check] * 15 + [self.click, self.empty]}
        self.fixed = {"reason":"All checks in fresh sessions", "cases":[
            {"steps":[self.click, self.check] * 15}, {"steps":[self.click, self.exact]}]}
        self.peer = RevisingPeer([self.old, self.fixed])
        routes = {"mac": self.peer, "ubuntu": PeerRoute("ubuntu")}
        config = {"nodes": {k:r.config for k,r in routes.items()}, "slots":10, "browser_python":sys.executable,
                  "peer_browser_revision_v1": {"required_acceptance":["Repeated click and genuine empty output"]}}
        self.run = private_mission.Run(self.root, config)
        self.run.routes = self.run.closed_routes = routes
        with patch.object(self.run, "assess_build", side_effect=lambda m,s,w,b,o,n: b):
            build = self.run.project("peer", {"owner":"ubuntu","objective":"read"})
        html = (self.root / build["result"]["artifact"]).read_text()
        candidate = self.run.release.package("peer", build["attempt_id"], artifact_root=self.root, output_dir=self.root/"zip")
        self.args = (self.run, "peer", build["attempt_id"], "mac", candidate, {"task":"Index the local observation"}, html)

    @unittest.skipUnless(Path(CHROME).is_file(), "requires Chrome")
    def test_release_rechecks_every_independent_case_including_a_revised_plan(self):
        self.old["steps"] = [self.click, self.check] * 16
        self.fixed["cases"][1]["steps"] = [self.click, self.check]
        result = self.run.project("revised-qa", {"owner":"ubuntu","objective":"read"})
        peer = result["independent_browser"]
        self.assertEqual(len(peer["plan_history"]), 2)
        self.assertEqual(len(peer["cases"]), 2)
        with self.run.kernel.store.transaction(write=False) as db:
            self.assertTrue(bundle_check(self.root, db, "revised-qa", result, require_peer=True))
            Path(peer["cases"][1]["browser_evidence"]["receipt_path"]).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "journal pin"):
                bundle_check(self.root, db, "revised-qa", result, require_peer=True)

    @unittest.skipUnless(Path(CHROME).is_file(), "requires Chrome")
    def test_native_revision_preserves_inputs_and_replays_separate_case_receipts(self):
        result = peer_browser(*self.args)
        self.assertEqual(result["status"], "failed")
        self.assertEqual([c["browser_evidence"]["status"] for c in result["cases"]], ["passed","failed"])
        self.assertNotEqual(*[c["browser_evidence"]["receipt_path"] for c in result["cases"]])
        defect = self.peer.payloads[1]["plan_revision"]
        self.assertEqual(defect["previous_plan"], self.old)
        self.assertEqual(defect["attempt"], result["plan_history"][0]["attempt"])
        self.assertIn("32 steps", str(defect["errors"]))
        self.assertIn("step 32", str(defect["errors"]))
        self.assertEqual(self.peer.payloads[0]["required_acceptance"], self.peer.payloads[1]["required_acceptance"])
        self.assertEqual(peer_browser(*self.args), result)
        self.assertEqual(len(self.peer.payloads), 2)

    def assert_cannot_shorten(self, revised):
        self.peer.answers[1] = {"reason":"shortened", "cases":[{"steps":revised}]}
        result = peer_browser(*self.args)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("original", result["reason"])

    def test_revision_cannot_drop_original_valid_interactions(self):
        self.assert_cannot_shorten([self.click, self.exact])

    def test_revision_cannot_drop_invalid_empty_output_check(self):
        self.assert_cannot_shorten([self.click, self.check] * 15)

    def test_revision_cannot_merge_originally_independent_browser_sessions(self):
        self.peer.answers[0] = {"reason":"Two fresh pages",
                                "cases":[{"steps":[self.click, self.check]}, {"steps":[self.click, self.empty]}]}
        self.assert_cannot_shorten([self.click, self.check, self.click, self.exact])

    def test_revision_keeps_first_completed_qa_worker_generation(self):
        other = RevisingPeer([self.old, {"hold_reason":"different generation"}])
        other.config["sha256"] = "other-worker"
        self.peer.answers[1] = {"hold_reason":"original generation"}
        turn = self.run.turn

        def add_generation_after_original(*args, **kwargs):
            result = turn(*args, **kwargs)
            self.run.recovery_routes = self.run.recovery_closed_routes = {"mac": other}
            return result

        with patch.object(self.run, "turn", side_effect=add_generation_after_original):
            result = peer_browser(*self.args)
        self.assertEqual(len(other.payloads), 0)
        self.assertEqual(result["reason"], "original generation")

    def test_reviewer_can_hold_without_browser_or_further_native_submissions(self):
        self.peer.answers[1] = {"hold_reason":"The original acceptance item cannot be expressed."}
        first = peer_browser(*self.args)
        self.assertEqual(first["status"], "hold")
        self.assertEqual(first["reason"], self.peer.answers[1]["hold_reason"])
        self.assertEqual(peer_browser(*self.args), first)
        self.assertEqual(len(self.peer.payloads), 2)

    @unittest.skipUnless(Path(CHROME).is_file(), "requires Chrome")
    def test_project_honors_new_frozen_policy_and_retains_explicit_hold(self):
        self.peer.answers[0] = {"hold_reason":"Need independently observed output."}
        result = self.run.project("another-project", {"owner":"ubuntu", "objective":"read"})
        self.assertEqual(result.get("release_blocked"), "independent_browser_hold")
        self.assertEqual(result["independent_browser"]["reason"], self.peer.answers[0]["hold_reason"])
        self.assertNotIn("release_acceptance", result)
