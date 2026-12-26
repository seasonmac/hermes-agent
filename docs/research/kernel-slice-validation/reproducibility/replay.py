"""Replay original authenticated private Missions with a sealed release and private evidence."""

import argparse
import builtins
from contextlib import closing
import hashlib
import io
import importlib.util
import socket
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
from urllib.parse import unquote, urlsplit
from unittest.mock import patch


def need(check, description):
    if not check:
        raise ValueError(description)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(obj):
    return sha(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode())


def tree(path):
    files = {}
    for member in sorted(path.rglob("*")):
        need(not member.is_symlink(), "linked input")
        if member.is_file():
            files[member.relative_to(path).as_posix()] = sha(member.read_bytes())
    return files


def guard(fixture, index, bundle, work):
    """Resolve historical path identities at the I/O boundary, preserving content and hashed JSON."""
    original_state = Path(index["original_state"])
    need(original_state.is_absolute() and len(original_state.parts)>2, "invalid source mapping")
    original_database = Path(index["original_database"])
    allowed = (bundle, fixture, work, Path(sysconfig.get_path("stdlib")).resolve(),
               Path(sysconfig.get_path("platstdlib")).resolve(), Path(sysconfig.get_path("purelib")).resolve(),
               Path(sysconfig.get_path("platlib")).resolve())
    real_stat = os.stat
    real_io = io.open
    real_builtin = builtins.open
    real_connect = sqlite3.connect
    forbidden = []

    def mapped(name):
        if isinstance(name, int):
            return name
        path = Path(os.fsdecode(name))
        if path == original_database:
            return fixture / "shared.sqlite"
        if path.is_relative_to(original_state):
            return fixture / "states" / path.relative_to(original_state)
        return name

    def connect(name, *args, **kw):
        if name == ":memory:":
            return real_connect(name, *args, **kw)
        name = os.fsdecode(name)
        is_uri = name.startswith("file:")
        path = Path(os.path.abspath(mapped(unquote(urlsplit(name).path) if is_uri else name)))
        if path.is_relative_to(fixture):
            need(is_uri and "mode=ro" in urlsplit(name).query.split("&"), "writable fixture database open")
            return real_connect(path.as_uri()+"?mode=ro&immutable=1", *args, **kw)
        need(path.is_relative_to(work), "unmapped database path")
        return real_connect(name, *args, **kw)

    def block(event):
        forbidden.append(event)
        raise RuntimeError("offline replay denied " + event)

    def audit(event, args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.posix_spawn", "os.fork")) or event in (
            "os.system", "os.kill", "os.link", "os.symlink", "sqlite3.enable_load_extension", "sqlite3.load_extension"
        ):
            block(event)
        if event == "open" and not isinstance(args[0], int):
            path = Path(os.path.abspath(os.fsdecode(args[0])))
            flags = args[2]
            writes = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if not any(path.is_relative_to(root) for root in ((work,) if writes else allowed)):
                block("write outside scratch" if writes else "read outside frozen inputs")
        if event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.rename", "os.truncate"}:
            paths = args[:2] if event == "os.rename" else args[:1]
            for name in paths:
                if not isinstance(name, int):
                    path = Path(os.fsdecode(name))
                    if ".." in path.parts or (path.is_absolute() and not path.is_relative_to(work)):
                        block("filesystem mutation outside scratch")

    os.stat = lambda path, *a, **kw: real_stat(mapped(path), *a, **kw)
    io.open = lambda path, *a, **kw: real_io(mapped(path), *a, **kw)
    builtins.open = lambda path, *a, **kw: real_builtin(mapped(path), *a, **kw)
    # Path.resolve is also used to serialize evidence identity. The fixture rejects all linked entries.
    real_resolve = Path.resolve
    def resolve(path, *a, **kw):
        return path if path.is_relative_to(original_state) or path == original_database else real_resolve(path, *a, **kw)
    Path.resolve = resolve
    sqlite3.connect = connect
    sys.addaudithook(audit)
    return forbidden


