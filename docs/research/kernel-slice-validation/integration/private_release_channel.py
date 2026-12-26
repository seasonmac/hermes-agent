"""Stage an independently reviewed HTML ZIP in a local, signed private channel."""
import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from collab_runtime.native_review import _terminal
from collab_runtime.store import canonical, digest
from private_mission_portfolio import bundle_check
from private_peer_preflight import current as current_candidate
from private_peer_preflight import read

MEMBERS = {"index.html", "manifest.json", "release-notes.md", "announcement.md"}
FORMAT = "hermes-private-static-zip-v1"


def fingerprint(data):
    return sha256(data).hexdigest()


def make_key(path):
    path = Path(path)
    key = Ed25519PrivateKey.generate()
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(key.private_bytes_raw())
    return key.public_key().public_bytes_raw().hex()


def _channel_directory(path):
    directory = Path(path)
    if not directory.is_absolute():
        raise ValueError("use an absolute staging directory")
    if directory.is_symlink() or (directory.exists() and (
            not directory.is_dir() or stat.S_IMODE(directory.stat().st_mode) & 0o077)):
        raise ValueError("staging directory must be owner-only")
    return directory


def check_config(config):
    if not isinstance(config, dict) or set(config) != {"directory", "signing_key"}:
        raise ValueError("expected private channel directory and signing_key")
    directory, key = Path(config["directory"]), Path(config["signing_key"])
    if not directory.is_absolute() or not key.is_absolute() or key.resolve().is_relative_to(directory.resolve()):
        raise ValueError("use absolute paths and a key outside the staging directory")
    if key.is_symlink() or not key.is_file() or stat.S_IMODE(key.stat().st_mode) & 0o077:
        raise ValueError("private signing key must be an owner-only regular file")
    return _channel_directory(directory), Ed25519PrivateKey.from_private_bytes(key.read_bytes())


def describe(raw, proof):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sorted(z.namelist()) != sorted(MEMBERS):
            raise ValueError("expected only the approved HTML, manifest, release notes and announcement")
        files = {name: z.read(name) for name in MEMBERS}
    manifest = json.loads(files["manifest.json"])
    if (not all(files.values()) or fingerprint(files["index.html"]) != manifest["artifact_sha256"]
            or not manifest.get("mission") or not manifest.get("revision")):
        raise ValueError("package content differs from its release manifest")
    return dict(format=FORMAT, product=manifest["mission"], revision=manifest["revision"],
                package_sha256=fingerprint(raw), members={n: fingerprint(b) for n, b in files.items()},
                acceptance=proof)


def verify_envelope(public_key_hex, envelope, raw):
    body = envelope["descriptor"]
    if body != describe(raw, body["acceptance"]):
        raise ValueError("signed package and material digests differ")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(
            bytes.fromhex(envelope["signature"]), canonical(body).encode())
    except InvalidSignature as exc:
        raise ValueError("private channel signature mismatch") from exc
    return body


def ro(state):
    return closing(sqlite3.connect((state / "mission.sqlite").as_uri() + "?mode=ro", uri=True))


def approved_package(state, pin):
    """Verify fresh approval before staging or consuming a private build."""
    if not isinstance(pin, str) or not re.fullmatch("[a-f0-9]{64}", pin):
        raise ValueError("invalid candidate checksum")
    state = Path(state).resolve(strict=True)
    config = read(state / "contract.json")
    with ro(state) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if config.get("scope") == "peer_expectation_review":
            result = read(state / "private-preflight.json")
            origin = config["peer_expectation_v1"]
            mark = db.execute("SELECT details FROM journal WHERE mission=? AND event='private_preflight_recorded' "
                              "AND subject=?", (config["mission"], pin)).fetchone()
            if (not mark or pin != origin["candidate_sha256"] or result["candidate_sha256"] != pin
                    or result["private_preflight"] != "PASS" or json.loads(mark[0])["result_sha256"] != digest(result)):
                raise ValueError("recorded independent private preflight PASS required")
            actor, vote, inputs = _terminal(db, config["mission"], result["native_final"]["attempt"])
            if (actor["agent"] != origin["reviewer"] or vote != result["native_final"]["reply"]
                    or vote["verdict"] != "PASS" or vote["candidate_sha256"] != pin
                    or actor["native_id"] != result["native_final"]["native_id"]
                    or inputs["candidate_sha256"] != pin or result["source"] != config["source"]):
                raise ValueError("private preflight differs from the frozen terminal vote")
            source = Path(config["source"]["source"])
            if digest(read(source / "contract.json")) != config["source"]["contract_sha256"]:
                raise ValueError("source mission contract changed")
            current_candidate(source, origin)
            current_candidate(Path(config["source"]["live_state"]), origin)
            proof = {"qa_mission": config["mission"], "qa_turn": actor["native_id"],
                     "qa_receipt_sha256": digest(result)}
        else:
            row = db.execute("SELECT mission FROM release_candidates WHERE sha256=?", (pin,)).fetchone()
            if not row:
                raise ValueError("unknown release candidate")
            child = row[0]
            if "challenge_stop" in config:
                from private_stop_challenge import adjudicate
                result = read(state / "challenge-result.json")
                if config["challenge_stop"]["child"] != child or adjudicate(state, config, result) != "accepted_private_package":
                    raise ValueError("independent challenge lacks an accepted private package")
            else:
                from private_mission_portfolio import audit
                outcome = audit(state)
                if not outcome or not any(c.get("package_sha256") == pin for c in outcome["children"]):
                    raise ValueError("completed parent return for the release required")
                result = json.loads(db.execute("SELECT result FROM private_child_assignments WHERE child=?", (child,)).fetchone()[0])
            if not bundle_check(state, db, child, result, require_peer=True,
                                require_coverage=config.get("private_acceptance_coverage_v1") is True):
                raise ValueError("current non-author QA acceptance required")
            proof = {"qa_mission": child, "qa_receipt_sha256": digest(result["release_acceptance"])}
            source = state
    raw = (source / "packages" / (pin + ".zip")).read_bytes()
    if fingerprint(raw) != pin:
        raise ValueError("private package bytes differ from the approved candidate")
    return raw, proof


