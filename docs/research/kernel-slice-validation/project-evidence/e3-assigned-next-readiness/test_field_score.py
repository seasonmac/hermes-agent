"""Cold DOM scoring against synthetic archived role payloads and package bytes."""

from contextlib import closing
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import stat
import sys
from zipfile import ZipFile

import pytest


def _hash(raw):
    return sha256(raw).hexdigest()


def _write_ledger(path, attempts, *, bundle=None, captures=(), earlier_response=None,
                  worker_state="/worker-state"):
    from collab_runtime.store import digest
    import native_mission_worker
    from private_mission import development_payload
    from private_mission_transport import identity

    path.parent.mkdir(parents=True)
    worker_pin = _hash(Path(native_mission_worker.__file__).read_bytes())
    config = {"mission": path.parent.name, "planner_research": True,
              "nodes": {"node-" + actor: {"hostname": actor, "sha256": worker_pin,
                                        "state": str(worker_state), "python": sys.executable}
                        for actor in ("mac", "ubuntu")}}
    (path.parent / "contract.json").write_text(json.dumps(config))
    receipts = path.parent / "receipts"
    receipts.mkdir()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE bindings (id TEXT, agent TEXT, node TEXT, native_target TEXT);
            CREATE TABLE attempts (id TEXT, mission TEXT, step TEXT, binding TEXT, payload TEXT,
              payload_hash TEXT, state TEXT, native_id TEXT, disposed INTEGER, cancel_requested INTEGER);
            CREATE TABLE native_development_attempts (mission TEXT, attempt TEXT);
            CREATE TABLE release_candidates (mission TEXT, attempt TEXT, sha256 TEXT, developer TEXT, bundle BLOB);
        """)
        for aid, actor, mission, step, packet in attempts:
            payload = json.dumps(packet, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, 'completed', 'native-id', 0, 0)",
                       (aid, mission, step, aid, payload, _hash(payload.encode())))
            mode = "public_research" if step == "plan" else "closed"
            native_packet = {"mission": mission, "attempt": aid, "binding": aid,
                             "payload": development_payload(packet, config) if step == "development" else packet}
            db.execute("INSERT INTO bindings VALUES (?, ?, ?, ?)",
                       (aid, actor, "node-" + actor, identity(native_packet)["session_id"]))
            receipt = dict(identity(native_packet), hostname=actor, source_sha256=worker_pin,
                           fingerprint=digest([native_packet, mode]), mode=mode,
                           status="completed", native_id="native-id", captures=list(captures),
                           turns=[{"turn_id": "native-id", "response": "{}"}], final_response="{}")
            if earlier_response:
                receipt["turns"].insert(0, {"turn_id": "earlier-turn", "response": earlier_response})
            (receipts / (digest(aid) + ".json")).write_text(json.dumps(receipt))
        if bundle is not None:
            db.execute("INSERT INTO native_development_attempts VALUES ('A.1', 'build')")
            db.execute("INSERT INTO release_candidates VALUES ('A.1', 'build', ?, 'mac', ?)",
                       (_hash(bundle), bundle))


def _proof(tmp_path, *, parent_actor="ubuntu", page="<textarea></textarea>",
           source_capture=None, retain_source=True, earlier_response=None, source_charset="utf-8",
           rendered_excerpt=None, retain_excerpt=True, worker_state="/worker-state", signed=False):
    from collab_runtime.store import digest

    root = tmp_path / "private-runs"
    artifact = page.encode()
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("index.html", artifact)
        if signed:
            archive.writestr("manifest.json", json.dumps(
                {"mission": "A.1", "revision": "1", "artifact_sha256": _hash(artifact)},
            ))
            archive.writestr("release-notes.md", "Private test notes")
            archive.writestr("announcement.md", "Private test artifact")
    package = buffer.getvalue()
    build = root / "A" / "mission.sqlite"
    parent = root / "A.round-0" / "mission.sqlite"
    _write_ledger(build, [("build", "mac", "A.1", "development", {"work": "Convert a cell"})],
                  bundle=package, worker_state=worker_state)
    capture_dir = tmp_path / "captured"
    capture_dir.mkdir()
    captures = []
    if source_capture is not None:
        pin = _hash(source_capture)
        url = "https://example.test/original"
        captures.append({"requested_url": url, "url": url, "sha256": pin, "bytes": len(source_capture),
                         "status": 200, "mime": "text/html", "truncated": False})
        if source_charset:
            captures[-1]["charset"] = source_charset
        if retain_source:
            (capture_dir / pin).write_bytes(source_capture)
        if rendered_excerpt is not None:
            excerpt_pin = _hash(rendered_excerpt)
            worker_attempt = Path(worker_state) / digest(["A.round-0", "planning"])
            captures[-1]["path"] = str(worker_attempt / "captures" / pin)
            captures[-1]["rendered_excerpt"] = {
                "sha256": excerpt_pin, "bytes": len(rendered_excerpt),
                "path": str(worker_attempt / "excerpts" / excerpt_pin),
            }
            if retain_excerpt:
                excerpt_dir = tmp_path / "excerpts"
                excerpt_dir.mkdir(mode=0o700)
                file = excerpt_dir / excerpt_pin
                file.write_bytes(rendered_excerpt)
                file.chmod(0o400)
    planner = {"role": "plan"} if source_capture is not None or earlier_response is not None else {
        "nested": [{"source": "red\nblue"}]
    }
    _write_ledger(parent, [("planning", parent_actor, "A.round-0", "plan", planner)],
                  captures=captures, earlier_response=earlier_response, worker_state=worker_state)
    inventory = tmp_path / "private-run-contents.json"
    raw = json.dumps({p.relative_to(root).as_posix(): _hash(p.read_bytes())
                      for p in root.rglob("*") if p.is_file()}).encode()
    inventory.write_bytes(raw)
    return {
        "archive_root": root, "inventory_path": inventory, "inventory_sha256": _hash(raw), "window_mission": "A",
        "candidate_ledger": "A/mission.sqlite", "child": "A.1", "package_sha256": _hash(package),
        "artifact_sha256": _hash(artifact), "approved_bytes": package,
        "challenge": {"actions": [{"op": "fill", "value": "red\nblue"}], "expected": "Red, Blue"},
    }


@pytest.fixture
def verify(monkeypatch):
    this_file = Path(__file__).resolve()
    monkeypatch.syspath_prepend(str(this_file.parents[2] / "integration"))
    monkeypatch.syspath_prepend(str(this_file.parents[6] / "collaboration-runtime" / "src"))
    from field_score import verify_dom_unseen

    return verify_dom_unseen


@pytest.fixture
def verify_file(verify):
    from field_score import verify_text_file_unseen

    return verify_text_file_unseen


def _local_route_proof(tmp_path, *, parent_actor="mac", text="red\nblue"):
    from collab_runtime.store import canonical, digest
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from native_mission_worker import archive_rendered_excerpt
    from private_mission_transport import Route
    from private_release_channel import describe, verify_envelope

    worker_state = tmp_path / "worker-state"
    worker_state.mkdir(mode=0o700)
    attempt = worker_state / digest(["A.round-0", "planning"])
    attempt.mkdir(mode=0o700)
    witness = archive_rendered_excerpt(attempt, text)
    scope = _proof(tmp_path, parent_actor=parent_actor, source_capture=b"<p>Source</p>",
                   rendered_excerpt=text.encode(), retain_excerpt=False, source_charset=None,
                   worker_state=worker_state, signed=True)
    key = Ed25519PrivateKey.generate()
    body = describe(scope["approved_bytes"], {"qa_mission": "A.1", "qa_receipt_sha256": "a" * 64})
    signed = {"descriptor": body, "signature": key.sign(canonical(body).encode()).hex()}
    assert verify_envelope(key.public_key().public_bytes_raw().hex(), signed,
                           scope["approved_bytes"])["package_sha256"] == scope["package_sha256"]
    ledger = scope["archive_root"] / "A.round-0" / "contract.json"
    routes = json.loads(ledger.read_bytes())["nodes"]
    return scope, {node: Route(route) for node, route in routes.items()}, Path(witness["path"])


@pytest.mark.parametrize("lane", ["dom", "text"])
def test_observer_seals_real_local_route_excerpt_and_scores(verify, tmp_path, lane):
    from field_score import capture_and_score

    scope, routes, original = _local_route_proof(tmp_path)
    if lane == "text":
        del scope["challenge"]
        scope["sealed_inputs"] = (b"red\nblue", b"other independent case")
    annex = tmp_path / "sealed-excerpts"
    assert capture_and_score(**scope, authorized_routes=routes, excerpt_directory=annex) is False
    leaf, = annex.iterdir()
    assert leaf.name == original.name and leaf.read_bytes() == original.read_bytes()
    assert stat.S_IMODE(annex.stat().st_mode) == 0o700
    assert stat.S_IMODE(leaf.stat().st_mode) == 0o400
    original.unlink()
    assert capture_and_score(**scope, authorized_routes=routes, excerpt_directory=annex) is False


def test_observer_rejects_other_route_and_skips_nonauthor_sidecar(verify, tmp_path):
    from field_score import capture_and_score

    wrong = tmp_path / "wrong"
    wrong.mkdir()
    scope, routes, _ = _local_route_proof(wrong)
    annex = wrong / "sealed-excerpts"
    with pytest.raises(ValueError, match="authorized original route"):
        capture_and_score(**scope, authorized_routes={"node-mac": routes["node-ubuntu"]},
                          excerpt_directory=annex)
    assert not annex.exists()

    other = tmp_path / "nonauthor"
    other.mkdir()
    scope, _, original = _local_route_proof(other, parent_actor="ubuntu")
    original.unlink()
    annex = other / "sealed-excerpts"
    assert capture_and_score(**scope, authorized_routes={}, excerpt_directory=annex) is True
    assert not annex.exists()


def test_json_escaped_operand_in_author_planning_role_is_seen(verify, tmp_path):
    assert verify(**_proof(tmp_path, parent_actor="mac")) is False


def test_same_operand_remains_unseen_when_only_the_nonauthor_receives_it(verify, tmp_path):
    assert verify(**_proof(tmp_path)) is True


def test_exact_artifact_contains_the_held_out_operand(verify, tmp_path):
    scope = _proof(tmp_path, page='<textarea>red&#10;blue</textarea>')
    assert verify(**scope) is False


def test_inventory_cannot_omit_an_existing_window_role_ledger(verify, tmp_path):
    scope = _proof(tmp_path, parent_actor="mac")
    inventory = scope["inventory_path"]
    items = json.loads(inventory.read_bytes())
    del items["A.round-0/mission.sqlite"]
    raw = json.dumps(items).encode()
    inventory.write_bytes(raw)
    scope["inventory_sha256"] = _hash(raw)

    with pytest.raises(ValueError, match="role ledger"):
        verify(**scope)


def test_public_capture_seen_by_author_counts_as_exposure(verify, tmp_path):
    scope = _proof(tmp_path, parent_actor="mac", source_capture=b"<p>red&#10;blue</p>")
    assert verify(**scope, capture_directory=tmp_path / "captured") is False


def test_prior_author_response_in_conversation_history_counts_as_exposure(verify, tmp_path):
    scope = _proof(tmp_path, parent_actor="mac", earlier_response=json.dumps({"example": "red\nblue"}))
    assert verify(**scope) is False


def test_author_public_capture_without_exact_raw_bytes_blocks_credit(verify, tmp_path):
    scope = _proof(tmp_path, parent_actor="mac", source_capture=b"<p>red&#10;blue</p>", retain_source=False)
    with pytest.raises(ValueError, match="raw capture"):
        verify(**scope)


def test_raw_public_capture_without_original_charset_blocks_credit(verify, tmp_path):
    raw = "<p>日本語</p>".encode("iso2022_jp")
    scope = _proof(tmp_path, parent_actor="mac", source_capture=raw, source_charset=None)
    scope["challenge"]["actions"][0]["value"] = "日本語"
    with pytest.raises(ValueError, match="charset"):
        verify(**scope, capture_directory=tmp_path / "captured")


@pytest.mark.parametrize("visible,expected", [(True, False), (False, True)])
def test_native_rendered_excerpt_controls_author_exposure(verify, tmp_path, visible, expected):
    text = "日本語" if visible else "another projected source"
    raw = "<p>日本語</p>".encode("iso2022_jp")
    scope = _proof(tmp_path, parent_actor="mac", source_capture=raw, source_charset=None,
                   retain_source=False, rendered_excerpt=text.encode())
    scope["challenge"]["actions"][0]["value"] = "日本語"
    assert verify(**scope, excerpt_directory=tmp_path / "excerpts") is expected


def test_missing_rendered_excerpt_blocks_credit_even_with_original_raw(verify, tmp_path):
    scope = _proof(tmp_path, parent_actor="mac", source_capture=b"<p>Different</p>",
                   rendered_excerpt=b"Different", retain_excerpt=False)
    with pytest.raises(ValueError, match="rendered excerpt"):
        verify(**scope, capture_directory=tmp_path / "captured", excerpt_directory=tmp_path / "excerpts")


@pytest.mark.parametrize("encoded_leak", [False, True])
def test_both_sealed_text_files_must_remain_unseen(verify_file, tmp_path, encoded_leak):
    inputs = (b"red\nblue", b"green-orange")
    rendered = b64encode(inputs[1]).decode() if encoded_leak else ""
    scope = _proof(tmp_path, page=f'<textarea data-example="{rendered}"></textarea>')
    del scope["challenge"]
    assert verify_file(**scope, sealed_inputs=inputs) is not encoded_leak


@pytest.mark.parametrize("damage", ["role_ledger_missing", "role_ledger_changed",
                                   "author_receipt_missing", "signed_bytes_changed"])
def test_missing_or_changed_custody_blocks_credit(verify, tmp_path, damage):
    scope = _proof(tmp_path)
    role = scope["archive_root"] / "A.round-0" / "mission.sqlite"
    if damage == "role_ledger_missing":
        role.unlink()
    elif damage == "role_ledger_changed":
        role.write_bytes(role.read_bytes() + b"changed")
    elif damage == "author_receipt_missing":
        next((scope["archive_root"] / "A" / "receipts").glob("*.json")).unlink()
    else:
        scope["approved_bytes"] += b"changed"

    with pytest.raises(ValueError):
        verify(**scope)
