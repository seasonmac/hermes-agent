"""Freeze prior operator and peer checks from a pinned QA input, then replay them offline."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import tempfile

import private_html_smoke as browser


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _pinned_json(path, checksum):
    if path.is_symlink() or sha256(raw := path.read_bytes()).hexdigest() != checksum:
        raise ValueError("frozen evidence digest mismatch: " + path.name)
    return json.loads(raw)


def _case(name, mode, output, fixture, expect):
    if mode not in {"enc", "dec"}:
        raise ValueError("unrecognized frozen form")
    return dict(name=name, field=f"#{mode}-input", button=f"#{mode}-btn",
                output=output, input=fixture, expect=expect)


# These two historical operators defined the literal repeat fixture, inclusive cap,
# full-result digest, and short size-error predicate. Unknown semantics require a new importer.
SIZE_DRIVERS = {
    "size_limit": ("size-limit-checks", "bb43186d8a6a56e0a01f20362a55b7ed0c39f0a9aea99ed83a88f3074102106a"),
    "aligned_size_overflow": ("size-boundary-followup", "b62e450e6f6f4dd95d02a9501eea9981e9fffdc2d63a4a3f01d0daee83e28755"),
}


def _size_cases(report, artifact, driver):
    if report["artifact_sha256"] != artifact or report["driver_sha256"] != driver:
        raise ValueError("unknown size fixture semantics or source artifact")
    for item in report["cases"]:
        n, mode = item["bytes"], item["mode"]
        if item["fixture"] != "ASCII A repeated" or n not in (1048576, 1048577, 1048580):
            raise ValueError("unknown repeated input")
        if n == 1048576:
            if item["passed"] is not True:
                raise ValueError("exact boundary lacks a known passing reference")
            expect = {k: item["observed"][k] for k in ("length", "sha256")}
        else:
            expect = {"length_lt": 300, "prefix_length": 100,
                      "contains_any_ci": ["limit", "large", "exceed", "mib", "mb", "maximum"]}
        fixture = {"repeat": "A", "count": n, "bootstrap": "QQ==" if mode == "dec" else "A"}
        yield _case(f"{mode}-{n}", mode, "#dec-hex" if mode == "dec" else "#enc-out", fixture, expect)


def freeze(archive, parent_candidate_sha256, final_qa_payload_sha256):
    """The caller supplies independent package and terminal-input pins from the parent ledger."""
    archive = Path(archive).resolve(strict=True)
    with closing(sqlite3.connect((archive / "ledger.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT payload, payload_hash FROM attempts WHERE step=? AND state='completed' "
                          "AND payload_hash=?", ("final-independent-qa-disposition", final_qa_payload_sha256)).fetchall()
    if len(rows) != 1 or sha256(rows[0][0].encode()).hexdigest() != final_qa_payload_sha256:
        raise ValueError("terminal QA payload pin mismatch")
    payload = json.loads(rows[0][0])
    if payload["release_candidate"] != parent_candidate_sha256 or not re.fullmatch("[a-f0-9]{64}", parent_candidate_sha256):
        raise ValueError("parent candidate digest mismatch")
    pins = payload["input_evidence_sha256"]
    artifact = sha256(payload["implementation"].encode()).hexdigest()
    pre = _pinned_json(archive / "independent-preflight" / parent_candidate_sha256 / "index.json", pins["preflight"])
    if pre["artifact_sha256"] != artifact or pre["package"] != parent_candidate_sha256:
        raise ValueError("preflight belongs to another candidate")
    plan = _pinned_json(archive / "qa-plan.json", pre["plan"])
    if len(plan) != len(pre["checks"]) or not plan:
        raise ValueError("incomplete operator checks")
    cases = []
    for item, check in zip(plan, pre["checks"]):
        if any(check[k] != v for k, v in item.items()):
            raise ValueError("operator plan differs from pinned observation")
        rule = "equals" if item["exact"] else "contains_ci"
        cases.append(_case(item["label"], item["mode"], item["selector"],
                           {"text": item["value"]}, {rule: item["expected"]}))
    for key, (folder, driver) in SIZE_DRIVERS.items():
        report = _pinned_json(archive / folder / artifact / "index.json", pins[key])
        cases.extend(_size_cases(report, artifact, driver))
    previous = _pinned_json(archive / "peer-diagnostics" / "index.json", pins["peer_plan_diagnostics"])
    peer = {"native_id": previous["peer_native_id"], "response_sha256": previous["original_response_sha256"],
            "original_status": payload["independent_findings"]["regular_peer_review_status"],
            "steps": previous["original_plan"],
            "segments": [{k: segment[k] for k in ("start", "end", "status")} for segment in previous["segments"]]}
    frozen = {"sources": {"package": parent_candidate_sha256, "artifact": artifact, "plan": pre["plan"],
                          "final_qa_payload": final_qa_payload_sha256, **pins}, "cases": cases, "peer": peer}
    return {**frozen, "suite_sha256": fingerprint(frozen)}


VISIBLE = """async function(selector) {
  const nodes = document.querySelectorAll(selector);
  if (nodes.length !== 1) throw Error('output selector count');
  const e = nodes[0], rect = e.getBoundingClientRect();
  if (!e.checkVisibility({opacityProperty:true, visibilityProperty:true}) || rect.width <= 0 || rect.height <= 0)
    throw Error('output hidden');
  const s = e.innerText, bytes = new TextEncoder().encode(s);
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return {length:s.length, prefix:s.slice(0,1024), sha256:Array.from(digest, b=>b.toString(16).padStart(2,'0')).join('')};
}"""
REPEAT = """function(field, value, count) {
  const nodes = document.querySelectorAll(field);
  if (nodes.length !== 1) throw Error('field selector count');
  const e = nodes[0];
  e.value = value.repeat(count);
  e.dispatchEvent(new Event('input', {bubbles:true}));
  return e.value === value.repeat(count);
}"""


def _observe(c, case, repeated):
    target = next(x["targetId"] for x in c.call("Target.getTargets")["targetInfos"] if x["type"] == "page")
    session = c.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
    tree = c.call("Page.getFrameTree", {}, session)["frameTree"]
    frame = next(x["frame"]["id"] for x in tree["childFrames"] if x["frame"]["url"] == browser.APP)
    context = c.call("Page.createIsolatedWorld", {"frameId": frame, "worldName": "regression"}, session)["executionContextId"]

    def evaluate(source, *args):
        response = c.call("Runtime.callFunctionOn", {"functionDeclaration": source, "executionContextId": context,
                          "arguments": [{"value": v} for v in args], "returnByValue": True, "awaitPromise": True}, session)
        if "exceptionDetails" in response:
            raise ValueError("failed to read visible result or settle repeated input")
        return response["result"]["value"]

    if repeated:
        f = case["input"]
        if not (len(f["repeat"]) == 1 and 1 <= f["count"] <= 2 * 1024 * 1024):
            raise ValueError("repeat fixture exceeds bound")
        if not evaluate(REPEAT, case["field"], f["repeat"], f["count"]):
            raise ValueError("repeated input did not settle")
        hit = evaluate(browser.INSPECT, {"op": "click", "selector": case["button"]})
        if not hit.get("ready"):
            raise ValueError("button unavailable")
        for event in ("mousePressed", "mouseReleased"):
            c.call("Input.dispatchMouseEvent", {"type": event, "x": hit["x"], "y": hit["y"],
                                               "button": "left", "clickCount": 1}, session)
    return evaluate(VISIBLE, case["output"])


def _matches(observed, expect):
    prefix = observed["prefix"]
    if "equals" in expect:
        return observed["sha256"] == sha256(expect["equals"].encode()).hexdigest()
    if "contains_ci" in expect:
        # Historical preflight compared the 350-character readback from the smoke driver.
        return expect["contains_ci"].lower() in prefix[:350].lower()
    if "sha256" in expect:
        return all(observed[k] == expect[k] for k in ("sha256", "length"))
    return observed["length"] < expect["length_lt"] and any(
        word in prefix[:expect["prefix_length"]].lower() for word in expect["contains_any_ci"])


def _execute(raw, steps, folder, case=None):
    folder.mkdir(mode=0o700)
    proof = {"steps": [], "screenshots": []}
    try:
        with browser.chrome(raw) as c:
            browser.render(c, steps, folder, proof)
            if case is not None:
                observed = _observe(c, case, "repeat" in case["input"])
                proof.update(observed=observed, passed=_matches(observed, case["expect"]))
            else:
                proof["passed"] = True
    except (ValueError, RuntimeError, OSError, TimeoutError) as exc:
        proof.update(passed=False, error=str(exc)[:300])
    return proof


def replay(frozen, artifact, artifact_sha256, evidence_dir):
    suite = {k: v for k, v in frozen.items() if k != "suite_sha256"}
    if fingerprint(suite) != frozen["suite_sha256"]:
        raise ValueError("frozen suite digest mismatch")
    with Path(artifact).open("rb") as handle:
        raw = handle.read(262145)
    if len(raw) > 262144 or sha256(raw).hexdigest() != artifact_sha256:
        raise ValueError("artifact digest or size mismatch")
    raw.decode("utf-8")
    envelope = {"artifact_sha256": artifact_sha256, "suite_sha256": frozen["suite_sha256"],
                "replay_driver_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                "browser_driver_sha256": sha256(Path(browser.__file__).read_bytes()).hexdigest()}
    root = Path(evidence_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="replay-", dir=root))

    def record(proof, folder):
        data = browser.dump({**envelope, **proof}).encode()
        pin = sha256(data).hexdigest()
        path = folder / (pin + ".json")
        path.write_bytes(data)
        return {"receipt_path": str(path.resolve()), "receipt_sha256": pin}

    checks = []
    for index, case in enumerate(suite["cases"]):
        fixture = case["input"]
        small = fixture["text"] if "text" in fixture else fixture.get("bootstrap", fixture["repeat"])
        steps = [{"op": "fill", "selector": case["field"], "value": small},
                 {"op": "click", "selector": case["button"]}, {"op": "assert_visible", "selector": case["output"]}]
        folder = run / f"case-{index}"
        proof = _execute(raw, browser.plan({"steps": steps}), folder, case)
        checks.append({"index": index, "name": case["name"], "passed": proof["passed"],
                       **{k: proof[k] for k in ("observed", "error") if k in proof},
                       **record({**proof, "case": case}, folder)})
    peer = suite["peer"]
    segments = []
    for item in peer["segments"]:
        lo, hi = item["start"], item["end"]
        steps = peer["steps"][lo:hi]
        try:
            browser.plan({"steps": steps})
        except ValueError as exc:
            if item["status"] != "invalid_native_plan":
                raise
            segments.append({"start": lo, "end": hi, "status": "invalid_native_plan", "reason": str(exc)})
            continue
        folder = run / f"peer-{lo}-{hi}"
        proof = _execute(raw, steps, folder)
        segments.append({"start": lo, "end": hi, "status": "passed" if proof["passed"] else "failed",
                         **record(proof, folder)})
    report = {**envelope, "sources": suite["sources"], "checks": checks,
              "peer": {**{k: v for k, v in peer.items() if k not in {"steps", "segments"}}, "segments": segments},
              "passed": bool(checks) and all(c["passed"] for c in checks) and
                        all(s["status"] != "failed" for s in segments)}
    return {**report, **record(report, run)}
