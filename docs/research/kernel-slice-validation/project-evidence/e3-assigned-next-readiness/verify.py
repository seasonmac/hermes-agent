"""Check the next E3 preregistration and optional already-archived source responses offline."""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
PREVIOUS = HERE.parent / "e3-assigned-field-readiness"


def occupied(previous, known, interval):
    plans = [row for name, row in known.items() if name.endswith(("protocol.json", "prior-empty-window-sampling.json"))]
    ranges = {"api.github.com": [], "api.stackexchange.com": []}
    for plan in (*plans, previous):
        for row in plan["windows"]:
            source = row["index"]
            ranges[urlsplit(source).netloc].append(interval(source))
    return ranges


def latest_unused_half_year(cutoff, earlier):
    for year in range(cutoff.year, 1970, -1):
        for first, last in ((date(year, 7, 1), date(year, 12, 31)), (date(year, 1, 1), date(year, 6, 30))):
            if last <= cutoff and all(last < lower or first > upper for lower, upper in earlier):
                return first, last
    raise ValueError("no unused completed half-year")


def recheck_selection(plan, previous, known, core):
    require, interval = core["require"], core["interval"]
    source_dates = occupied(previous, known, interval)
    registered_at = datetime.fromisoformat(plan["registered_utc"])
    cutoff = date.fromisoformat(plan["selection_rule"]["cutoff_utc_day"])
    require(registered_at.utcoffset() == timedelta(0) and cutoff == registered_at.date() - timedelta(days=1), "UTC cutoff differs from preregistration")
    github_latest = max(right for _, right in source_dates["api.github.com"])
    expected = (github_latest + timedelta(days=1), cutoff), latest_unused_half_year(cutoff, source_dates["api.stackexchange.com"])
    require(len(plan["windows"]) == len(previous["windows"]) == 2, "expected two source populations")
    for current, old, span in zip(plan["windows"], previous["windows"], expected, strict=True):
        terms = ("created:",) if current["id"] == "A" else ("fromdate", "todate")
        start, end = span
        require(start <= end and (current["start_date"], current["end_date"]) == (start.isoformat(), end.isoformat()), "registered dates differ from precommitted rule")
        require({k: v for k, v in current.items() if k not in {"start_date", "end_date", "index"}} ==
                {k: v for k, v in old.items() if k not in {"start_date", "end_date", "index"}}, "population or source filter changed")
        before, after = urlsplit(old["index"]), urlsplit(current["index"])
        require((before.scheme, before.netloc, before.path, before.fragment) ==
                (after.scheme, after.netloc, after.path, after.fragment), "endpoint changed")
        originals, fresh = parse_qs(before.query, keep_blank_values=True), parse_qs(after.query, keep_blank_values=True)
        if current["id"] == "A":
            old_dates = f"{old['start_date']}..{old['end_date']}"
            require(
                originals["q"][0].count(terms[0] + old_dates) == 1
                and fresh["q"] == [originals["q"][0].replace(terms[0] + old_dates, terms[0] + f"{start}..{end}")],
                "GitHub query changed beyond the date range",
            )
            terms = ("q",)
        else:
            first = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
            rollover = end + timedelta(days=1)
            last = int(datetime(rollover.year, rollover.month, rollover.day, tzinfo=timezone.utc).timestamp()) - 1
            require((fresh["fromdate"], fresh["todate"]) == ([str(first)], [str(last)]), "Stack Exchange UTC dates changed")
        require({k: v for k, v in fresh.items() if k not in terms} == {k: v for k, v in originals.items() if k not in terms}, "query filter or page changed")
        require(interval(current["index"]) == span, "index dates differ from the precommitted rule")
    require(expected[1][1] < expected[0][0], "new pair UTC periods overlap")
    return {row["id"]: (span[1] - span[0]).days + 1 for row, span in zip(plan["windows"], expected, strict=True)}


