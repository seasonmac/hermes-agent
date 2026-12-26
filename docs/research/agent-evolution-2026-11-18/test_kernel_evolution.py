"""Behavior contracts for the staged evolution decision and its audit record."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("kernel_evolution.py")
DEFAULT_RUNTIME = SCRIPT.resolve().parents[4] / "collaboration-runtime"


class KernelEvolutionTest(unittest.TestCase):
    def setUp(self):
        runtime = Path(os.environ.get("COLLAB_RUNTIME_CHECKOUT", DEFAULT_RUNTIME))
        if not (runtime / "src/collab_runtime/kernel.py").is_file():
            self.skipTest(
                "set COLLAB_RUNTIME_CHECKOUT to the independent runtime checkout"
            )
        self.runtime = str(runtime)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())) / "evolution"

    def run_cli(self, action, *options, succeeds=True, script=SCRIPT, work=None):
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(script),
                action,
                "--runtime",
                self.runtime,
                "--work",
                str(work or self.work),
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        if not succeeds:
            self.assertNotEqual(completed.returncode, 0, completed.stdout)
            return completed.stderr
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def synthetic_receiver(self):
        receiver_input = self.work.parent / "receiver-only.json"
        cases = json.loads((SCRIPT.parent / "fixture" / "holdout.json").read_bytes())[
            "receiver"
        ]
        for case in cases:
            case["id"] = "new-" + case["id"]
            for row in case["rows"]:
                row["source"] = "fresh-" + row["source"]
                row["value"] += 100
        receiver_input.write_bytes(json.dumps(cases).encode())
        return receiver_input

    def approve_source(self, receiver_input, *, work=None):
        pin = sha256(receiver_input.read_bytes()).hexdigest()
        staged = self.run_cli("stage", "--receiver-holdout-sha256", pin, work=work)
        return self.run_cli(
            "decide",
            "--principal",
            "operator",
            "--expect-artifact-sha256",
            staged["artifact_sha256"],
            work=work,
        )

    def test_operator_acceptance_survives_new_process_and_replay(self):
        staged = self.run_cli("stage")
        self.assertEqual(staged["decision"], "awaiting_operator")
        self.assertEqual(staged["attempts"], 1)
        artifact = staged["artifact_sha256"]
        pin = ("--expect-artifact-sha256", artifact)
        self.assertIn(
            "unauthorized",
            self.run_cli("decide", "--principal", "evaluator", *pin, succeeds=False),
        )
        self.assertEqual(self.run_cli("status"), staged)

        delivered = self.run_cli("decide", "--principal", "operator", *pin)
        self.assertEqual(delivered["decision"], "fixture_promotion_accepted")
        self.assertEqual(delivered["attempts"], 2)
        self.assertEqual(delivered["promotion_acceptance_count"], 1)
        self.assertEqual(delivered["artifact_sha256"], artifact)
        self.assertEqual(
            delivered["frozen_input_sha256"], staged["frozen_input_sha256"]
        )
        self.assertEqual(self.run_cli("status"), delivered)
        self.assertEqual(
            self.run_cli("decide", "--principal", "operator", *pin), delivered
        )

    def test_mutated_evaluation_artifact_cannot_be_approved(self):
        staged = self.run_cli("stage")
        wrong_pin = self.run_cli(
            "decide",
            "--principal",
            "operator",
            "--expect-artifact-sha256",
            "0" * 64,
            succeeds=False,
        )
        self.assertIn("artifact approval hash mismatch", wrong_pin)
        artifact = self.work / "evaluation.json"
        original = artifact.read_bytes()
        artifact.write_bytes(original + b"\n")
        error = self.run_cli(
            "decide",
            "--principal",
            "operator",
            "--expect-artifact-sha256",
            staged["artifact_sha256"],
            succeeds=False,
        )
        self.assertIn("artifact hash mismatch", error)
        artifact.write_bytes(original)
        self.assertEqual(self.run_cli("status"), staged)

    def test_receiver_adopts_own_split_and_withdrawal_keeps_original_in_flight_hash(
        self,
    ):
        receiver_input = self.synthetic_receiver()
        receiver_bytes = receiver_input.read_bytes()
        staged = self.run_cli(
            "stage", "--receiver-holdout-sha256", sha256(receiver_bytes).hexdigest()
        )
        source = (
            "--principal",
            "operator",
            "--expect-artifact-sha256",
            staged["artifact_sha256"],
        )
        self.assertIn(
            "source promotion",
            self.run_cli(
                "receiver-evaluate", "--holdout", str(receiver_input), succeeds=False
            ),
        )
        self.run_cli("decide", *source)

        receiver_input.write_bytes(receiver_bytes + b"\n")
        self.assertIn(
            "receiver holdout",
            self.run_cli(
                "receiver-evaluate", "--holdout", str(receiver_input), succeeds=False
            ),
        )
        receiver_input.write_bytes(receiver_bytes)
        shadow = self.work.parent / "changed-experiment"
        shadow.mkdir()
        for name in (
            "kernel_evolution.py",
            "receiver_evolution.py",
            "offline_experiment.py",
        ):
            shutil.copyfile(SCRIPT.parent / name, shadow / name)
        shutil.copytree(SCRIPT.parent / "fixture", shadow / "fixture")
        with (shadow / "offline_experiment.py").open("ab") as modified:
            modified.write(b"\n# Changed after source evaluation\n")
        self.assertIn(
            "frozen harness",
            self.run_cli(
                "receiver-evaluate",
                "--holdout",
                str(receiver_input),
                script=shadow / SCRIPT.name,
                succeeds=False,
            ),
        )
        evaluated = self.run_cli("receiver-evaluate", "--holdout", str(receiver_input))
        self.assertEqual(evaluated["receiver_evaluation"]["verdict"], "eligible")
        self.assertEqual(evaluated["receiver_evaluation"]["pair_count"], 4)
        self.assertEqual(
            evaluated["current_bundle_sha256"], evaluated["baseline_sha256"]
        )
        for pair in evaluated["receiver_evaluation"]["pairs"]:
            baseline, candidate = pair["baseline"], pair["candidate"]
            self.assertEqual(
                baseline["matched_input_sha256"], candidate["matched_input_sha256"]
            )
            self.assertEqual(
                baseline["loaded_bundle_sha256"], evaluated["baseline_sha256"]
            )
            self.assertEqual(
                candidate["loaded_bundle_sha256"], evaluated["candidate_sha256"]
            )
            self.assertEqual(candidate["activated_checks"], ["same-basis"])
        self.assertIn(
            "candidate pending",
            self.run_cli(
                "receiver-bind",
                "--slot",
                "in-flight",
                "--bundle",
                "candidate",
                succeeds=False,
            ),
        )

        approval = (
            "--expect-artifact-sha256",
            evaluated["receiver_evaluation"]["artifact_sha256"],
        )
        self.assertIn(
            "receiver principal",
            self.run_cli(
                "receiver-adopt", "--principal", "operator", *approval, succeeds=False
            ),
        )
        adopted = self.run_cli(
            "receiver-adopt", "--principal", "receiver-operator", *approval
        )
        self.assertEqual(adopted["current_bundle_sha256"], adopted["candidate_sha256"])
        first = self.run_cli(
            "receiver-bind", "--slot", "in-flight", "--bundle", "candidate"
        )["bindings"]["in-flight"]
        self.assertEqual(first["state"], "running")
        self.assertEqual(first["bundle_sha256"], adopted["candidate_sha256"])
        withdrawn = self.run_cli(
            "receiver-withdraw", "--principal", "receiver-operator", *approval
        )
        self.assertEqual(withdrawn["current_bundle_sha256"], adopted["baseline_sha256"])
        self.assertEqual(withdrawn["bindings"]["in-flight"], first)
        self.assertIn(
            "withdrawn",
            self.run_cli(
                "receiver-bind",
                "--slot",
                "new",
                "--bundle",
                "candidate",
                succeeds=False,
            ),
        )
        bound = self.run_cli("receiver-bind", "--slot", "new")
        self.assertEqual(
            bound["bindings"]["new"]["bundle_sha256"], adopted["baseline_sha256"]
        )
        settled = self.run_cli("receiver-settle", "--slot", "in-flight")
        original = settled["bindings"]["in-flight"]
        self.assertEqual(original["state"], "completed")
        self.assertEqual(original["loaded_bundle_sha256"], first["bundle_sha256"])
        self.assertEqual(original["payload_sha256"], first["payload_sha256"])
        settled = self.run_cli("receiver-settle", "--slot", "new")
        self.assertEqual(
            settled["bindings"]["new"]["loaded_bundle_sha256"],
            adopted["baseline_sha256"],
        )
        self.assertEqual(
            [
                (item["decision"], item["principal"], item["artifact_sha256"])
                for item in settled["receiver_decisions"]
            ],
            [
                (
                    decision,
                    "receiver-operator",
                    evaluated["receiver_evaluation"]["artifact_sha256"],
                )
                for decision in ("adopted", "withdrawn")
            ],
        )
        self.assertEqual(self.run_cli("receiver-status"), settled)
        self.assertEqual(
            self.run_cli(
                "receiver-withdraw", "--principal", "receiver-operator", *approval
            ),
            settled,
        )

    def test_cold_receiver_ledger_is_bound_to_source_attempt_and_holdout(self):
        local = self.synthetic_receiver()
        local_source = self.approve_source(local)
        evaluated = self.run_cli("receiver-evaluate", "--holdout", str(local))
        for distinct_bytes in (True, False):
            foreign = self.work.parent / f"foreign-evolution-{distinct_bytes}"
            other = self.work.parent / f"foreign-holdout-{distinct_bytes}.json"
            other.write_bytes(local.read_bytes() + (b"\n" if distinct_bytes else b""))
            competing_source = self.approve_source(other, work=foreign)
            self.assertEqual(
                competing_source["artifact_sha256"], local_source["artifact_sha256"]
            )
            foreign_ledger = foreign / "receiver.sqlite"
            shutil.copyfile(self.work / "receiver.sqlite", foreign_ledger)
            before = sha256(foreign_ledger.read_bytes()).hexdigest()
            self.assertIn(
                "source Attempt or receiver holdout",
                self.run_cli(
                    "receiver-status",
                    work=foreign,
                    succeeds=False,
                ),
            )
            self.assertIn(
                "source Attempt or receiver holdout",
                self.run_cli(
                    "receiver-adopt",
                    "--principal",
                    "receiver-operator",
                    "--expect-artifact-sha256",
                    evaluated["receiver_evaluation"]["artifact_sha256"],
                    work=foreign,
                    succeeds=False,
                ),
            )
            self.assertEqual(sha256(foreign_ledger.read_bytes()).hexdigest(), before)
        self.assertEqual(self.run_cli("receiver-status"), evaluated)

    def test_withdrawal_releases_only_unclaimed_candidate_reservation_after_restart(
        self,
    ):
        local = self.synthetic_receiver()
        self.approve_source(local)
        evaluated = self.run_cli("receiver-evaluate", "--holdout", str(local))
        pin = (
            "--principal",
            "receiver-operator",
            "--expect-artifact-sha256",
            evaluated["receiver_evaluation"]["artifact_sha256"],
        )
        self.run_cli("receiver-adopt", *pin)
        running = self.run_cli("receiver-bind", "--slot", "in-flight")["bindings"][
            "in-flight"
        ]
        interrupted = self.work.parent / "interrupted.py"
        interrupted.write_text(
            f"""\
