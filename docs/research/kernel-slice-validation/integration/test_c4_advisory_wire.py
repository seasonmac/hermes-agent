"""Check the C4 provider byte-and-budget boundary without a transport."""

from dataclasses import replace
from hashlib import sha256
import json

import pytest


ENDPOINT = "https://provider.example/operator/v1/chat/completions"
MODEL = "dedicated-model"
RENDERER = "a" * 64
COUNTER = "b" * 64
MESSAGES = [
    {"role": "system", "content": "附上路由建议。"},
    {"role": "user", "content": "Select a candidate from the frozen choice."},
]


class TrustedOfflineCounter:
    model = MODEL
    renderer_sha256 = RENDERER
    counter_sha256 = COUNTER

    def __init__(self, count=41):
        self.count = count
        self.inputs = []

    def count_upper_bound(self, input_body):
        self.inputs.append(input_body)
        return self.count


def prepare(*, raw=None, counter=None, endpoint=ENDPOINT, policy_changes=None, **wire):
    from c4_advisory_wire import AdvisoryWirePolicy, prepare_advisory_request

    policy = AdvisoryWirePolicy(
        endpoint=ENDPOINT, model=MODEL, renderer_sha256=RENDERER,
        counter_sha256=COUNTER, total_tokens=50,
    )
    policy = replace(policy, **(policy_changes or {}))
    if raw is None:
        raw = json.dumps({"model": MODEL, "messages": MESSAGES, **wire}).encode()
    return prepare_advisory_request(raw, endpoint=endpoint, policy=policy, counter=counter)


def test_counter_sees_exact_final_non_cap_body_and_grows_no_budget():
    counter = TrustedOfflineCounter()
    request = prepare(counter=counter, max_completion_tokens=25)
    expected_input = {
        "messages": MESSAGES, "model": MODEL, "n": 1, "stream": False,
        "response_format": {"type": "json_object"},
    }
    assert request.endpoint == ENDPOINT
    assert request.input_tokens_bound == 41
    assert request.completion_cap == 9
    assert len(counter.inputs) == 1
    assert request.input_sha256 == sha256(counter.inputs[0]).hexdigest()
    assert json.loads(counter.inputs[0]) == expected_input
    assert json.loads(request.body) == {**expected_input, "max_completion_tokens": 9}
    assert MESSAGES[0]["content"].encode() in request.body


@pytest.mark.parametrize("requested,expected", [(None, 9), (4, 4)])
def test_pinned_older_output_field_uses_remaining_or_requested_cap(requested, expected):
    counter = TrustedOfflineCounter()
    fields = {} if requested is None else {"max_tokens": requested}
    request = prepare(
        counter=counter, policy_changes={"completion_field": "max_tokens"}, **fields
    )
    body = json.loads(request.body)
    assert body["max_tokens"] == request.completion_cap == expected
    assert "max_completion_tokens" not in body
    assert "max_tokens" not in json.loads(counter.inputs[0])


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "another-model"}, {"stream": True}, {"stream": 0}, {"n": 2}, {"n": True},
        {"tools": []}, {"functions": []}, {"function_call": "none"}, {"tool_choice": "none"},
        {"web_search_options": {}}, {"modalities": ["audio"]}, {"batch": []},
        {"enable_thinking": False}, {"reasoning_effort": "low"},
        {"response_format": {"type": "json_schema"}}, {"max_tokens": 3},
        {"max_completion_tokens": None}, {"max_completion_tokens": True},
        {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
        {"messages": [{"role": "tool", "content": "unexpected old tool output"}]},
        {"messages": [{"role": "user", "content": "text", "function_call": None}]},
        {"messages": [{"role": "user", "content": "text"}, {"role": "user", "content": "more"}]},
    ],
)
def test_wrong_or_side_effect_capable_wire_body_is_denied_before_count(changes):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, **changes)
    assert counter.inputs == []


