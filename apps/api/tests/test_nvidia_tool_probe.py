import asyncio
import copy
import json

import pytest
from test_nvidia_embeddings import Admission, Response, Session, settings

from law_rag_api.nvidia_generation import GENERATION_MODEL
from law_rag_api.nvidia_tool_probe import ProbeError, ToolProbe, parse_selection


def envelope(*, tool=True):
    message = {"role": "assistant", "content": "" if tool else "확인"}
    if tool:
        message["tool_calls"] = [
            {
                "id": "call_korean_1",
                "type": "function",
                "function": {
                    "name": "ProbeSearch",
                    "arguments": json.dumps({"query": "태양광 공개 자료"}, ensure_ascii=False),
                },
            }
        ]
    return {
        "model": GENERATION_MODEL,
        "choices": [
            {"index": 0, "message": message, "finish_reason": "tool_calls" if tool else "stop"}
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }


def client(actions, admission=None):
    gate = admission or Admission()
    probe = ToolProbe(settings(), gate)
    calls, sessions = [], []
    actions = iter(actions)

    def session():
        result = Session(next(actions), calls)
        sessions.append(result)
        return result

    probe._sdk._async_client.get_async_session_fn = session
    return probe, gate, calls, sessions


def test_pinned_sdk_serializes_schema_korean_and_call_id_without_executing_tools():
    probe, gate, calls, sessions = client(
        [Response(envelope()), Response(envelope(tool=False)), Response(envelope(tool=False))]
    )
    report = asyncio.run(probe.run())
    assert report["status"] == "passed" and report["calls"] == gate.calls == 3
    assert report["executed_tools"] == 0
    assert calls[0]["tools"][0]["function"]["parameters"]["additionalProperties"] is False
    assert calls[0]["tool_choice"] == {"type": "function", "function": {"name": "ProbeSearch"}}
    assert calls[0]["max_tokens"] == 256
    assert calls[1]["tool_choice"] == calls[2]["tool_choice"] == "none"
    result = calls[1]["messages"][-1]
    assert result["role"] == "tool" and result["tool_call_id"] == "call_korean_1"
    assert "실제 검색은 수행하지 않았다" in result["content"]
    assert all(session.closed for session in sessions)
    assert probe._sdk._async_client.last_inputs == {}
    assert probe._sdk._async_client.last_response is None


@pytest.mark.parametrize(
    "arguments",
    ["{}", '{"query": 1}', '{"query":" "}', '{"query":"ok","url":"secret"}', "broken"],
)
def test_invalid_model_arguments_are_rejected_without_disclosing_content(arguments):
    data = envelope()
    data["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = arguments
    with pytest.raises(ProbeError, match="^invalid_tool_selection$"):
        parse_selection(json.dumps(data), required=True)


@pytest.mark.parametrize("failure", ["model", "choice", "empty", "many", "id", "name", "finish"])
def test_invalid_envelopes_and_unallowed_selections_fail(failure):
    data = envelope()
    choice = data["choices"][0]
    calls = choice["message"]["tool_calls"]
    if failure == "model":
        data["model"] = "another-model"
    elif failure == "choice":
        data["choices"].append(copy.deepcopy(choice))
    elif failure == "empty":
        calls.clear()
    elif failure == "many":
        calls.append(copy.deepcopy(calls[0]))
    elif failure == "id":
        calls[0]["id"] = ""
    elif failure == "name":
        calls[0]["function"]["name"] = "submit_contract"
    else:
        choice["finish_reason"] = "length"
    with pytest.raises(ProbeError):
        parse_selection(json.dumps(data), required=True)


def test_none_choice_rejects_unexpected_calls_and_empty_responses():
    with pytest.raises(ProbeError):
        parse_selection(json.dumps(envelope()), required=False)
    data = envelope(tool=False)
    data["choices"][0]["message"]["content"] = ""
    with pytest.raises(ProbeError):
        parse_selection(json.dumps(data), required=False)
    assert parse_selection(json.dumps(envelope(tool=False)), required=False) is None


def test_rate_limit_defers_shared_gate_without_retry_and_scrubs_sdk():
    probe, gate, calls, sessions = client([Response({}, status=429, headers={"Retry-After": "7"})])
    with pytest.raises(ProbeError, match="^probe_rate_limited$"):
        asyncio.run(probe.run())
    assert len(calls) == gate.calls == len(gate.deferred) == 1
    assert sessions[0].closed
    assert probe._sdk._async_client.last_response is None


def test_cancellation_closes_session_and_prevents_further_calls():
    probe, _, calls, sessions = client(["hang"])

    async def scenario():
        task = asyncio.create_task(probe.run())
        while not calls:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert len(calls) == 1 and sessions[0].closed
    assert probe._sdk._async_client.last_inputs == {}


def test_fourth_call_is_blocked_before_admission_or_transport():
    probe, gate, calls, _ = client([])
    probe.calls = 3
    with pytest.raises(ProbeError, match="^probe_call_limit$"):
        asyncio.run(probe._request([], required=True))
    assert gate.calls == 0 and calls == []


@pytest.mark.parametrize(
    "config",
    [
        {"environment": "production"},
        {"ai_mode": "disabled"},
        {"nvidia_generation_model": "another-model"},
        {"nvidia_base_url": "https://example.com/v1"},
    ],
)
def test_only_explicit_internal_selected_model_configuration_is_allowed(config):
    value = settings().model_copy(update=config)
    with pytest.raises(ProbeError, match="^probe_not_configured$"):
        ToolProbe(value, Admission())


def test_shared_admission_failure_stops_before_model_request():
    from law_rag_api.provider_budget import ProviderBudgetError

    class Unavailable(Admission):
        async def acquire(self, timeout_seconds):
            raise ProviderBudgetError("provider_budget_unavailable")

    probe, _, calls, _ = client([], Unavailable())
    with pytest.raises(ProbeError, match="^probe_admission_unavailable$"):
        asyncio.run(probe.run())
    assert calls == [] and probe.calls == 0


def test_local_deadline_failure_is_fixed_and_does_not_retry():
    class Expired(Admission):
        async def acquire(self, timeout_seconds):
            raise TimeoutError("private transport details")

    probe, _, calls, _ = client([], Expired())
    with pytest.raises(ProbeError, match="^probe_timeout$"):
        asyncio.run(probe.run())
    assert calls == [] and probe.calls == 0


def test_rejected_provider_request_does_not_retry_or_expose_body():
    probe, gate, calls, sessions = client([Response({"private": "not public"}, status=401)])
    with pytest.raises(ProbeError, match="^probe_request_failed$"):
        asyncio.run(probe.run())
    assert len(calls) == gate.calls == 1 and sessions[0].closed
