import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

import private_mission as mission
from private_html_smoke import CHROME
from private_mission_transport import identity
from test_private_development_resubmit import CappedAuthor


class SelectorRoute(CappedAuthor):
    replacement = "button"
    change_value = False
    paired = False

    def invoke(self, argv, **kw):
        if "-c" in argv:
            return super().invoke(argv, **kw)
        p = json.loads(kw["input"])
        v = p["payload"]
        if "frozen_steps" in v:
            fix = {"step": 1, "selector": self.replacement}
            if self.change_value:
                fix["value"] = "changed"
            ans = {
                "reason": "Check the displayed label after clicking the actual control",
                "replacements": [fix],
                "cases": [
                    {
                        "steps": [
                            {"op": "click", "selector": "button"},
                            {
                                "op": "assert_text",
                                "selector": "button",
                                "contains": "Read",
                            },
                        ]
                    }
                ],
            }
            if self.paired:
                fix["new_selector"] = fix.pop("selector")
                action, assertion = ans["cases"][0]["steps"]
                ans["cases"] = [
                    {
                        "steps": [
                            {
                                "action": action,
                                "assertion": {**assertion, "contains": "Unobserved"},
                            }
                        ]
                    }
                    for _ in range(5)
                ]
        elif "observed_peer_assertions" in v:
            ans = {
                "verdict": "PASS",
                "reason": "Observed the current label",
                "coverage": [
                    {
                        "condition": 1,
                        "assertion": "1.2",
                        "reason": "The clicked label reads Read",
                    }
                ],
            }
        elif "approved_input" in v or v["response_contract"] == mission.PROPOSAL:
            shadow = {
                **p,
                "payload": {
                    **v,
                    "response_contract": mission.DEVELOP
                    if "approved_input" in v
                    else mission.PROPOSAL,
                },
            }
            from test_private_mission import RecordedGateway

            receipt = json.loads(
                RecordedGateway.invoke(
                    self, argv, **{**kw, "input": json.dumps(shadow).encode()}
                )
            )
            ans = json.loads(receipt["final_response"])
            if "sources" in ans:
                ans["work_item"]["acceptance_conditions"] = [
                    {
                        "condition": "Click and read the control",
                        "input": "click",
                        "expected": "Read",
                    }
                ]
            else:
                ans["steps"] = [
                    {"op": "click", "selector": "#missing"},
                    {"op": "assert_text", "selector": "button", "contains": "Read"},
                ]
            text = json.dumps(ans)
            receipt.update(identity(p), final_response=text)
            receipt["turns"][-1]["response"] = text
            return json.dumps(receipt).encode()
        else:
            return super().invoke(argv, **kw)
        if "--query-only" not in argv:
            self.submits.append(p["attempt"])
        text = json.dumps(ans)
        native = "native-" + p["attempt"]
        return json.dumps(
            dict(
                identity(p),
                hostname=self.config["hostname"],
                source_sha256="fixed-worker",
                status="completed",
                native_id=native,
                final_response=text,
                turns=[dict(turn_id=native, response=text)],
                captures=[],
                usage={},
            )
        ).encode()


def test_selector_review_reads_both_failed_receipts_freezes_operands_and_uses_real_browser(
    tmp_path,
):
    from private_selector_preflight import run_stage

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    source = tmp_path / "original"
    routes = {k: SelectorRoute(k, "pass") for k in ("mac", "ubuntu")}
    cfg = dict(
        nodes={n: r.config for n, r in routes.items()},
        slots=8,
        mission="root",
        lead="mac",
        goal="explore",
        independent_browser_qa=True,
        browser_python=sys.executable,
    )
    with patch.object(
        mission, "Route", side_effect=lambda cfg: routes[cfg["hostname"]]
    ):
        (child,) = mission.run_contract(source, cfg)["projects"]
        assert (
            child["development_starts"] == 2
            and child["release_blocked"] == "browser_smoke_failed"
        )
        original = (source / "observation.json").read_bytes()
        args = (child["mission"], child["candidate"]["sha256"])
        target = tmp_path / "pass"
        passed = run_stage(source, target, *args)
        assert (
            passed["verdict"] == "PASS"
            and passed["reviewer"] == "mac"
            and not passed["coverage"]["missing"]
        )
        with (
            patch.object(
                SelectorRoute, "invoke", side_effect=AssertionError("network on replay")
            ),
            patch.object(
                mission.subprocess,
                "run",
                side_effect=AssertionError("browser on replay"),
            ),
        ):
            assert run_stage(source, target, *args) == passed
        routes["mac"].replacement = "#still-missing"
        failed = run_stage(source, tmp_path / "missing", *args)
        assert failed["verdict"] == "HOLD"
        routes["mac"].change_value = True
        invalid = run_stage(source, tmp_path / "invalid", *args)
        assert invalid["verdict"] == "HOLD"
        routes["mac"].change_value = False
        routes["mac"].replacement = "button"
        routes["mac"].paired = True
        v1 = tmp_path / "old-shape"
        first = run_stage(source, v1, *args)
        assert first["verdict"] == "HOLD" and "final_attempt" not in first
        submitted = len(routes["mac"].submits)
        v2 = tmp_path / "v2"
        upgraded = run_stage(source, v2, *args, protocol=2, reuse_plan=v1)
        assert len(routes["mac"].submits) == submitted + 1
        assert upgraded["replay_status"] == "passed" and upgraded["verdict"] == "HOLD"
        assert upgraded["plan_native_id"] == first["plan_native_id"]
        assert (
            upgraded["planned_case_steps"] == upgraded["observed_case_steps"] == [2] * 5
        )
        assert upgraded["coverage"]["missing"] == [1]
        from private_selector_preflight import audit_stage

        with (
            patch.object(
                SelectorRoute, "invoke", side_effect=AssertionError("model on replay")
            ),
            patch.object(
                mission.subprocess,
                "run",
                side_effect=AssertionError("browser on replay"),
            ),
        ):
            assert audit_stage(source, v2, *args) == upgraded
            assert audit_stage(source, v1, *args) == first
        assert (source / "observation.json").read_bytes() == original
