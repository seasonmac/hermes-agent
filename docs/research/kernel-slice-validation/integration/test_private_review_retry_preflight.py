"""An admitted replacement opinion can drive one independent private browser preflight."""
import json
from pathlib import Path
import sys

import pytest

from private_feishu_service import run_private
from private_html_smoke import CHROME
from private_ledger_summary import ledger_facts
from private_mission_portfolio import audit
from test_private_empty_review_retry import stations


@pytest.mark.skipif(not Path(CHROME).is_file(), reason="private browser QA uses local Chrome")
def test_replacement_pass_drives_one_build_and_one_independent_preflight(tmp_path, monkeypatch):
    routes, controller = stations(monkeypatch, tmp_path, "coverage")
    # This fixture's frozen work is deliberately a single task without the optional literal-coverage gate.
    cfg = dict(controller.config, browser_python=sys.executable)
    del cfg["private_acceptance_coverage_v1"]
    (tmp_path / "contract.json").write_text(json.dumps(cfg))
    result = run_private(tmp_path, cfg)

    original, successor = [packet for packet, queried in routes["mac"].requests if not queried]
    assert successor["payload"] == original["payload"]
    assert successor["attempt"] != original["attempt"]
    child, = audit(tmp_path)["children"]
    project, = ledger_facts(tmp_path)["projects"]
    assert (child["owner"], child["reviewer"], child["verdict"], child["starts"]) == ("ubuntu", "mac", "PASS", 1)
    assert project["admission_attempt"] == project["independent_opinion"]["attempt"] == successor["attempt"]
    assert project["private_preflight"] == "passed" and child["release_pass"]
    build, = [p for p in routes["ubuntu"].submitted if "approved_input" in p]
    preflight, = [p for p in routes["mac"].submitted if "qa_candidate" in p]
    assert build["approved_input"]["revision"] == successor["payload"]["review_packet"]["revision"]
    assert "私有发布前验收通过" in result["body"] and preflight["qa_candidate"]
    for route in routes.values():
        monkeypatch.setattr(route, "invoke", lambda *a, **k: pytest.fail("cold replay submitted more work"))
    assert run_private(tmp_path, cfg) == result