import os, runpy, sys
sys.path[:0] = [{str(Path(self.runtime) / "src")!r}, {str(SCRIPT.parent)!r}]
from collab_runtime.kernel import Kernel
def crash(self, attempt_id):
    assert attempt_id == 'receiver-work-new'
    print('interrupted before claim', file=sys.stderr, flush=True)
    os._exit(73)
Kernel.claim = crash
runpy.run_path({str(SCRIPT)!r}, run_name='__main__')
""",
            encoding="utf-8",
        )
        self.assertIn(
            "interrupted before claim",
            self.run_cli(
                "receiver-bind",
                "--slot",
                "new",
                script=interrupted,
                succeeds=False,
            ),
        )
        before = self.run_cli("receiver-status")
        self.assertEqual(before["bindings"]["new"]["state"], "pending")
        withdrawn = self.run_cli("receiver-withdraw", *pin)
        self.assertEqual(withdrawn["bindings"]["in-flight"], running)
        self.assertEqual(
            withdrawn["bindings"]["new"],
            {
                **before["bindings"]["new"],
                "state": "cancelled",
            },
        )
        uri = (self.work / "receiver.sqlite").as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as db:
            rows = db.execute(
                "SELECT id,state,coverage_complete,native_id,cancel_requested FROM attempts WHERE id LIKE 'receiver-work-%' ORDER BY id"
            ).fetchall()
            self.assertEqual(
                rows,
                [
                    (
                        "receiver-work-in-flight",
                        "running",
                        0,
                        "local-fixture:receiver-work-in-flight",
                        0,
                    ),
                    ("receiver-work-new", "cancelled", 1, None, 0),
                ],
            )
            cancellation = db.execute(
                "SELECT details FROM journal WHERE event='unclaimed_cancelled' AND subject='receiver-work-new'"
            ).fetchone()[0]
            self.assertIs(json.loads(cancellation)["submitted"], False)
        self.assertIn(
            "not accepted for execution",
            self.run_cli(
                "receiver-settle",
                "--slot",
                "new",
                succeeds=False,
            ),
        )
        settled = self.run_cli("receiver-settle", "--slot", "in-flight")
        self.assertEqual(
            settled["bindings"]["in-flight"]["loaded_bundle_sha256"],
            running["bundle_sha256"],
        )
        self.assertEqual(
            settled["bindings"]["in-flight"]["payload_sha256"],
            running["payload_sha256"],
        )
        self.assertEqual(self.run_cli("receiver-withdraw", *pin), settled)

    def test_receiver_rejects_prior_task_content_with_renamed_ids_and_reversed_rows(
        self,
    ):
        receiver_input = self.work.parent / "copied-source.json"
        cases = json.loads((SCRIPT.parent / "fixture" / "holdout.json").read_bytes())[
            "source"
        ]
        for case in cases:
            case["id"] = "renamed-" + case["id"]
            case["rows"].reverse()
            for row in case["rows"]:
                row["id"] = "renamed-" + row["id"]
        raw = json.dumps(cases).encode()
        receiver_input.write_bytes(raw)
        staged = self.run_cli(
            "stage", "--receiver-holdout-sha256", sha256(raw).hexdigest()
        )
        self.run_cli(
            "decide",
            "--principal",
            "operator",
            "--expect-artifact-sha256",
            staged["artifact_sha256"],
        )
        rejected = self.run_cli(
            "receiver-evaluate", "--holdout", str(receiver_input), succeeds=False
        )
        self.assertIn("receiver holdout overlaps", rejected)
        self.assertFalse((self.work / "receiver.sqlite").exists())
