"""Bind exact provider-facing source text to its original private capture."""

import hashlib
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

from collab_runtime.store import digest
import native_mission_worker as worker
from private_mission_transport import Route, identity


URL = "https://example.test/page"


def http_response(status, body, mime):
    wire = (
        f"HTTP/1.1 {status} Synthetic\r\nContent-Type: {mime}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body
    socket = type("SyntheticSocket", (), {"makefile": lambda *_: io.BytesIO(wire)})()
    response = http.client.HTTPResponse(socket)
    response.begin()
    return response


def test_archive_exact_clipped_provider_text_and_non_2xx_but_not_fetch_exception(
    tmp_path, monkeypatch
):
    (tmp_path / "captures").mkdir()
    text = "café " * 700
    body = text.encode("iso-8859-1")
    url_error = "https://example.test/not-found"
    pure_failure = "https://failed.test/no-body"
    responses = iter(
        [
            http_response(200, body, "text/plain; charset=iso-8859-1"),
            http_response(404, b"page not found", "text/plain"),
        ]
    )

    def address(host, *_args):
        if host == "failed.test":
            raise OSError("synthetic DNS failure")
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    class SyntheticHTTPS:
        def __init__(self, *_args, **_kwargs):
            self.response = next(responses)

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return self.response

        def close(self):
            pass

    monkeypatch.setattr(worker.socket, "getaddrinfo", address)
    monkeypatch.setattr(worker.http.client, "HTTPSConnection", SyntheticHTTPS)
    monkeypatch.setattr(worker, "now", lambda: "fixture time")
    snapshot = {"captures": []}
    pages = worker.capture_sources(
        [URL, url_error, pure_failure], "read_public", tmp_path, snapshot
    )
    assert pages == [
        {
            "declared_bytes": len(body),
            "excerpt_truncated": True,
            "requested_url": URL,
            "url": URL,
            "status": 200,
            "mime": "text/plain",
            "at": "fixture time",
            "bytes": len(body),
            "truncated": False,
            "sha256": hashlib.sha256(body).hexdigest(),
            "text": text[:2400],
        },
        {
            "declared_bytes": 14,
            "excerpt_truncated": False,
            "requested_url": url_error,
            "url": url_error,
            "status": 404,
            "mime": "text/plain",
            "at": "fixture time",
            "bytes": 14,
            "truncated": False,
            "sha256": hashlib.sha256(b"page not found").hexdigest(),
            "text": "page not found",
        },
        {"requested_url": pure_failure, "error": "OSError", "at": "fixture time"},
    ]
    assert json.loads((tmp_path / "progress.json").read_bytes()) == snapshot
    for page, source in zip(pages[:2], snapshot["captures"][:2], strict=True):
        raw = page["text"].encode()
        pin = hashlib.sha256(raw).hexdigest()
        witness = source["rendered_excerpt"]
        assert witness == {
            "path": str(tmp_path / "excerpts" / pin),
            "bytes": len(raw),
            "sha256": pin,
        }
        assert Path(witness["path"]).read_bytes() == raw
        assert Path(witness["path"]).stat().st_mode & 0o077 == 0
        assert "text" not in source
    assert snapshot["captures"][2] == pages[2]


@pytest.mark.parametrize(
    "text", ["", "🧪" * 11001], ids=["empty", "multibyte-index-limit"]
)
def test_index_custody_uses_the_existing_character_boundary(
    tmp_path, monkeypatch, text
):
    monkeypatch.setattr(
        worker,
        "public_page",
        lambda *_args, **_kwargs: {
            "requested_url": URL,
            "status": 200,
            "text": text,
            "presentation": worker.GITHUB_FROZEN_ISSUE_INDEX,
        },
    )
    snapshot = {"captures": []}
    (page,) = worker.capture_sources([URL], "read_index", tmp_path, snapshot)
    witness = snapshot["captures"][0]["rendered_excerpt"]
    assert page["text"] == text[:11000]
    assert page["excerpt_truncated"] is bool(text)
    assert Path(witness["path"]).read_bytes() == page["text"].encode()
    assert witness["bytes"] == (44000 if text else 0)


def bound_capture(tmp_path, raw=b"literal observed text"):
    state = tmp_path / "worker"
    state.mkdir(mode=0o700)
    packet = {
        "mission": "m",
        "attempt": "a",
        "binding": "author",
        "payload": {"goal": "frozen"},
    }
    folder = state / digest([packet["mission"], packet["attempt"]])
    folder.mkdir(mode=0o700)
    excerpts = folder / "excerpts"
    excerpts.mkdir(mode=0o700)
    pin = hashlib.sha256(raw).hexdigest()
    path = excerpts / pin
    path.write_bytes(raw)
    path.chmod(0o600)
    source = {
        "url": URL,
        "requested_url": URL,
        "status": 404,
        "sha256": "1" * 64,
        "path": str(folder / "captures" / ("1" * 64)),
        "rendered_excerpt": {"sha256": pin, "path": str(path), "bytes": len(raw)},
    }
    mode = "public_research"
    receipt = {
        **identity(packet),
        "hostname": "worker",
        "source_sha256": "2" * 64,
        "mode": mode,
        "fingerprint": digest([packet, mode]),
        "status": "completed",
        "native_id": "turn",
        "final_response": "answer",
        "turns": [{"turn_id": "turn", "response": "answer"}],
        "captures": [source],
    }
    route = Route(
        {
            "state": str(state),
            "hostname": "worker",
            "sha256": "2" * 64,
            "python": sys.executable,
        }
    )
    return route, packet, receipt, source, path


def test_read_exact_original_receipt_and_capture_never_requires_worker_entrypoint(
    tmp_path,
):
    route, packet, receipt, source, path = bound_capture(tmp_path, "exact é".encode())
    assert route.capture_excerpt(packet, source, receipt=receipt) == "exact é".encode()
    changed = {**source, "requested_url": "https://example.test/different"}
    wrong = {**packet, "payload": {"goal": "different"}}
    for bound_packet, item, saved in (
        (packet, changed, receipt),
        (wrong, source, receipt),
        (packet, source, {**receipt, "hostname": "other"}),
        (packet, source, {**receipt, "mode": "closed"}),
    ):
        with pytest.raises(ValueError):
            route.capture_excerpt(bound_packet, item, receipt=saved)
    legacy = {k: v for k, v in source.items() if k != "rendered_excerpt"}
    old_receipt = {**receipt, "captures": [legacy]}
    (path.parent.parent / "packet.json").write_text(json.dumps(packet))
    (path.parent.parent / "progress.json").write_text(json.dumps(old_receipt))
    assert route.query_terminal(packet, mode="public_research") == {
        **old_receipt,
        "receipt_replay": True,
    }
    with pytest.raises(ValueError, match="rendered excerpt"):
        route.capture_excerpt(packet, legacy, receipt=old_receipt)
    route.invoke = lambda *_args, **_kwargs: b"tampered"
    with pytest.raises(ValueError, match="original digest"):
        route.capture_excerpt(packet, source, receipt=receipt)


def test_same_length_tampering_emits_no_worker_stdout(tmp_path, monkeypatch):
    route, packet, receipt, source, path = bound_capture(tmp_path, b"text")
    path.write_bytes(b"evil")
    outbound = []

    def inspect_stdout(argv, **kwargs):
        process = subprocess.run(argv, stdout=subprocess.PIPE, check=False, **kwargs)
        outbound.append(process.stdout)
        process.check_returncode()
        return process.stdout

    monkeypatch.setattr(route, "invoke", inspect_stdout)
    with pytest.raises(ValueError, match="rendered excerpt"):
        route.capture_excerpt(packet, source, receipt=receipt)
    assert outbound == [b""]


@pytest.mark.parametrize(
    "damage", ["relative_path", "symlink", "wrong_pin", "oversized", "invalid_utf8"]
)
def test_excerpt_read_refuses_untrusted_sidecar_metadata_and_bytes(tmp_path, damage):
    route, packet, receipt, source, path = bound_capture(
        tmp_path, b"\xff" if damage == "invalid_utf8" else b"text"
    )
    witness = source["rendered_excerpt"]
    if damage == "symlink":
        elsewhere = tmp_path / "other-file"
        elsewhere.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(elsewhere)
    elif damage == "relative_path":
        witness["path"] = str(Path("excerpts") / witness["sha256"])
    elif damage == "wrong_pin":
        witness["sha256"] = "0" * 64
    elif damage == "oversized":
        witness["bytes"] = 44001
    with pytest.raises(ValueError, match="rendered excerpt"):
        route.capture_excerpt(packet, source, receipt=receipt)
