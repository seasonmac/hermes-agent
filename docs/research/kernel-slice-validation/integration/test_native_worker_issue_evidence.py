"""Optional exact discussion reads share the original read budget and keep independent source evidence."""
import hashlib
import http.client
import io
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

import native_mission_worker as worker
from test_native_worker_search_view import capture

ISSUE = "https://api.github.com/repos/example/demo/issues/42"
COMMENTS = ISSUE + "/comments?per_page=10&page=1"


def decode(obj, *, reads=6, prior=(), closed=False):
    return worker.RoundLimits({"max_reads": reads}, closed).classify(json.dumps(obj), 0, prior)


def test_read_issue_requires_two_available_reads_and_fixed_resources():
    for selected in ({"url": ISSUE}, {"url":"https://github.com/example/demo/issues/42#issuecomment-20"},
                     {"owner":"example", "repo":"demo", "number":42}):
        obj = {"action":"read_issue", **selected}
        assert decode(obj) == [ISSUE, COMMENTS]
        for limits in ({"reads":1}, {"closed":True}, {"prior":[{"requested_url":ISSUE}]}):
            with pytest.raises(ValueError):
                decode(obj, **limits)
    for selected in ({"url":ISSUE+"?redirect=1"}, {"url":ISSUE.replace("api.github.com","other.example")},
                     {"owner":"..","repo":"demo","number":42}, {"owner":"example","repo":"..","number":42},
                     {"url":ISSUE,"urls":[ISSUE]}, {"url":ISSUE,"owner":"example"}):
        with pytest.raises(ValueError):
            decode({"action":"read_issue", **selected})


def test_search_filters_are_agent_selected_and_may_omit_keywords():
    obj = {"action":"search_issues","min_comments":3,"min_reactions":2,"open":True,"sort":"comments","order":"desc","per_page":7}
    result, = decode(obj, reads=1)
    url = urlsplit(result)
    assert (url.scheme,url.netloc,url.path) == ("https","api.github.com","/search/issues")
    assert parse_qs(url.query) == {"q":["is:issue is:open comments:>=3 reactions:>=2"],"sort":["comments"],"order":["desc"],"per_page":["7"]}
    result, = decode({"action":"search_issues","keywords":"arbitrary words","label":"user request","repo":"example/demo"})
    assert parse_qs(urlsplit(result).query)["q"] == ['is:issue arbitrary words repo:example/demo label:"user request"']
    for extra in ({"per_page":100}, {"min_comments":True}, {"sort":"stars"}, {"repo":"example/.."},
                  {"label":'x" repo:other/demo'}, {"url":ISSUE}, {"order":"desc","sort":None}):
        with pytest.raises(ValueError):
            decode({**obj, **extra})
    with pytest.raises(ValueError):
        decode(obj,closed=True)


def test_issue_and_comment_views_are_ordered_verbatim_and_independently_archived(tmp_path):
    (tmp_path/"captures").mkdir()
    base={"user":{"login":"original-author"},"created_at":"2026-01-01","author_association":"MEMBER","reactions":{"total_count":4},
          "body":"A line from the source.\nAnother line.", "html_url":"https://github.com/example/demo/issues/42"}
    issue={**base,"title":"Question","number":42,"comments":2}
    comments=[{**base, "id":i,"user":{"login":f"author-{i}"},"body":"source "+str(i),"html_url":base["html_url"]+f"#issuecomment-{i}"} for i in (12,15)]
    for url,source in ((ISSUE,issue),(COMMENTS,comments)):
        data=json.dumps(source).encode()
        page=capture(url,data,tmp_path)
        assert Path(page["path"]).read_bytes()==data
        assert page["sha256"] == hashlib.sha256(data).hexdigest()
        v=json.loads(page["text"])
        rows=[dict(zip(v["columns"],r)) for r in v["rows"]]
        assert [r["author"] for r in rows] == ([base["user"]["login"]] if url==ISSUE else ["author-12","author-15"])
        assert rows[0]["body_excerpt"] == (base["body"] if url==ISSUE else "source 12")
        assert rows[0]["created_at"] == base["created_at"]
        assert rows[0]["author_association"] == "MEMBER" and rows[0]["reactions"]==4
        assert v["rows_omitted"]==0 and len(page["text"])<=2400


def test_exact_get_never_follows_redirect(tmp_path):
    (tmp_path/"captures").mkdir()
    wire=b"HTTP/1.1 301 Moved\r\nLocation: https://other.example/private\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
    sock=type("Socket",(),{"makefile":lambda *_:io.BytesIO(wire)})()
    response=http.client.HTTPResponse(sock)
    response.begin()
    with patch.object(worker.socket,"getaddrinfo",return_value=[(2,1,6,"",("93.184.216.34",443))]), patch.object(http.client,"HTTPSConnection") as conn:
        conn.return_value.getresponse.return_value=response
        page=worker.public_page(ISSUE,tmp_path,exact_api=True)
        assert page["status"]==301 and page["url"]==ISSUE
        assert conn.call_count == 1 and conn.return_value.request.call_count==1


def test_issue_action_executes_two_independent_gets_and_persists_consumed_reads(tmp_path):
    (tmp_path / "captures").mkdir()
    response_bodies = [b'{"number":42,"title":"Question","body":"Original report"}', b'[]']
    responses = []
    for body in response_bodies:
        wire = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        sock = type("Socket", (), {"makefile":lambda *_, wire=wire:io.BytesIO(wire)})()
        response = http.client.HTTPResponse(sock)
        response.begin()
        responses.append(response)
    action = {"action":"read_issue", "url":ISSUE}
    urls = decode(action)
    snapshot = {"captures":[]}
    with patch.object(worker.socket,"getaddrinfo",return_value=[(2,1,6,"",("93.184.216.34",443))]), patch.object(http.client,"HTTPSConnection") as conn:
        conn.return_value.getresponse.side_effect = responses
        evidence = worker.capture_sources(urls,action["action"],tmp_path,snapshot)
        assert [call.args[:2] for call in conn.return_value.request.call_args_list] == [
            ("GET","/repos/example/demo/issues/42"),("GET","/repos/example/demo/issues/42/comments?per_page=10&page=1")]
    receipts = json.loads((tmp_path/"progress.json").read_bytes())["captures"]
    assert [o["sha256"] for o in receipts] == [hashlib.sha256(body).hexdigest() for body in response_bodies]
    assert [o["url"] for o in receipts] == [ISSUE, COMMENTS]
    assert all("path" not in p and "text" in p for p in evidence)
    assert worker.RoundLimits({},False).available_reads(1, receipts) == 4
