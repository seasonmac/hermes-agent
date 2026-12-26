"""Prove the local C4 connector consumes only sealed first-hand source evidence."""

from dataclasses import replace
from hashlib import sha256
import json
from sqlite3 import IntegrityError

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected, canonical


URL = "https://api.github.com/repos/example/inventory/issues/42"
CAPTURED_AT = "2026-11-22T10:00:00.000000+00:00"
LATER = "2026-11-22T11:00:00.000000+00:00"
LATEST = "2026-11-22T12:00:00.000000+00:00"


def capture(*, url=URL, display="Reported item", at=CAPTURED_AT, document=None):
    path = url.removeprefix("https://api.github.com/repos/")
    raw = canonical(
        document
        if document is not None
        else {
            "url": url,
            "html_url": "https://github.com/" + path,
            "number": int(path.rsplit("/", 1)[1]),
            "title": display,
        }
    ).encode()
    receipt = canonical(
        {
            "status": "completed",
            "mode": "public_research",
            "captures": [
                dict(
                    requested_url=url,
                    url=url,
                    status=200,
                    truncated=False,
                    mime="application/json",
                    bytes=len(raw),
                    sha256=sha256(raw).hexdigest(),
                    at=at,
                )
            ],
        }
    ).encode()
    return receipt, raw


def accepted_basis(url, receipt, raw):
    return dict(
        source_url=url,
        content_sha256=sha256(raw).hexdigest(),
        native_receipt_sha256=sha256(receipt).hexdigest(),
    )


def make_ledger(path, baseline):
    kernel = Kernel(path, clock=lambda: 1_800_000_000)
    kernel.bootstrap("mission", "group", ("analyst", "reviewer"), 20)
    kernel.add_step("mission", "source", "analyst")
    kernel.add_step("mission", "dependent", "reviewer")
    kernel.add_dependency("mission", "dependent", "source")
    kernel.bind("mission", "analyst-slot", "analyst", "hermes", "analyst-node")
    kernel.bind("mission", "reviewer-slot", "reviewer", "hermes", "reviewer-node")
    attempt = kernel.admit(
        "mission", "source", "accepted-source", "analyst-slot", {}, reserve=1
    )
    kernel.claim(attempt.attempt_id)
    kernel.accept(attempt.attempt_id, "accepted-source-native")
    kernel.finish(
        attempt.attempt_id,
        "accepted-source-native",
        "completed",
        result={"source_evidence": baseline},
    )
    kernel.verify("mission", "source", "operator")
    return kernel


@pytest.fixture
def source(tmp_path):
    original = capture()
    return make_ledger(
        tmp_path / "ledger.sqlite", accepted_basis(URL, *original)
    ), original


def authority(
    operation,
    event,
    receipt,
    *,
    source_url=URL,
    version=0,
    attempt="accepted-source",
    collaboration="group",
    collaboration_version=1,
):
    from c4_sealed_source_connector import CaptureGrant, CaptureScope

    scope = CaptureScope(
        "mission",
        collaboration,
        collaboration_version,
        source_url,
        attempt,
        operation,
        event,
        version,
    )
    return scope, CaptureGrant("reviewed-collector", scope, sha256(receipt).hexdigest())


def apply(kernel, archive, scope, grant, *, principal="reviewed-collector"):
    from c4_sealed_source_connector import apply_sealed_capture

    return apply_sealed_capture(
        kernel,
        principal=principal,
        scope=scope,
        grant=grant,
        native_receipt=archive[0],
        captured_bytes=archive[1],
    )


def dump(kernel):
    with kernel.store.transaction(write=False) as db:
        return tuple(db.iterdump())


def test_sealed_binding_and_changed_direct_source_fence_and_replay(source):
    kernel, original = source
    binding = apply(kernel, original, *authority("bind", "original", original[0]))
    assert (
        binding["version"] == 1
        and binding["capture"]["content_sha256"] == sha256(original[1]).hexdigest()
    )
    kernel.admit(
        "mission", "dependent", "pending-dependent", "reviewer-slot", {}, reserve=3
    )
    second = capture(at=LATER, display="Revised first-hand request")
    arguments = authority("observe", "changed", second[0], version=1)
    receipt = apply(kernel, second, *arguments)
    assert receipt["version"] == 2
    assert receipt["affected_steps"] == ["dependent", "source"]
    assert receipt["unsubmitted_attempts"] == ["pending-dependent"]
    assert kernel.step_state("mission", "source") == "verified"
    assert kernel.step_state("mission", "dependent") == "blocked"
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    before = dump(reopened)
    assert apply(reopened, second, *arguments) == receipt
    assert (
        apply(reopened, original, *authority("bind", "original", original[0]))
        == binding
    )
    assert dump(reopened) == before


