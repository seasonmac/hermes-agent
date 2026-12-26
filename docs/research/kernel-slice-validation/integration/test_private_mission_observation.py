import unittest

import private_mission_observation as export


class ObservationTests(unittest.TestCase):
    def test_measures_only_terminal_cumulative_usage_once_per_session(self):
        def receipt(session, counters):
            turns = [{"usage_cumulative": {"prompt_tokens": v, "completion_tokens": v,
                                          "total_tokens": 2*v}} for v in counters]
            return {"session_id": session, "status": "completed", "usage_status": "reported",
                    "turns": turns, "usage": turns[-1]["usage_cumulative"]}
        first = receipt("one", [3, 7])
        second = receipt("two", [5])
        valid = export.usage_summary([first, first, second])
        self.assertEqual(valid["total_tokens"], 24)
        self.assertEqual(valid["measured_sessions"], 2)
        mixed = export.usage_summary([first, receipt("three", [0])])
        self.assertIsNone(mixed["total_tokens"])
        self.assertEqual(mixed["known_session_subtotal"]["total_tokens"], 14)
        self.assertEqual(mixed["unknown_sessions"], 1)
        self.assertIsNone(mixed["cost"])

    def test_redaction_keeps_public_evidence_and_drops_credentials_and_paths(self):
        clean = export.Redact(["private-machine.local"])
        example = "Read https://example.org/issues?q=bug&api_key=SECRET from /Users/alex/work on private-machine.local"
        result = clean.text(example)
        self.assertIn("https://example.org/issues?q=bug", result)
        for word in ["SECRET", "/Users/alex", "private-machine.local"]:
            self.assertNotIn(word, result)
        self.assertNotIn("secret", clean.url("https://user:secret@inside.invalid/api"))
        self.assertNotIn("192.168.", clean.url("https://192.168.1.1/private"))
        self.assertNotIn("/tmp/x", clean.text("http://127.0.0.1/tmp/x"))

    def test_baseline_compares_observed_ids_not_replay_boolean(self):
        before = {"format": export.FORMAT, "mission": "same", "execution_ids": {
            "sessions":["s1"], "native_turns":["t1"], "development_starts":[]}}
        after = {**before, "execution_ids": {**before["execution_ids"],"native_turns":["t1","t2"]}}
        self.assertEqual(export.compare(after, before)["additional"]["native_turns"], 1)
        self.assertEqual(export.compare(before, before)["additional"]["native_turns"], 0)
        with self.assertRaises(ValueError):
            export.compare(after, {**before, "mission":"other"})


class BrowserEvidenceTests(unittest.TestCase):
    def test_modified_screenshot_cannot_reuse_a_valid_browser_receipt(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json
        with TemporaryDirectory() as folder:
            state = Path(folder)
            artifact = state/"artifacts"/export.digest("build")/"index.html"
            browser = artifact.parent/"browser"
            browser.mkdir(parents=True)
            artifact.write_text("<button>Calculate</button>")
            screenshot = b"screen evidence"
            shot_sha = export.sha(screenshot)
            image = browser/(shot_sha+".png")
            image.write_bytes(screenshot)
            receipt = {"artifact_sha256": export.file_digest(artifact), "status": "passed",
                       "screenshots":[{"label":"after","sha256":shot_sha,"bytes":len(screenshot)}]}
            data = json.dumps(receipt).encode()
            ref = export.sha(data)
            (browser/(ref+".json")).write_bytes(data)
            (artifact.parent/"smoke.json").write_text(json.dumps({**receipt, "receipt_sha256":ref}))
            self.assertEqual(export.safe_proof(state, "build", {})["browser"]["receipt_sha256"], ref)
            image.write_bytes(b"other screen")
            with self.assertRaisesRegex(ValueError, "screenshot digest"):
                export.safe_proof(state, "build", {})
