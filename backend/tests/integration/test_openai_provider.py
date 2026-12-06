# pyright: basic

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import pytest
from app.infrastructure.clock import FixedClock
from app.infrastructure.model_gateway import (
    ModelConfigurationError,
    ModelErrorCode,
    ModelGatewayError,
    ModelOperation,
    OpenAICompatConfig,
    OpenAICompatGateway,
    ProviderResponse,
)
from pydantic import BaseModel, ConfigDict, Field

API_KEY = "integration-secret-token"


class ReadIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["read"]
    target_format: Literal["csv"]


class VisionObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    confidence: float = Field(ge=0.0, le=1.0)


@dataclass(frozen=True, slots=True)
class RecordedCall:
    url: str
    headers: Mapping[str, str]
    payload: object
    timeout_seconds: float


class StubTransport:
    def __init__(
        self,
        responses: Sequence[ProviderResponse] = (),
        *,
        error: Exception | None = None,
    ) -> None:
        self._responses = list(responses)
        self._error = error
        self.calls: list[RecordedCall] = []

    async def post(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
        payload: object,
        timeout_seconds: float,
    ) -> ProviderResponse:
        self.calls.append(
            RecordedCall(url, dict(headers), payload, timeout_seconds),
        )
        if self._error is not None:
            raise self._error
        if self._responses:
            return self._responses.pop(0)
        return completion('{"kind":"read","target_format":"csv"}')


def completion(
    content: str,
    *,
    prompt_tokens: int = 12,
    completion_tokens: int = 4,
) -> ProviderResponse:
    return ProviderResponse(
        status_code=200,
        body={
            "id": "chatcmpl-test",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


def status_response(status_code: int) -> ProviderResponse:
    return ProviderResponse(status_code=status_code, body={"error": "provider error"})


def content_policy_response(status_code: int = 400) -> ProviderResponse:
    return ProviderResponse(
        status_code=status_code,
        body={
            "error": {
                "code": "content_policy_violation",
                "message": "blocked",
            },
        },
    )


def make_config(
    *,
    max_attempts: int = 1,
    backoff_seconds: float = 0.5,
    max_schema_replans: int = 1,
    base_url: str = "https://model.example/v1/",
) -> OpenAICompatConfig:
    return OpenAICompatConfig(
        base_url=base_url,
        api_key=API_KEY,
        text_model="text-model",
        vision_model="vision-model",
        timeout_seconds=30.0,
        max_attempts=max_attempts,
        backoff_seconds=backoff_seconds,
        max_schema_replans=max_schema_replans,
    )


def make_gateway(
    transport: StubTransport,
    *,
    max_attempts: int = 1,
    backoff_seconds: float = 0.5,
    max_schema_replans: int = 1,
) -> tuple[OpenAICompatGateway, FixedClock]:
    clock = FixedClock(now=datetime(2026, 11, 20, tzinfo=UTC))
    gateway = OpenAICompatGateway(
        make_config(
            max_attempts=max_attempts,
            backoff_seconds=backoff_seconds,
            max_schema_replans=max_schema_replans,
        ),
        transport=transport,
        clock=clock,
    )
    return gateway, clock


@pytest.mark.asyncio
async def test_provider_validates_output_and_records_usage() -> None:
    transport = StubTransport([completion('{"kind":"read","target_format":"csv"}')])
    gateway, _ = make_gateway(transport)

    result = await gateway.understand({"instruction": "读取 CSV"}, ReadIntent)

    assert result == ReadIntent(kind="read", target_format="csv")
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call.url == "https://model.example/v1/chat/completions"
    assert call.headers["Authorization"] == f"Bearer {API_KEY}"
    assert call.timeout_seconds == 30.0
    payload = json.loads(json.dumps(call.payload))
    assert payload["model"] == "text-model"
    assert payload["temperature"] == 0
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["response_format"]["json_schema"]["name"] == "ReadIntent"
    assert "MODEL_SCHEMA_INVALID" not in payload["response_format"]["type"]
    assert len(gateway.usage) == 1
    assert gateway.usage[0].operation is ModelOperation.UNDERSTAND
    assert gateway.usage[0].attempts == 1
    assert gateway.usage[0].prompt_tokens == 12
    assert gateway.usage[0].completion_tokens == 4
    assert len(gateway.usage[0].input_sha256) == 64


@pytest.mark.asyncio
async def test_provider_retries_rate_limit_and_advances_fixed_clock() -> None:
    transport = StubTransport(
        [
            status_response(429),
            completion('{"kind":"read","target_format":"csv"}'),
        ]
    )
    gateway, clock = make_gateway(transport, max_attempts=3, backoff_seconds=0.5)

    result = await gateway.understand({"instruction": "读取 CSV"}, ReadIntent)

    assert result.kind == "read"
    assert len(transport.calls) == 2
    assert clock.monotonic() == 0.5
    assert gateway.usage[0].attempts == 2


@pytest.mark.asyncio
async def test_provider_exhausts_retries_with_stable_error() -> None:
    transport = StubTransport([status_response(503)] * 3)
    gateway, _ = make_gateway(transport, max_attempts=3)

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取 CSV"}, ReadIntent)

    assert exc_info.value.code is ModelErrorCode.MODEL_REQUEST_FAILED
    assert exc_info.value.http_status == 503
    assert exc_info.value.retryable is True
    assert len(transport.calls) == 3
    assert gateway.usage[0].attempts == 3
    assert API_KEY not in str(exc_info.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "code", "retryable"),
    [
        (401, ModelErrorCode.MODEL_REQUEST_FAILED, False),
        (400, ModelErrorCode.MODEL_REQUEST_FAILED, False),
        (404, ModelErrorCode.MODEL_REQUEST_FAILED, False),
        (413, ModelErrorCode.MODEL_CONTEXT_EXCEEDED, False),
        (422, ModelErrorCode.MODEL_REQUEST_FAILED, False),
        (429, ModelErrorCode.MODEL_RATE_LIMITED, True),
        (500, ModelErrorCode.MODEL_REQUEST_FAILED, True),
    ],
)
async def test_provider_maps_terminal_status_codes(
    status_code: int,
    code: ModelErrorCode,
    retryable: bool,
) -> None:
    transport = StubTransport([status_response(status_code)])
    gateway, _ = make_gateway(transport)

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is code
    assert exc_info.value.retryable is retryable
    assert exc_info.value.http_status == status_code


@pytest.mark.asyncio
async def test_provider_maps_explicit_content_policy_error() -> None:
    transport = StubTransport([content_policy_response()])
    gateway, _ = make_gateway(transport)

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is ModelErrorCode.MODEL_CONTENT_REJECTED
    assert exc_info.value.retryable is False
    assert exc_info.value.http_status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError("boom"), ModelErrorCode.MODEL_TIMEOUT),
        (OSError("boom"), ModelErrorCode.MODEL_REQUEST_FAILED),
    ],
)
async def test_provider_maps_transport_failures(
    error: Exception,
    code: ModelErrorCode,
) -> None:
    transport = StubTransport(error=error)
    gateway, _ = make_gateway(transport)

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is code
    assert "boom" not in str(exc_info.value)
    assert API_KEY not in str(exc_info.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "expected_detail"),
    [
        ("not-json", "response:invalid_json"),
        ('["not-an-object"]', "response:not_object"),
        ('{"kind":"edit","target_format":"csv"}', "kind:literal_error"),
    ],
)
async def test_provider_rejects_invalid_structured_output(
    content: str,
    expected_detail: str,
) -> None:
    gateway, _ = make_gateway(
        StubTransport([completion(content)]),
        max_schema_replans=0,
    )

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is ModelErrorCode.MODEL_SCHEMA_INVALID
    assert any(detail.startswith(expected_detail) for detail in exc_info.value.details)


