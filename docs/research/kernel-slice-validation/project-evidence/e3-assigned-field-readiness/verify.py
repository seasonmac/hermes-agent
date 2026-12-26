"""Offline E3 intake check. This command performs no retrieval, deployment or Mission operation."""
import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import runpy
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RELEASE = ROOT / "reproducibility/releases/67708046"
EARLIER = {
    "source-windows": "two-windows-20261122",
    "fresh-source-windows": "two-fresh-windows-20261122",
    "prospective-index-windows": "prospective-index-windows-20261122",
    "capability-filtered-2024-windows": "capability-filtered-2024-windows-20261123",
    "file-processing-windows": "file-processing-windows-20261123",
    "unseen-text-windows": "unseen-text-windows-20261123",
}


def pin(raw):
    return sha256(raw).hexdigest()


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def context():
    plan_file = HERE / "preregistration.json"
    raw = plan_file.read_bytes()
    require(not plan_file.stat().st_mode & 0o222, "writable preregistration")
    plan = json.loads(raw)
    known = {}
    for name, digest in plan["prior_seals"].items():
        evidence = (ROOT / name).read_bytes()
        require(pin(evidence) == digest, "prior cohort seal mismatch")
        known[name] = json.loads(evidence)
    require(len(known) == 14, "preregistered archives must include all six pairs and no-run evidence")
    return plan, pin(raw), known


def interval(url):
    endpoint = urlsplit(url)
    params = parse_qs(endpoint.query)
    if endpoint.netloc == "api.github.com":
        text = re.search(r"created:(\d{4}-\d\d-\d\d)\.\.(\d{4}-\d\d-\d\d)", params["q"][0])
        return tuple(date.fromisoformat(value) for value in text.groups())
    return tuple(datetime.fromtimestamp(int(params[k][0]), timezone.utc).date() for k in ("fromdate", "todate"))


def history(plan, known):
    excluded = set()
    prior_primary = set()
    earlier = {}
    for name, data in known.items():
        if name.endswith(("protocol.json", "prior-empty-window-sampling.json")):
            for row in data["windows"]:
                url = row["index"]
                host = urlsplit(url).netloc
                earlier.setdefault(host, []).append(interval(url))
        if name.endswith("membership.json"):
            prior_primary.update(data["prior_primary_sha256"])
            for row in data["windows"].values():
                excluded.update(row["members_sha256"])
    no_run = json.loads((ROOT / "unseen-text-windows/sampling.json").read_bytes())
    latest_sampling = ROOT / "unseen-text-windows/sampling.json"
    latest_protocol = known["unseen-text-windows/protocol.json"]
    require(pin(latest_sampling.read_bytes()) == latest_protocol["sampling_sha256"], "latest sampling seal mismatch")
    for row in no_run["previous_no_run"]["windows"].values():
        excluded.update(row["membership_sha256"])
    require(len(excluded) == 78, "prior population did not include 72 live and 6 no-run members")
    windows = plan["windows"]
    require([row["id"] for row in windows] == ["A", "B"], "unexpected precommitted pair")
    require(interval(windows[0]["index"])[1] < interval(windows[1]["index"])[0], "windows overlap in UTC")
    for row in windows:
        url = row["index"]
        start, end = interval(url)
        require((start.isoformat(), end.isoformat()) == (row["start_date"], row["end_date"]), "query dates differ")
        require(max(dates[1] for dates in earlier[urlsplit(url).netloc]) < start, "date overlaps earlier population")
    return excluded, prior_primary


def frozen_sources(plan):
    rebuild = RELEASE / "rebuild-proof.json"
    require(pin(rebuild.read_bytes()) == plan["candidate_rebuild_evidence_sha256"], "candidate proof digest differs")
    rebuilt = json.loads(rebuild.read_bytes())
    lock = json.loads((RELEASE / "source-lock.json").read_bytes())
    earlier_host = ROOT / "unseen-text-windows/field-evidence/seals.json"
    require(pin(earlier_host.read_bytes()) == plan["historical_route_example_sha256"], "historical route example differs")
    example = json.loads(earlier_host.read_bytes())
    require(example["plan"]["goal_sha256"] == plan["marked_objective_sha256"], "marked objective pin differs")
    require(rebuilt["release"] == lock["release_tree_sha256"] == plan["controller_candidate_release"], "controller candidate differs")
    archive, = RELEASE.glob("source-*.zip")
    require(pin(archive.read_bytes()) == lock["source_archive_sha256"] == plan["candidate_source_archive_sha256"],
            "controller source archive differs")
    workers = {}
    with ZipFile(archive) as zip_file:
        for role, filename in (("public", "native_mission_worker.py"), ("closed", "native_generation_worker.py")):
            name, = [name for name in lock["files"] if name.endswith("/" + filename)]
            raw = zip_file.read(name)
            digest = pin(raw)
            require(digest == lock["files"][name]["sha256"], "worker source does not match lock")
            for node, route in plan["expected_route_pins"].items():
                historical = example["hosts"][node]
                require((route["provider"], route["model"], route["gateway_sha256"]) ==
                        (historical["provider"], historical["model"], historical["gateway_sha256"]), "roster expectation changed")
                expected_key = "candidate_public_worker_sha256" if role == "public" else "closed_worker_sha256"
                require(route[expected_key] == digest, "expected worker pin differs")
                if role == "public":
                    require(route["historical_public_worker_sha256"] == historical["workers"][0], "prior public worker differs")
                else:
                    require(digest == historical["workers"][1], "closed worker must remain the historical one")
            workers[role] = raw
    return workers


