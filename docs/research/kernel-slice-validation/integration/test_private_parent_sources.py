import json
from hashlib import sha256

import pytest

from private_mission import PLANNING, Run
from test_private_mission_lineage import ParentGateway


class PlanningSource(ParentGateway):
    url = "https://api.github.com/repos/sample/records/issues/18/comments?per_page=10"
    link = "https://github.com/sample/records/issues/18#issuecomment-9"
    raw = json.dumps([{"user": {"login": "reporter"}, "html_url": link,
                       "body": "I transcribe each entry twice."}]).encode()

    def invoke(self, argv, **kwargs):
        result = super().invoke(argv, **kwargs)
        if "-c" in argv:
            return result
        receipt = json.loads(result)
        if json.loads(kwargs["input"])["payload"]["response_contract"] == PLANNING:
            receipt["captures"] = [
                {"url": self.url, "requested_url": self.url, "status": 200, "mime": "application/json",
                 "bytes": len(self.raw), "sha256": sha256(self.raw).hexdigest(), "truncated": False},
                {"requested_url": "https://example.org/denied", "status": 403},
            ]
        return json.dumps(receipt).encode()


def campaign(state, assignments=None):
    if assignments is None:
        assignments = [{"owner": "mac", "objective": "Check first"}]
    planner = PlanningSource("ubuntu", assignments)
    child = ParentGateway("mac", assignments)
    run = Run(state, dict(mission="root", goal="Trace the sources", lead="ubuntu", slots=5,
                          planner_research=True, parent_source_handoff=True, nodes={"mac": {}, "ubuntu": {}}))
    run.closed_routes = run.routes = {"ubuntu": planner, "mac": child}
    attempt, _, _ = run.turn("root", "plan", "ubuntu", {"goal": run.config["goal"], "response_contract": PLANNING})
    return run, planner, child, attempt


def test_summary_receives_actual_public_reads_when_lead_assigns_no_children(tmp_path):
    run, planner, _, original = campaign(tmp_path, [])
    run.config["summarize_planning_reads"] = True
    planner.capture = lambda *_: pytest.fail("the summary must not fetch source bytes again")
    observation = run.run()
    reads = observation["planning_reads"]
    assert reads["attempt"] == original.attempt_id
    assert reads["requests"] == 2 and reads["responses_2xx"] == 1
    assert [row["status"] for row in reads["captures"]] == [200, 403]
    assert planner.packets[-1]["payload"]["planning_reads"] == reads
    previous = len(planner.packets)
    assert run.run() == observation and len(planner.packets) == previous


def test_resumed_parent_delivers_actual_records_and_read_limits_in_child_packet(tmp_path):
    run, planner, child, plan = campaign(tmp_path)
    run.run()
    payload = child.packets[0]["payload"]
    assert payload["objective"] == "Check first"
    evidence = payload["parent_source_evidence"]
    assert (evidence["mission"], evidence["plan_attempt"]) == ("root", plan.attempt_id)
    source, denied = evidence["captures"]
    assert (source["url"], source["sha256"]) == (planner.url, sha256(planner.raw).hexdigest())
    assert all(value in source["excerpt"] for value in ("reporter", planner.link, "I transcribe each entry twice."))
    assert source["truncated"] is False and source["excerpt_truncated"] is True
    assert denied["status"] == 403 and "excerpt" not in denied


def test_changed_parent_capture_blocks_child_admission(tmp_path):
    run, planner, child, _ = campaign(tmp_path)
    planner.capture = lambda packet, cap: b"Different source bytes"
    with pytest.raises((RuntimeError, ValueError)):
        run.run()
    assert not child.packets


@pytest.mark.parametrize("collection,author_field,link_field", [
    ("items", "owner", "link"),
    ("hits", "author", "url"),
])
def test_public_api_index_preserves_concrete_records_after_long_metadata(collection, author_field, link_field):
    from private_parent_sources import source_view

    rows = [
        {"metadata": "x" * 5000, author_field: {"display_name": "first"} if collection == "items" else "first",
         link_field: "https://public.example/1", "body": "My first observation."},
        {author_field: {"display_name": "second"} if collection == "items" else "second",
         link_field: "https://public.example/2", "body": "My second observation."},
    ]
    shown, limited = source_view(
        {"url": "https://public.example/search", "mime": "application/json", "truncated": False},
        json.dumps({collection: rows}).encode(),
    )
    assert limited and all(value in shown for value in
                           ("first", "second", rows[0]["body"], rows[1]["body"], rows[1][link_field]))
