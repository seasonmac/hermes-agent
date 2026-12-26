"""Read-only author-exposure checks for an independently verified private release."""

from base64 import b64encode
from contextlib import ExitStack, closing
from functools import partial
from hashlib import sha256
from html import unescape
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from unicodedata import normalize


def _pinned_bytes(path, pin):
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing original field scoring evidence")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("field scoring evidence differs from its seal")
    return raw


def _ledger(root, name, inventory, stack):
    relative = PurePosixPath(name)
    path = root / relative
    if (relative.as_posix() != name or relative.is_absolute() or ".." in relative.parts
            or not path.resolve().is_relative_to(root)):
        raise ValueError("field scoring ledger is outside the original Mission archive")
    raw = _pinned_bytes(path, inventory[name])
    db = stack.enter_context(closing(sqlite3.connect(":memory:")))
    db.deserialize(raw)
    db.execute("PRAGMA query_only = ON")
    return db


def _window_ledgers(root, inventory, mission):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", mission):
        raise ValueError("invalid field Mission identity")
    window_paths = [root / mission, *root.glob(mission + ".*")]
    actual = {path.relative_to(root).as_posix() for window_path in window_paths
              for path in window_path.rglob("mission.sqlite")}
    recorded = {name for name in inventory if PurePosixPath(name).name == "mission.sqlite"}
    if mission + "/mission.sqlite" not in actual or recorded != actual:
        raise ValueError("original field inventory differs from the window's role ledgers")
    return recorded


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _text(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def _operands(challenge):
    return [
        step["value"] for step in challenge["actions"] if step["op"] in ("fill", "select")
        and isinstance(step.get("value"), str) and _text(step["value"])
    ]


def _unseen(value, corpus):
    spellings = {_text(value), _text(json.dumps(value, ensure_ascii=False)[1:-1]),
                 _text(json.dumps(value, ensure_ascii=True)[1:-1])}
    return not any(spelling in visible for spelling in spellings for visible in corpus)


def _private_annex(directory):
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("expected an owner-private rendered excerpt annex")


def _rendered_excerpt(cap, excerpt_directory, attempt_excerpts, char_limit, retrieve):
    ref = cap["rendered_excerpt"]
    if not isinstance(ref, dict) or set(ref) != {"sha256", "bytes", "path"}:
        raise ValueError("invalid author rendered excerpt witness")
    pin, length = ref["sha256"], ref["bytes"]
    if (not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin)
            or type(length) is not int or not 0 <= length <= char_limit * 4
            or ref["path"] != str(attempt_excerpts / pin) or excerpt_directory is None):
        raise ValueError("invalid or unavailable author rendered excerpt witness")
    path = Path(excerpt_directory) / pin
    if retrieve is not None and not os.path.lexists(path):
        if os.path.lexists(path.parent):
            _private_annex(path.parent)
        retrieve(path, char_limit)
    try:
        _private_annex(path.parent)
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o400 or info.st_size != length):
                raise ValueError("missing sealed author rendered excerpt")
            raw = file.read(length + 1)
    except OSError as error:
        raise ValueError("missing sealed author rendered excerpt") from error
    if len(raw) != length or sha256(raw).hexdigest() != pin:
        raise ValueError("archived author rendered excerpt differs from its native witness")
    text = raw.decode("utf-8")
    if len(text) > char_limit:
        raise ValueError("archived author rendered excerpt exceeds its native text bound")
    return text


def _capture_text(cap, db, capture_directory, excerpt_directory, attempt_excerpts, char_limit, retrieve):
    from private_parent_sources import source_view

    pin = cap.get("sha256")
    if pin is None and cap.get("error") and "status" not in cap:
        return []
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise ValueError("author receipt is missing an exact raw capture digest")
    if "rendered_excerpt" in cap:
        return [_rendered_excerpt(cap, excerpt_directory, attempt_excerpts, char_limit, retrieve)]
    if cap.get("charset") not in ("utf-8", "utf8"):
        raise ValueError("author capture lacks the original UTF-8 charset witness")
    row = None
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='native_review_sources'").fetchone():
        row = db.execute("SELECT bytes FROM native_review_sources WHERE sha256=?", (pin,)).fetchone()
    if row is not None:
        raw = row[0]
    elif capture_directory is not None:
        raw = _pinned_bytes(Path(capture_directory) / pin, pin)
    else:
        raise ValueError("author receipt is missing the original raw capture")
    if (not isinstance(raw, bytes) or sha256(raw).hexdigest() != pin
            or type(cap.get("bytes")) is not int or len(raw) != cap["bytes"]):
        raise ValueError("author raw capture differs from its native receipt")
    original = raw.decode("utf-8")
    view, _ = source_view(cap, raw)
    try:
        fields = list(_strings(json.loads(original)))
    except json.JSONDecodeError:
        fields = []
    return [original, view, unescape(original), unescape(view), *fields]


