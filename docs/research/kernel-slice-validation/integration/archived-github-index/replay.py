"""Compare the archived Window A lead view with a new offline numbered read."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import native_mission_worker as worker
from collab_runtime.store import digest as json_digest
from private_evidence_handoff import _read_view
from private_investigation_history import record_key
from private_mission_transport import submission_receipt_digest
from private_parent_sources import index_record_links, source_view
from test_native_worker_search_view import source_response

if not __debug__:
    raise RuntimeError("replay requires assertion checks enabled")

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "archive",
    type=Path,
    help="directory containing Window A's native-index and scorecard files",
)
parser.add_argument(
    "historical_state",
    type=Path,
    help="directory containing the historical private-run folders",
)
args = parser.parse_args()
windows = Path(__file__).resolve().parents[2] / "fresh-source-windows"
protocol = json.loads((windows / "protocol.json").read_bytes())
coverage_file = json.loads(
    (windows / "field-evidence" / "source-coverage.json").read_bytes()
)
assert (
    worker.digest((windows / "protocol.json").read_bytes())
    == coverage_file["protocol_sha256"]
)
coverage = coverage_file["windows"]["A"]
pins = json.loads((windows / "membership.json").read_bytes())["windows"]["A"][
    "members_sha256"
]
index = next(w["index"] for w in protocol["windows"] if w["id"] == "A")
(index_pin,) = {r["index_sha256"] for r in coverage["index_projections"]}
raw = (args.archive / f"native-index-{index_pin}.json").read_bytes()
assert worker.digest(raw) == index_pin
items = json.loads(raw)["items"]
assert [worker.digest(record_key(i["html_url"]).encode()) for i in items] == pins
mid = json.loads((args.archive / "scorecard.json").read_bytes())["mission"]
history = args.historical_state / mid
round_pins = {
    r["round_mission"]: r["verified_round_sha256"]
    for r in coverage["index_projections"]
}
legacy = set()
legacy_digests = set()
checked_rounds = set()
for result_path in sorted(history.rglob("group-round-result.json")):
    result = json.loads(result_path.read_bytes())
    assert json_digest(result) == round_pins[result["mission"]]
    observations = result["planning_observations"]
    receipt_path = (
        result_path.parent
        / "receipts"
        / (json_digest(observations["plan_attempt"]) + ".json")
    )
    receipt = json.loads(receipt_path.read_bytes())
    assert submission_receipt_digest(receipt) == observations["receipt_sha256"]
    (cap,) = [c for c in receipt["captures"] if c.get("sha256") == index_pin]
    (prior,) = [c for c in observations["captures"] if c.get("sha256") == index_pin]
    assert cap["requested_url"] == cap["url"] == index and cap["bytes"] == len(raw)
    assert cap["presentation"] == "github_search_index"
    assert source_view(cap, raw) == (prior["excerpt"], prior["excerpt_truncated"])
    assert _read_view(raw, cap)[1] == prior["excerpt"]
    checked_rounds.add(result["mission"])
    legacy.add(prior["excerpt"])
    legacy_digests.add(receipt["source_sha256"])
(original_text,) = legacy
(worker_source,) = legacy_digests
assert checked_rounds == round_pins.keys()
old = json.loads(original_text)
limits = worker.RoundLimits({"max_reads": 2}, False, numbered_indexes=[index])
snapshot = {"captures": []}
response = '{"action":"read_index","ids":[1]}'
urls = limits.classify(response, 0, snapshot["captures"])
with TemporaryDirectory() as temp:
    folder = Path(temp)
    (folder / "captures").mkdir()
    with source_response(raw) as conn:
        (page,) = worker.capture_sources(
            urls, "read_index", folder, snapshot, limits=limits
        )
    assert conn.request.call_count == 1
    parsed = urlsplit(index)
    assert conn.request.call_args.args == ("GET", parsed.path + "?" + parsed.query)
    (cap,) = snapshot["captures"]
    assert cap["sha256"] == index_pin and Path(cap["path"]).read_bytes() == raw
text = page["text"]
assert source_view(cap, raw) == (text, True) and _read_view(raw, cap)[1] == text
new = json.loads(text)
rows = [dict(zip(new["columns"], row)) for row in new["rows"]]
assert [(r["id"], r["title"], r["api_url"], r["html_url"]) for r in rows] == [
    (i["id"], i["title"], i["url"], i["html_url"]) for i in items
]
assert {i[key] for i in items for key in ("url", "comments_url")} == set(
    index_record_links(cap, raw)
)
assert (
    old["rows_omitted"] == len(items) - len(old["rows"]) == 2
    and new["rows_omitted"] == 0
)
print(
    json.dumps(
        {
            "kind": "offline_replay_of_authenticated_window_a_capture",
            "protocol_sha256": coverage_file["protocol_sha256"],
            "raw_index_sha256": index_pin,
            "captured_bytes": len(raw),
            "captured_members_matching_precommit_in_order": len(pins),
            "legacy": {
                "presentation": "github_search_index",
                "worker_sha256": worker_source,
                "archived_rounds_reproduced_exactly": len(checked_rounds),
                "visible_members": len(old["rows"]),
                "rows_omitted": old["rows_omitted"],
                "excerpt_characters": len(original_text),
                "excerpt_sha256": worker.digest(original_text.encode()),
            },
            "candidate": {
                "presentation": cap["presentation"],
                "worker_sha256": worker.digest(worker.SCRIPT.read_bytes()),
                "visible_members": len(rows),
                "rows_omitted": new["rows_omitted"],
                "excerpt_characters": len(text),
                "excerpt_sha256": worker.digest(text.encode()),
                "identity_title_and_direct_urls_match_capture": True,
                "presentation_matches_handoff_and_citation": True,
                "record_link_authorization_matches_displayed_issue_and_comments_urls": True,
                "http_fixture_gets": conn.request.call_count,
                "request_url_matches_frozen_index": True,
            },
            "external_calls": 0,
        },
        indent=2,
    )
)
