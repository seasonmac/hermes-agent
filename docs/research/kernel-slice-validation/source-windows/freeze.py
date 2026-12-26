"""Freeze an already defined public population; report identities without opening topics to the operator."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import gzip
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent


def pin(raw):
    return sha256(raw).hexdigest()


def identity(url):
    if not isinstance(url, str):
        return None
    p = urlsplit(url)
    if p.hostname in {"github.com", "api.github.com"}:
        m = re.fullmatch(r"(?:/repos)?/([^/]+)/([^/]+)/issues/([0-9]+)(?:/comments)?/?", p.path)
        if m:
            return f"gh:{m[1].lower()}/{m[2].lower()}:{m[3]}"
    if p.hostname == "softwarerecs.stackexchange.com":
        m = re.match(r"/(?:questions|q)/([0-9]+)(?:/|$)", p.path)
        if m:
            return f"se:softwarerecs:{m[1]}"
    if p.hostname == "api.stackexchange.com" and "site=softwarerecs" in p.query.split("&"):
        m = re.fullmatch(r"/2\.\d+/questions/([0-9]+)(?:/answers)?", p.path)
        if m:
            return f"se:softwarerecs:{m[1]}"
    return None


def prior_keys(path):
    keys = set()
    def walk(value):
        if isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            key = identity(value.get("primary_request_url"))
            if key:
                keys.add(key)
            for v in value.values():
                walk(v)
    for file in path.glob("*/**/group-round-result.json"):
        walk(json.loads(file.read_bytes()))
    for file in path.glob("*/**/receipts/*.json"):
        data = json.loads(file.read_bytes())
        try:
            response = json.loads(data.get("final_response") or "null")
        except (ValueError, TypeError):
            continue
        walk(response)
    return keys


def members(window, data):
    rows = data["items"]
    if data.get("incomplete_results") or not (1 <= len(rows) <= 6):
        raise ValueError("incomplete or invalid source window")
    result = []
    times = []
    for r in rows:
        if window == "A":
            if ("pull_request" in r or r["state"] != "open" or
                not "2025-01-01" <= r["created_at"][:10] <= "2025-06-30"):
                raise ValueError("record outside GitHub sampling rules")
            key = identity(r["html_url"])
            times.append(r["created_at"])
        else:
            if not 1751328000 <= r["creation_date"] <= 1767225599 or r["answer_count"] != 0:
                raise ValueError("record outside Stack Exchange sampling rules")
            key = identity(r["link"])
            times.append(r["creation_date"])
        if not key or key in result:
            raise ValueError("unrecognized or duplicated source identity")
        result.append(key)
    if times != sorted(times, reverse=True):
        raise ValueError("unexpected source ordering")
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("archive", type=Path)
    p.add_argument("history", type=Path)
    p.add_argument("manifest", type=Path)
    args = p.parse_args()
    protocol = (HERE / "protocol.json").read_bytes()
    history = prior_keys(args.history)
    args.archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    report = {"protocol_sha256": pin(protocol), "prior_primary_identity_count": len(history),
              "prior_primary_sha256": sorted(pin(x.encode()) for x in history), "windows": {}}
    for window in json.loads(protocol)["windows"]:
        label = window["id"]
        f = args.archive / (label + ".json")
        if not f.exists():
            request = Request(window["index"], headers={"User-Agent":"Hermes-private-window-evaluation/1",
                                                        "Accept":"application/json"})
            with urlopen(request, timeout=35) as response:
                if response.geturl() != window["index"]:
                    raise ValueError("unexpected redirect")
                body = response.read(4_000_001)
                if len(body) > 4_000_000:
                    raise ValueError("source response too large")
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            members(label, json.loads(body))
            with f.open("xb") as out:
                out.write(body)
        raw = f.read_bytes()
        keys = members(label, json.loads(raw))
        report["windows"][label] = {"retrieved_utc": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
            "body_sha256":pin(raw), "members_sha256":[pin(k.encode()) for k in keys],
            "previously_proposed_count": len(set(keys) & history)}
    with args.manifest.open("x") as out:
        out.write(json.dumps(report, indent=2) + "\n")
    print({k:len(v["members_sha256"]) for k,v in report["windows"].items()})

if __name__ == "__main__":
    main()
