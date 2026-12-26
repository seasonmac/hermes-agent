import unittest

import private_mission_portfolio as portfolio


class PortfolioTests(unittest.TestCase):
    def test_outcomes_do_not_count_self_archive_or_failed_browser_as_independent_kpis(
        self,
    ):
        kpis = portfolio.attained(
            [
                {
                    "children": [
                        {"archive_reason": "not enough evidence", "starts": 0},
                        {"verdict": "PASS", "starts": 1, "release_pass": False},
                        {"verdict": "HOLD", "starts": 0},
                    ]
                }
            ]
        )
        self.assertEqual(
            kpis,
            {"independent_hold_zero_build": True, "accepted_private_package": False},
        )

    def test_unchanged_work_cannot_pass_as_new_by_changing_its_display_name(self):
        previous = [
            {
                "work_sha256": "same",
                "proposal": "Earlier name",
                "sources": [{"sha256": "old"}],
            }
        ]
        proposal = {
            "work_sha256": "same",
            "proposal": "New brand",
            "sources": [{"sha256": "old"}],
        }
        vote = {
            "verdict": "PASS",
            "novelty": "different_need",
            "difference": "Rebranded",
            "evidence_sha256": [],
        }
        with self.assertRaises(ValueError):
            portfolio.validate_novelty(previous, proposal, vote)
        proposal["sources"].append({"sha256": "fresh"})
        with self.assertRaises(ValueError):
            portfolio.validate_novelty(
                previous,
                proposal,
                {**vote, "novelty": "changed_evidence", "evidence_sha256": ["old"]},
            )
        portfolio.validate_novelty(
            previous,
            proposal,
            {
                **vote,
                "novelty": "changed_evidence",
                "difference": "New observations",
                "evidence_sha256": ["fresh"],
            },
        )
        portfolio.validate_novelty(previous, proposal, {"verdict": "HOLD"})


