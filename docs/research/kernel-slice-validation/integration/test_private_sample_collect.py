import json
from hashlib import sha256

import pytest

import private_sample_collect as collector
from private_fixed_sample import coverage, eligible_url
from test_private_fixed_sample import fixture


def setup_case(root):
    channels, reads = fixture()
    (root/"captures").mkdir()
    native = coverage(channels, reads[:2])
    def store(cap, *, truncated=False):
        raw = json.dumps(cap["document"]).encode()
        key = sha256(raw).hexdigest()
        (root/"captures"/key).write_bytes(raw)
        return dict(url=cap["url"],requested_url=cap["url"],sha256=key,bytes=len(raw),at="2026-11-20T00:00:00Z",
                    status=200,mime="application/json",truncated=truncated)
    reused = [dict(**store(c), provenance="native_archive",artifact="captures/"+sha256(json.dumps(c["document"]).encode()).hexdigest(),
                   node="lead",original_plan=True) for c in reads[:2]]
    by_url = {c["url"]:c for c in reads[2:]}
    log = {"contract":{"origin_mission":"m"},"requests":[]}
    return channels,native,reused,by_url,store,log


def test_missing_only_gets_and_offline_replay(tmp_path):
    channels,native,reused,pages,store,log = setup_case(tmp_path)
    seen = []
    def fetch(url, folder, *, follow_redirects):
        assert not follow_redirects
        seen.append(url)
        return store(pages[url])
    first,n = collector.complete(tmp_path,channels,native,reused,log,True,fetch,lambda _:None)
    assert first["source_material_complete"] and n == len(pages) == len(set(seen))
    assert not first["native_claim_admitted"]
    assert sum(c["provenance"] == "deterministic_get" for c in first["captures"]) == len(pages)
    raw = (tmp_path/"snapshot.json").read_bytes()
    second,n = collector.complete(tmp_path,channels,native,reused,log,True,
                                 lambda *a,**k:pytest.fail("already-captured URL fetched"), lambda _:None)
    assert second == first and n == 0 and raw == (tmp_path/"snapshot.json").read_bytes()


@pytest.mark.parametrize("mode", ["truncated","transport","wrong-question","page-cap","backoff"])
def test_incomplete_or_unread_material_stays_incomplete(tmp_path, monkeypatch, mode):
    channels,native,reused,pages,store,log = setup_case(tmp_path)
    if mode == "page-cap":
        monkeypatch.setattr(collector,"MAX_PAGES",1)
    last = eligible_url(92,True) + "&page=2"
    def fetch(url, folder, *, follow_redirects):
        page=pages[url]
        if mode == "backoff" and url==eligible_url(47):
            page["document"]["backoff"]=600
        if url==last:
            if mode=="transport":
                raise OSError("offline")
            if mode=="wrong-question":
                page["document"]["items"][0]["question_id"]=999
            return store(page,truncated=mode=="truncated")
        return store(page)
    result,_ = collector.complete(tmp_path,channels,native,reused,log,True,fetch,lambda _:None)
    assert not result["source_material_complete"]
    if mode in {"truncated","transport","wrong-question"}:
        assert log["requests"][-1]["result"]=="failed"
    if mode=="backoff":
        assert len(log["requests"])==1