class Channel:
    def __init__(self, config):
        self.directory, self.key = check_config(config)
        self.public = self.key.public_key().public_bytes_raw().hex()

    @contextmanager
    def transaction(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.directory / "channel.sqlite", timeout=30)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS signer (slot INTEGER PRIMARY KEY CHECK(slot=1), public TEXT)")
                db.execute("INSERT OR IGNORE INTO signer VALUES (1,?)", (self.public,))
                if db.execute("SELECT public FROM signer WHERE slot=1").fetchone()[0] != self.public:
                    raise ValueError("private staging signer changed")
                db.execute("CREATE TABLE IF NOT EXISTS releases "
                           "(pin TEXT PRIMARY KEY, product TEXT, prior TEXT, source TEXT, envelope TEXT, bundle BLOB)")
                db.execute("CREATE TABLE IF NOT EXISTS products (id TEXT PRIMARY KEY, active TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS events "
                           "(id TEXT PRIMARY KEY, action TEXT, receipt TEXT)")
                yield db

    def verified(self, row):
        envelope = json.loads(row["envelope"])
        raw, proof = approved_package(Path(row["source"]), row["pin"])
        desc = verify_envelope(self.public, envelope, row["bundle"])
        if desc["acceptance"] != proof or raw != row["bundle"]:
            raise ValueError("staged release no longer matches approved source")
        return envelope, raw

    def stage(self, state, pin):
        state = Path(state).resolve(strict=True)
        with self.transaction() as db:
            existing = db.execute("SELECT * FROM releases WHERE pin=?", (pin,)).fetchone()
            if existing:
                self.verified(existing)
                return json.loads(db.execute("SELECT receipt FROM events WHERE id=?", ("stage:" + pin,)).fetchone()[0])
            raw, proof = approved_package(state, pin)
            descriptor = describe(raw, proof)
            envelope = dict(descriptor=descriptor, signature=self.key.sign(canonical(descriptor).encode()).hex())
            product = descriptor["product"]
            old = db.execute("SELECT active FROM products WHERE id=?", (product,)).fetchone()
            prior = old[0] if old else None
            db.execute("INSERT INTO releases VALUES (?,?,?,?,?,?)", (pin, product, prior, str(state), canonical(envelope), raw))
            db.execute("INSERT INTO products VALUES (?,?) ON CONFLICT(id) DO UPDATE SET active=excluded.active", (product, pin))
            receipt = dict(action="private_stage", product=product, package_sha256=pin, prior=prior,
                           revision=descriptor["revision"], signature=envelope["signature"], public_key=self.public)
            db.execute("INSERT INTO events VALUES (?, 'stage', ?)", ("stage:" + pin, canonical(receipt)))
            return receipt

    def current(self, product):
        with self.transaction() as db:
            row = db.execute("SELECT r.* FROM releases r JOIN products p ON p.active=r.pin WHERE p.id=?", (product,)).fetchone()
            return self.verified(row) if row else None

    def rollback(self, pin, *, withdraw=False):
        with self.transaction() as db:
            event = "rollback:" + pin
            old = db.execute("SELECT receipt FROM events WHERE id=?", (event,)).fetchone()
            if old:
                receipt = json.loads(old[0])
                if withdraw and receipt["restored"] is not None:
                    raise ValueError("the rollback has already restored its previous release")
                return receipt
            row = db.execute("SELECT r.* FROM releases r JOIN products p ON p.active=r.pin WHERE r.pin=?", (pin,)).fetchone()
            if not row:
                raise ValueError("only an active release can be rolled back")
            prior = None if withdraw else row["prior"]
            if prior:
                self.verified(db.execute("SELECT * FROM releases WHERE pin=?", (prior,)).fetchone())
            db.execute("UPDATE products SET active=? WHERE id=?", (prior, row["product"]))
            receipt = dict(action="private_rollback", package_sha256=pin, restored=prior, product=row["product"])
            db.execute("INSERT INTO events VALUES (?, 'rollback', ?)", (event, canonical(receipt)))
            return receipt

    def feedback(self, pin, event_id, text):
        if not isinstance(event_id, str) or not 1 <= len(event_id) <= 256 or not text.strip() or len(text) > 8000:
            raise ValueError("a bounded feedback event id and nonempty text are required")
        with self.transaction() as db:
            row = db.execute("SELECT product FROM releases WHERE pin=?", (pin,)).fetchone()
            if not row:
                raise ValueError("feedback requires a staged candidate")
            receipt = dict(action="private_feedback", product=row[0], package_sha256=pin, event_id=event_id, text=text)
            key = "feedback:" + digest([row[0], event_id])
            old = db.execute("SELECT receipt FROM events WHERE id=?", (key,)).fetchone()
            if old and json.loads(old[0]) != receipt:
                raise ValueError("feedback event id already has different content")
            db.execute("INSERT OR IGNORE INTO events VALUES (?, 'feedback', ?)", (key, canonical(receipt)))
            return receipt

    def feedback_for(self, pin):
        with self.transaction() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT receipt FROM events WHERE action='feedback' AND json_extract(receipt,'$.package_sha256')=? "
                "ORDER BY rowid", (pin,))]


