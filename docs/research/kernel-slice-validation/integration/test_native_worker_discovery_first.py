"""The optional discovery observation gates reads on actual index evidence."""
import json
from unittest.mock import patch
import pytest
import native_mission_worker as worker
from test_native_worker_search_view import capture, issue

def decide(limits, obj, captures=()):
    return limits.classify(json.dumps(obj),0,captures)

def test_initial_read_accepts_generic_search_or_stop_rejects_topic_and_repo():
    limits=worker.RoundLimits({"discovery_first":True},False)
    assert decide(limits,{"action":"search_issues","open":True,"min_comments":3,"label":"enhancement"})
    assert decide(limits,{"stop_reason":"I choose to stop"}) is None
    for obj in ({"proposal":"unobserved"},{"stop_reason":"  "},{"stop_reason":"stop","proposal":"unobserved"},{"action":"search_issues","keywords":"named product"},{"action":"search_issues","repo":"example/demo"},
                {"action":"search_issues","label":"arbitrary product name"},
                {"action":"read_issue","owner":"example","repo":"demo","number":5},
                {"action":"read_public","urls":["https://github.com/search?q=product"]}):
        with pytest.raises(ValueError):
            decide(limits,obj)
    normal=worker.RoundLimits({},False)
    assert decide(normal,{"action":"search_issues","keywords":"named product"})

def test_only_returned_candidate_rows_unlock_followup(tmp_path):
    (tmp_path/"captures").mkdir()
    limits=worker.RoundLimits({"discovery_first":True},False)
    urls=decide(limits,{"action":"search_issues","min_comments":1})
    follow={"action":"read_issue","owner":"example","repo":"demo","number":5}
    for items in ([],[issue(5)]):
        raw=json.dumps({"items":items,"total_count":len(items)}).encode()
        page=capture(urls[0],raw,tmp_path)
        snapshot={"captures":[]}
        with patch.object(worker,"public_page",return_value=page):
            worker.capture_sources(urls,"search_issues",tmp_path,snapshot,limits=limits)
        if items:
            assert decide(limits,follow,snapshot["captures"])
        else:
            with pytest.raises(ValueError):
                decide(limits,follow,snapshot["captures"])
    for invalid in ({"status":403,"bytes":123},{"presentation":"github_search_index","status":200,"bytes":100}):
        with pytest.raises(ValueError):
            decide(limits,follow,[invalid])

def test_other_sponsor_frozen_index_only_no_redirect_or_companion_request(tmp_path):
    index="https://requests.example.org/browse"
    limits=worker.RoundLimits({"discovery_first":True,"discovery_indexes":[index]},False)
    assert decide(limits,{"action":"read_public","urls":[index]}) == [index]
    for urls in ([index+"?q=topic"],[index,"https://other.example/"],["https://api.github.com/search/issues?q=word"]):
        with pytest.raises(ValueError):
            decide(limits,{"action":"read_public","urls":urls})
    for indexes in (["https://github.com/search?q=word"],["http://requests.example.org"],["https://api.github.com/search/issues?q=topic"]):
        with pytest.raises(ValueError):
            worker.RoundLimits({"discovery_first":True,"discovery_indexes":indexes},False)
    with pytest.raises(ValueError):
        worker.RoundLimits({"discovery_first":"true"},False)
    closed=worker.RoundLimits({"discovery_first":True},True)
    with pytest.raises(ValueError):
        decide(closed,{"action":"search_issues"})


def test_frozen_external_index_requires_direct_success_and_nonempty_content(tmp_path):
    index = "https://requests.example.org/browse"
    limits = worker.RoundLimits({"discovery_first":True, "discovery_indexes":[index],
                                "final_shapes":[["stop_reason"],["proposal"]]},False)
    base = {"status":200, "bytes":8, "sha256":worker.digest(b"requests"), "text":"requests",
            "url":index, "requested_url":index}
    for overrides, expected in (({},True), ({"text":" "},False), ({"status":403},False),
                                ({"url":"https://other.example/"},False)):
        snapshot={"captures":[]}
        with patch.object(worker,"public_page",return_value={**base, **overrides}) as fetch:
            worker.capture_sources([index],"read_public",tmp_path,snapshot,limits=limits)
            fetch.assert_called_once_with(index,tmp_path,exact_api=False,follow_redirects=False)
        receipts=snapshot["captures"]
        assert receipts[0]["discovery_index_returned"] is expected
        if expected:
            assert decide(limits,{"proposal":"from observed index"},receipts) is None
        else:
            with pytest.raises(ValueError):
                decide(limits,{"proposal":"unobserved"},receipts)
            assert decide(limits,{"stop_reason":"No usable index"},receipts) is None
