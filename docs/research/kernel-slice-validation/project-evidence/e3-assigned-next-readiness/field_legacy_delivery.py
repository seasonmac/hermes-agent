"""Deliver one previously retained legacy completion under its original route."""

from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from json import JSONDecodeError
from urllib.error import HTTPError

from field_legacy_reconciliation import _digest, read_cutover_result


@dataclass(frozen=True)
class LegacyResultRoute:
    """The trusted operator's authenticated current transport for the original node.

    The operator binds `post` to the current controller and original ledger,
    using the independently authenticated original node credential. The callable
    implements the BridgeClient contract: one POST to /v1/result, without
    redirects or retries. The route pins are local scope assertions supplied by
    that trusted binding. They confer no authority to construct a binding.
    """

    node: str
    roster_sha256: str
    post: Callable[[str, dict], object]


def deliver_original_result(*, controller, gateway, mission, attempt, trigger, node, roster_sha256, route):
    """Try the exact sealed completion once and report only its receipt digest.

    An unavailable listener or lost acknowledgement can be reconciled against
    the original attempt and may be retried with the same sealed evidence. A
    missing original result is ineligible. A transport acknowledgement alone
    does not attest a ledger delta or close a usage reservation.
    """
    if (type(route) is not LegacyResultRoute or not callable(route.post)
            or (route.node, route.roster_sha256) != (node, roster_sha256)):
        raise ValueError("legacy_result_route_mismatch")
    result = read_cutover_result(controller=controller, gateway=gateway, mission=mission, attempt=attempt,
                                 trigger=trigger, node=node, roster_sha256=roster_sha256)
    result_pin = _digest(result)
    try:
        response = route.post("result", result)
    except HTTPError as error:
        if error.code >= 500:
            raise ConnectionError("legacy_result_ack_unknown") from None
        raise ValueError("legacy_result_not_acknowledged") from None
    except (HTTPException, OSError):
        raise ConnectionError("legacy_result_ack_unknown") from None
    except JSONDecodeError:
        raise ValueError("legacy_result_ack_invalid") from None
    if type(response) is not dict or response != {"projection": None}:
        raise ValueError("legacy_result_ack_invalid")
    return {"status": "original_result_acknowledged", "receipt_sha256": result_pin}