@pytest.mark.asyncio
async def test_provider_replans_once_after_schema_invalid_then_succeeds() -> None:
    transport = StubTransport(
        [
            completion('["not-an-object"]'),
            completion('{"kind":"read","target_format":"csv"}'),
        ]
    )
    gateway, _ = make_gateway(transport, max_attempts=3, backoff_seconds=0.0)

    result = await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert result.kind == "read"
    assert len(transport.calls) == 2
    assert gateway.usage[0].attempts == 2
    # The replan tells the model what was wrong with the previous answer.
    replan_payload = json.loads(json.dumps(transport.calls[1].payload))
    replan_text = replan_payload["messages"][1]["content"][-1]["text"]
    assert "上一次输出未通过结构校验" in replan_text
    assert "response:not_object" in replan_text


@pytest.mark.asyncio
async def test_provider_schema_replan_has_its_own_budget() -> None:
    transport = StubTransport(
        [
            completion('["not-an-object"]'),
            completion('{"kind":"read","target_format":"csv"}'),
        ]
    )
    # A single transport attempt must still allow the schema replan: the two
    # budgets are independent.
    gateway, _ = make_gateway(
        transport,
        max_attempts=1,
        backoff_seconds=0.0,
        max_schema_replans=1,
    )

    result = await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert result.kind == "read"
    assert len(transport.calls) == 2


@pytest.mark.asyncio
async def test_provider_stops_after_one_schema_replan() -> None:
    transport = StubTransport(
        [
            completion('["not-an-object"]'),
            completion('["still-not-an-object"]'),
        ]
    )
    gateway, _ = make_gateway(transport, max_attempts=3, backoff_seconds=0.0)

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is ModelErrorCode.MODEL_SCHEMA_INVALID
    assert len(transport.calls) == 2
    assert gateway.usage[0].attempts == 2


