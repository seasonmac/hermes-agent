from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "offline_experiment.py"
FIXTURE = HERE / "fixture"


class OfflineExperimentTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.frozen = self.work / "frozen.json"
        self.protocol = self.work / "protocol.json"
        self.development = self.work / "development.json"
        for path in (self.protocol, self.development):
            shutil.copyfile(FIXTURE / path.name, path)

    def prepare(self):
        return self.run_cli(
            "prepare",
            "--protocol",
            self.protocol,
            "--development",
            self.development,
            "--out",
            self.frozen,
        )

    def evaluate(self, holdout=FIXTURE / "holdout.json"):
        return self.run_cli("evaluate", "--frozen", self.frozen, "--holdout", holdout)

    def run_cli(self, *args, succeeds=True):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args],
            cwd=self.work,
            capture_output=True,
            text=True,
            check=False,
        )
        if succeeds:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def update_protocol(self, update):
        protocol = json.loads(self.protocol.read_text())
        update(protocol)
        self.protocol.write_text(json.dumps(protocol))

    def test_freeze_needs_only_development_and_commits_one_candidate(self):
        self.assertFalse((self.work / "holdout.json").exists())
        self.prepare()
        plan = json.loads(self.frozen.read_text())
        self.assertEqual(plan["selected"]["name"], "same-basis")
        self.assertEqual(
            set(plan["development_task_ids"]), {"dev-01", "dev-02", "dev-03"}
        )
        self.assertIn("holdout_sha256", plan)

    def test_held_out_pairs_show_activation_and_preserve_preexisting_bindings(self):
        self.prepare()
        result = self.evaluate()
        self.assertEqual(result.stdout, self.evaluate().stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["evidence_type"], "deterministic_fixture")
        plan = json.loads(self.frozen.read_text())
        baseline = plan["baseline"]["sha256"]
        candidate = plan["selected"]["sha256"]
        for role in ("source", "receiver"):
            result = report["holdout"][role]
            self.assertEqual(result["status"], "eligible")
            self.assertEqual(
                result["quality"], {"baseline": 2, "candidate": 4, "paired_delta": 2}
            )
            for pair in result["pairs"]:
                before = pair["baseline"]
                after = pair["candidate"]
                self.assertEqual(
                    before["matched_input_sha256"], after["matched_input_sha256"]
                )
                self.assertEqual(before["loaded_bundle_sha256"], baseline)
                self.assertEqual(after["loaded_bundle_sha256"], candidate)
                self.assertEqual(after["activated_checks"], ["same-basis"])
        self.assertEqual(report["bindings"]["source_before_approval"], "blocked")
        self.assertEqual(report["bindings"]["source_after_approval"], candidate)
        self.assertEqual(report["bindings"]["receiver_before_own_approval"], "blocked")
        self.assertEqual(report["bindings"]["receiver_after_own_approval"], candidate)
        self.assertEqual(report["bindings"]["unapproved_scope"], "blocked")
        self.assertEqual(report["bindings"]["source_default_after_rollback"], baseline)
        self.assertEqual(
            report["bindings"]["source_candidate_after_rollback"], "blocked"
        )
        self.assertEqual(
            report["bindings"]["source_in_flight_after_rollback"], candidate
        )

    def test_holdout_must_match_commitment_and_exclude_development_ids(self):
        self.prepare()
        changed = self.work / "holdout.json"
        original = (FIXTURE / "holdout.json").read_text()
        changed.write_text(original.replace('"hold-01"', '"dev-01"'))
        rejected = self.run_cli(
            "evaluate",
            "--frozen",
            self.frozen,
            "--holdout",
            changed,
            succeeds=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("holdout SHA-256", rejected.stderr)

        self.update_protocol(
            lambda protocol: protocol.update(
                holdout_sha256=sha256(changed.read_bytes()).hexdigest()
            )
        )
        self.frozen.unlink()
        self.prepare()
        rejected = self.run_cli(
            "evaluate",
            "--frozen",
            self.frozen,
            "--holdout",
            changed,
            succeeds=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("disjoint task IDs", rejected.stderr)

    def test_missing_lifecycle_cost_stays_unknown(self):
        self.update_protocol(
            lambda protocol: protocol["lifecycle_costs"].update(maintenance=None)
        )
        self.prepare()
        report = json.loads(self.evaluate().stdout)
        self.assertEqual(report["economics"]["lifecycle_status"], "cost_unknown")
        self.assertIsNone(report["economics"]["lifecycle_overhead"])
        self.assertIsNone(report["economics"]["break_even_reuses"])
        self.assertEqual(report["bindings"]["source_after_approval"], "blocked")

    def test_lifecycle_and_deployment_cost_are_reported_separately(self):
        self.prepare()
        economics = json.loads(self.evaluate().stdout)["economics"]
        self.assertEqual(economics["lifecycle_status"], "accounted")
        self.assertEqual(
            economics["source_deployment"], {"baseline": 20, "candidate": 24}
        )
        self.assertEqual(economics["lifecycle_overhead"], 173)
        self.assertIsNone(economics["break_even_reuses"])

    def test_candidate_loaded_without_trigger_is_inconclusive(self):
        def disable_checks(protocol):
            for candidate in protocol["candidates"]:
                candidate.update(check_basis=False, min_sources=1)

        self.update_protocol(disable_checks)
        self.prepare()
        report = json.loads(self.evaluate().stdout)
        self.assertEqual(report["holdout"]["source"]["status"], "inconclusive")
        self.assertIn("activation_unobserved", report["holdout"]["source"]["reasons"])
        self.assertEqual(report["bindings"]["source_after_approval"], "blocked")


if __name__ == "__main__":
    unittest.main()