class PortfolioReplayTests(unittest.TestCase):
    def test_planner_reads_on_authorized_worker_and_exports_observed_source(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json
        from native_mission_worker import RoundLimits
        from private_mission import PLANNING, store
        from private_mission_transport import identity
        from private_mission_observation import report
        from test_private_mission_lineage import ParentGateway

        link = "https://example.org/records/47"

        class Research(ParentGateway):
            def receipt(self, packet, *, submit):
                self.packets.append(packet)
                limits = RoundLimits(packet["payload"]["worker_limits"], False)
                action = json.dumps({"action": "read_public", "urls": [link]})
                limits.classify(action, 0, [])
                plan = {
                    "rationale": "Investigate this record",
                    "assignments": [{"owner": "mac", "objective": "Verify " + link}],
                }
                final = json.dumps(plan)
                return {
                    **identity(packet),
                    "hostname": "ubuntu",
                    "source_sha256": "research-worker",
                    "native_id": "plan-2",
                    "mode": "public_research",
                    "status": "completed",
                    "final_response": final,
                    "turns": [
                        {"turn_id": "plan-1", "response": action},
                        {"turn_id": "plan-2", "response": final},
                    ],
                    "captures": [
                        {
                            "url": link,
                            "status": 200,
                            "at": "2026-11-20",
                            "sha256": "f" * 64,
                        }
                    ],
                }

        with TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            cfg = {
                "mission": "test",
                "goal": "Find a need",
                "lead": "ubuntu",
                "slots": 10,
                "nodes": {
                    n: {"hostname": n, "sha256": "research-worker"}
                    for n in ("mac", "ubuntu")
                },
                "closed_nodes": {
                    n: {"sha256": "fixed-worker"} for n in ("mac", "ubuntu")
                },
                "private_research_v2": True,
                "planner_research": True,
            }
            run = portfolio.PortfolioRun(
                state, cfg, [{"summary": "No package yet", "children": []}], 1
            )
            run.closed_routes["ubuntu"] = ParentGateway("ubuntu", [])
            run.routes["ubuntu"] = Research("ubuntu", [])
            store(state / "contract.json", cfg)
            (state / "runner.lock").touch()
            run.turn(
                "test",
                "plan",
                "ubuntu",
                {"goal": cfg["goal"], "response_contract": PLANNING},
            )
            self.assertEqual(len(run.closed_routes["ubuntu"].packets), 0)
            sent = run.routes["ubuntu"].packets[0]["payload"]
            self.assertEqual(sent["worker_limits"]["max_reads"], 3)
            self.assertEqual(sent["per_assignment_research"]["max_reads"], 6)
            self.assertNotIn("without browsing", sent["response_contract"])
            plan = report(state)["planning"]
            self.assertEqual(plan["research_mode"], "public_research")
            self.assertEqual(plan["public_reads"][0]["url"], link)
            self.assertIn(link, plan["assignments"][0]["objective"])

    def test_real_ledger_bounded_round_exhaustion_and_replay_make_zero_new_dispatches(
        self,
    ):
        from pathlib import Path
        import tempfile
        from private_mission import Run, store
        from test_private_mission_lineage import ParentGateway

        class OfflineRound(portfolio.PortfolioRun):
            created = []

            def __init__(self, state, config, rounds, remaining):
                super().__init__(state, config, rounds, remaining)
                self.routes = self.closed_routes = {
                    n: ParentGateway(n, []) for n in config["nodes"]
                }
                self.created.append(self)

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            initial = root / "pilot"
            initial.mkdir()
            config = {
                "mission": "initial",
                "lead": "ubuntu",
                "goal": "Investigate independently",
                "slots": 10,
                "nodes": {
                    n: {"sha256": "a" * 64, "worker": "/old/native_mission_worker.py"}
                    for n in ("mac", "ubuntu")
                },
                "closed_nodes": {},
                "browser_python": "unused",
            }
            store(initial / "contract.json", config)
            (initial / "runner.lock").touch()
            seed = Run(initial, config)
            seed.routes = seed.closed_routes = {
                n: ParentGateway(n, [{"owner": "mac", "objective": "Check second"}])
                for n in config["nodes"]
            }
            seed.run()
            pins = {
                "version": 4,
                "nodes": {
                    n: {"worker": "/new/native_mission_worker.py", "sha256": "b" * 64}
                    for n in config["nodes"]
                },
                "closed_nodes": {
                    n: {
                        "worker": "/new/native_generation_worker.py",
                        "sha256": "c" * 64,
                    }
                    for n in config["nodes"]
                },
            }
            campaign = root / "campaign"
            preview = portfolio.execute(initial, campaign, pins, 2, inspect=True)
            research_preview = portfolio.execute(
                initial, campaign, pins, 2, planner_research=True, inspect=True
            )
            self.assertNotEqual(
                preview["observation_id"], research_preview["observation_id"]
            )
            self.assertTrue(preview["kpis"]["independent_hold_zero_build"])
            self.assertFalse(campaign.exists())
            out = portfolio.execute(initial, campaign, pins, 2, runner=OfflineRound)
            self.assertEqual(out["status"], "budget_exhausted")
            self.assertEqual(out["additional_rounds_concluded"], 2)
            self.assertEqual(len(OfflineRound.created), 2)
            with self.assertRaisesRegex(ValueError, "frozen"):
                portfolio.execute(
                    initial, campaign, pins, 2, planner_research=True, inspect=True
                )
            with portfolio.locked(campaign / "round-1" / "runner.lock", True):
                snapshot = portfolio.execute(initial, campaign, pins, 2, inspect=True)
                self.assertEqual(snapshot["status"], "round_in_progress")
            for r in OfflineRound.created:
                self.assertEqual(r.config["lead"], "ubuntu")
                self.assertTrue(r.config["private_research_v2"])
                packet = r.closed_routes["ubuntu"].packets[0]["payload"]
                self.assertEqual(packet["goal"], config["goal"])
                self.assertEqual(
                    packet["previous_outcomes"]["outcomes_still_unobserved"],
                    ["accepted_private_package"],
                )
            self.assertEqual(
                out, portfolio.execute(initial, campaign, pins, 2, runner=OfflineRound)
            )
            self.assertEqual(len(OfflineRound.created), 2)
            with self.assertRaises(ValueError):
                portfolio.execute(initial, campaign, pins, 1, runner=OfflineRound)
            store(
                campaign / "round-1" / "portfolio-input.json", {"prior_conclusions": []}
            )
            with self.assertRaisesRegex(ValueError, "checkpoint"):
                portfolio.execute(initial, campaign, pins, 2, inspect=True)

    def test_private_package_audit_rechecks_approved_bytes_and_real_browser_receipt(
        self,
    ):
        from pathlib import Path
        import sys
        import tempfile
        from private_html_smoke import CHROME
        from private_mission import Run
        from test_private_mission_repair import RepairGateway

        if not Path(CHROME).is_file():
            self.skipTest("requires the local browser")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            cfg = {
                "slots": 10,
                "nodes": {"mac": {}, "ubuntu": {}},
                "browser_python": sys.executable,
            }
            run = Run(state, cfg)
            run.routes = run.closed_routes = {
                n: RepairGateway(n, reject_first=True) for n in cfg["nodes"]
            }
            got = run.project("counter", {"owner": "mac", "objective": "Test counter"})
            import private_mission_observation as observation
            config = {**cfg, "mission": "counter", "nodes": {key: route.config for key, route in run.routes.items()}}
            with run.kernel.store.transaction(write=False) as db:
                report = observation.inspect(state, db, config, {}, False)
                self.assertEqual(set(report["execution_ids"]["development_starts"]),
                                 {got["build_attempt"], got["prior_development"]["build_attempt"]})
                self.assertEqual(report["projects"][0]["development_starts"], 2)
            with run.kernel.store.transaction(write=False) as db:
                self.assertTrue(portfolio.bundle_check(state, db, "counter", got))
                self.assertFalse(portfolio.bundle_check(state, db, "counter", got, require_peer=True))
            # A later finding leaves the historical vote intact but changes the effective release state.
            with run.kernel.store.transaction() as db:
                digest = got["candidate"]["sha256"]
                db.execute("INSERT INTO release_qa_failures VALUES(?,?,?,?,?)",
                           (digest, "1" * 64, "{}", b"{}", b"{}"))
                self.assertFalse(portfolio.bundle_check(state, db, "counter", got))
                report = observation.inspect(state, db, config, {}, False)
                revised = next(item for item in report["projects"][0]["builds"] if item["attempt"] == got["build_attempt"])
                self.assertEqual(revised["release_review"]["verdict"], "PASS")
                self.assertEqual(revised["current_release_state"], "invalidated_by_qa")
                db.execute("DELETE FROM release_qa_failures WHERE candidate=?", (digest,))
                Path(got["candidate"]["path"]).write_bytes(b"altered")
                with self.assertRaisesRegex(ValueError, "package bytes"):
                    portfolio.bundle_check(state, db, "counter", got)