def _author_text(db, developer, root, name, inventory, capture_directory, excerpt_directory,
                 observe_excerpt):
    from collab_runtime.store import digest
    import native_mission_worker as source_worker
    from private_mission import development_payload
    from private_mission_transport import validate_receipt

    folder = PurePosixPath(name).parent
    rows = db.execute(
        """SELECT a.mission,a.id,a.binding,a.step,a.payload,a.payload_hash,a.native_id,b.node,b.native_target
           FROM attempts a JOIN bindings b ON b.id=a.binding WHERE b.agent=?""", (developer,),
    ).fetchall()
    if not rows:
        return
    config_name = (folder / "contract.json").as_posix()
    config = json.loads(_pinned_bytes(root / config_name, inventory[config_name]))
    for mission, attempt, binding, step, raw, payload_sha256, native_id, node, session in rows:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or digest(payload) != payload_sha256:
            raise ValueError("author-visible packet differs from the original attempt")
        build = db.execute("SELECT 1 FROM native_development_attempts WHERE mission=? AND attempt=?",
                           (mission, attempt)).fetchone()
        public = (step == "proposal" or step == "plan" and config.get("planner_research") is True
                  or step == "proposal-revision" and payload.get("revision_reason") == "missing_proposer_captures")
        mode = "public_research" if public else "closed"
        route = config["nodes"][node]
        if not public:
            route = {**route, **config.get("closed_nodes", {}).get(node, {})}
        packet = {"mission": mission, "attempt": attempt, "binding": binding,
                  "payload": development_payload(payload, config) if build else payload}
        receipt_name = (folder / "receipts" / (digest(attempt) + ".json")).as_posix()
        receipt = json.loads(_pinned_bytes(root / receipt_name, inventory[receipt_name]))
        validate_receipt(route, packet, receipt)
        captures = receipt["captures"]
        if (not native_id or receipt["native_id"] != native_id or receipt["mode"] != mode
                or not build and receipt["session_id"] != session
                or receipt["fingerprint"] != digest([packet, mode])
                or receipt["status"] not in ("completed", "failed")
                or not isinstance(captures, list) or (not public and captures)):
            raise ValueError("author receipt differs from the original role and packet")
        yield from _strings(packet["payload"])
        for turn in receipt["turns"]:
            yield from _strings(turn.get("response"))
        if any(cap.get("sha256") and "rendered_excerpt" not in cap for cap in captures) and (
            sha256(Path(source_worker.__file__).read_bytes()).hexdigest() != route["sha256"]
        ):
            raise ValueError("archived source renderer differs from the original native worker")
        attempt_excerpts = None
        if any("rendered_excerpt" in cap for cap in captures):
            attempt_excerpts = PurePosixPath(route["state"]) / digest([mission, attempt]) / "excerpts"
        for cap in captures:
            yield from _strings(cap)
            limit = (source_worker.INDEX_VIEW_CHARS if cap.get("presentation") in source_worker.INDEX_VIEW_RENDERERS
                     else 2400)
            retrieve = None if observe_excerpt is None else partial(observe_excerpt, node, route, packet, cap, receipt)
            yield from _capture_text(cap, db, capture_directory, excerpt_directory, attempt_excerpts, limit, retrieve)


def _archive_corpus(archive_root, inventory_path, *, inventory_sha256, window_mission,
                    candidate_ledger, child, package_sha256, artifact_sha256, approved_bytes,
                    capture_directory=None, excerpt_directory=None, _observe_excerpt=None):
    """Load the author-visible text from a signed bundle and its original Mission archive.

    `archive_root` is the owner-private `private-runs/` directory and
    `inventory_path` is the original per-window `private-run-contents.json`
    path-to-digest mapping. `candidate_ledger` is relative to `archive_root`.
    Pass its independently retained SHA-256 from the masked `tree_sha256`
    field. The masked counts file itself does not contain the source inventory.
    Before sealing the archive, an authorized observer can copy rendered
    author excerpts through `Route.capture_excerpt(packet, cap, receipt=...)`.
    Seal them as owner-private, read-only files named by their SHA-256 in
    `excerpt_directory`. The matching digest and length come from the
    original sealed worker receipt. A prior receipt that records its charset
    can use exact raw bytes from `Route.capture` in `capture_directory`.
    The 67708046 worker retained neither witness, so raw bytes alone cannot
    establish unseen input after that author's source-bearing public read.
    """
    from private_browser_file_case import sealed_candidate_html

    try:
        root = Path(archive_root).resolve(strict=True)
        inventory = json.loads(_pinned_bytes(Path(inventory_path), inventory_sha256))
        ledgers = _window_ledgers(root, inventory, window_mission)
        if candidate_ledger not in ledgers:
            raise ValueError("missing original candidate ledger")
        html = sealed_candidate_html(approved_bytes, package_sha256, artifact_sha256).decode("utf-8")
        corpus = {_text(unescape(html)), _text(html)}
        with ExitStack() as stack:
            db = _ledger(root, candidate_ledger, inventory, stack)
            developer, bound_author, bundle = db.execute(
                """SELECT c.developer,b.agent,c.bundle FROM release_candidates c
                   JOIN native_development_attempts d ON d.mission=c.mission AND d.attempt=c.attempt
                   JOIN attempts a ON a.mission=d.mission AND a.id=d.attempt
                   JOIN bindings b ON b.id=a.binding
                   WHERE c.mission=? AND c.sha256=? AND a.state='completed' AND a.native_id IS NOT NULL
                     AND NOT a.disposed AND NOT a.cancel_requested""",
                (child, package_sha256),
            ).fetchone()
            if not developer or developer != bound_author or bundle != approved_bytes:
                raise ValueError("signed package differs from the original development custody")
            for name in sorted(ledgers):
                roles = db if name == candidate_ledger else _ledger(root, name, inventory, stack)
                corpus.update(_text(value) for value in
                              _author_text(roles, developer, root, name, inventory, capture_directory,
                                           excerpt_directory, _observe_excerpt))
        return corpus
    except (OSError, sqlite3.Error, KeyError, TypeError, AttributeError) as error:
        raise ValueError("missing or invalid original field scoring custody") from error