@pytest.mark.asyncio
async def test_provider_schema_replan_can_be_disabled() -> None:
    gateway, _ = make_gateway(
        StubTransport([completion('["not-an-object"]')]),
        max_schema_replans=0,
    )

    with pytest.raises(ModelGatewayError) as exc_info:
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert exc_info.value.code is ModelErrorCode.MODEL_SCHEMA_INVALID
    assert gateway.usage[0].attempts == 1


@pytest.mark.asyncio
async def test_provider_records_usage_when_structured_output_is_invalid() -> None:
    gateway, _ = make_gateway(
        StubTransport(
            [
                completion(
                    "not-json",
                    prompt_tokens=17,
                    completion_tokens=5,
                ),
            ],
        ),
        max_schema_replans=0,
    )

    with pytest.raises(ModelGatewayError):
        await gateway.understand({"instruction": "读取"}, ReadIntent)

    assert len(gateway.usage) == 1
    assert gateway.usage[0].prompt_tokens == 17
    assert gateway.usage[0].completion_tokens == 5


@pytest.mark.asyncio
async def test_provider_vision_uses_vision_model_and_encodes_images() -> None:
    transport = StubTransport(
        [completion('{"text":"收入表","confidence":0.91}')],
    )
    gateway, _ = make_gateway(transport)
    image = b"\x89PNG\r\n\x1a\nimage-bytes"

    result = await gateway.vision([image], "读取表格", VisionObservation)

    assert result == VisionObservation(text="收入表", confidence=0.91)
    payload = json.loads(json.dumps(transport.calls[0].payload))
    assert payload["model"] == "vision-model"
    parts = payload["messages"][1]["content"]
    assert parts[0]["type"] == "text"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert gateway.usage[0].model == "vision-model"


@pytest.mark.asyncio
async def test_provider_vision_uses_jpeg_mime_for_jpeg_bytes() -> None:
    transport = StubTransport(
        [completion('{"text":"收入表","confidence":0.91}')],
    )
    gateway, _ = make_gateway(transport)

    await gateway.vision([b"\xff\xd8\xffjpeg-bytes"], "读取表格", VisionObservation)

    payload = json.loads(json.dumps(transport.calls[0].payload))
    parts = payload["messages"][1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_provider_config_reads_environment_and_hides_secret() -> None:
    config = OpenAICompatConfig.from_env(
        env={
            "MODEL_BASE_URL": "https://env.example/v1",
            "MODEL_API_KEY": API_KEY,
            "MODEL_TEXT_NAME": "env-text",
            "MODEL_VISION_NAME": "env-vision",
            "MODEL_REQUEST_TIMEOUT_SECONDS": "45",
        }
    )

    assert config.endpoint == "https://env.example/v1/chat/completions"
    assert config.timeout_seconds == 45.0
    assert config.vision_model == "env-vision"
    assert API_KEY not in repr(config)


def test_provider_config_reads_schema_replan_budget() -> None:
    config = OpenAICompatConfig.from_env(
        env={
            "MODEL_BASE_URL": "https://env.example/v1",
            "MODEL_API_KEY": API_KEY,
            "MODEL_TEXT_NAME": "env-text",
            "DOC_AGENT_MAX_SCHEMA_REPLANS": "3",
        }
    )
    assert config.max_schema_replans == 3


def test_provider_config_defaults_to_two_schema_replans() -> None:
    config = OpenAICompatConfig.from_env(
        env={
            "MODEL_BASE_URL": "https://env.example/v1",
            "MODEL_API_KEY": API_KEY,
            "MODEL_TEXT_NAME": "env-text",
        }
    )

    assert config.max_schema_replans == 2

    with pytest.raises(ModelConfigurationError):
        OpenAICompatConfig.from_env(
            env={
                "MODEL_BASE_URL": "https://env.example/v1",
                "MODEL_API_KEY": API_KEY,
                "MODEL_TEXT_NAME": "env-text",
                "DOC_AGENT_MAX_SCHEMA_REPLANS": "-1",
            }
        )


def test_provider_config_reports_missing_names_without_secrets() -> None:
    with pytest.raises(ModelConfigurationError) as exc_info:
        OpenAICompatConfig.from_env(
            env={"MODEL_API_KEY": API_KEY, "MODEL_BASE_URL": ""},
        )

    message = str(exc_info.value)
    assert "MODEL_BASE_URL" in message
    assert "MODEL_TEXT_NAME" in message
    assert API_KEY not in message


def test_provider_config_rejects_remote_plain_http() -> None:
    with pytest.raises(ModelConfigurationError, match="HTTPS"):
        make_config(base_url="http://model.example/v1")


def test_provider_config_allows_loopback_http() -> None:
    config = make_config(base_url="http://127.0.0.1:11434/v1")

    assert config.endpoint == "http://127.0.0.1:11434/v1/chat/completions"