def visit_primary(value, identity, keys):
    if isinstance(value, list):
        for child in value:
            visit_primary(child, identity, keys)
    elif isinstance(value, dict):
        key = identity(value.get("primary_request_url"))
        direct = value.get("primary_record")
        if isinstance(direct, str) and re.fullmatch(r"(?:gh:[^/:]+/[^/:]+|se:softwarerecs):\d+", direct):
            keys.add(pin(direct.encode()))
        if key:
            keys.add(pin(key.encode()))
        for child in value.values():
            visit_primary(child, identity, keys)


def archived_primary(archives, identity):
    keys = set()
    for old in EARLIER.values():
        root = archives / ("season-p0-" + old)
        for label in ("A", "B"):
            inventory = json.loads((root / label / "private-run-contents.json").read_bytes())
            for name, digest in inventory.items():
                file = root / "private-runs" / name
                if file.name != "group-round-result.json" and file.parent.name != "receipts":
                    continue
                require(file.resolve().is_relative_to((root / "private-runs").resolve()), "archive inventory escaped root")
                raw = file.read_bytes()
                require(pin(raw) == digest, "archive receipt hash mismatch")
                body = json.loads(raw)
                visit_primary(body, identity, keys)
                response = body.get("final_response")
                if isinstance(response, str) and response.strip():
                    try:
                        native = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", response.strip()))
                    except ValueError:
                        continue
                    visit_primary(native, identity, keys)
    return keys


def qualify(window, directory, worker, identity):
    label = window["id"]
    source, envelope = directory / f"{label}.json", directory / f"{label}-source-receipt.json"
    require(all(file.is_file() and not file.is_symlink() and not file.stat().st_mode & 0o222
                for file in (source, envelope)), f"{label} requires readonly archived capture and receipt")
    raw = source.read_bytes()
    receipt = json.loads(envelope.read_bytes())
    require(receipt == dict(requested_url=window["index"], final_url=window["index"], status=200,
                            truncated=False, body_sha256=pin(raw)), f"{label} response receipt does not bind the exact frozen URL and bytes")
    require(0 < len(raw) <= worker["MAX_BYTES"], f"{label} body outside frozen worker cap")
    doc = json.loads(raw)
    items = doc["items"]
    require(isinstance(items, list) and len(items) == 6 and not doc.get("incomplete_results"), f"{label} needs six complete members")
    start, end = interval(window["index"])
    keys, ordered = [], []
    for row in items:
        if label == "A":
            stamp = datetime.fromisoformat(row["created_at"]).astimezone(timezone.utc)
            labels = {tag["name"].casefold() for tag in row["labels"]}
            eligible = row["state"] == "open" and "pull_request" not in row and "enhancement" in labels
            url = row["html_url"]
        else:
            stamp = datetime.fromtimestamp(row["creation_date"], timezone.utc)
            eligible = (not row.get("closed_date") and not row.get("accepted_answer_id")
                        and window["title_term"] in row["title"].casefold())
            url = row["link"]
        key = identity(url)
        require(key and eligible and start <= stamp.date() <= end, f"{label} contains an ineligible member")
        keys.append(key)
        ordered.append(stamp)
    require(ordered == sorted(ordered, reverse=True) and len(set(keys)) == 6, f"{label} has duplicate or unordered members")
    renderer = worker["github_frozen_issue_index_view" if label == "A" else "stack_question_view"]
    view = json.loads(renderer(window["index"], raw.decode(), doc, False))
    column = view["columns"].index("html_url" if label == "A" else "question_url")
    require([identity(row[column]) for row in view["rows"]] == keys and view["rows_omitted"] == 0,
            f"{label} pinned renderer did not present all six original members")
    return dict(body_sha256=pin(raw), bytes=len(raw), members_sha256=[pin(k.encode()) for k in keys],
                candidate_worker_projected_members=6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-archives", type=Path,
                        help="readonly root containing all six earlier experiment archives")
    parser.add_argument("--exact-captures", type=Path,
                        help="already captured owner-private exact responses and provenance receipts")
    args = parser.parse_args()
    if args.exact_captures and not args.previous_archives:
        parser.error("checking captures also requires the earlier exact archives")
    plan, plan_digest, known = context()
    workers = frozen_sources(plan)
    sampled, prior_primary = history(plan, known)
    result = dict(preregistration_sha256=plan_digest, controller_candidate_release=plan["controller_candidate_release"],
                  previous_seals=len(known), excluded_presealed_members=len(sampled),
                  expected_worker_pins_checked_against_local_archive=True, past_roster_expectations_match=True,
                  actual_live_roster_verified=False, member_non_overlap_verified=False, fetches=0,
                  field_missions_started=0, source_status="not_captured_for_this_check", send_ready=False)
    identity = runpy.run_path(str(ROOT / "source-windows/freeze.py"))["identity"]
    if args.previous_archives:
        prior_primary.update(archived_primary(args.previous_archives, identity))
        result.update(archived_primary_identity_count=len(prior_primary),
                      archived_primary_set_sha256=pin("\n".join(sorted(prior_primary)).encode()))
    if args.exact_captures:
        worker = {"__name__": "readonly_pinned_renderers", "__file__": "native_mission_worker.py"}
        exec(compile(workers["public"], "native_mission_worker.py", "exec"), worker)
        checked = {w["id"]: qualify(w, args.exact_captures, worker, identity) for w in plan["windows"]}
        a, b = (set(checked[key]["members_sha256"]) for key in ("A", "B"))
        require(a.isdisjoint(b) and (a | b).isdisjoint(sampled | prior_primary), "cohort overlaps a prior sample or primary request")
        result.update(source_status="provided_exact_capture_preflight_passed", windows=checked, member_non_overlap_verified=True)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as error:
        # Keep raw bytes, source-specific values and absolute paths out of failed preflight output.
        raise SystemExit(f"offline preflight rejected ({type(error).__name__})") from None
