"""Apply one sealed advisory budget at the existing disposable worker's HTTP boundary."""

from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
import threading

from c4_advisory_wire import prepare_advisory_request


_USAGE = ("prompt_tokens", "completion_tokens", "total_tokens")


def _retain_usage(evidence, response):
    record = evidence.records[0]
    record.update(http_status=response.status_code, headers_received=datetime.now(UTC).isoformat())
    evidence.persist()
    if not response.is_success:
        return
    response.read()
    try:
        reply = response.json()
    except ValueError:
        return
    if not isinstance(reply, dict):
        return
    response_id, usage = reply.get("id"), reply.get("usage")
    if isinstance(response_id, str) and 0 < len(response_id) <= 512 and response_id.isprintable():
        record["provider_response_id"] = response_id
    if isinstance(usage, dict):
        record["provider_usage"] = {key: usage[key] for key in _USAGE
                                    if type(usage.get(key)) is int and usage[key] >= 0}
    evidence.persist()


def _check_response(response, prepared, total):
    if not response.is_success:
        return
    try:
        reply = response.json()
        choice, = reply["choices"]
        message = choice["message"]
        usage = reply["usage"]
        inputs, outputs, used = (usage[key] for key in _USAGE)
        accepted = (
            not message.get("tool_calls")
            and {"function_call", "function_calls"}.isdisjoint(message)
            and all(type(count) is int and count >= 0 for count in (inputs, outputs, used))
            and inputs <= prepared.input_tokens_bound
            and outputs <= prepared.completion_cap
            and inputs + outputs == used <= total
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        accepted = False
    if not accepted:
        raise PermissionError("advisory response differs from bounded tool-free usage contract")


def guarded_provider_evidence(base, policy, counter, *, permit_transport=nullcontext):
    """Bind the existing ProviderEvidence in a dedicated, single-use worker process."""
    import httpx

    lock = threading.Lock()
    installed = attempted = False

    class AdvisoryProviderEvidence(base):
        def __init__(self, folder, endpoint, *, model=None, **kwargs):
            nonlocal installed
            if model != policy.model or endpoint.rstrip("/") + "/chat/completions" != policy.endpoint:
                raise PermissionError("loaded provider differs from authorized advisory route")
            with lock:
                if installed:
                    raise PermissionError("advisory transport is already installed")
                original = httpx.Client._send_single_request

                def send_and_retain_usage(client, request):
                    response = original(client, request)
                    # Keep provider accounting even if the inherited choice parser rejects the reply.
                    _retain_usage(self, response)
                    return response

                httpx.Client._send_single_request = send_and_retain_usage
                try:
                    super().__init__(folder, endpoint, model=model, **kwargs)
                except Exception:
                    httpx.Client._send_single_request = original
                    raise
                recorded_send = httpx.Client._send_single_request
                installed = True

            def send(client, request):
                nonlocal attempted
                with lock:
                    if attempted:
                        raise PermissionError("advisory transport already attempted")
                    attempted = True
                    if request.method != "POST" or len(self.records) != 1:
                        raise PermissionError("advisory requires one authorized provider POST")
                    try:
                        prepared = prepare_advisory_request(request.content, endpoint=str(request.url),
                                                           policy=policy, counter=counter)
                    except (httpx.RequestNotRead, ValueError) as error:
                        raise PermissionError("advisory request failed its pre-dispatch budget or scope") from error
                    self.records[0]["advisory_budget"] = {
                        "total_cap": policy.total_tokens,
                        "input_tokens_bound": prepared.input_tokens_bound,
                        "completion_cap": prepared.completion_cap,
                        "input_sha256": prepared.input_sha256,
                        "body_sha256": sha256(prepared.body).hexdigest(),
                        "renderer_sha256": policy.renderer_sha256,
                        "counter_sha256": policy.counter_sha256,
                    }
                    self.persist()

                headers = request.headers.copy()
                for name in ("host", "content-length", "content-encoding", "transfer-encoding"):
                    headers.pop(name, None)
                headers["content-type"] = "application/json"
                replacement = httpx.Request("POST", prepared.endpoint, headers=headers,
                                            content=prepared.body, extensions=request.extensions)
                try:
                    with permit_transport():
                        response = recorded_send(client, replacement)
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise PermissionError("advisory transport or result did not satisfy its frozen contract") from error
                _check_response(response, prepared, policy.total_tokens)
                return response

            httpx.Client._send_single_request = send

    return AdvisoryProviderEvidence