def stopped_identities(plan, previous, outcome, archive, core, identity):
    require, pin = core["require"], core["pin"]
    commitment = plan["prior_intake"]["observed_stopped_members_sha256"]
    require(outcome["pair_disposition"] == "preflight_stopped" and outcome["missions_started"] == 0, "prior pair was not an unstarted stop")
    excluded = set()
    for window, column in zip(previous["windows"], ("html_url", "link"), strict=True):
        label = window["id"]
        finding = outcome["windows"][label]
        files = [archive / f"{label}.json", archive / f"{label}-source-receipt.json"]
        require(all(not f.is_symlink() and f.is_file() and not f.stat().st_mode & 0o277 for f in files), "stopped archive is not owner-readonly")
        body, receipt = (file.read_bytes() for file in files)
        require(pin(body) == finding["body_sha256"] and pin(receipt) == finding["http_response_receipt_sha256"], "stopped capture proof changed")
        require(json.loads(receipt) == dict(requested_url=window["index"], final_url=window["index"], status=200,
                                           truncated=False, body_sha256=pin(body)), "stopped capture URL or content changed")
        keys = [identity(item[column]) for item in json.loads(body)["items"]]
        require(all(keys) and len(set(keys)) == len(keys) == finding["first_page_count"], "stopped member identities differ")
        require([pin(key.encode()) for key in keys] == commitment[label], "stopped member seal changed")
        excluded.update(commitment[label])
    require(len(excluded) == 7, "missing stopped pair members")
    return excluded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stopped-archive", required=True, type=Path, help="owner-readonly raw archive of the 6/1 stop")
    parser.add_argument("--previous-archives", required=True, type=Path, help="root of the six started-cohort exact archives")
    parser.add_argument("--exact-captures", type=Path, help="new owner-private responses already obtained under separate authorization")
    args = parser.parse_args()
    plan_path = HERE / "preregistration.json"
    raw = plan_path.read_bytes()
    plan = json.loads(raw)
    ancestry = plan["prior_intake"]
    core_path = PREVIOUS / "verify.py"
    if sha256(core_path.read_bytes()).hexdigest() != ancestry["core_verifier_sha256"] or plan_path.stat().st_mode & 0o222:
        raise ValueError("previous verifier or read-only preregistration changed")
    core = runpy.run_path(str(core_path))
    pin, require = core["pin"], core["require"]
    previous, previous_pin, known = core["context"]()
    prior = (PREVIOUS / "first-read-outcome.json").read_bytes()
    outcome = json.loads(prior)
    require(previous_pin == ancestry["plan_sha256"] == outcome["preregistration_sha256"]
            and pin(prior) == ancestry["outcome_sha256"], "previous no-run seals changed")
    for field in ("policy", "proposed_window_optins", "expected_route_pins", "marked_objective_sha256"):
        require(plan[field] == previous[field], "candidate capability, execution policy or objective changed")
    durations = recheck_selection(plan, previous, known, core)
    sampled, primaries = core["history"](previous, known)
    identity = runpy.run_path(str(core["ROOT"] / "source-windows/freeze.py"))["identity"]
    stopped = stopped_identities(plan, previous, outcome, args.stopped_archive, core, identity)
    require(sampled.isdisjoint(stopped) and len(sampled | stopped) == ancestry["excluded_presealed_members"] == 85,
            "previous member exclusion corpus differs")
    primaries.update(core["archived_primary"](args.previous_archives, identity))
    workers = core["frozen_sources"](plan)
    result = dict(preregistration_sha256=pin(raw), prior_no_run_preregistration_sha256=previous_pin,
                  prior_no_run_outcome_sha256=pin(prior), controller_candidate_release=plan["controller_candidate_release"],
                  preregistered_durations_days=durations, previous_member_exclusions=len(sampled | stopped),
                  latest_stopped_member_exclusions=len(stopped),
                  prior_primary_exclusions=len(primaries), prior_primary_set_sha256=pin("\n".join(sorted(primaries)).encode()),
                  expected_worker_pins_checked=True, actual_live_roster_verified=False, fresh_member_non_overlap_verified=False,
                  network_fetches=0, group_sends=0, field_missions_started=0, send_ready=False)
    if args.exact_captures:
        worker = {"__name__": "readonly_pinned_renderers", "__file__": "native_mission_worker.py"}
        exec(compile(workers["public"], "native_mission_worker.py", "exec"), worker)
        pair = {row["id"]: core["qualify"](row, args.exact_captures, worker, identity) for row in plan["windows"]}
        a, b = (set(pair[key]["members_sha256"]) for key in ("A", "B"))
        require(a.isdisjoint(b) and (a | b).isdisjoint(sampled | stopped | primaries), "next cohort overlaps a previous member or primary record")
        result.update(fresh_member_non_overlap_verified=True, provided_archived_capture_preflight_passed=True, windows=pair)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f"offline successor preflight rejected ({type(error).__name__})") from None
