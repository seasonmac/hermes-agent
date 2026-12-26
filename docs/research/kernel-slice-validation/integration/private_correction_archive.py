"""Verify private correction receipts by content, or export a movable, private evidence directory."""

import argparse
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from zipfile import ZipFile

from collab_runtime.native_review import _terminal
from collab_runtime.store import digest, one
from private_mission import store
from private_mission_observation import usage_summary


def checked(root, path, checksum, label):
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(label + " is outside the evidence archive")
    data = path.read_bytes()
    if sha256(data).hexdigest() != checksum:
        raise ValueError(label + " digest mismatch")
    return data


def portable_proof(root, checksum, indexed):
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("invalid evidence digest")
    path = next(root.rglob(checksum + ".json"), None)
    if path is None:
        raise ValueError("missing portable browser proof")
    proof = json.loads(checked(root, path, checksum, "browser proof"))
    indexed[checksum] = path.relative_to(root).as_posix()
    for shot in proof.get("screenshots", []):
        key = shot["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("invalid screenshot digest")
        image = path.parent / (key + ".png")
        if len(checked(root, image, key, "screenshot")) != shot["bytes"]:
            raise ValueError("screenshot length mismatch")
        indexed[key] = image.relative_to(root).as_posix()
    return proof


def _candidate(root, db, record, index):
    from private_correction_stage import review_evidence

    candidate, decision = record["candidate"], record["native_release"]
    mission, key, html = (
        record["mission"],
        candidate["sha256"],
        candidate["artifact_sha256"],
    )
    row = one(
        db,
        "SELECT bundle,attempt FROM release_candidates WHERE mission=? AND sha256=?",
        (mission, key),
    )
    package = checked(root, root / "packages" / (key + ".zip"), key, "package")
    if row["bundle"] != package or row["attempt"] != record["build_attempt"]:
        raise ValueError("candidate does not match ledger")
    with ZipFile(BytesIO(package)) as bundle:
        if sha256(bundle.read("index.html")).hexdigest() != html or bundle.testzip():
            raise ValueError("package artifact mismatch")
    native, reply, payload = _terminal(db, mission, decision["attempt"])
    if (
        reply != {k: decision[k] for k in ("candidate_sha256", "reason", "verdict")}
        or native["native_id"] != decision["native_id"]
        or key != reply["candidate_sha256"]
    ):
        raise ValueError("release vote does not match the native turn")
    smoke, regression, peer = (
        record[k] for k in ("smoke", "frozen_regression", "independent_peer")
    )
    if review_evidence(smoke, regression, peer) != payload["browser_evidence"]:
        raise ValueError("release evidence does not match native reviewer input")
    leaves = [smoke, regression] + [
        case["browser_evidence"] for case in peer.get("cases", [])
    ]
    for leaf in leaves:
        proof = portable_proof(root, leaf["receipt_sha256"], index)
        if (
            proof
            != {
                k: v
                for k, v in leaf.items()
                if k not in ("receipt_path", "receipt_sha256")
            }
            or proof["artifact_sha256"] != html
        ):
            raise ValueError(
                "browser receipt differs from the reviewed bytes or report"
            )
    for item in regression["checks"] + regression["peer"]["segments"]:
        if "receipt_sha256" in item:
            proof = portable_proof(root, item["receipt_sha256"], index)
            if (
                proof["artifact_sha256"] != html
                or proof["suite_sha256"] != regression["suite_sha256"]
            ):
                raise ValueError(
                    "regression child belongs to a different suite or artifact"
                )
    accepted = db.execute(
        "SELECT decision FROM release_acceptance WHERE candidate=?", (key,)
    ).fetchone()
    if (json.loads(accepted[0]) if accepted else None) != record["release_acceptance"]:
        raise ValueError("private acceptance differs from ledger")
    ready = (
        smoke["status"] == "passed"
        and regression["passed"]
        and peer["status"] == "passed"
        and reply["verdict"] == "PASS"
        and accepted is not None
    )
    if record["private_ready"] != ready:
        raise ValueError("private readiness differs from verification")
    failures = []
    for case in peer.get("cases", []):
        test = case["browser_evidence"]
        if test["status"] == "failed" and test["steps"]:
            last = test["steps"][-1]
            failures.append(
                dict(
                    inputs=[
                        step.get("value", "")[:128]
                        for step in case["steps"]
                        if step["op"] == "fill"
                    ],
                    expected=last["step"],
                    observed=(last.get("observed") or {}).get("text", "")[:256],
                    receipt_sha256=test["receipt_sha256"],
                )
            )
    return dict(
        package_sha256=key,
        html_sha256=html,
        independent_failures=failures,
        smoke=smoke["status"],
        frozen_passed=regression["passed"],
        frozen_checks=len(regression["checks"]),
        frozen_checks_passed=sum(c["passed"] for c in regression["checks"]),
        independent_browser=peer["status"],
        independent_cases=len(peer.get("cases", [])),
        independent_passed=sum(
            c["browser_evidence"]["status"] == "passed" for c in peer.get("cases", [])
        ),
        native_release=reply["verdict"],
        private_ready=ready,
        release_blocked=record["release_blocked"],
    )


def audit(root):
    root = root.resolve(strict=True)
    current = json.loads((root / "engineering-result.json").read_bytes())
    mission = current["mission"]
    if not current.get("candidate"):
        raise ValueError("no terminal candidate result to export")
    indexed = {}
    with closing(
        sqlite3.connect(
            (root / "mission.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True
        )
    ) as db:
        db.row_factory = sqlite3.Row
        budget = one(db, "SELECT budget FROM missions WHERE id=?", (mission,))[0]
        receipts = []
        for row in db.execute(
            "SELECT id,native_id,state FROM attempts WHERE mission=? ORDER BY rowid",
            (mission,),
        ):
            receipt = json.loads(
                (root / "receipts" / (digest(row["id"]) + ".json")).read_bytes()
            )
            if (
                receipt["attempt"] != row["id"]
                or receipt["status"] != row["state"]
                or receipt["native_id"] != row["native_id"]
                or receipt["turns"][-1]["turn_id"] != row["native_id"]
                or receipt["final_response"] != receipt["turns"][-1]["response"]
            ):
                raise ValueError("native terminal receipt conflict")
            receipts.append(receipt)
        first = json.loads((root / "candidate-1.json").read_bytes())
        records = [_candidate(root, db, first, indexed)]
        if first["candidate"]["sha256"] != current["candidate"]["sha256"]:
            records.append(_candidate(root, db, current, indexed))
        elif current != first:
            raise ValueError("initial and terminal result conflict")
        counts = {
            table: db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in (
                "native_review_starts",
                "native_review_repairs",
                "release_acceptance",
                "release_authorizations",
                "release_intents",
            )
        }
    summary = dict(
        mission=mission,
        scope="private engineering correction",
        stage_budget=budget,
        native_attempts=len(receipts),
        provider_requests=sum(len(r.get("provider_requests", [])) for r in receipts),
        usage=usage_summary(receipts),
        counts=counts,
        candidates=records,
    )
    return summary, indexed


def archive(root, destination):
    root, destination = root.resolve(strict=True), destination.resolve()
    if destination.is_relative_to(root) or destination.exists():
        raise ValueError(
            "choose a new private archive directory outside the live state"
        )
    audit(root)
    with tempfile.TemporaryDirectory(
        dir=destination.parent, prefix=".correction-"
    ) as tmp:
        stage = Path(tmp) / "export"
        stage.mkdir(mode=0o700)
        for name in (
            "authorization.json",
            "contract.json",
            "frozen-qa.json",
            "mission.sqlite",
            "development.json",
            "candidate-1.json",
            "engineering-result.json",
            "packages",
            "artifacts",
            "regression",
            "peer-browser",
            "browser-drivers",
            "receipts",
        ):
            path = root / name
            if (
                path.is_symlink()
                or path.is_dir()
                and any(p.is_symlink() for p in path.rglob("*"))
            ):
                raise ValueError("symlink in source archive")
            if path.is_dir():
                shutil.copytree(path, stage / name)
            else:
                shutil.copyfile(path, stage / name)
        shutil.copyfile(stage / "mission.sqlite", stage / "ledger.sqlite")
        summary, indexed = audit(stage)
        delivery = stage / "delivery"
        delivery.mkdir()
        key = summary["candidates"][-1]["package_sha256"]
        shutil.copyfile(stage / "packages" / (key + ".zip"), delivery / "candidate.zip")
        with ZipFile(delivery / "candidate.zip") as package:
            for name in (
                "index.html",
                "manifest.json",
                "release-notes.md",
                "announcement.md",
            ):
                (delivery / name).write_bytes(package.read(name))
        store(stage / "index.json", summary)
        store(stage / "portable-browser-index.json", indexed)
        manifest = {
            p.relative_to(stage).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in sorted(stage.rglob("*"))
            if p.is_file()
        }
        store(stage / "file-sha256.json", manifest)
        stage.rename(destination)
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.export:
        summary = archive(args.state, args.export)
    else:
        summary, _ = audit(args.state)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
