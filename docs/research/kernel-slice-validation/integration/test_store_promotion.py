"""Exercise opt-in store promotion with real release intents and simulated routes."""

from hashlib import sha256
import json

from collab_runtime.kernel import Kernel
from collab_runtime.native import Observation
from collab_runtime.native_review import NativeReviewGate
from collab_runtime.release_gate import DeliveryRoute, ReleaseGate


def terminal(kernel, aid, actor, payload, result):
    kernel.add_step("mission", aid, actor)
    kernel.admit("mission", aid, aid, actor, payload, reserve=1)
    kernel.claim(aid)
    kernel.accept(aid, aid + "-native")
    kernel.finish(aid, aid + "-native", "completed", result={"final_response": json.dumps(result)})


def setup(tmp_path):
    kernel = Kernel(tmp_path / "ledger.sqlite")
    kernel.bootstrap("mission", "evaluation", ("author", "reviewer"), 40)
    for actor in ("author", "reviewer"):
        kernel.bind("mission", actor, actor, "hermes", actor + "-device")
        kernel.attach_native_binding("mission", actor, authority=actor + "-profile", native_target=actor + "-session")
    kernel.bind("mission", "build", "author", "reviewed-local", "author-device")

    url = "https://example.org/requests/reading"
    review = NativeReviewGate(kernel)
    terminal(kernel, "proposal", "author", {}, {
        "proposal": "Read a saved page", "criteria": "Read with the network disconnected",
        "work_item": {"accepted_task": "Make a local reading app"}, "sources": [url],
    })
    frozen = review.freeze("mission", "proposal", {url: b"Read without an internet connection."}, expected_version=0)
    terminal(kernel, "decide", "reviewer", {"review_packet": frozen},
             {"revision": frozen["revision"], "reason": "Read original request", "verdict": "PASS"})
    decision = review.decide("mission", "decide")
    content = b"<!doctype html><title>Local reading</title>"

    class Build:
        def submit(self, claim):
            (tmp_path / "index.html").write_bytes(content)
            return "built"

        def query(self, claim):
            return Observation("built", "completed", result={
                "filename": "index.html", "artifact": "index.html", "sha256": sha256(content).hexdigest(),
                "release_notes": "Local reader", "announcement": "A dated draft for this release",
            })

    built = review.execute("mission", decision["decision_id"], binding="build", reserve=1, adapter=Build())
    gate = ReleaseGate(kernel)
    pin = gate.package("mission", built["attempt_id"], artifact_root=tmp_path, output_dir=tmp_path / "private")["sha256"]
    terminal(kernel, "private-acceptance", "reviewer", {"release_candidate": pin},
             {"candidate_sha256": pin, "verdict": "PASS", "reason": "Verified exact private bundle"})
    gate.accept("mission", pin, "private-acceptance")
    for action, channel in (("publish", "test-store"), ("promote", "test-feed")):
        gate.authorize("mission", pin, action=action, operator="test-operator", account="test-account",
                       channel=channel, scope="approved-preview", unit="requests", max_units=1)
    return gate, pin


class Port:
    def __init__(self, state):
        self.state = state
        self.submitted = []
        self.queried = []

    def submit(self, intent, bundle):
        assert sha256(bundle).hexdigest() == intent["candidate_sha256"]
        self.submitted.append(intent)
        return {**intent, "native_id": "native-" + intent["action"], "state": self.state, "public_version": "reader-v1"}

    def query(self, intent):
        self.queried.append(intent)
        return {**intent, "native_id": "native-" + intent["action"], "state": self.state, "public_version": "reader-v1"}


def observe(gate, aid, actor, receipt, changes=None):
    keys = ("request_id", "native_id", "candidate_sha256", "account", "channel", "scope", "public_version")
    subject = {key: receipt[key] for key in keys}
    terminal(gate.kernel, aid, actor, {"store_availability": subject}, {
        **subject, "verdict": "PASS", "observation": "installed", "device": "synthetic-physical-device",
        "evidence_sha256": "f" * 64, **(changes or {}),
    })


def test_promotion_requires_store_availability_and_post_publication_independent_witness(tmp_path):
    from store_promotion import promote_verified_store

    gate, pin = setup(tmp_path)
    store, feed = Port("submitted"), Port("succeeded")
    routes = {("publish", "test-account", "test-store"): DeliveryRoute(store, "requests", 1),
              ("promote", "test-account", "test-feed"): DeliveryRoute(feed, "requests", 1)}
    assert promote_verified_store(gate, "mission", pin, None, routes=routes)["reason"] == "published_version_required"
    submitted = gate.deliver("mission", pin, action="publish", routes=routes)
    observe(gate, "too-early", "reviewer", submitted["receipt"])
    assert promote_verified_store(gate, "mission", pin, "too-early", routes=routes)["reason"] == "published_version_required"

    store.state = "succeeded"
    published = gate.deliver("mission", pin, action="publish", routes=routes)
    observe(gate, "self-review", "author", published["receipt"])
    observe(gate, "wrong-version", "reviewer", published["receipt"], {"public_version": "other-version"})
    for attempt in ("too-early", "self-review", "wrong-version"):
        assert promote_verified_store(gate, "mission", pin, attempt, routes=routes)["reason"] == "verified_store_availability_required"
    assert feed.submitted == []

    observe(gate, "independent-install", "reviewer", published["receipt"])
    delivered = promote_verified_store(gate, "mission", pin, "independent-install", routes=routes)
    assert delivered["state"] == "succeeded"
    assert len(feed.submitted) == 1
    assert feed.submitted[0]["action"] == "promote"
    assert promote_verified_store(gate, "mission", pin, "independent-install", routes=routes) == delivered
    assert len(feed.submitted) == 1