@pytest.mark.parametrize(
    "case",
    [
        "no_grant",
        "wrong_principal",
        "forged_manifest",
        "wrong_bytes",
        "wrong_identity",
        "unaccepted_source",
        "wrong_accepted_attempt",
    ],
)
def test_seal_bytes_native_identity_and_accepted_basis_are_all_required(source, case):
    kernel, original = source
    archive = original
    if case == "wrong_identity":
        archive = capture(
            document={
                "url": URL,
                "html_url": "https://github.com/example/inventory/issues/43",
                "number": 43,
                "title": "Unrelated",
            }
        )
    if case == "unaccepted_source":
        archive = capture(
            display="A valid capture not included in the accepted decision"
        )
    scope, grant = authority(
        "bind",
        "original",
        archive[0],
        attempt="not-the-accepted-attempt"
        if case == "wrong_accepted_attempt"
        else "accepted-source",
    )
    if case == "forged_manifest":
        archive = capture(display="Rewritten native receipt and its fabricated digest")
    if case == "wrong_bytes":
        archive = archive[0], b"{}"
    before = dump(kernel)
    with pytest.raises((Rejected, ValueError)):
        apply(
            kernel,
            archive,
            scope,
            None if case == "no_grant" else grant,
            principal="other-collector"
            if case == "wrong_principal"
            else "reviewed-collector",
        )
    assert dump(kernel) == before


def test_sealed_bulk_index_never_becomes_a_source_version(source):
    kernel, _ = source
    index = "https://api.github.com/search/issues?q=inventory"
    raw = canonical({"items": [{"number": 42}]}).encode()
    receipt = canonical(
        {
            "status": "completed",
            "mode": "public_research",
            "captures": [
                dict(
                    requested_url=index,
                    url=index,
                    status=200,
                    truncated=False,
                    mime="application/json",
                    bytes=len(raw),
                    sha256=sha256(raw).hexdigest(),
                    at=CAPTURED_AT,
                )
            ],
        }
    ).encode()
    before = dump(kernel)
    with pytest.raises(Rejected, match="invalid_source_identity"):
        apply(
            kernel,
            (receipt, raw),
            *authority("bind", "index", receipt, source_url=index),
        )
    assert dump(kernel) == before


def test_stale_revision_and_older_capture_do_not_advance_source(source):
    kernel, original = source
    apply(kernel, original, *authority("bind", "original", original[0]))
    changed = capture(at=LATER, display="Current revision")
    apply(kernel, changed, *authority("observe", "changed", changed[0], version=1))
    before = dump(kernel)
    newer = capture(at=LATEST, display="Later revision")
    with pytest.raises(Rejected, match="revision_conflict"):
        apply(
            kernel, newer, *authority("observe", "stale-version", newer[0], version=1)
        )
    with pytest.raises(Rejected, match="stale_source_capture"):
        apply(
            kernel, original, *authority("observe", "backdated", original[0], version=2)
        )
    with pytest.raises(Rejected, match="source_capture_conflict"):
        apply(kernel, newer, *authority("observe", "changed", newer[0], version=2))
    assert dump(kernel) == before


def test_legitimate_collaboration_close_rejects_delayed_observation_and_old_replay(
    source,
):
    kernel, original = source
    original_args = authority("bind", "original", original[0])
    apply(kernel, original, *original_args)
    delayed = capture(at=LATER, display="Captured before collaboration closed")
    delayed_args = authority("observe", "delayed", delayed[0], version=1)
    assert kernel.close_collaboration("mission", "operator", 1) == {
        "collaboration_state": "closed",
        "collaboration_version": 2,
    }
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    before = dump(reopened)
    with pytest.raises(Rejected, match="collaboration_closed"):
        apply(reopened, delayed, *delayed_args)
    with pytest.raises(Rejected, match="collaboration_closed"):
        apply(reopened, original, *original_args)
    with pytest.raises(Rejected, match="collaboration_closed"):
        apply(
            reopened,
            delayed,
            *authority(
                "observe",
                "current-but-closed",
                delayed[0],
                version=1,
                collaboration_version=2,
            ),
        )
    assert dump(reopened) == before


@pytest.mark.parametrize(
    ("scope", "reason"),
    [
        ({"collaboration": "unrelated-group"}, "unauthorized_source_capture"),
        ({"collaboration_version": 2}, "revision_conflict"),
        ({"collaboration_version": True}, "revision_conflict"),
    ],
)
def test_open_collaboration_requires_exact_current_identity_and_version(
    source, scope, reason
):
    kernel, original = source
    old = dump(kernel)
    with pytest.raises(Rejected, match=reason):
        apply(kernel, original, *authority("bind", "wrong-scope", original[0], **scope))
    assert dump(kernel) == old
    apply(kernel, original, *authority("bind", "correct-scope", original[0]))
    newer = capture(at=LATER, display="Second source capture")
    reopened = Kernel(kernel.store.path, clock=kernel.clock)
    before = dump(reopened)
    with pytest.raises(Rejected, match=reason):
        apply(
            reopened,
            newer,
            *authority("observe", "wrong-scope", newer[0], version=1, **scope),
        )
    assert dump(reopened) == before


def test_capture_receipt_failure_rolls_back_source_invalidation(source):
    kernel, original = source
    apply(kernel, original, *authority("bind", "original", original[0]))
    kernel.admit(
        "mission", "dependent", "pending-dependent", "reviewer-slot", {}, reserve=3
    )
    with kernel.store.transaction() as db:
        db.execute("""CREATE TRIGGER fail_source_receipt BEFORE INSERT ON journal
                      WHEN NEW.event='c4_sealed_source_applied'
                      BEGIN SELECT RAISE(ABORT, 'fixture source receipt error'); END""")
    changed = capture(at=LATER, display="Revised first-hand request")
    before = dump(kernel)
    with pytest.raises(IntegrityError, match="fixture source receipt error"):
        apply(kernel, changed, *authority("observe", "changed", changed[0], version=1))
    assert dump(kernel) == before
    assert kernel.attempt("pending-dependent").state == "pending"
