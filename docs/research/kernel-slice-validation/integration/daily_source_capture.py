"""Capture the two public discovery indexes once per UTC day and submit sealed bytes to history."""
import argparse
from datetime import UTC, datetime
from http.client import HTTPException
import json
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from incremental_source_history import _captures, _check_utc, ingest
from native_mission_worker import public_page, store
from private_mission_portfolio import locked

INDEX_QUERY_FIELDS = {
    ("api.github.com", "/search/issues"): {"q", "sort", "order", "per_page", "page"},
    ("api.stackexchange.com", "/2.3/questions"): {
        "site", "filter", "tagged", "sort", "order", "fromdate", "todate", "pagesize", "page"
    },
    ("api.stackexchange.com", "/2.3/questions/no-answers"): {
        "site", "filter", "tagged", "sort", "order", "fromdate", "todate", "pagesize", "page"
    },
    ("api.stackexchange.com", "/2.3/search/advanced"): {
        "site", "filter", "tagged", "nottagged", "q", "title", "accepted", "closed",
        "sort", "order", "fromdate", "todate", "pagesize", "page",
    },
}


def _channels(channels):
    if not isinstance(channels, dict) or not 1 <= len(channels) <= 2:
        raise ValueError("expected one or two approved public source indexes")
    for name, url in channels.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
            raise ValueError("expected a stable source channel name")
        if not isinstance(url, str):
            raise ValueError("expected a public URL")
        parsed = urlsplit(url)
        params = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        fields = INDEX_QUERY_FIELDS.get((parsed.netloc, parsed.path))
        keys = dict(params)
        if (parsed.scheme != "https" or parsed.fragment or not fields or not params
                or len(keys) != len(params) or not keys.keys() <= fields):
            raise ValueError("expected an anonymous supported public index URL")
    return {name: channels[name] for name in sorted(channels)}


def _capture(directory, name, url, fetch):
    manifest = {"channel": name, "url": url}
    try:
        page = fetch(url, directory, follow_redirects=False)
        checksum = page.get("sha256")
        if (page.get("requested_url") != url or page.get("url") != url or page.get("status") != 200
                or page.get("mime") != "application/json" or page.get("truncated") is not False
                or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
            return dict(manifest, unavailable="inexact_or_unavailable_capture")
        blob = directory / "captures" / checksum
        if blob.is_symlink() or blob.stat().st_size != page.get("bytes"):
            return dict(manifest, unavailable="capture_size_or_path_mismatch")
        result = dict(manifest, sha256=checksum, path=f"captures/{checksum}")
        _captures(directory, [result])
        return result
    except (OSError, ValueError, HTTPException):
        return dict(manifest, unavailable="fetch_or_document_error")


def collect_day(database, root, channels, observed_utc, *, fetch=public_page):
    """Resume one daily run, admitting its completed byte-pinned manifest to the history once."""
    _check_utc(observed_utc)
    channels = _channels(channels)
    root = root.resolve()
    day = root / observed_utc[:10]
    day.mkdir(mode=0o700, parents=True, exist_ok=True)
    captures = day / "captures"
    if day.is_symlink() or captures.is_symlink():
        raise ValueError("unexpected linked daily capture directory")
    captures.mkdir(mode=0o700, exist_ok=True)
    with locked(root / "daily.lock", True):
        return _collect_locked(database, day, channels, observed_utc, fetch)


def _collect_locked(database, day, channels, observed_utc, fetch):
    state_file = day / "requests.json"
    if state_file.exists():
        state = json.loads(state_file.read_bytes())
        if state["channels"] != channels:
            raise ValueError("frozen daily channels differ")
    else:
        state = dict(observed_utc=observed_utc, channels=channels, captures={})
        store(state_file, state)
    entries = state["captures"]
    for name, url in channels.items():
        if name not in entries:
            entries[name] = None
            store(state_file, state)
            entries[name] = _capture(day, name, url, fetch)
        elif entries[name] is None:
            entries[name] = dict(channel=name, url=url, unavailable="interrupted_before_capture_committed")
        else:
            continue
        store(state_file, state)
    window = day / "window.json"
    manifest = dict(observed_utc=state["observed_utc"], captures=[entries[name] for name in channels])
    if window.exists():
        if json.loads(window.read_bytes()) != manifest:
            raise ValueError("sealed daily manifest differs from captures")
    else:
        store(window, manifest)
    return ingest(database, window)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("channels", type=Path, help="approved JSON mapping from channel name to exact index URL")
    args = parser.parse_args()
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = collect_day(args.database, args.archive, json.loads(args.channels.read_bytes()), now)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