def handoff(config, state, observation):
    setting = config.get("private_release_channel")
    if setting is None:
        return observation
    channel = Channel(setting)
    ready = [(state, p["candidate"]["sha256"]) for p in observation["projects"]
             if (p.get("release_acceptance") or {}).get("verdict") == "PASS"]
    challenge = observation.get("stop_challenge", {})
    if challenge.get("status") == "accepted_private_package":
        ready.append((state.with_name(state.name + ".stop-review"), challenge["candidate"]))
    return dict(observation, private_staging=[channel.stage(source, pin) for source, pin in ready])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keygen").add_argument("key", type=Path)
    for action in ("validate", "stage", "rollback", "feedback", "list-feedback", "export"):
        p = commands.add_parser(action)
        p.add_argument("--directory", required=True, type=Path)
        p.add_argument("--key", required=True, type=Path)
        if action in ("stage", "rollback", "feedback", "list-feedback"):
            p.add_argument("--candidate", required=True)
        if action == "rollback":
            p.add_argument("--withdraw", action="store_true", help="withdraw without restoring a previous revision")
        if action == "stage":
            p.add_argument("--state", required=True, type=Path)
        if action == "feedback":
            p.add_argument("--event", required=True)
            p.add_argument("--text", required=True)
        if action == "export":
            p.add_argument("--product", required=True)
            p.add_argument("--output", required=True, type=Path)
    p = commands.add_parser("verify")
    p.add_argument("--bundle", required=True, type=Path)
    p.add_argument("--envelope", required=True, type=Path)
    p.add_argument("--public-key", required=True)
    args = parser.parse_args()
    if args.command == "keygen":
        return make_key(args.key)
    if args.command == "verify":
        return verify_envelope(args.public_key, read(args.envelope), args.bundle.read_bytes())
    channel = Channel(dict(directory=str(args.directory), signing_key=str(args.key)))
    if args.command == "validate":
        return {"public_key": channel.public}
    if args.command == "stage":
        return channel.stage(args.state, args.candidate)
    if args.command == "rollback":
        return channel.rollback(args.candidate, withdraw=args.withdraw)
    if args.command == "feedback":
        return channel.feedback(args.candidate, args.event, args.text)
    if args.command == "list-feedback":
        return channel.feedback_for(args.candidate)
    active = channel.current(args.product)
    if not active:
        raise ValueError("no current private release")
    envelope, raw = active
    # Export to a fresh directory so an interrupted export can never mix versions.
    args.output.mkdir(mode=0o700)
    (args.output / "bundle.zip").write_bytes(raw)
    (args.output / "envelope.json").write_text(canonical(envelope))
    return envelope["descriptor"]


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(main(), ensure_ascii=False))
