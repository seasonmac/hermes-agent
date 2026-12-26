"""Source presentation uses archived or fixture bytes; these tests never query a public service."""
from contextlib import contextmanager
import http.client
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native_mission_worker as worker


@contextmanager
def source_response(raw):
    wire = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw
    sock = type("SourceSocket", (), {"makefile": lambda *_: io.BytesIO(wire)})()
    response = http.client.HTTPResponse(sock)
    response.begin()
    with patch.object(worker.socket,"getaddrinfo",return_value=[(2,1,6,"",("93.184.216.34",443))]), patch.object(http.client,"HTTPSConnection") as conn:
        conn.return_value.getresponse.return_value = response
        yield conn.return_value


def capture(url, raw, folder):
    with source_response(raw):
        return worker.public_page(url,folder)


def issue(i):
    base=f"https://api.github.com/repos/demo/project/issues/{i}"
    item={"title":f"Issue {i}", "body":"Long body. "*200 if i==1 else "Next", "url":base,
          "html_url":f"https://github.com/demo/project/issues/{i}", "comments_url":base+"/comments",
          "comments":i, "user":{"login":"writer"}}
    if i==1:
        item.update(reactions={"total_count":3}, author_association="MEMBER", pull_request={})
    return item


class SearchViewTests(unittest.TestCase):
    def test_issue_index_keeps_order_original_links_and_raw_bytes(self):
        items=[issue(i) for i in range(1,18)]
        evidence=json.dumps({"total_count":1800,"incomplete_results":True,"items":items}).encode()
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d); (folder/"captures").mkdir()
            page=capture("https://api.github.com/search/issues?q=example",evidence,folder)
            self.assertEqual(Path(page["path"]).read_bytes(),evidence)
            self.assertEqual(page["sha256"],worker.digest(evidence))
            self.assertFalse(page["truncated"])
            self.assertLessEqual(len(page["text"]),2400)
            view=json.loads(page["text"])
            rows=[dict(zip(view["columns"],row)) for row in view["rows"]]
            self.assertGreater(len(rows),1)
            self.assertEqual(view["rows_omitted"],len(items)-len(rows))
            self.assertEqual(view["item_filter"],"none")
            self.assertTrue(view["incomplete_results"])
            self.assertEqual([r["title"] for r in rows],[o["title"] for o in items[:len(rows)]])
            self.assertEqual(rows[0]["comments_url"],items[0]["comments_url"])
            self.assertEqual(rows[0]["html_url"],items[0]["html_url"])
            self.assertEqual(rows[0]["api_url"],items[0]["url"])
            self.assertTrue(rows[0]["pull_request"])
            self.assertFalse(rows[1]["pull_request"])
            self.assertIn("…",rows[0]["body_excerpt"])
            self.assertIsNone(rows[1]["participants_count"])

    def test_repo_navigation_and_ordinary_json(self):
        item={"full_name":"org/project","description":"Project summary","url":"https://api.github.com/repos/org/project",
              "html_url":"https://github.com/org/project","open_issues_count":7,"stargazers_count":42,"owner":{"login":"org"}}
        raw=json.dumps({"items":[item],"total_count":1,"incomplete_results":False}).encode()
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);(folder/"captures").mkdir()
            page=capture("https://api.github.com/search/repositories?q=example",raw,folder)
            v=json.loads(page["text"]);row=dict(zip(v["columns"],v["rows"][0]))
            self.assertEqual((row["full_name"],row["open_issues_count"],row["owner"]),("org/project",7,"org"))
            for u in ("https://other.example/search/repositories?q=example","https://api.github.com/repos/org/project"):
                self.assertEqual(capture(u,raw,folder)["text"],raw.decode())

    def test_byte_capped_capture_only_lists_complete_rows_and_preserves_partial_status(self):
        items=[issue(1),issue(2),{**issue(3),"body":"x"*worker.MAX_BYTES}]
        raw=json.dumps({"total_count":3,"incomplete_results":False,"items":items}).encode()
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);(folder/"captures").mkdir()
            page=capture("https://api.github.com/search/issues?q=example",raw,folder)
            self.assertTrue(page["truncated"])
            self.assertEqual(Path(page["path"]).read_bytes(),raw[:worker.MAX_BYTES])
            self.assertEqual(page["sha256"],worker.digest(raw[:worker.MAX_BYTES]))
            v=json.loads(page["text"])
            self.assertTrue(v["capture_truncated"])
            self.assertEqual(v["complete_items_in_capture"],2)
            self.assertEqual([r[0] for r in v["rows"]],["Issue 1","Issue 2"])
