"""Test the context-only inbox against the real local Mission ledger."""

import pytest

from collab_runtime.kernel import Kernel
from collab_runtime.store import Rejected


SCOPE = ("mission", "collaboration", "sources", "author")


@pytest.fixture
def ledger(tmp_path):
    now = [100]
    kernel = Kernel(tmp_path / "ledger.sqlite", clock=lambda: now[0])
    for mission in ("mission", "other"):
        kernel.bootstrap(mission, "collaboration", ("author", "reader"), 20)
    return kernel, now


def inbox(kernel, *, grants=((*SCOPE, "reader"),)):
    from context_subscription import ContextSubscriptions

    return ContextSubscriptions(kernel, grants=grants)


def publish(
    service, *, summary="The source has changed.", version=1, principal="author"
):
    return service.publish(
        SCOPE,
        principal=principal,
        context_id="source-a",
        version=version,
        source="source-a-v1",
        summary=summary,
        expires_at=110,
    )


def test_publication_is_immutable_and_does_not_create_work(ledger):
    kernel, now = ledger
    service = inbox(kernel)
    service.set_subscription(
        SCOPE, principal="reader", enabled=True, expected_version=0
    )
    before = kernel.status("mission")
    with pytest.raises(Rejected, match="unauthorized_context"):
        publish(service, principal="reader")
    published = publish(service)
    restarted = Kernel(kernel.store.path, clock=lambda: now[0])
    service = inbox(restarted)
    assert publish(service) == published
    with pytest.raises(Rejected, match="context_version_conflict"):
        publish(service, summary="Changed evidence.")
    (received,) = service.read(SCOPE, principal="reader")
    assert received == published
    assert received["context"]["summary"] == "The source has changed."
    assert received["context"]["scope"] == list(SCOPE)
    assert received["context"]["subscribers"] == {"reader": 1}
    assert service.read(SCOPE, principal="reader") == [received]
    assert restarted.status("mission") == before
    assert restarted.messages("mission") == []
    with restarted.store.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM steps").fetchone()[0] == 0
    now[0] = 110
    assert service.read(SCOPE, principal="reader") == []
    with pytest.raises(Rejected, match="context_expired"):
        publish(service, version=2)


def test_revocation_and_resubscription_cannot_backfill_old_publications(ledger):
    kernel, now = ledger
    service = inbox(kernel)
    with pytest.raises(Rejected, match="unauthorized_context"):
        service.set_subscription(
            SCOPE, principal="author", enabled=True, expected_version=0
        )
    with pytest.raises(Rejected, match="unauthorized_context"):
        service.set_subscription(
            ("other", *SCOPE[1:]), principal="reader", enabled=True, expected_version=0
        )
    first = service.set_subscription(
        SCOPE, principal="reader", enabled=True, expected_version=0
    )
    assert (
        service.set_subscription(
            SCOPE, principal="reader", enabled=True, expected_version=0
        )
        == first
    )
    old = publish(service)
    service.set_subscription(
        SCOPE, principal="reader", enabled=False, expected_version=1
    )
    service = inbox(Kernel(kernel.store.path, clock=lambda: now[0]))
    with pytest.raises(Rejected, match="inactive_subscription"):
        service.read(SCOPE, principal="reader")
    with pytest.raises(Rejected, match="revision_conflict"):
        service.set_subscription(
            SCOPE, principal="reader", enabled=True, expected_version=0
        )
    assert publish(service) == old
    service.set_subscription(
        SCOPE, principal="reader", enabled=True, expected_version=2
    )
    assert service.read(SCOPE, principal="reader") == []
    new = publish(service, version=2)
    assert service.read(SCOPE, principal="reader") == [new]
    with pytest.raises(Rejected, match="unauthorized_context"):
        inbox(kernel, grants=()).read(SCOPE, principal="reader")
    kernel.close_collaboration("mission", "operator", 1)
    with pytest.raises(Rejected, match="collaboration_closed"):
        service.read(SCOPE, principal="reader")
