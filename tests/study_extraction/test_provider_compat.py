"""Synthetic HTTP contract and configuration tests for Anthropic and Gemini models."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import litellm
import pytest
from pydantic import BaseModel

from perla_extract.study_extraction.client import ModelCallError, ModelClient
from perla_extract.study_extraction.configuration import ExtractionConfig
from perla_extract.study_extraction.deployment import DeploymentSettings
from perla_extract.study_extraction.models import PaperMetadata, StudyExtraction
from perla_extract.study_extraction.provider_compat import (
    default_max_output_tokens,
    extract_raw_json_content,
    model_supports_param,
    parse_json_content,
)
from perla_extract.study_extraction.source import _vlm_transcribe_page
from perla_extract.study_extraction.spans import EvidenceSpan
from perla_extract.study_extraction.transport import (
    expand_span_citations,
    span_citation_schema,
)


class Answer(BaseModel):
    value: int


def _empty_study() -> dict:
    return StudyExtraction(
        paper=PaperMetadata(title="Synthetic PV Study", doi="10.1000/test"),
        device_families=[],
        individual_devices=[],
        performance_observations=[],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    ).model_dump(mode="json")


@pytest.mark.parametrize(
    ("model", "catalog_cap", "expected_assemble", "expected_read"),
    [
        ("anthropic/claude-sonnet-4-6", 64_000, 64_000, 30_000),
        ("anthropic/claude-haiku-4-5-20251001", 64_000, 64_000, 30_000),
        ("anthropic/claude-opus-4-1-20250805", 32_000, 32_000, 30_000),
        ("anthropic/claude-opus-4-6", 128_000, 80_000, 30_000),
        ("gemini/gemini-2.5-pro", 65_535, 65_535, 30_000),
        ("gemini/gemini-3.1-pro-preview", 65_536, 65_536, 30_000),
        ("openai/gpt-5.2", 128_000, 80_000, 30_000),
        ("openrouter/google/gemini-2.5-pro", 8_192, 80_000, 30_000),
        ("test/model", None, 80_000, 30_000),
    ],
)
def test_stage_policy_clamps_default_max_output_tokens_for_strict_providers(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    catalog_cap: int | None,
    expected_assemble: int,
    expected_read: int,
) -> None:
    # Pin the local catalog entry so the test verifies our clamping contract
    # independently of upstream LiteLLM model-cost-map revisions.
    if catalog_cap is not None:
        provider, bare = model.split("/", 1)
        entry = {
            "litellm_provider": provider,
            "mode": "chat",
            "max_input_tokens": 200_000,
            "max_output_tokens": catalog_cap,
            "input_cost_per_token": 1e-6,
            "output_cost_per_token": 5e-6,
        }
        monkeypatch.setitem(litellm.model_cost, model, entry)
        monkeypatch.setitem(litellm.model_cost, bare, entry)
    config = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={"default": DeploymentSettings(model=model)},
    )
    assert config.stage_policy("assemble").max_output_tokens == expected_assemble
    assert config.stage_policy("refine").max_output_tokens == expected_assemble
    assert config.stage_policy("read").max_output_tokens == expected_read


def test_explicit_max_output_tokens_is_not_clamped() -> None:
    config = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model="anthropic/claude-sonnet-4-6", max_output_tokens=12_345
            )
        },
    )
    assert config.stage_policy("assemble").max_output_tokens == 12_345


def test_provider_policy_rejects_incompatible_anthropic_and_gemini_settings() -> None:
    anthropic_thinking_temp = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model="anthropic/claude-sonnet-4-6",
                reasoning_effort="medium",
                temperature=0.0,
            )
        },
    )
    with pytest.raises(ValueError, match="does not support temperature=0.0"):
        anthropic_thinking_temp.stage_policy("assemble")

    anthropic_temp_and_top_p = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model="anthropic/claude-sonnet-4-6",
                temperature=0.0,
                top_p=0.9,
            )
        },
    )
    with pytest.raises(ValueError, match="both temperature and top_p"):
        anthropic_temp_and_top_p.stage_policy("assemble")

    gemini_25_pro_no_thinking = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model="gemini/gemini-2.5-pro",
                reasoning_effort="none",
            )
        },
    )
    with pytest.raises(ValueError, match="thinking cannot be disabled"):
        gemini_25_pro_no_thinking.stage_policy("assemble")


@pytest.mark.parametrize(
    ("model", "reasoning_effort", "expect_output_config"),
    [
        ("anthropic/claude-sonnet-4-6", None, False),
        ("anthropic/claude-sonnet-4-6", "medium", True),
        ("anthropic/claude-opus-4-6", "high", True),
        ("anthropic/claude-opus-4-7", None, False),
        ("anthropic/claude-haiku-4-5-20251001", None, False),
    ],
)
def test_anthropic_http_contract_with_study_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    reasoning_effort: str | None,
    expect_output_config: bool,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    spans = [EvidenceSpan(span_id=1, block_id="main-p1-b1", text="PCE of 25.2%")]
    sent_requests: list[tuple[str, dict, dict]] = []

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        payload = json.loads(request.content)
        sent_requests.append((str(request.url), dict(request.headers), payload))
        if "tools" in payload:
            content = [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "json_tool_call",
                    "input": _empty_study(),
                }
            ]
            stop_reason = "tool_use"
        else:
            content = []
            if reasoning_effort:
                content.append({"type": "thinking", "thinking": "Checked spans."})
            content.append({"type": "text", "text": json.dumps(_empty_study())})
            stop_reason = "end_turn"
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": payload["model"],
                "content": content,
                "stop_reason": stop_reason,
                "usage": {
                    "input_tokens": 500,
                    "output_tokens": 120,
                    "cache_read_input_tokens": 100,
                },
            },
        )

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    config = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model=model,
                reasoning_effort=reasoning_effort,
            )
        },
    )
    client = ModelClient(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        heartbeat_seconds=0,
        stage_policies=config.stage_policies(),
    )
    result = client.complete(
        stage="assemble",
        kind="complete_study",
        slug="anthropic_study",
        system="Extract study JSON.",
        prompt="[S1] PCE of 25.2%",
        response_model=StudyExtraction,
        request_schema=span_citation_schema(StudyExtraction, spans),
        decode=lambda payload: expand_span_citations(payload, spans),
    )

    assert result.paper.title == "Synthetic PV Study"
    assert len(sent_requests) == 1
    url, _headers, body = sent_requests[0]
    assert "api.anthropic.com/v1/messages" in url
    assert "seed" not in body
    assert body["max_tokens"] == default_max_output_tokens(model, 80_000)
    if expect_output_config:
        assert body["thinking"]["type"] == "adaptive"
        assert body["output_config"]["effort"] == reasoning_effort
        assert "temperature" not in body
    # StudyExtraction exceeds Anthropic's 16-union strict json_schema cap, so it must
    # downgrade to schema-prompted JSON (preserving full Pydantic validation + repair).
    assert "output_format" not in body
    sys_text = json.dumps(body.get("system", ""))
    assert "strictly conforms to this JSON Schema" in sys_text
    usage = client.calls[0]["usage"]
    assert usage["total_tokens"] == 720
    assert usage["cost"] is not None and usage["cost"] > 0


def test_anthropic_direct_client_drops_implicit_zero_temperature_when_thinking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    sent: list[dict] = []

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "msg_direct",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": '{"value": 42}'}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 50, "output_tokens": 10},
            },
        )

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    # Direct ModelClient defaults to temperature=0; with Anthropic thinking active
    # that implicit default must be omitted so Anthropic does not reject with 400.
    client = ModelClient(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        heartbeat_seconds=0,
    )
    answer = client.complete(
        kind="direct",
        slug="direct",
        model="anthropic/claude-sonnet-4-6",
        system="Return JSON.",
        prompt="Value is 42.",
        response_model=Answer,
        max_output_tokens=16_000,
        reasoning_effort="low",
    )
    assert answer.value == 42
    assert "temperature" not in sent[0]
    assert "seed" not in sent[0]
    assert sent[0]["thinking"]["type"] == "adaptive"


@pytest.mark.parametrize(
    ("model", "reasoning_effort"),
    [
        ("gemini/gemini-2.5-pro", None),
        ("gemini/gemini-2.5-pro", "medium"),
        ("gemini/gemini-2.5-flash", "none"),
        ("gemini/gemini-2.5-flash", "low"),
        ("gemini/gemini-3.1-pro-preview", "medium"),
        ("gemini/gemini-3-flash-preview", "low"),
    ],
)
def test_gemini_http_contract_with_study_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    reasoning_effort: str | None,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    spans = [EvidenceSpan(span_id=1, block_id="main-p1-b1", text="PCE of 25.2%")]
    sent_requests: list[tuple[str, dict]] = []

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        payload = json.loads(request.content)
        sent_requests.append((str(request.url), payload))
        return httpx.Response(
            200,
            request=request,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {"text": "Internal reasoning", "thought": True},
                                {"text": json.dumps(_empty_study())},
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 400,
                    "candidatesTokenCount": 90,
                    "thoughtsTokenCount": 60,
                    "totalTokenCount": 550,
                },
            },
        )

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    config = ExtractionConfig(
        pdf=Path("paper.pdf"),
        deployments={
            "default": DeploymentSettings(
                model=model,
                reasoning_effort=reasoning_effort,
            )
        },
    )
    client = ModelClient(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        heartbeat_seconds=0,
        stage_policies=config.stage_policies(),
    )
    result = client.complete(
        stage="assemble",
        kind="complete_study",
        slug="gemini_study",
        system="Extract study JSON.",
        prompt="[S1] PCE of 25.2%",
        response_model=StudyExtraction,
        request_schema=span_citation_schema(StudyExtraction, spans),
        decode=lambda payload: expand_span_citations(payload, spans),
    )

    assert result.paper.title == "Synthetic PV Study"
    assert len(sent_requests) == 1
    url, body = sent_requests[0]
    assert "generativelanguage.googleapis.com" in url
    gen_cfg = body["generationConfig"]
    assert ("seed" in gen_cfg) == model_supports_param(model, "seed")
    assert gen_cfg["max_output_tokens"] == default_max_output_tokens(model, 80_000)
    assert gen_cfg["response_mime_type"] == "application/json"
    # StudyExtraction exceeds Gemini's strict json_schema FSM state limit, so it uses
    # application/json mode with the full JSON Schema embedded in the system instruction.
    assert "response_json_schema" not in gen_cfg
    assert "strictly conforms to this JSON Schema" in json.dumps(
        body.get("system_instruction") or body.get("systemInstruction") or ""
    )
    if reasoning_effort is not None:
        assert "thinkingConfig" in gen_cfg
    usage = client.calls[0]["usage"]
    assert usage["total_tokens"] == 550
    assert usage["cost"] is not None and usage["cost"] > 0


@pytest.mark.parametrize(
    ("model", "env_var", "provider_response"),
    [
        (
            "anthropic/claude-sonnet-4-6",
            "ANTHROPIC_API_KEY",
            {
                "id": "msg_trunc",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "content": [{"type": "text", "text": '{"value":'}],
                "stop_reason": "max_tokens",
                "usage": {"input_tokens": 50, "output_tokens": 10},
            },
        ),
        (
            "gemini/gemini-2.5-pro",
            "GEMINI_API_KEY",
            {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": '{"value":'}]},
                        "finishReason": "MAX_TOKENS",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 50,
                    "candidatesTokenCount": 10,
                    "totalTokenCount": 60,
                },
            },
        ),
    ],
)
def test_truncation_is_not_retried_on_anthropic_or_gemini(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    env_var: str,
    provider_response: dict,
) -> None:
    monkeypatch.setenv(env_var, "test-key")
    attempts = 0

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(200, request=request, json=provider_response)

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    client = ModelClient(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        heartbeat_seconds=0,
    )
    with pytest.raises(ModelCallError, match="output truncation"):
        client.complete(
            kind="test",
            slug="trunc",
            model=model,
            system="Return JSON.",
            prompt="Value",
            response_model=Answer,
            max_output_tokens=16,
            reasoning_effort=None,
        )
    assert attempts == 1
    assert client.calls[0]["usage"]["finish_reason"] == "length"


@pytest.mark.parametrize(
    ("model", "env_var"),
    [
        ("anthropic/claude-sonnet-4-6", "ANTHROPIC_API_KEY"),
        ("gemini/gemini-2.5-pro", "GEMINI_API_KEY"),
    ],
)
def test_validation_repair_multiturn_works_on_anthropic_and_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, env_var: str
) -> None:
    monkeypatch.setenv(env_var, "test-key")
    calls = 0

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        nonlocal calls
        calls += 1
        text = '{"value": "not-an-int"}' if calls == 1 else '{"value": 9}'
        if "anthropic" in str(request.url):
            payload = {
                "id": f"msg_{calls}",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 40, "output_tokens": 8},
            }
        else:
            payload = {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": text}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 40,
                    "candidatesTokenCount": 8,
                    "totalTokenCount": 48,
                },
            }
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    client = ModelClient(
        cache_dir=tmp_path / "cache",
        output_dir=tmp_path / "out",
        heartbeat_seconds=0,
    )
    result = client.complete(
        kind="repair_test",
        slug="repair_test",
        model=model,
        system="Return JSON.",
        prompt="Value is 9.",
        response_model=Answer,
        max_output_tokens=1000,
        reasoning_effort="low",
    )
    assert result.value == 9
    assert calls == 2
    assert client.calls[0]["validation_repair"] is True
    assert client.calls[0]["attempt_count"] == 2


def test_json_extraction_tolerates_markdown_fences_and_tool_calls() -> None:
    fenced = '```json\n{"value": 5}\n```'
    assert parse_json_content(fenced) == {"value": 5}

    tool_message = {
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "json_tool_call", "arguments": '{"value": 8}'},
            }
        ],
    }
    raw = extract_raw_json_content(tool_message)
    assert parse_json_content(raw) == {"value": 8}

    with pytest.raises(json.JSONDecodeError):
        parse_json_content("not json at all")


@pytest.mark.parametrize(
    ("model", "env_var", "expect_temp"),
    [
        ("anthropic/claude-sonnet-4-6", "ANTHROPIC_API_KEY", True),
        ("anthropic/claude-opus-4-7", "ANTHROPIC_API_KEY", False),
        ("gemini/gemini-2.5-flash", "GEMINI_API_KEY", True),
        ("gemini/gemini-3-flash-preview", "GEMINI_API_KEY", False),
        ("openai/gpt-5-mini", "OPENAI_API_KEY", False),
    ],
)
def test_vlm_page_transcription_handles_anthropic_gemini_and_openai(
    monkeypatch: pytest.MonkeyPatch, model: str, env_var: str, expect_temp: bool
) -> None:
    monkeypatch.setenv(env_var, "test-vlm-key")
    sent: list[dict] = []

    def fake_send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        url = str(request.url)
        if "anthropic" in url:
            resp = {
                "id": "m1",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": [{"type": "text", "text": "# Results\n\nPCE = 25%"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 100, "output_tokens": 12},
            }
        elif "generativelanguage" in url:
            resp = {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": "# Results\n\nPCE = 25%"}],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "candidatesTokenCount": 12,
                    "totalTokenCount": 112,
                },
            }
        else:
            resp = {
                "id": "c1",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "# Results\n\nPCE = 25%",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 12,
                    "total_tokens": 112,
                },
            }
        return httpx.Response(200, request=request, json=resp)

    monkeypatch.setattr(httpx.Client, "send", fake_send)
    markdown = _vlm_transcribe_page(
        b"\x89PNG\r\n\x1a\nfake", model=model, page=1, total_pages=3
    )
    assert markdown == "# Results\n\nPCE = 25%"
    if "generationConfig" in sent[0]:
        if expect_temp:
            assert sent[0]["generationConfig"].get("temperature") == 0
        else:
            assert sent[0]["generationConfig"].get("temperature") != 0
    else:
        if expect_temp:
            assert sent[0].get("temperature") == 0
        else:
            assert "temperature" not in sent[0]


def test_parse_json_content_recovers_preamble_wrapped_anthropic_json() -> None:
    # Exact Claude schema-prompted failure pattern: 1-line preamble + ```json fence
    fenced_with_preamble = (
        "I'll systematically extract all device-centered data from the supplied evidence.\n\n"
        "```json\n"
        '{"paper": {"title": "Test"}, "device_families": []}\n'
        "```\n"
        "Done."
    )
    assert parse_json_content(fenced_with_preamble) == {
        "paper": {"title": "Test"},
        "device_families": [],
    }

    # Preamble + bare JSON object + trailing note
    bare_with_preamble = (
        "Here is the JSON output:\n"
        '{"value": 42, "nested": {"ok": true}}\n'
        "Hope this helps."
    )
    assert parse_json_content(bare_with_preamble) == {
        "value": 42,
        "nested": {"ok": True},
    }

    # Truncated / genuinely invalid JSON must still fail loudly (never return nested child dict)
    with pytest.raises(json.JSONDecodeError):
        parse_json_content('{"paper": {"title": "Real"}, "device_families": [{"id": "F1"}')
    with pytest.raises(json.JSONDecodeError):
        parse_json_content("I'll extract it now:\n```json\n{\"paper\": {\"title\": \"cut off")

    # Preceding non-JSON fence must not desynchronize ```json extraction, and largest dict wins
    multi_fence = (
        "```python\nx = 1\n```\n"
        "Here is the extraction:\n"
        '```json\n{"paper": {"title": "Real Study"}, "device_families": [{"id": "F1"}]}\n```\n'
        'Note: ignored tiny example ```json\n{"bad": true}\n```'
    )
    assert parse_json_content(multi_fence) == {
        "paper": {"title": "Real Study"},
        "device_families": [{"id": "F1"}],
    }