def verify_dom_unseen(archive_root, inventory_path, *, challenge, **custody):
    """Check the verified challenge's inner actions after native release and signature verification.

    Seal the original archive before calling this in `hidden_proof.check_dom`
    and only emit credit after this check. See `_archive_corpus` for the inputs.
    """
    corpus = _archive_corpus(archive_root, inventory_path, **custody)
    return any(_unseen(value, corpus) for value in _operands(challenge))


def verify_text_file_unseen(archive_root, inventory_path, *, sealed_inputs, **custody):
    """Check both original bytes from the selected condition's authenticated `_sealed_cases`.

    Call in `hidden_proof.check_file` after the original file QA, signature,
    and per-case input/output bindings have been verified for this same package.
    """
    fixtures = tuple(sealed_inputs)
    if (len(fixtures) != 2 or any(not isinstance(raw, bytes) or not raw for raw in fixtures)
            or fixtures[0] == fixtures[1]):
        raise ValueError("expected the two distinct original text fixtures")
    corpus = _archive_corpus(archive_root, inventory_path, **custody)
    for raw in fixtures:
        decoded = raw.decode("utf-8")
        if not _text(decoded) or not all(_unseen(value, corpus) for value in
                                         (decoded, b64encode(raw).decode("ascii"), raw.hex())):
            return False
    return True


def _seal_excerpt(path, raw, witness, char_limit):
    if (not isinstance(raw, bytes) or len(raw) != witness["bytes"]
            or sha256(raw).hexdigest() != witness["sha256"] or len(raw.decode("utf-8")) > char_limit):
        raise ValueError("observed rendered excerpt differs from its original receipt")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _private_annex(path.parent)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        scratch = Path(file.name)
        try:
            file.write(raw)
            file.flush()
            os.fchmod(file.fileno(), 0o400)
            os.fsync(file.fileno())
            try:
                os.link(scratch, path)
            except FileExistsError:
                pass
        finally:
            scratch.unlink()


def capture_and_score(archive_root, inventory_path, *, authorized_routes, excerpt_directory,
                      challenge=None, sealed_inputs=None, **custody):
    """Score one signed release after sealing the original author's missing excerpts.

    Call after the release, signature and per-case evidence checks and after sealing
    the original window inventory. Supply only already-authorized Route instances
    keyed by their original binding node. Existing sealed files are checked locally.
    The result is the same DOM or text-file unseen-input Boolean as offline replay.
    """
    from private_mission_transport import Route

    if (challenge is None) == (sealed_inputs is None):
        raise ValueError("select one independently accepted field scoring case")

    def observe(node, original_route, packet, source, receipt, path, char_limit):
        route = authorized_routes.get(node)
        if not isinstance(route, Route) or route.config != original_route:
            raise ValueError("excerpt capture requires the authorized original route")
        raw = route.capture_excerpt(packet, source, receipt=receipt)
        _seal_excerpt(path, raw, source["rendered_excerpt"], char_limit)

    if challenge is not None:
        return verify_dom_unseen(archive_root, inventory_path, challenge=challenge,
                                 excerpt_directory=excerpt_directory, _observe_excerpt=observe, **custody)
    return verify_text_file_unseen(archive_root, inventory_path, sealed_inputs=sealed_inputs,
                                   excerpt_directory=excerpt_directory, _observe_excerpt=observe, **custody)
