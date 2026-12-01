"""Operator-only, three-call compatibility probe; never executes a selected tool."""

import argparse
import asyncio
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableBinding
from langchain_nvidia_ai_endpoints import ChatNVIDIA
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .http_retry import retry_after_time
from .nvidia_embeddings import BASE_URL, Admission
from .nvidia_generation import GENERATION_MODEL
from .provider_budget import ProviderBudgetError, open_provider_budget
from .settings import Settings


class ProbeError(Exception):
    """Only fixed error codes may leave this evaluation boundary."""


class ProbeSearch(BaseModel):
    """Select a public Korean search query for a synthetic compatibility test."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    query: str = Field(min_length=1, max_length=160, pattern=r"\S")


@dataclass(frozen=True)
class Selection:
    call_id: str
    arguments: ProbeSearch


def parse_selection(raw: str, *, required: bool) -> Selection | None:
    """Validate raw envelope before the SDK discards model/choice information."""
    try:
        if len(raw) > 16000:
            raise ValueError
        data = json.loads(raw)
        choices = data["choices"]
        if data.get("model") != GENERATION_MODEL or len(choices) != 1:
            raise ValueError
        choice = choices[0]
        message = choice["message"]
        if choice["index"] != 0 or message["role"] != "assistant":
            raise ValueError
        calls = message.get("tool_calls") or []
        if not required:
            if calls or choice["finish_reason"] != "stop":
                raise ValueError
            if not isinstance(message.get("content"), str) or not message["content"].strip():
                raise ValueError
            return None
        if choice["finish_reason"] != "tool_calls" or len(calls) != 1:
            raise ValueError
        call = calls[0]
        call_id = call["id"]
        if (
            call["type"] != "function"
            or not isinstance(call_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", call_id)
            or call["function"]["name"] != "ProbeSearch"
        ):
            raise ValueError
        arguments = ProbeSearch.model_validate_json(call["function"]["arguments"])
        return Selection(call_id, arguments)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, ValidationError):
        raise ProbeError("invalid_tool_selection") from None


class ToolProbe:
    def __init__(self, settings: Settings, admission: Admission) -> None:
        if (
            settings.environment != "development"
            or settings.vercel_env is not None
            or settings.ai_mode != "live"
            or not settings.nvidia_api_key
            or not settings.nvidia_api_key.get_secret_value().strip()
            or settings.nvidia_base_url.rstrip("/") != BASE_URL
            or settings.nvidia_generation_model != GENERATION_MODEL
        ):
            raise ProbeError("probe_not_configured")
        self._admission = admission
        self.calls = 0
        self._lock = asyncio.Lock()
        self._sdk = ChatNVIDIA(
            model=GENERATION_MODEL,
            api_key=settings.nvidia_api_key.get_secret_value(),
            base_url=BASE_URL,
            temperature=0,
            max_completion_tokens=256,
            usage_telemetry_enabled=False,
        )
        self._sdk._async_client.timeout = 100
        self._sdk._async_client.interval = 180

    async def _request(
        self, messages: list[BaseMessage], *, required: bool
    ) -> tuple[str, AIMessage]:
        # Serial calls avoid sharing SDK last_response/last_inputs between requests.
        async with self._lock:
            try:
                if self.calls >= 3:
                    raise ProbeError("probe_call_limit")
                async with asyncio.timeout(110):
                    await self._admission.acquire(40)
                    bound = self._sdk.bind_tools(
                        [ProbeSearch], tool_choice="ProbeSearch" if required else "none"
                    )
                    if not isinstance(bound, RunnableBinding):
                        raise ProbeError("sdk_tool_mapping_failed")
                    _, payload, headers = self._sdk._prepare_inputs_and_payload(
                        messages,
                        None,
                        stream=False,
                        **bound.kwargs,
                        reasoning_effort="none",
                        chat_template_kwargs={"enable_thinking": False},
                    )
                    self.calls += 1
                    # Bypass invoke callbacks and structured-output fallback requests.
                    raw = await self._sdk._async_client.aget_req(
                        payload=payload, extra_headers=headers
                    )
                    selected = parse_selection(raw, required=required)
                    result = self._sdk._process_generate_response(raw).generations[0].message
                    if not isinstance(result, AIMessage):
                        raise ProbeError("sdk_tool_mapping_failed")
                    if selected and result.tool_calls != [
                        {
                            "name": "ProbeSearch",
                            "args": selected.arguments.model_dump(),
                            "id": selected.call_id,
                            "type": "tool_call",
                        }
                    ]:
                        raise ProbeError("sdk_tool_mapping_failed")
                    return raw, result
            except asyncio.CancelledError:
                raise
            except ProbeError:
                raise
            except ProviderBudgetError:
                raise ProbeError("probe_admission_unavailable") from None
            except TimeoutError:
                raise ProbeError("probe_timeout") from None
            except Exception:
                response = self._sdk._async_client.last_response
                status = getattr(response, "status", None)
                if status == 429 and response is not None:
                    now = datetime.now(UTC)
                    until = retry_after_time(response.headers.get("Retry-After"), now)
                    await self._admission.defer(until or now + timedelta(seconds=60))
                    raise ProbeError("probe_rate_limited") from None
                raise ProbeError("probe_request_failed") from None
            finally:
                self._sdk._async_client.last_inputs = {}
                self._sdk._async_client.last_response = None
                self._sdk._client.last_inputs = {}
                self._sdk._client.last_response = None

    async def run(self) -> dict[str, bool | int | str]:
        try:
            async with asyncio.timeout(120):
                query = "태양광 공개 자료"
                messages: list[BaseMessage] = [
                    SystemMessage(
                        "비민감 합성 검사다. 요청된 도구만 선택하고 법률 답변은 하지 않는다."
                    ),
                    HumanMessage(f"ProbeSearch를 query='{query}'로 한 번 선택해 주세요."),
                ]
                raw, response = await self._request(messages, required=True)
                selected = parse_selection(raw, required=True)
                if selected is None or selected.arguments.query != query:
                    raise ProbeError("korean_arguments_mismatch")
                messages.extend(
                    [
                        response,
                        ToolMessage(
                            content="합성 결과: 실제 검색은 수행하지 않았다. 확인이라고 답하세요.",
                            tool_call_id=selected.call_id,
                            name="ProbeSearch",
                        ),
                    ]
                )
                await self._request(messages, required=False)
                await self._request(
                    [HumanMessage("도구가 필요 없는 합성 검사다. 확인이라고 답하세요.")],
                    required=False,
                )
                return {
                    "status": "passed",
                    "model": GENERATION_MODEL,
                    "calls": self.calls,
                    "korean_arguments": True,
                    "sdk_call_id_mapping": True,
                    "tool_result_roundtrip": True,
                    "no_tool": True,
                    "executed_tools": 0,
                }
        except TimeoutError:
            raise ProbeError("probe_timeout") from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Explicitly allow at most 3 model calls"
    )
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required; no requests were sent")

    async def execute() -> dict[str, bool | int | str]:
        settings = Settings()
        if not settings.database_url:
            raise ProbeError("probe_not_configured")
        async with open_provider_budget(settings.database_url, rpm=settings.nvidia_rpm) as gate:
            return await ToolProbe(settings, gate).run()

    try:
        print(json.dumps(asyncio.run(execute())))
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"error": "probe_cancelled"}))
        return 130
    except ProbeError as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except Exception:
        print(json.dumps({"error": "probe_failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
