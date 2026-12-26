import json
from types import SimpleNamespace
import sys

import pytest
from collab_runtime.kernel import Kernel
from collab_runtime.store import digest


@pytest.mark.parametrize("protocol", [1, 2])
def test_parent_records_independent_selector_return_and_replays_with_no_work(
    tmp_path, monkeypatch, protocol
):
    import private_group_selector as selector

    state = tmp_path / "source"
    state.mkdir()
    kernel = Kernel(state / "mission.sqlite")
    kernel.bootstrap("mid", "pair", ["ubuntu", "mac"], 5)
    project = dict(
        mission="mid.1",
        candidate=dict(sha256="a" * 64),
        smoke={"status": "failed"},
        release_blocked="browser_smoke_failed",
        prior_development={"release_blocked": "browser_smoke_failed"},
    )
    (state / "observation.json").write_text(json.dumps(dict(projects=[project])))
    with kernel.store.transaction() as db:
        db.execute(
            "CREATE TABLE private_child_assignments(parent,ordinal,child,result,evidence)"
        )
        db.execute(
            "INSERT INTO private_child_assignments VALUES(?,?,?,?,?)",
            (
                "mid",
                1,
                "mid.1",
                json.dumps(project),
                json.dumps({"result_sha256": digest(project)}),
            ),
        )
    config = dict(
        mission="mid",
        private_acceptance_coverage_v1=True,
        independent_browser_qa=True,
    )

    config[f"group_selector_preflight_v{protocol}"] = True

    def run(source, archive, child, candidate, **kwargs):
        assert kwargs.get("protocol", 1) == protocol and "reuse_plan" not in kwargs
        archive.mkdir()
        (archive / "contract.json").write_text(
            json.dumps({"selector_protocol": protocol} if protocol == 2 else {})
        )
        r = dict(
            scope="private_selector_preflight",
            verdict="PASS",
            reviewer="mac",
            source=dict(child=child, candidate=candidate, author="ubuntu"),
        )
        (archive / "proof.json").write_text(json.dumps(r))
        return r

    def audit(source, archive, child, candidate):
        return json.loads((archive / "proof.json").read_bytes())

    backend = SimpleNamespace(
        inspect_source=lambda folder, child, candidate: dict(
            child=child, candidate=candidate, author="ubuntu"
        ),
        run_stage=run,
        audit_stage=audit,
        NotEligible=type("NotEligible", (ValueError,), {}),
    )
    monkeypatch.setitem(sys.modules, "private_selector_preflight", backend)
    base = dict(
        body="开发者浏览器检查未通过",
        evidence_sha256=digest("base"),
        native_session_id="s",
        native_turn_id="t",
    )
    assert selector.attach(state, {}, base) == base
    result = selector.attach(state, config, base)
    assert (
        "开发者浏览器检查未通过" in result["body"]
        and "独立定位复检 PASS" in result["body"]
    )
    backend.run_stage = lambda *a: pytest.fail("repeated private dispatch")
    assert selector.attach(state, config, base) == result
    assert selector.audit(state, config) == result["selector_preflight"]
    assert result["evidence_sha256"] == selector.evidence(
        base["evidence_sha256"], result["selector_preflight"]
    )
    with kernel.store.transaction(write=False) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM journal WHERE event='private_selector_preflight_returned' AND mission='mid'"
            ).fetchone()[0]
            == 1
        )
    backend.audit_stage = lambda *a: dict(
        scope="private_selector_preflight",
        verdict="HOLD",
        reviewer="mac",
        source=dict(child="mid.1", candidate="a" * 64),
    )
    with pytest.raises(ValueError):
        selector.audit(state, config)