def blocked(config, policy, gateway, mid, work):
    from collab_runtime.store import digest as ledger_digest
    from private_feishu_service import PrivateBridge

    class EndTick(BaseException):
        pass

    def disabled(*args, **kw):
        raise RuntimeError("suspended Mission dispatched work")

    with tempfile.TemporaryDirectory(dir=work) as folder:
        local = Path(folder)
        replica = local / "shared.sqlite"
        with closing(sqlite3.connect(Path(config["database"]).as_uri()+"?mode=ro", uri=True)) as src, closing(sqlite3.connect(replica)) as dest:
            src.backup(dest)
            trigger, contract, failures, retry, completion, reply = dest.execute(
                "SELECT trigger,contract,failures,retry_at,completion,reply_id FROM private_group_jobs WHERE mission=?", (mid,)
            ).fetchone()
            need(failures > 0 and (retry, completion, reply) == (-1, None, None), "unexpected suspended state")
            dest.execute("UPDATE private_group_storage SET directory=? WHERE mission=?", (str(local/"frozen"), mid))
            dest.commit()
        with closing(sqlite3.connect(gateway.as_uri()+"?mode=ro", uri=True)) as db:
            packet, envelope, nonce = db.execute("SELECT packet,envelope,nonce FROM observed WHERE trigger=?", (trigger,)).fetchone()
            packet, envelope = json.loads(packet), json.loads(envelope)
            seed_origin = "human_operator" if packet["sender_type"] == "user" else "prepared_peer"
            need(packet["message_id"] == envelope["event"]["message"]["message_id"] == trigger, "suspended callback mismatch")
        template = local / "contract.json"
        template.write_text(contract)
        template.chmod(0o600)
        bridge = PrivateBridge(dict(config, database=str(replica)), dict(policy, state_root=str(local/"queue"), template=str(template)))
        def state():
            with closing(sqlite3.connect(replica)) as db:
                return digest(list(db.iterdump()))
        before = state()
        with patch.object(bridge, "process", disabled), patch.object(bridge.wake, "wait", side_effect=EndTick) as tick:
            first = bridge.inbound(config["lead"], dict(packet, delivery_nonce=nonce, directed_output_safe=True))
            second = bridge.inbound(config["lead"], dict(packet, delivery_nonce=ledger_digest([mid,"duplicate"]), directed_output_safe=True))
            need(first == dict(action="private_queued", mission_id=mid) and second == dict(action="ignore"), "suspended replay differs")
            try:
                bridge.serve_jobs(disabled)
            except EndTick:
                pass
            tick.assert_called_once()
        need(before == state() and not (local/"frozen").exists(), "suspended replay changed state")
        return dict(controller_failures=failures, seed_origin=seed_origin, same_sql_dump=True, final_group_replies=0,
                    same_nonce=first["action"], fresh_nonce=second["action"], dispatcher_ticks=1)


