import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

import private_mission as mission
from collab_runtime.store import digest
from private_html_smoke import CHROME
from private_mission_transport import identity
from test_private_peer_browser import PeerRoute


class CappedAuthor(PeerRoute):
    def __init__(self, name, mode):
        super().__init__(name)
        self.mode = mode
        self.submits = []

    def invoke(self, argv, **kwargs):
        if "-c" in argv:
            return super().invoke(argv, **kwargs)
        packet = json.loads(kwargs["input"])
        payload = packet["payload"]
        if "--query-only" not in argv:
            self.submits.append(packet["attempt"])
        turn = "native-" + packet["attempt"]
        receipt = dict(
            identity(packet),
            hostname=self.config["hostname"],
            source_sha256="fixed-worker",
            native_id=turn,
            captures=[],
            usage={},
        )
        if "children" in payload:
            reply = {"summary": "Returned child"}
        elif "goal" in payload:
            reply = {
                "rationale": "Explore",
                "assignments": [{"owner": "ubuntu", "objective": "read"}],
            }
        elif "approved_input" in payload:
            if "resubmission" in payload["approved_input"] and self.mode != "again":
                if self.mode == "stop":
                    reply = {
                        "stop_reason": "Unable to meet the original scope in one reply"
                    }
                else:
                    shadow = {
                        **packet,
                        "payload": {**payload, "response_contract": mission.DEVELOP},
                    }
                    out = json.loads(
                        super().invoke(
                            argv, **{**kwargs, "input": json.dumps(shadow).encode()}
                        )
                    )
                    reply = json.loads(out["final_response"])
            else:
                reason = "length" if self.mode != "invalid" else "stop"
                receipt.update(
                    status="failed",
                    native_completed=False,
                    native_exit_reason="provider_output_limit",
                    turns=[
                        dict(
                            turn_id=turn,
                            native_completed=False,
                            native_exit_reason="provider_output_limit",
                        )
                    ],
                    provider_requests=[
                        dict(
                            round=1,
                            http_status=200,
                            finish_reason=reason,
                            provider_response_id="test-provider-id",
                            visible_sha256="a" * 64,
                        )
                    ],
                )
                if self.mode == "invalid":
                    receipt["turns"][0]["response"] = receipt["final_response"] = (
                        "ordinary failure"
                    )
                return json.dumps(receipt).encode()
        else:
            return super().invoke(argv, **kwargs)
        text = json.dumps(reply)
        return json.dumps(
            dict(
                receipt,
                status="completed",
                final_response=text,
                turns=[dict(turn_id=turn, response=text)],
            )
        ).encode()


@pytest.mark.parametrize(
    "mode,slots,enabled,count",
    [
        ("pass", 8, True, 2),
        ("stop", 8, True, 2),
        ("again", 8, True, 2),
        ("invalid", 8, True, 1),
        ("disabled", 8, False, 1),
        ("budget", 3, True, 1),
    ],
)
def test_frozen_contract_resubmits_only_verified_length_once_and_cold_replays(
    tmp_path, mode, slots, enabled, count
):
    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    routes = {n: CappedAuthor(n, mode) for n in ("mac", "ubuntu")}
    cfg = dict(
        nodes={n: r.config for n, r in routes.items()},
        slots=slots,
        mission="root",
        goal="investigate",
        lead="mac",
        independent_browser_qa=True,
        browser_python=sys.executable,
    )
    if enabled:
        cfg["private_development_resubmit_v1"] = True
    with patch.object(
        mission, "Route", side_effect=lambda cfg: routes[cfg["hostname"]]
    ):
        if mode == "pass":
            from private_development_resubmit import run_admitted_development

            def disconnect(kernel, attempt, adapter):
                result = run_admitted_development(kernel, attempt, adapter)
                if attempt.attempt_id.startswith("resubmit:"):
                    raise SystemExit(
                        "controller stopped after the resubmitted build finished"
                    )
                return result

            with patch(
                "private_development_resubmit.run_admitted_development",
                side_effect=disconnect,
            ):
                with pytest.raises(SystemExit, match="controller stopped"):
                    mission.run_contract(tmp_path, cfg)
            builds_before = [
                a
                for a in routes["ubuntu"].submits
                if a.startswith(("development:", "resubmit:"))
            ]
        obs = mission.run_contract(tmp_path, cfg)
        (child,) = obs["projects"]
        assert child["development_starts"] == count
        if mode == "pass":
            assert child["release_acceptance"]["verdict"] == "PASS"
            assert child["independent_browser"]["reviewer"] == "mac"
            assert len(builds_before) == len(set(builds_before)) == 2
            assert builds_before == [
                a
                for a in routes["ubuntu"].submits
                if a.startswith(("development:", "resubmit:"))
            ]
        elif mode == "stop":
            assert child["release_blocked"] == "development_resubmission_declined"
        elif mode == "budget":
            assert child["resubmission_blocked"] == "budget_exceeded"
        else:
            assert child["release_blocked"] == "development_failed"
        if count == 2:
            prior = child["prior_development"]
            receipt = tmp_path / "receipts" / (digest(prior["build_attempt"]) + ".json")
            assert (
                json.loads(receipt.read_bytes())["provider_requests"][-1][
                    "finish_reason"
                ]
                == "length"
            )
            assert prior["release_blocked"] == "development_failed"
        before = {k: list(r.submits) for k, r in routes.items()}
        assert mission.run_contract(tmp_path, cfg) == obs
        assert before == {k: r.submits for k, r in routes.items()}
        if mode == "pass":
            from private_mission_portfolio import audit

            assert audit(tmp_path)["children"][0]["release_pass"]
            original = json.loads(receipt.read_bytes())
            original["provider_requests"][0]["finish_reason"] = "stop"
            receipt.write_text(json.dumps(original))
            with pytest.raises(ValueError, match="sealed original failure"):
                mission.run_contract(tmp_path, cfg)
            with pytest.raises(ValueError, match="sealed original failure"):
                audit(tmp_path)
