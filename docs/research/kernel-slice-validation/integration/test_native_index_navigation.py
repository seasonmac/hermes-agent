import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import native_mission_worker as worker
from private_challenger_handoff import scoped_captures
from private_evidence_handoff import _read_view
from private_parent_sources import index_record_links, source_view
from test_native_worker_search_view import capture, issue, source_response


SE = "https://api.stackexchange.com/2.3/search/advanced?site=softwarerecs&filter=withbody"
GH = "https://api.github.com/search/issues?q=is%3Aissue+offline+in%3Abody"
GH_WINDOW = GH + "&sort=created&order=desc&per_page=6"


def frozen_issues():
    return [dict(issue(i), id=2300 + i, body="The requester needs offline processing. " * 100,
                 title=f"Offline request {i} with a specific need: " + "long description " * 7 + str(i))
            for i in range(1, 7)]


@pytest.mark.parametrize(("action", "truncate_capture"), [("read_index", False), ("read_index", True), ("read_public", False)])
def test_frozen_issue_window_survives_numbered_read_and_verified_handoffs(tmp_path, action, truncate_capture):
    items = frozen_issues()
    if truncate_capture:
        items[-1]["body"] = "x" * worker.MAX_BYTES
    raw = json.dumps({"total_count": 900, "incomplete_results": False, "items": items}).encode()
    captured = raw[:worker.MAX_BYTES]
    complete = items[:-1] if truncate_capture else items
    (tmp_path / "captures").mkdir()
    limits = worker.RoundLimits({"max_reads": 2}, False, numbered_indexes=[GH_WINDOW])
    snapshot = {"captures": []}
    fields = {"ids": [1]} if action == "read_index" else {"urls": [GH_WINDOW]}
    urls = limits.classify(json.dumps({"action": action, **fields}), 0, snapshot["captures"])
    with source_response(raw) as connection:
        handed, = worker.capture_sources(urls, action, tmp_path, snapshot, limits=limits)
    connection.request.assert_called_once()
    endpoint = urlsplit(GH_WINDOW)
    assert connection.request.call_args.args == ("GET", endpoint.path + "?" + endpoint.query)
    receipt, = snapshot["captures"]
    assert Path(receipt["path"]).read_bytes() == captured
    assert limits.available_reads(1, snapshot["captures"]) == 1

    view = json.loads(handed["text"])
    rows = [dict(zip(view["columns"], row)) for row in view["rows"]]
    assert [row["api_url"] for row in rows] == [item["url"] for item in complete]
    assert [row["html_url"] for row in rows] == [item["html_url"] for item in complete]
    assert [row["title"] for row in rows] == [item["title"] for item in complete]
    assert [row["id"] for row in rows] == [item["id"] for item in complete]
    assert view["capture_truncated"] is truncate_capture
    assert view["complete_items_in_capture"] == len(complete)
    assert view["rows_omitted"] == 0
    assert view["total_matches"] == 900
    assert source_view(receipt, captured) == (handed["text"], True)

    last_issue = items[-1]["url"]
    last_comments = items[-1]["comments_url"]
    config = {"public_request_channels": [{"url": GH_WINDOW}]}
    followup = {"requested_url": last_issue, "url": last_issue}
    unlisted = {"requested_url": last_issue + "0", "url": last_issue + "0"}
    allowed = scoped_captures(config, {}, [receipt, followup, unlisted], lambda _: captured)
    links = index_record_links(receipt, captured)
    if truncate_capture:
        assert last_issue not in links
        assert allowed == [receipt]
    else:
        assert _read_view(raw, receipt) == (raw.decode(), handed["text"])
        assert {last_issue, last_comments} <= set(links)
        assert allowed == [receipt, followup]


def test_historical_issue_projection_still_replays_its_original_rows(tmp_path):
    items = frozen_issues()
    raw = json.dumps({"items": items, "total_count": 900, "incomplete_results": False}).encode()
    (tmp_path / "captures").mkdir()
    page = capture(GH_WINDOW, raw, tmp_path)
    assert page["presentation"] == "github_search_index"
    assert json.loads(page["text"])["rows_omitted"] > 0
    assert source_view(page, raw)[0] == _read_view(raw, page)[1] == page["text"]
    assert items[-1]["url"] not in index_record_links(page, raw)