@pytest.mark.parametrize("protocol", [1, 2])
def test_normal_group_runs_independent_browser_once_and_keeps_original_package_gate(
    tmp_path, monkeypatch, protocol
):
    from pathlib import Path
    import private_mission
    from private_html_smoke import CHROME
    from private_mission_transport import identity
    from private_feishu_service import PrivateBridge, run_private
    from private_group_selector import audit
    from test_private_feishu_service import setup, event, human_envelope
    from test_private_selector_preflight import SelectorRoute

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")

    class GroupRoute(SelectorRoute):
        def invoke(self, argv, **kwargs):
            if "-c" in argv:
                return super().invoke(argv, **kwargs)
            packet = json.loads(kwargs["input"])
            payload = packet["payload"]
            if "objective" in payload:
                shadow = dict(
                    packet,
                    payload=dict(payload, response_contract=private_mission.PROPOSAL),
                )
                r = json.loads(
                    super().invoke(
                        argv, **dict(kwargs, input=json.dumps(shadow).encode())
                    )
                )
                r.update(identity(packet))
            elif "review_packet" in payload:
                answer = dict(
                    revision=payload["review_packet"]["revision"],
                    verdict="PASS",
                    reason="Check the rendered button",
                    coverage=[
                        dict(
                            condition=1,
                            supported=True,
                            method="Click and read label",
                            action=dict(op="click"),
                            assertion=dict(op="assert_text", contains="Read"),
                        )
                    ],
                )
                t = "native-" + packet["attempt"]
                text = json.dumps(answer)
                r = dict(
                    identity(packet),
                    hostname=self.config["hostname"],
                    source_sha256=self.config["sha256"],
                    status="completed",
                    native_id=t,
                    final_response=text,
                    turns=[dict(turn_id=t, response=text)],
                    captures=[],
                )
            else:
                r = json.loads(super().invoke(argv, **kwargs))
            r.setdefault("provider_requests", [])
            r["usage"] = {"total_tokens": 0}
            return json.dumps(r).encode()

    routes = {k: GroupRoute(k, "pass") for k in ("mac", "ubuntu")}
    monkeypatch.setattr(private_mission, "Route", lambda c: routes[c["hostname"]])
    cfg, service = setup(tmp_path)
    template = dict(
        lead="mac",
        nodes={n: r.config for n, r in routes.items()},
        slots=8,
        private_acceptance_coverage_v1=True,
        independent_browser_qa=True,
        browser_python=sys.executable,
    )
    template[f"group_selector_preflight_v{protocol}"] = True
    Path(service["template"]).write_text(json.dumps(template))
    bridge = PrivateBridge(cfg, service)
    seed = event("[Mission private-selector] Test the private use case.")
    bridge.inbound("mac", seed)
    sends = []
    bridge.process(
        "private-selector", run_private, lambda msg: sends.append(msg) or "om_final"
    )
    state = Path(service["state_root"]) / "private-selector"
    observation = json.loads((state / "observation.json").read_bytes())
    assert observation["projects"][0]["release_blocked"] == "browser_smoke_failed"
    assert (
        "私有预检通过 0" in sends[0]["text"] and "独立定位复检 PASS" in sends[0]["text"]
    )
    assert len(audit(state, template | {"mission": "private-selector"})) == 1
    monkeypatch.setattr(
        GroupRoute, "invoke", lambda *args, **kw: pytest.fail("unexpected native rerun")
    )
    assert bridge.inbound("mac", seed) == {"action": "ignore"}
    bridge.process(
        "private-selector", run_private, lambda _: pytest.fail("duplicate reply")
    )
    assert len(sends) == 1
    import sqlite3
    from private_feishu_observation import export

    gateway = tmp_path / "gateway.sqlite"
    with sqlite3.connect(gateway) as db:
        db.execute("CREATE TABLE observed(trigger, packet, nonce, ready, envelope)")
        envelope = human_envelope(seed)
        db.execute(
            "INSERT INTO observed VALUES(?,?,?,?,?)",
            (
                seed["message_id"],
                json.dumps(seed),
                seed["delivery_nonce"],
                1,
                json.dumps(envelope),
            ),
        )
    report = export(cfg, service, gateway, "private-selector")
    assert report["independent_selector_preflights"][0]["verdict"] == "PASS"
    assert (
        report["independent_selector_preflights"][0].get("selector_protocol", 1)
        == protocol
    )
    assert any(
        r["ledger_role"] == "independent_selector_preflight" for r in report["ledgers"]
    )
    assert report["cold_replay"]["same_sql_dump"]
