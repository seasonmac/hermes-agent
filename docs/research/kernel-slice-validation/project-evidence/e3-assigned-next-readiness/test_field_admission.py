"""Prepare the existing one-start operation from a frozen field handoff."""

from hashlib import sha256
import json
from pathlib import Path
import stat

import pytest


def _json(body):
    return (json.dumps(body, indent=2, ensure_ascii=False) + "\n").encode()


def _sha(raw):
    return sha256(raw).hexdigest()


def _fixture(path):
    handoff, sources = (path / name for name in ("handoff", "sources"))
    handoff.mkdir()
    sources.mkdir()
    release, worker, closed, roster = (_sha(token.encode()) for token in ("release", "worker", "closed", "roster"))
    goal = "【测试】Find one original request and report the verified outcome."
    flags = {"private_file_acceptance_v1": True, "group_proposer_assigned_reads_v1": True}
    default = {"nodes": {node: {"sha256": worker} for node in ("mac", "ubuntu")},
               "closed_nodes": {node: {"sha256": closed} for node in ("mac", "ubuntu")}}
    templates = {}
    files = {}

    def seal(name, data):
        raw = _json(data)
        (handoff / name).write_bytes(raw)
        files[name] = _sha(raw)
        return files[name]

    default_pin = seal("prospective-default-template.json", default)
    models = {"mac": {"provider": "custom", "model": "glm-5.3"}, "ubuntu": {
        "provider": "alibaba-cn", "model": "glm-5.2",
    }}
    route_pin = seal("current-route-readback.json", {"nodes": models})
    deploy_pin = seal("deployment-intent.json", {
        "controller_release": release, "prospective_default_template": str(handoff / "prospective-default-template.json"),
        "prospective_default_template_sha256": default_pin,
        "baseline": {"controller_config_sha256": roster},
        "local_and_single_remote_public_worker": {
            node: {"source_sha256": worker, "closed_worker_sha256_unchanged": closed}
            for node in ("mac", "ubuntu")},
    })
    prereg = {"experiment": "test-frozen-pair", "marked_objective_sha256": _sha(goal.encode()), "windows": []}
    source_preflight = {"windows": {}}
    launch = {"controller_release": release, "deployment_intent_sha256": deploy_pin, "order": ["A", "B"],
              "maximum_starts": 2, "original_marked_goal": goal, "original_marked_goal_sha256": _sha(goal.encode()),
              "observed_predeployment_route_sha256": route_pin,
              "field_template_only_flags": flags, "assigned_worker_sha256": worker,
              "authorized_existing_private_route": {"sender": "ubuntu", "recipient": "mac",
                                                    "controller_roster_sha256": roster},
              "windows": []}
    for label in ("A", "B"):
        url = "https://example.test/" + label
        body, receipt = _json({"content": label}), _json({"status": 200, "source": url})
        (sources / f"{label}.json").write_bytes(body)
        (sources / f"{label}-source-receipt.json").write_bytes(receipt)
        ids = [_sha((label + str(n)).encode()) for n in range(6)]
        template_name = f"window-{label}-template.json"
        template = dict(default, **flags, public_request_channels=[{"name": "field", "url": url}])
        templates[label] = _json(template)
        template_pin = seal(template_name, template)
        prereg["windows"].append({"id": label, "index": url, "source": label})
        source_preflight["windows"][label] = {"body_sha256": _sha(body), "members_sha256": ids,
                                             "http_response_receipt_sha256": _sha(receipt),
                                             "candidate_worker_projected_members": 6, "first_page_count": 6}
        launch["windows"].append({
            "label": label, "mission": "test-frozen-" + label, "template_file": str(handoff / template_name),
            "template_sha256": template_pin, "exact_start_count": 1, "members": 6,
            "index_body_sha256": _sha(body), "exact_index_receipt_sha256": _sha(receipt),
            "membership_sha256": _sha(json.dumps(ids, separators=(",", ":")).encode()),
            "require_terminal_window": "A" if label == "B" else None,
        })
    for filename, body in (("preregistration.json", prereg), ("source-preflight-outcome.json", source_preflight)):
        (path / filename).write_bytes(_json(body))
    launch["source_preregistration_sha256"] = _sha(_json(prereg))
    launch["source_preflight_outcome_sha256"] = _sha(_json(source_preflight))
    seal("launch-intent.json", launch)
    masked = _json({"candidate_release": release, "candidate_public_worker_sha256": worker, "files": files})
    (handoff / "masked-receipt.json").write_bytes(masked)
    args = dict(handoff=handoff, handoff_sha256=_sha(masked), scratch=path / "prepared",
                preregistration=path / "preregistration.json",
                source_preflight=path / "source-preflight-outcome.json", source_archive=sources)
    runtime = {"release": release, "controller_authenticated": True,
               "default_template_sha256": default_pin, "controller_roster_sha256": roster,
               "inflight_controller_jobs": 0, "unconsumed_current_human_grants": 0, "unacknowledged_projections": 0,
               **{node: {"workers": [worker, closed], "feishu": "connected", **models[node]}
                  for node in ("mac", "ubuntu")},
               "windows": {"A": {"queued": False}, "B": {"queued": False}}}
    return args, templates, runtime


