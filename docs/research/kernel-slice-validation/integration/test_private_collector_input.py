from hashlib import sha256
import json
from pathlib import Path

import pytest

from private_fixed_sample import coverage
from private_mission import Run
from private_sample_collect import FORMAT
from test_private_fixed_sample import fixture
from test_private_mission_lineage import ParentGateway


def snapshot(folder, *, incomplete=False):
    folder.mkdir()
    (folder / "captures").mkdir()
    channels, reads = fixture()
    if incomplete:
        reads.pop()
    result = coverage(channels, reads)
    captures = []
    for read in reads:
        raw = json.dumps(read["document"]).encode()
        pin = sha256(raw).hexdigest()
        entry = {k: read[k] for k in ("node", "original_plan", "url", "requested_url")}
        entry.update(bytes=len(raw), sha256=pin, artifact="captures/" + pin, status=200, truncated=False,
                     mime="application/json", provenance="native_archive" if read["original_plan"] else "deterministic_get")
        (folder / entry["artifact"]).write_bytes(raw)
        captures.append(entry)
    index = folder / "snapshot.json"
    index.write_text(json.dumps(dict(format=FORMAT, origin_mission="previous", records=result["records"],
                                     index_members=result["index_members"], native_claim_admitted=False,
                                     source_material_complete=result["claim_admitted"], captures=captures)))
    return dict(index_path=str(index), index_sha256=sha256(index.read_bytes()).hexdigest())


def simulate(state, pointer):
    state.mkdir()
    cfg = dict(nodes={"mac": {}, "ubuntu": {}}, mission="fresh-offline", goal="Investigate",
               planner_research=True, public_sample_snapshot=pointer, slots=6, lead="ubuntu",
               summarize_planning_reads=True)
    run = Run(state, cfg)
    assignments = [{"owner": "mac", "objective": "Check first"}]
    parent = ParentGateway("ubuntu", assignments)
    peer = ParentGateway("mac", assignments)
    run.routes = run.closed_routes = {"mac": peer, "ubuntu": parent}
    observed = run.run()
    return parent.packets[0]["payload"], peer.packets[0]["payload"], observed


def test_every_completed_member_and_answer_page_reaches_both_agents_separately_from_native_reads(tmp_path):
    pointer = snapshot(tmp_path / "evidence")
    plan, peer, observed = simulate(tmp_path / "db", pointer)
    evidence = plan["collector_snapshot"]
    assert evidence["input_kind"] == "collector_snapshot" and evidence["index_sha256"] == pointer["index_sha256"]
    assert evidence["source_material_complete"] and not evidence["native_claim_admitted"]
    reads = observed["planning_reads"]
    assert reads["requests"] == 0 and reads["supplied_collector"] == {
        "index_sha256": pointer["index_sha256"], "sample_size": 2,
        "bodies_supplied": 2, "complete_answer_lists_supplied": 2,
        "distinct_answers_supplied": 4, "source_documents": 7,
    }
    assert peer["parent_source_evidence"]["collector_snapshot"] == evidence
    assert peer["parent_source_evidence"]["captures"] == [] and observed["projects"][0]["development_starts"] == 0
    assert [r["question_id"] for r in evidence["records"]] == [47, 92]
    questions = [i for s in evidence["sources"] for i in s.get("items", []) if "body" in i and "answer_id" not in i]
    answers = [i for s in evidence["sources"] for i in s.get("items", []) if "answer_id" in i]
    assert [q["body"] for q in questions] == ["Question 47.", "Question 92."]
    assert [a["answer_id"] for a in answers] == [100, 101, 102, 103]
    assert {s["provenance"] for s in evidence["sources"]} == {"deterministic_get", "native_archive"}
    assert str(tmp_path) not in json.dumps(evidence)


def test_missing_member_and_tampered_capture_are_not_supplied_as_complete_material(tmp_path):
    from private_parent_sources import collector_snapshot
    pointer = snapshot(tmp_path / "evidence", incomplete=True)
    evidence = collector_snapshot(pointer)
    assert not evidence["source_material_complete"]
    assert [r["question_id"] for r in evidence["records"] if not r["answers_complete"]] == [92]
    assert "Question 92." not in json.dumps(evidence) and "Question 47." in json.dumps(evidence)
    index = Path(pointer["index_path"])
    cap = json.loads(index.read_bytes())["captures"][0]
    (index.parent / cap["artifact"]).write_bytes(b'{}')
    with pytest.raises(ValueError, match="checksum"):
        collector_snapshot(pointer)
    with pytest.raises(ValueError, match="digest"):
        collector_snapshot(dict(pointer, index_sha256="0" * 64))
