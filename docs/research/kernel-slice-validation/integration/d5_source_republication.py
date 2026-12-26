"""Verify independently attributed republication from frozen public responses."""

from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from incremental_source_history import (
    SHA256, _captures, _check_utc, _github_rows, _json, _stack_rows,
)
from private_primary_evidence_identity import API
from private_review_evidence_handoff import _QuestionBody
from private_stack_question_identity import api_key


SCHEMA = "hermes-d5-source-republication-v1"
SUPPORTED_RECORD = re.compile(r"(?:gh:[^:/]+/[^:/]+|se:[a-z0-9-]+):[0-9]+")
_REVIEWER = re.compile(r"reviewer:[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_DECLARATION = re.compile(r"Originally published at: (https://[^\s<>]+)")
_FIRST_PARAGRAPH = re.compile(
    r'^<p>Originally published at: (?:<a href="(https://[^"<>]+)">[^<>]+</a>|(https://[^\s<>]+))</p>'
)
_PLAIN_PARAGRAPH = re.compile(r"<p>([^<>]+)</p>")
_MARKDOWN_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


class _RequestBody(_QuestionBody):
    inline = frozenset("a b em i span strong sub sup u".split())
    blocks = frozenset({"p"})


def _pinned(path, pin, *, limit):
    if not isinstance(pin, str) or not SHA256.fullmatch(pin) or path.is_symlink():
        raise ValueError("expected a pinned republication input file")
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit or sha256(raw).hexdigest() != pin:
        raise ValueError("republication input length or digest mismatch")
    return _json(raw)


def _rows(url, raw):
    parsed = urlsplit(url)
    if parsed.netloc == "api.github.com":
        _, rows = _github_rows(parsed, _json(raw))
        return rows
    if parsed.netloc == "api.stackexchange.com":
        _, rows = _stack_rows(url, _json(raw))
        return rows
    return []


def _attribution(identity, body):
    if not isinstance(body, str):
        return None
    if identity.startswith("se:"):
        match = _FIRST_PARAGRAPH.match(body.lstrip())
        if match:
            return f"Originally published at: {unescape(match[1] or match[2])}"
        return None
    first_line, _, _ = body.partition("\n")
    first_line = first_line.removesuffix("\r")
    return first_line if _DECLARATION.fullmatch(first_line) else None


def _quote_present(identity, body, quote):
    if identity.startswith("se:"):
        view = _RequestBody()
        view.feed(body)
        view.close()
        view.boundary()
        return quote in view.passages and any(
            unescape(passage) == quote for passage in _PLAIN_PARAGRAPH.findall(body)
        )
    fence = None
    for paragraph in re.split(r"\r?\n[ \t]*\r?\n", body):
        if fence is None and paragraph == quote:
            return True
        for line in paragraph.splitlines():
            if match := _MARKDOWN_FENCE.match(line):
                marker = match[1]
                if fence is None:
                    fence = marker
                elif marker.startswith(fence) and not line[match.end():].strip():
                    fence = None
    return False


def _endpoint(frozen, endpoint):
    if not isinstance(endpoint, dict) or set(endpoint) != {"identity", "capture_sha256", "text_sha256"}:
        raise ValueError("expected republication evidence for an exact record and text version")
    marker = (endpoint["identity"], endpoint["capture_sha256"], endpoint["text_sha256"])
    if not all(isinstance(value, str) for value in marker) or marker not in frozen:
        raise ValueError("republication endpoint absent from the frozen record versions")
    return marker[0], frozen[marker]


def _windows(root, windows):
    frozen = {}
    observed = set()
    for ref in windows:
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"} or not isinstance(ref["path"], str):
            raise ValueError("expected pinned D5 window")
        file = root / ref["path"]
        if Path(ref["path"]).is_absolute() or not file.resolve().is_relative_to(root):
            raise ValueError("D5 window must be under the republication archive")
        manifest = _pinned(file, ref["sha256"], limit=256_000)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("captures"), list):
            raise ValueError("invalid D5 window")
        when = manifest.get("observed_utc")
        _check_utc(when)
        if when in observed:
            raise ValueError("duplicate D5 republication window")
        observed.add(when)
        _, originals, records = _captures(file.parent.resolve(), manifest["captures"])
        for cap in manifest["captures"]:
            if (capture_pin := cap.get("sha256")) is None:
                continue
            for identity, row in _rows(cap["url"], originals[capture_pin]):
                title, body = row.get("title"), row.get("body")
                if not isinstance(title, str) or not isinstance(body, str) or not body.strip():
                    continue
                text = json.dumps([title, body.replace("\r\n", "\n")], ensure_ascii=False).encode()
                text_pin = sha256(text).hexdigest()
                if text_pin not in records[identity]["text_sha256"]:
                    raise ValueError("republication text differs from the D5 source history")
                frozen[identity, capture_pin, text_pin] = row
    return frozen


def _relation(frozen, relation):
    if not isinstance(relation, dict) or set(relation) != {"original", "repost", "declaration", "request_quote"}:
        raise ValueError("invalid republication relation")
    original, origin = _endpoint(frozen, relation["original"])
    copy, repost = _endpoint(frozen, relation["repost"])
    origin_url = origin["link"] if original.startswith("se:") else origin["html_url"]
    repost_url = repost["link"] if copy.startswith("se:") else repost["html_url"]
    if urlsplit(origin_url).netloc == urlsplit(repost_url).netloc:
        raise ValueError("republication relation must name distinct sites")
    declaration = relation["declaration"]
    if (declaration != f"Originally published at: {origin_url}"
            or declaration != _attribution(copy, repost["body"])):
        raise ValueError("exact republication declaration missing from the attributed source body")
    quote = relation["request_quote"]
    if not isinstance(quote, str) or not quote.strip() or quote != quote.strip() or len(quote) > 500 \
            or quote.startswith((">", "`", "~", "<")) or "\n" in quote or not (
        _quote_present(original, origin["body"], quote) and _quote_present(copy, repost["body"], quote)
    ):
        raise ValueError("republication request quote must appear in both exact source bodies")
    evidence = {
        "original": dict(relation["original"], url=origin_url),
        "repost": dict(relation["repost"], url=repost_url),
    }
    return copy, original, quote, evidence


def project(pointer):
    """Read the independently pinned attribution and replay its precise source versions."""
    if not isinstance(pointer, dict) or set(pointer) != {"path", "sha256", "reviewer"}:
        raise ValueError("expected an independently pinned republication receipt")
    reviewer = pointer["reviewer"]
    if not isinstance(reviewer, str) or not _REVIEWER.fullmatch(reviewer):
        raise ValueError("expected a named independent republication reviewer")
    if not isinstance(pointer["path"], str) or not (path := Path(pointer["path"])).is_absolute():
        raise ValueError("republication receipt path must be absolute")
    receipt = _pinned(path, pointer["sha256"], limit=64_000)
    if (not isinstance(receipt, dict) or set(receipt) != {"schema", "reviewer", "windows", "relations"}
            or receipt["schema"] != SCHEMA or receipt["reviewer"] != reviewer
            or not isinstance(receipt["windows"], list) or not 1 <= len(receipt["windows"]) <= 4
            or not isinstance(receipt["relations"], list) or len(receipt["relations"]) > 16):
        raise ValueError("invalid independently attributed republication receipt")
    frozen = _windows(path.parent.resolve(), receipt["windows"])
    edges = {}
    for relation in receipt["relations"]:
        copy, original, quote, proof = _relation(frozen, relation)
        if copy in edges:
            raise ValueError("duplicate or conflicting republication origin")
        edges[copy] = (original, quote, proof)
    roots = {}
    for copy in edges:
        root, visited, child = copy, set(), None
        while root in edges:
            if root in visited:
                raise ValueError("cyclic republication claims have no primary source")
            visited.add(root)
            parent, quote, proof = edges[root]
            if child is not None and child != (quote, proof["repost"]["text_sha256"]):
                raise ValueError("republication chain joins different request versions")
            child = (quote, proof["original"]["text_sha256"])
            root = parent
        roots[copy] = root
    return {"receipt_sha256": pointer["sha256"], "reviewer": reviewer, "roots": roots,
            "relations": [proof for _, _, proof in edges.values()]}


def unresolved(url, raw, identity):
    """Require an exact direct record before attributing its words to a firsthand source."""
    if not SUPPORTED_RECORD.fullmatch(identity):
        return False
    if not raw or not (API.fullmatch(url) or api_key(url)):
        return True
    rows = _rows(url, raw)
    return len(rows) != 1 or rows[0][0] != identity or bool(_attribution(identity, rows[0][1].get("body")))