def test_preparation_preserves_exact_windows_and_does_not_generate_go(tmp_path):
    from field_admission import prepare_field

    args, templates, _ = _fixture(tmp_path)
    result = prepare_field(**args)
    scratch = args["scratch"]
    assert result["plan_sha256"] == _sha((scratch / "plan.json").read_bytes())
    for label in ("A", "B"):
        assert (scratch / label / "template.json").read_bytes() == templates[label]
        assert (scratch / label / "peer-mission").read_text() == "test-frozen-" + label
        assert stat.S_IMODE((scratch / label / "template.json").stat().st_mode) == 0o400
    assert len(set(result["approval_scope_sha256"].values())) == 2
    assert [] == list(scratch.rglob("GO")) == list(scratch.rglob("launch-started"))


@pytest.mark.parametrize("attempt", ["success", "missing-go", "wrong-scope", "stale-runtime", "before-terminal",
                                    "unknown-native-result", "changed-original-index", "model-drift"])
def test_one_original_gate_uses_external_window_scope_and_fresh_readback(tmp_path, attempt):
    from field_admission import admit_window, prepare_field

    args, _, runtime = _fixture(tmp_path)
    prepared = prepare_field(**args)
    scratch = args["scratch"]
    label = "B" if attempt in ("success", "before-terminal") else "A"
    scope = prepared["approval_scope_sha256"][label if attempt != "wrong-scope" else "B"]
    go = tmp_path / "externally-authorized-go"
    if attempt != "missing-go":
        go.write_text(scope + "\n")
    if attempt == "stale-runtime":
        runtime["release"] = "wrong-controller"
    if attempt == "model-drift":
        runtime["ubuntu"]["model"] = "other-model"
    if attempt == "changed-original-index":
        path = scratch / "sealed-indexes" / "A.json"
        path.chmod(0o600)
        path.write_bytes(path.read_bytes() + b" ")
    if attempt == "success":
        runtime["windows"]["A"] = {"queued": True, "replied": True}
    calls = []

    def read_current():
        calls.append("runtime")
        return runtime

    def native_start(window):
        assert (scratch / label / "launch-started").exists()
        calls.append(window)
        if attempt == "unknown-native-result":
            raise RuntimeError("original native result needs reconciliation")
        return "accepted"

    def run():
        return admit_window(scratch, prepared["plan_sha256"], label, original_go=(go, _sha((scope + "\n").encode())),
                            read_runtime=read_current, native_start=native_start)

    if attempt == "success":
        assert run() == "accepted"
        assert calls[0] == "runtime" and calls[1]["mission"] == "test-frozen-B"
        assert calls[1]["template_path"] == scratch / "B" / "template.json"
        with pytest.raises(ValueError):
            run()
        assert len(calls) == 2
    elif attempt == "unknown-native-result":
        with pytest.raises(RuntimeError, match="reconciliation"):
            run()
        with pytest.raises(ValueError, match="already attempted"):
            run()
        assert len(calls) == 2
    else:
        with pytest.raises(ValueError):
            run()
        assert calls == ([] if attempt in ("missing-go", "wrong-scope", "changed-original-index") else ["runtime"])
        assert not (scratch / label / "launch-started").exists()


def test_unknown_native_result_reconciles_across_two_local_preparations(tmp_path):
    from field_admission import admit_window, prepare_field

    args, _, runtime = _fixture(tmp_path)
    other = tmp_path / "second-preparation"
    first = prepare_field(**args)
    assert prepare_field(**dict(args, scratch=other)) == first
    scope = first["approval_scope_sha256"]["A"]
    receipts = tmp_path / "original-approved-scope"
    receipts.mkdir(mode=0o700)
    go = receipts / "GO"
    raw = (scope + "\n").encode()
    go.write_bytes(raw)
    calls = []

    def native_start(window):
        calls.append(window["mission"])
        raise TimeoutError("original native result needs reconciliation")

    def run(workspace):
        return admit_window(workspace, first["plan_sha256"], "A", original_go=(go, _sha(raw)),
                            read_runtime=lambda: runtime, native_start=native_start)

    with pytest.raises(TimeoutError):
        run(args["scratch"])
    with pytest.raises(ValueError, match="already attempted"):
        run(other)
    assert calls == ["test-frozen-A"]
    marker, = [path for path in receipts.iterdir() if path != go]
    assert marker.read_bytes() == raw and stat.S_IMODE(marker.stat().st_mode) == 0o400
    assert not (other / "A" / "launch-started").exists()