def run(bundle, fixture, index, reference, work):
    sys.path.insert(0, str(bundle))
    # Load the report-only helper before restricting file access to release, fixture and scratch.
    spec = importlib.util.spec_from_file_location("replay_scorecard", Path(__file__).with_name("replay_scorecard.py"))
    scores = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scores)
    forbidden = guard(fixture, index, bundle, work)
    probes = [
        ("socket.__new__", lambda: socket.socket()),
        ("subprocess.Popen", lambda: subprocess.run([sys.executable, "-V"], check=True)),
        ("read outside frozen inputs", lambda: (work.parent / "replay-isolation-canary").read_bytes()),
    ]
    for expected_event, probe in probes:
        try:
            probe()
        except RuntimeError:
            need(forbidden == [expected_event], "unexpected isolation probe failure")
            forbidden.clear()
        else:
            raise RuntimeError("isolation probe unexpectedly succeeded")
    import private_feishu_observation as observation
    result = {}
    scorecards = {}
    gateway = fixture / "gateway.sqlite"
    shared = fixture / "shared.sqlite"
    with closing(sqlite3.connect(shared.as_uri()+"?mode=ro", uri=True)) as db:
        lead, nodes = json.loads(db.execute("SELECT scope FROM feishu_binding").fetchone()[0])
        archived = dict(db.execute("SELECT mission,reply_id FROM private_group_jobs"))
        need(set(archived) == set(reference["settled_report_sha256"]) | set(reference["suspended_missions"]), "Mission set differs")
        for node in nodes.values():
            node["token"] = secrets.token_hex(32)
        config = dict(lead=lead, nodes=nodes, database=str(shared))
        policy = dict(mission_prefix="season-private-")
        for mid, expected in reference["settled_report_sha256"].items():
            exported = observation.export(config, policy, gateway, mid)
            need(digest(exported) == expected, "settled original receipt differs for " + mid)
            if mid == reference["latest_mission"]:
                native = reference["latest_native_readback"]
                need((mid, exported["group_trigger_sha256"], exported["final_group_reply_sha256"],
                      sha(exported["verified_group_result"].encode())) ==
                     (native["mission"], native["trigger"], native["reply"], native["body"]), "native readback differs")
            result[mid] = dict(terminal_report_sha256=expected, **exported["cold_replay"])
            scorecards[mid] = scores.summarize(db, fixture/"states", mid, reference, exported)
        for mid in reference["suspended_missions"]:
            result[mid] = blocked(config, policy, gateway, mid, work)
            scorecards[mid] = scores.summarize(db, fixture/"states", mid, reference)
            need(result[mid]["seed_origin"] == scorecards[mid]["seed_origin"], "suspended seed origin differs")
    need(not forbidden, "forbidden action observed")
    need(all(Path(m.__file__).is_relative_to(bundle) for name, m in sys.modules.items()
             if name.startswith(("private_", "collab_runtime"))), "ambient controller import")
    return dict(release_sha256=reference["release"], missions=result, original_mission_scorecards=scorecards,
                isolation_probes_blocked=[event for event,_ in probes], forbidden_events=forbidden)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("bundle", "fixture", "reference"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--fixture-sha256", required=True)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    bundle, fixture = args.bundle.resolve(), args.fixture.resolve()
    reference = json.loads(args.reference.read_bytes())
    raw = (fixture / "fixture.json").read_bytes()
    need(sha(raw) == args.fixture_sha256, "fixture seal mismatch")
    index = json.loads(raw)
    need(tree(fixture) == {**index["files"], "fixture.json": sha(raw)}, "private evidence inventory differs")
    inv = tree(bundle)
    release = hashlib.sha256(b"".join(k.encode()+b"\0"+bytes.fromhex(v) for k,v in sorted(inv.items()))).hexdigest()
    need(release == reference["release"], "release seal mismatch")
    if args.child:
        work = Path.cwd().resolve()
        need(Path(tempfile.gettempdir()).resolve() == work == Path.home().resolve()
             and work.stat().st_mode & 0o077 == 0 and not any(work.iterdir()), "child needs a fresh private HOME and TMPDIR")
        print(json.dumps(run(bundle, fixture, index, reference, work), ensure_ascii=False, sort_keys=True))
        return
    with tempfile.TemporaryDirectory(prefix="mission-replay-") as folder:
        work = Path(folder).resolve()
        args_list = ["--bundle", str(bundle), "--fixture", str(fixture), "--reference", str(args.reference.resolve()),
                     "--fixture-sha256", args.fixture_sha256, "--child"]
        report = subprocess.check_output([sys.executable,"-I","-B",str(Path(__file__).resolve()),*args_list],
                                         env=dict(HOME=str(work), TMPDIR=str(work), LC_ALL="C"), cwd=work)
    need(tree(fixture) == {**index["files"], "fixture.json": sha(raw)} and tree(bundle)==inv, "sealed files changed")
    print(json.dumps(dict(**json.loads(report), fixture_sha256=sha(raw), stable_input_files=len(index["files"]),
                          stable_release_files=len(inv)), ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
