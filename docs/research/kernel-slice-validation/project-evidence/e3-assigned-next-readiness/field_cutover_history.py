"""Keep custody of one original legacy completion during a controller switch."""

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3

from field_legacy_cutover_guard import _ledger_pin, _unchanged_hold, runtime_source_pin, verify_legacy_cutover
from field_legacy_delivery import LegacyResultRoute, deliver_original_result
from field_legacy_reconciliation import _controller_claim, _digest, _snapshot, _terminal_matches, read_cutover_result


_IDENTITY = {"mission", "attempt", "trigger", "node", "roster_sha256"}


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class LedgerSnapshot:
    """Seal of a standalone SQLite backup and independently observed live identity.

    Device and inode belong to the original ledger. The trusted collector
    samples the wall clock when it establishes the SQLite read snapshot, and
    binds the release to the observed controller or stopped service boundary.
    """

    reference: tuple[Path, str]
    device: int
    inode: int
    release: str
    observed_at_ns: int


@dataclass(frozen=True)
class Classification:
    status: str
    snapshot: LedgerSnapshot
    ledger_sha256: str
    receipt_sha256: str | None = None


class CutoverHistory:
    """Prove unchanged history or the precise effect of one original receipt.

    The caller independently binds the release-to-runtime pins, the original
    identity and route credentials, and the gateway archive. The caller holds
    the cutover lock across captures and maintains a durable one-shot recovery
    marker across invocations. The only writable ledger operation offered here
    is a single authenticated result delivery through that route.
    """

    def __init__(self, *, contract: Mapping, runtimes: Mapping[str, tuple[Path, str]],
                 identity: Mapping[str, str], read_original_gateway: Callable[[], tuple[Path, str] | None]):
        if (identity.keys() != _IDENTITY
                or any(not isinstance(value, str) or not value.strip() for value in identity.values())
                or not _sha256(identity["roster_sha256"])
                or not callable(read_original_gateway)):
            raise ValueError("invalid original legacy cutover evidence binding")
        self._contract = deepcopy(dict(contract))
        self._runtimes = {release: (Path(path), pin) for release, (path, pin) in runtimes.items()}
        self._identity = dict(identity)
        self._read_gateway = read_original_gateway
        self._recovery_attempted = False

    @property
    def identity(self) -> dict[str, str]:
        return self._identity.copy()

    def read_original_gateway(self) -> tuple[Path, str] | None:
        return self._read_gateway()

    def _check_runtime(self, release):
        runtime, pin = self._runtimes[release]
        if runtime_source_pin(runtime) != pin:
            raise ValueError("cutover runtime package differs from its independent pin")

    def check_binding(self, contract: Mapping, packages: Mapping[str, Path]):
        """Bind the local verifier to the approved configuration and releases."""
        if _digest(self._contract) != _digest(dict(contract)):
            raise ValueError("cutover config differs from the approved controller config")
        if {release: Path(path) for release, path in packages.items()} != {
            release: runtime[0] for release, runtime in self._runtimes.items()
        }:
            raise ValueError("cutover runtime package paths differ from the approved releases")
        for release in packages:
            self._check_runtime(release)

    def _validate_pair(self, before, current):
        for snapshot in (before, current):
            if (type(snapshot) is not LedgerSnapshot or not _sha256(snapshot.release)
                    or snapshot.release not in self._runtimes
                    or not _sha256(self._runtimes[snapshot.release][1])
                    or type(snapshot.observed_at_ns) is not int or snapshot.observed_at_ns <= 0
                    or type(snapshot.device) is not int or snapshot.device < 0
                    or type(snapshot.inode) is not int or snapshot.inode <= 0):
                raise ValueError("invalid cutover snapshot or release binding")
        if (before.device, before.inode) != (current.device, current.inode):
            raise ValueError("cutover ledger lineage changed")
        if before.observed_at_ns >= current.observed_at_ns:
            raise ValueError("cutover snapshots are out of order")

    def _classify(self, before, current, gateway):
        self._validate_pair(before, current)
        try:
            with ExitStack() as stack:
                old, new = (_snapshot(item.reference, stack) for item in (before, current))
                for db in (old, new):
                    if any(row[2] in ("virtual", "shadow") for row in db.execute("PRAGMA main.table_list")):
                        raise ValueError("cutover evidence contains unsupported SQLite tables")
                observed = _ledger_pin(new)
                if _ledger_pin(old) == observed:
                    return Classification("unchanged", current, observed)
                last = old.execute("SELECT coalesce(max(seq),0) FROM journal").fetchone()[0]
                accepted = new.execute(
                    "SELECT recorded_at_ns FROM journal WHERE seq>? ORDER BY seq LIMIT 1", (last,),
                ).fetchone()
        except (AttributeError, IndexError, OSError, TypeError, sqlite3.Error) as error:
            raise ValueError("invalid sealed cutover snapshot") from error
        lower, upper = before.observed_at_ns + 1, current.observed_at_ns
        if accepted is None or type(accepted[0]) is not int or not lower <= accepted[0] <= upper:
            raise ValueError("cutover change lacks a result within the observed interval")
        gateway = self.read_original_gateway() if gateway is None else gateway
        if gateway is None:
            raise ValueError("original legacy completion evidence unavailable")

        def resolve_original(**identity):
            return read_cutover_result(controller=before.reference, gateway=gateway, **identity)

        evidence = verify_legacy_cutover(
            before=before.reference, after=current.reference, contract=self._contract,
            runtime=self._runtimes[current.release], accepted_at_ns=accepted[0],
            accepted_interval_ns=(lower, upper), resolve_original=resolve_original, **self._identity,
        )
        return Classification(evidence["status"], current, observed, evidence["receipt_sha256"])

    def classify(self, before: LedgerSnapshot, current: LedgerSnapshot) -> Classification:
        """Validate independently sealed history between ordered observations."""
        return self._classify(before, current, None)

    def _check_recovery_hold(self, current):
        try:
            self._check_runtime(current.release)
            with ExitStack() as stack:
                db = _snapshot(current.reference, stack)
                claim, _, _ = _controller_claim(db, **self._identity)
                if (claim["state"] != "claimed" or claim["native_id"] is not None
                        or _terminal_matches(db, claim, None, self._identity["trigger"])):
                    raise ValueError("original legacy claim is not held for recovery")
                _unchanged_hold(db, claim, False)
        except (AttributeError, KeyError, OSError, TypeError, sqlite3.Error) as error:
            raise ValueError("invalid sealed legacy claim for recovery") from error

    def recover(self, before: LedgerSnapshot, current: LedgerSnapshot, *,
                capture_current: Callable[[], LedgerSnapshot], route: LegacyResultRoute,
                gateway: tuple[Path, str] | None = None) -> Classification:
        """Deliver the retained receipt once, then independently prove the write."""
        if self._recovery_attempted:
            raise ValueError("legacy receipt recovery already attempted")
        self._recovery_attempted = True
        prior = self._classify(before, current, gateway)
        if prior.status == "exact_original_completion":
            return prior
        self._check_recovery_hold(current)
        gateway = self.read_original_gateway() if gateway is None else gateway
        if gateway is None:
            raise ValueError("original legacy completion evidence unavailable")
        try:
            deliver_original_result(controller=current.reference, gateway=gateway, route=route, **self._identity)
        except ConnectionError:
            # A disconnect may happen after the controller commits the result.
            pass
        observed = capture_current()
        self._validate_pair(current, observed)
        if observed.release != current.release:
            raise ValueError("controller release changed during legacy receipt recovery")
        outcome = self._classify(current, observed, gateway)
        if outcome.status != "exact_original_completion":
            raise ValueError("legacy receipt recovery is unconfirmed")
        return outcome
