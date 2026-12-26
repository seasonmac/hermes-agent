"""Exercise today's sealed controller and v6 runtime on isolated C4 entry points."""

import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest


HERE = Path(__file__).resolve().parent
REBUILD = HERE.parent / "reproducibility"
RELEASE = "c7ffb979523c3ce9e30f9bece66ae56b985a89aff9eb89ef06e9b9c1313c5b5f"
RUNTIME = HERE.parents[4] / "collaboration-runtime" / "src"
SOURCE_SNAPSHOT = HERE / "public-opportunity-source" / "snapshot-v2.json"


@pytest.fixture(scope="module")
def sealed(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("c4-current-release")
    manifest = REBUILD / "releases" / RELEASE[:8]
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            REBUILD / "rebuild.py",
            "build",
            "--source",
            manifest,
            "--release",
            RELEASE,
            "--output",
            scratch,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    expected = json.loads(
        (
            HERE.parent / "project-evidence/empty-summary-settlement/deployment.json"
        ).read_bytes()
    )
    assert (expected["release"], expected["files"]) == (RELEASE, 96)
    assert json.loads(result.stdout)["files"] == expected["files"]
    names = {
        entry["package_path"]
        for entry in json.loads((manifest / "source-lock.json").read_bytes())[
            "files"
        ].values()
    }
    assert not names.intersection(
        {
            "work_handoff.py",
            "context_subscription.py",
            "request_routing.py",
            "source_revalidation.py",
        }
    )
    return scratch / RELEASE


def _scenario(scratch, package, scenario):
    subprocess.run(
        [sys.executable, "-I", "-B", __file__, package, scratch, scenario],
        check=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "scenario", ["auth", "known_direct", "private_scope", "native_router"]
)
def test_current_sealed_controller_and_runtime(sealed, tmp_path, scenario):
    _scenario(tmp_path, sealed, scenario)


@pytest.mark.parametrize(
    "scenario",
    ["auth", "known_direct", "native_router", "port_recovery", "source_replay"],
)
def test_v6_workspace_runtime(tmp_path, scenario):
    _scenario(tmp_path, RUNTIME, scenario)


def _routing_attempt(scratch):
    from collab_runtime.kernel import Kernel
    from request_routing import RequestRouting, RouterAllowance

    kernel = Kernel(scratch / "routing.sqlite", clock=lambda: 100)
    kernel.bootstrap("inventory", "group", ("lead", "peer"), 10)
    kernel.add_step("inventory", "inventory-work", "lead")
    kernel.bind("inventory", "lead-slot", "lead", "hermes", "lead-node")
    kernel.bind(
        "inventory", "router-slot", "peer", "collaboration-router", "router-node"
    )
    kernel.admit("inventory", "inventory-work", "original", "lead-slot", {}, reserve=2)
    assert kernel.claim("original") is not None
    kernel.accept("original", "original-native")
    allowance = {("inventory", "group", "lead"): RouterAllowance("router-slot", 3)}
    routing = RequestRouting(kernel, router_allowances=allowance)
    receipt = routing.route(
        "inventory",
        "group",
        "original",
        "request",
        "message",
        principal="lead",
        body="Check sealed inventory.",
    )
    assert receipt["state"] == "routing_registered"
    return kernel, allowance, receipt["attempt_id"]


def _native_router(scratch):
    from collab_runtime.runner import NativeRoutes, dispatch, reconcile
    from collab_runtime.store import Rejected

    kernel, _, attempt = _routing_attempt(scratch)
    binding = kernel.attach_native_binding(
        "inventory",
        "router-slot",
        authority="fixture-authority",
        native_target="fixture-session",
    )

    def fail_wire(*args):
        pytest.fail("unsupported advisory binding reached an authenticated transport")

    routes = NativeRoutes(
        {(binding.harness, binding.node, binding.authority): fail_wire}
    )
    assert routes.resolve(binding) is None
    before = kernel.status("inventory")
    with pytest.raises(Rejected, match="adapter_unavailable"):
        dispatch(kernel, attempt, routes)
    assert reconcile(kernel, "inventory", routes, attempt_id=attempt) == {}
    assert kernel.status("inventory") == before
    assert kernel.attempt(attempt).state == "pending"
    assert not kernel.messages("inventory")


def _port_recovery(scratch):
    from collab_runtime.kernel import Kernel
    from collab_runtime.native import Observation
    from collab_runtime.runner import dispatch, reconcile
    from request_routing import RequestRouting

    kernel, allowance, attempt = _routing_attempt(scratch)
    original_payload = {
        "action": "suggest_request_recipient",
        "request_id": "request",
        "body": "Check sealed inventory.",
        "candidate_members": ["peer"],
        "messages": [],
    }
    response = scratch / "fixture-advisory.json"
    suggestion = {
        "request_id": "request",
        "recipient": "peer",
        "reason": "Inventory assignment.",
    }

    class LostAcknowledgement:
        def submit(self, claim):
            assert claim.attempt_id == attempt and claim.payload == original_payload
            with response.open("x", encoding="utf-8") as target:
                json.dump(
                    {
                        "attempt": attempt,
                        "native": "fixture-advisory",
                        "result": suggestion,
                    },
                    target,
                )
            raise TimeoutError

    assert (
        dispatch(kernel, attempt, {"router-slot": LostAcknowledgement()}) == "unknown"
    )
    assert not kernel.messages("inventory")
    assert kernel.status("inventory")["reserved"] == 5

    class QueryOnly:
        def submit(self, claim):
            pytest.fail("a cold advisory read resubmitted the original claim")

        def query(self, claim):
            original = json.loads(response.read_bytes())
            assert (
                claim.attempt_id == original["attempt"]
                and claim.payload == original_payload
            )
            return Observation(original["native"], "completed", original["result"])

    reopened = Kernel(kernel.store.path, clock=lambda: 100)
    assert reconcile(
        reopened, "inventory", {"router-slot": QueryOnly()}, attempt_id=attempt
    ) == {attempt: "completed"}
    assert not reopened.messages("inventory")
    service = RequestRouting(reopened, router_allowances=allowance)
    applied = service.apply_recommendation(
        "inventory", "original", "request", principal="lead"
    )
    assert applied["state"] == "admitted" and applied["recipient"] == "peer"
    assert (
        service.apply_recommendation(
            "inventory", "original", "request", principal="lead"
        )
        == applied
    )
    assert len(reopened.messages("inventory")) == 1
    assert len(reopened.status("inventory")["attempts"]) == 2


def _source_replay(scratch):
    from collab_runtime import public_issue_source
    from collab_runtime.kernel import Kernel
    from collab_runtime.store import Rejected
    from source_revalidation import SourceRevalidation

    def fail_fetch(*args, **kwargs):
        pytest.fail("archive replay attempted external I/O")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(public_issue_source, "urlopen", fail_fetch)
        verified = public_issue_source.replay(SOURCE_SNAPSHOT)
        assert verified["raw_verified"] is True and verified["captured_at"].endswith(
            "Z"
        )
        pin = verified["response_sha256"]
        capture = SOURCE_SNAPSHOT.with_name(f"raw-{pin}.json.gz")
        assert sha256(gzip.decompress(capture.read_bytes())).hexdigest() == pin
        fake = scratch / "modified-snapshot.json"
        fake.write_bytes(SOURCE_SNAPSHOT.read_bytes())
        (scratch / capture.name).write_bytes(gzip.compress(b"[]"))
        with pytest.raises(ValueError, match="raw GitHub response digest mismatch"):
            public_issue_source.replay(fake)

    kernel = Kernel(scratch / "scope.sqlite")
    kernel.bootstrap("fixture-mission", "fixture-group", ("lead", "peer"), 4)
    service = SourceRevalidation(kernel, observation_grants=())
    before = kernel.events("fixture-mission")
    with pytest.raises(Rejected, match="unauthorized_source_observation"):
        service.bind(
            "fixture-mission",
            "issue-connector",
            principal="lead",
            content_sha256=pin,
            accepted_attempt="fixture-native-decision",
        )
    assert kernel.events("fixture-mission") == before
    with kernel.store.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM source_freshness").fetchone()
        assert not db.execute("SELECT 1 FROM source_revalidation_holds").fetchone()


if __name__ == "__main__":
    package, scratch = (Path(part).resolve() for part in sys.argv[1:3])
    sys.path[:0] = [str(package), str(HERE)]
    from collab_runtime import feishu_bridge, runner
    from collab_runtime.kernel import Kernel
    from test_c4_field_boundary import _api_scope, _bound_direct_route, _private_scope

    for module in (feishu_bridge, runner):
        assert Path(module.__file__).resolve().is_relative_to(package)
    schema = Kernel(scratch / "schema.sqlite")
    with schema.store.transaction(write=False) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == (
            5 if package.name == RELEASE else 6
        )
    scenarios = {
        "auth": _api_scope,
        "known_direct": _bound_direct_route,
        "private_scope": _private_scope,
        "native_router": _native_router,
        "port_recovery": _port_recovery,
        "source_replay": _source_replay,
    }
    scenarios[sys.argv[3]](scratch)