@pytest.mark.parametrize(
    "raw",
    [
        b'{"model":"dedicated-model","model":"dedicated-model","messages":[{"role":"user","content":"x"}]}',
        b'{"model":"dedicated-model","messages":[{"role":"user","role":"user","content":"x"}]}',
        b'{"model":"dedicated-model","n":NaN,"messages":[{"role":"user","content":"x"}]}',
        b'{"model":"dedicated-model","messages":[{"role":"user","content":"\\ud800"}]}',
        b'{"model":"dedicated-model","messages":[{"role":"user","content":"x"}]}{}',
        b'{"model":"dedicated-model","messages":[{"role":"user","content":"\xff"}]}',
    ],
)
def test_ambiguous_or_invalid_json_never_reaches_counter(raw):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(raw=raw, counter=counter)
    assert counter.inputs == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://provider.example/operator/v1/chat/completions",
        "https://provider.example/operator/v1/chat/completions?",
        "https://provider.example/operator/v1/chat/completions#",
        "https://provider.example/operator/../v1/chat/completions",
        "https://provider.example/operator/%2e/v1/chat/completions",
        "https://owner@provider.example/operator/v1/chat/completions",
        "https://provider.example/operator/v1/chat",
        "https://provider.example/operator//v1/chat/completions",
        "https://provider.example:0/operator/v1/chat/completions",
    ],
)
def test_even_an_identical_pin_does_not_authorize_an_ambiguous_endpoint(endpoint):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, endpoint=endpoint, policy_changes={"endpoint": endpoint})
    assert counter.inputs == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://replacement.example/operator/v1/chat/completions",
        "https://provider.example/other/v1/chat/completions",
    ],
)
def test_pinned_origin_and_full_path_are_checked_before_count(endpoint):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, endpoint=endpoint)
    assert counter.inputs == []


@pytest.mark.parametrize(
    "member,replacement",
    [("model", "different"), ("renderer_sha256", "c" * 64), ("counter_sha256", "c" * 64)],
)
def test_mismatched_counter_identity_is_refused_without_counting(member, replacement):
    counter = TrustedOfflineCounter()
    setattr(counter, member, replacement)
    with pytest.raises(ValueError):
        prepare(counter=counter)
    assert counter.inputs == []


@pytest.mark.parametrize("count", [50, 51, -1, 0, True, 2.0, None])
def test_missing_or_no_remaining_input_budget_is_refused(count):
    counter = TrustedOfflineCounter(count=count)
    with pytest.raises(ValueError):
        prepare(counter=counter)
    assert len(counter.inputs) == 1


@pytest.mark.parametrize("total", [0, -1, True, "50"])
def test_invalid_authorized_budget_does_not_reach_counter(total):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, policy_changes={"total_tokens": total})
    assert counter.inputs == []


def test_unprovisioned_counter_never_prepares_provider_bytes():
    with pytest.raises(ValueError):
        prepare()


@pytest.mark.parametrize(
    "pair", [("enable_thinking", False), ("reasoning_effort", "low")]
)
def test_exact_authorized_reasoning_parameter_is_counted_and_sent(pair):
    counter = TrustedOfflineCounter()
    request = prepare(
        counter=counter, policy_changes={"reasoning_parameters": (pair,)}, **dict([pair])
    )
    expected = dict([pair])
    name = pair[0]
    assert json.loads(counter.inputs[0])[name] == expected[name]
    assert json.loads(request.body)[name] == expected[name]
    assert sha256(counter.inputs[0]).hexdigest() == request.input_sha256


@pytest.mark.parametrize("wire", [{}, {"enable_thinking": 0}, {"enable_thinking": True},
                                  {"enable_thinking": False, "reasoning_effort": "low"}])
def test_reasoning_parameter_must_match_policy_exactly_before_count(wire):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(
            counter=counter, policy_changes={"reasoning_parameters": (("enable_thinking", False),)},
            **wire,
        )
    assert counter.inputs == []


@pytest.mark.parametrize(
    "policy_rules",
    [
        (("enable_thinking", 0),),
        (("reasoning_effort", "high"),),
        (("function_call", "none"),),
        (("enable_thinking", False), ("reasoning_effort", "low")),
        ("enable_thinking", False),
        [("enable_thinking", False)],
    ],
)
def test_unsupported_reasoning_policy_does_not_count(policy_rules):
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, policy_changes={"reasoning_parameters": policy_rules})
    assert counter.inputs == []


def test_malformed_completion_field_fails_before_count():
    counter = TrustedOfflineCounter()
    with pytest.raises(ValueError):
        prepare(counter=counter, policy_changes={"completion_field": ["max_tokens"]})
    assert counter.inputs == []