@pytest.mark.parametrize("case", ["long_titles", "oversized_title", "unlinked_issue", "excess_members"])
def test_frozen_issue_window_keeps_complete_capture_facts_when_projection_is_bounded(tmp_path, case):
    items = frozen_issues()
    if case == "long_titles":
        repo = "o" * 39 + "/" + "r" * 100
        for number, item in enumerate(items, 100000):
            api = f"https://api.github.com/repos/{repo}/issues/{number}"
            item.update(title='\\"' * 128, url=api, comments_url=api + "/comments",
                        html_url=f"https://github.com/{repo}/issues/{number}")
    elif case == "oversized_title":
        items[-1]["title"] = "x" * 12000
    elif case == "unlinked_issue":
        items[-1]["url"] = "https://api.github.com/repos/demo/project/issues?per_page=100"
    else:
        items.append(dict(issue(7), id=2307))
    raw = json.dumps({"total_count": 900, "incomplete_results": False, "items": items}).encode()
    (tmp_path / "captures").mkdir()
    limits = worker.RoundLimits({"discovery_first": True}, False, numbered_indexes=[GH_WINDOW])
    snapshot = {"captures": []}
    urls = limits.classify('{"action":"read_index","ids":[1]}', 0, snapshot["captures"])
    with source_response(raw):
        page, = worker.capture_sources(urls, "read_index", tmp_path, snapshot, limits=limits)
    receipt, = snapshot["captures"]

    assert Path(receipt["path"]).read_bytes() == raw
    assert receipt["truncated"] is False
    assert len(page["text"]) <= worker.INDEX_VIEW_CHARS
    view = json.loads(page["text"])
    assert view["complete_items_in_capture"] == len(items)
    assert source_view(receipt, raw) == (page["text"], True)
    assert _read_view(raw, receipt)[1] == page["text"]
    if case == "long_titles":
        rows = [dict(zip(view["columns"], row)) for row in view["rows"]]
        assert [row["title"] for row in rows] == [item["title"] for item in items]
        assert [row["api_url"] for row in rows] == [item["url"] for item in items]
        assert receipt["discovery_index_returned"] is True
    else:
        assert view["projection_error"] and view["rows_omitted"] == len(items)
        assert view["rows"] == [] and index_record_links(receipt, raw) == []
        assert receipt["discovery_index_returned"] is False


def test_six_question_rows_reach_next_native_turn_and_peer_with_intact_links(tmp_path, monkeypatch):
    items = [dict(question_id=i, title=f"Title &amp; {i}", owner={"display_name":f"Author {i}"},
                  body=f"<p>Evidence {i}.</p><p>"+("Long material "*350)+"</p>") for i in range(100,106)]
    raw = json.dumps({"items":items, "has_more":True}).encode()
    (tmp_path/"captures").mkdir()
    page = capture(SE, raw, tmp_path)
    assert page["presentation"] == "stackexchange_question_index"
    monkeypatch.setattr(worker, "public_page", lambda *a, **k:page)
    handed, = worker.capture_sources([SE], "read_index", tmp_path, {"captures":[]})
    view = json.loads(handed["text"])
    assert view["capture_truncated"] is False and view["rows_omitted"] == 0 and view["has_more"]
    assert len(view["rows"]) == 6 and Path(page["path"]).read_bytes() == raw
    assert source_view(page, raw) == (handed["text"], True)
    for item,row in zip(items,view["rows"]):
        member = dict(zip(view["columns"],row))
        qid = item["question_id"]
        assert member["question_id"] == qid and member["title"] == f"Title & {qid}"
        assert member["author"] == f"Author {qid}" and member["body_excerpt"].startswith(f"Evidence {qid}.")
        assert member["body_clipped"] is True
        assert member["question_url"] == f"https://api.stackexchange.com/2.3/questions/{qid}?site=softwarerecs&filter=withbody"
        assert member["answers_url"] == f"https://api.stackexchange.com/2.3/questions/{qid}/answers?site=softwarerecs&filter=withbody&pagesize=3"
    truncated = json.loads(worker.stack_question_view(SE,raw.decode()[:-700],None,True))
    assert truncated["capture_truncated"] and len(truncated["rows"]) == 5 and truncated["has_more"] is None


def test_index_ids_resolve_only_to_frozen_exact_channels_and_share_read_budget(tmp_path, monkeypatch):
    limits = worker.RoundLimits({"max_reads":2}, False, numbered_indexes=[GH,SE])
    assert limits.state(0,[])["read_index"]["entries"][0] == {"id":1,"url":GH}
    def decide(value, previous=()):
        return limits.classify(json.dumps(value),0,previous)
    assert decide({"action":"read_index","ids":[2,1]}) == [SE,GH]
    for obj in ({"action":"read_index","ids":[0]}, {"action":"read_index","ids":[True]},
                {"action":"read_index","ids":[1,1]}, {"action":"read_index","ids":[1],"url":SE},
                {"action":"read_public","urls":[GH.replace("in%3Abody","in%3AAbbody")]}):
        with pytest.raises(ValueError):
            decide(obj)
    with pytest.raises(ValueError):
        decide({"action":"read_index","ids":[1]},[{"requested_url":GH}])
    with pytest.raises(ValueError):
        worker.RoundLimits({}, True, numbered_indexes=[GH])
    with pytest.raises(ValueError):
        worker.RoundLimits({}, False).classify('{"action":"read_index","ids":[1]}',0,[])
    reads = []
    def fake_get(url, folder, **kw):
        reads.append((url,kw["follow_redirects"]))
        return dict(url=url,requested_url=url,status=200,sha256="hash",bytes=1,text="evidence")
    monkeypatch.setattr(worker,"public_page",fake_get)
    worker.capture_sources([SE,GH],"read_index",tmp_path,{"captures":[]},limits=limits)
    assert reads == [(SE,False),(GH,False)]
