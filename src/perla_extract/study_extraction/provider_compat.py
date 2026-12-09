"""Provider capability and transport normalization for OpenAI, Anthropic, and Gemini.

LiteLLM normalizes most chat-completion fields across providers, but direct
Anthropic and Google Gemini endpoints have a few strict transport rules that
would otherwise fail with HTTP 400 under ``drop_params=False``:

- Neither direct Anthropic nor Google AI Studio Gemini supports ``seed``.
- Claude Sonnet/Haiku 4.5–4.6 (64k) and Gemini 2.5/3 (65,535–65,536) have
  smaller max-output-token ceilings than OpenAI's 128k, so stage defaults of
  80,000 must clamp to the model's declared limit unless the caller explicitly
  configured ``max_output_tokens``.
- Anthropic rejects ``temperature != 1`` when thinking is enabled, rejects
  specifying both ``temperature`` and ``top_p``, and newer models such as
  ``claude-opus-4-7`` reject non-default sampling parameters.
- Gemini 2.5 Pro cannot disable thinking (``reasoning_effort="none"`` ->
  ``thinkingBudget=0`` fails on the server), and Gemini 3+ deprecates
  explicit ``temperature=0``.
"""

from __future__ import annotations

import json
import re
from typing import Any

import litellm

_DIRECT_CAP_PROVIDERS = {"anthropic", "gemini", "vertex_ai"}
_ACTIVE_REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh", "max"}
_FENCED_JSON_RE = re.compile(
    r"^\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


def resolve_provider(model: str) -> tuple[str, str] | None:
    """Resolve ``(model_name, provider)`` without printing noise for unknown IDs."""

    if not isinstance(model, str) or not model.strip():
        return None
    if "/" in model:
        prefix = model.split("/", 1)[0]
        if prefix not in litellm.provider_list:
            return None
    try:
        from litellm.litellm_core_utils.get_llm_provider_logic import get_llm_provider

        model_name, provider, _, _ = get_llm_provider(model)
    except Exception:
        return None
    if not provider:
        return None
    return model_name, str(provider)


def _is_anthropic_model(model_name: str, provider: str) -> bool:
    return provider == "anthropic" or "claude" in model_name.lower()


def _is_gemini_model(model_name: str, provider: str) -> bool:
    return provider == "gemini" or (
        provider in {"vertex_ai", "openrouter"} and "gemini" in model_name.lower()
    )


_SCHEMA_COMPLEXITY_PATTERNS = (
    "too many states for serving",
    "too many parameters with union types",
    "constraint that has too many states",
    "exceeds the maximum number of grammar states",
)


def _count_schema_unions(node: Any) -> int:
    """Count union/nullable constructs (anyOf, oneOf, or multi-type arrays) in a JSON Schema."""

    if isinstance(node, list):
        return sum(_count_schema_unions(item) for item in node)
    if not isinstance(node, dict):
        return 0
    total = 0
    if "anyOf" in node or "oneOf" in node:
        total += 1
    if isinstance(node.get("type"), list) and len(node["type"]) > 1:
        total += 1
    for value in node.values():
        total += _count_schema_unions(value)
    return total


def is_schema_complexity_error(message: str) -> bool:
    """Return True when a provider rejects strict json_schema compilation due to schema size."""

    low = message.casefold()
    return any(pat in low for pat in _SCHEMA_COMPLEXITY_PATTERNS)


def downgrade_complex_json_schema(body: dict[str, Any], *, model: str) -> dict[str, Any]:
    """Return a copy of ``body`` downgraded from strict json_schema to schema-prompted JSON."""

    updated = dict(body)
    rf = updated.get("response_format")
    if not isinstance(rf, dict) or rf.get("type") != "json_schema":
        return updated
    js = rf.get("json_schema")
    schema = js.get("schema") if isinstance(js, dict) else None
    if not isinstance(schema, dict):
        return updated

    schema_instruction = (
        "\n\nReturn ONLY one valid JSON object that strictly conforms to this JSON Schema "
        "(no markdown code fences, no prose):\n"
        + json.dumps(schema, separators=(",", ":"), ensure_ascii=False)
    )
    messages = updated.get("messages")
    if isinstance(messages, list):
        new_msgs = list(messages)
        for idx, msg in enumerate(new_msgs):
            if (
                isinstance(msg, dict)
                and msg.get("role") == "system"
                and isinstance(msg.get("content"), str)
            ):
                if "strictly conforms to this JSON Schema" not in msg["content"]:
                    new_msgs[idx] = {**msg, "content": msg["content"] + schema_instruction}
                break
        updated["messages"] = new_msgs

    resolved = resolve_provider(model)
    use_json_object = bool(
        resolved is not None and _is_gemini_model(resolved[0], resolved[1])
    )
    if use_json_object:
        updated["response_format"] = {"type": "json_object"}
    else:
        updated.pop("response_format", None)
    return updated


def model_supports_param(model: str, param: str) -> bool:
    """Return whether LiteLLM declares ``param`` supported for ``model``.

    Unknown or custom test/self-hosted model identifiers return ``True`` so
    existing OpenAI-compatible transport and cache identity stay unchanged.
    """

    resolved = resolve_provider(model)
    if resolved is None:
        return True
    model_name, provider = resolved
    try:
        from litellm.utils import ProviderConfigManager

        config = ProviderConfigManager.get_provider_chat_config(
            model=model_name, provider=litellm.LlmProviders(provider)
        )
        if config is None:
            return True
        supported = config.get_supported_openai_params(model=model_name)
    except Exception:
        return True
    if supported is None:
        return True
    return param in supported


def supports_zero_temperature(
    model: str, *, reasoning_effort: str | None = None
) -> bool:
    """Return whether ``temperature=0`` is valid and non-deprecated for ``model``."""

    resolved = resolve_provider(model)
    if resolved is None:
        return True
    model_name, provider = resolved
    lower = model_name.lower()
    thinking_active = reasoning_effort in _ACTIVE_REASONING_EFFORTS

    if _is_anthropic_model(model_name, provider):
        if thinking_active:
            return False
        try:
            from litellm.llms.anthropic.common_utils import AnthropicModelInfo

            if not AnthropicModelInfo._supports_sampling_params(model_name):
                return False
        except Exception:
            pass
        return True

    if _is_gemini_model(model_name, provider):
        # Google deprecates explicit temperature=0 on Gemini 3+ models.
        if re.search(r"gemini-3(\.|[-/]|$)", lower):
            return False
        return True

    if provider == "openai":
        if lower.startswith(("o1", "o3", "o4")):
            return False
        if lower.startswith("gpt-5"):
            # gpt-5.1+ allows temperature=0 only when reasoning_effort is none/unset;
            # gpt-5 and gpt-5-mini forbid temperature != 1 altogether.
            if lower.startswith(("gpt-5-", "gpt-5.")) and not lower.startswith(
                ("gpt-5-mini", "gpt-5-nano", "gpt-5-codex")
            ):
                return not thinking_active
            return False

    return True


def default_max_output_tokens(model: str, requested_default: int) -> int:
    """Clamp stage defaults to the model's declared max output tokens on strict APIs.

    Only applies to direct Anthropic / Gemini / Vertex endpoints whose APIs
    reject ``max_tokens`` above the model ceiling with HTTP 400. Explicit user
    overrides in ``DeploymentSettings.max_output_tokens`` are never clamped here.
    """

    resolved = resolve_provider(model)
    if resolved is None:
        return requested_default
    model_name, provider = resolved
    if provider not in _DIRECT_CAP_PROVIDERS:
        return requested_default
    try:
        info = litellm.get_model_info(model)
    except Exception:
        info = (
            litellm.model_cost.get(model)
            or litellm.model_cost.get(f"{provider}/{model_name}")
            or litellm.model_cost.get(model_name)
        )
    cap = info.get("max_output_tokens") if isinstance(info, dict) else None
    if isinstance(cap, int) and cap > 0:
        return min(requested_default, cap)
    return requested_default


def validate_provider_stage_policy(
    model: str,
    *,
    reasoning_effort: str | None,
    temperature: float | None,
    top_p: float | None,
) -> None:
    """Reject provider-incompatible explicit generation settings before dispatch."""

    resolved = resolve_provider(model)
    if resolved is None:
        return
    model_name, provider = resolved
    thinking_active = reasoning_effort in _ACTIVE_REASONING_EFFORTS

    if _is_anthropic_model(model_name, provider):
        if thinking_active and temperature is not None and temperature != 1:
            raise ValueError(
                f"{model} does not support temperature={temperature} when "
                f"reasoning_effort={reasoning_effort!r} enables thinking; omit "
                "temperature or set reasoning_effort='none'"
            )
        if temperature is not None and top_p is not None:
            raise ValueError(
                f"{model} does not allow specifying both temperature and top_p"
            )

    if _is_gemini_model(model_name, provider):
        if reasoning_effort == "none" and "gemini-2.5-pro" in model_name.lower():
            raise ValueError(
                f"{model} does not support reasoning_effort='none' (thinking cannot "
                "be disabled on gemini-2.5-pro); use 'omit', 'low', 'medium', or 'high'"
            )


def normalize_provider_request(
    body: dict[str, Any],
    *,
    explicit_temperature: bool,
) -> None:
    """Adjust ``body`` in place for Anthropic/Gemini transport rules before caching.

    Runs prior to request hashing so the cache key, saved request artifact, and
    live HTTP payload always match.
    """

    model = str(body.get("model") or "")
    resolved = resolve_provider(model)
    if resolved is None:
        return
    model_name, provider = resolved
    reasoning_effort = body.get("reasoning_effort")
    thinking_active = reasoning_effort in _ACTIVE_REASONING_EFFORTS

    if "seed" in body and not model_supports_param(model, "seed"):
        body.pop("seed", None)

    if explicit_temperature:
        validate_provider_stage_policy(
            model,
            reasoning_effort=str(reasoning_effort)
            if isinstance(reasoning_effort, str)
            else None,
            temperature=body.get("temperature"),
            top_p=body.get("top_p"),
        )
    else:
        validate_provider_stage_policy(
            model,
            reasoning_effort=str(reasoning_effort)
            if isinstance(reasoning_effort, str)
            else None,
            temperature=None,
            top_p=body.get("top_p"),
        )
        if _is_anthropic_model(model_name, provider):
            if thinking_active and "temperature" in body and body["temperature"] != 1:
                body.pop("temperature", None)
            if "temperature" in body and "top_p" in body:
                body.pop("temperature", None)

    if (
        "temperature" in body
        and not explicit_temperature
        and body["temperature"] == 0
        and not supports_zero_temperature(
            model,
            reasoning_effort=str(reasoning_effort)
            if isinstance(reasoning_effort, str)
            else None,
        )
    ):
        body.pop("temperature", None)

    # Anthropic enforces a hard 16-union cap and Gemini enforces a finite-state-machine
    # state cap on strict json_schema compilation (StudyExtraction/StudyRepair have >20
    # union definitions, ~58 expanded nullable fields). Downgrading oversized schemas up
    # front avoids wasted 400 preflights and preserves full 2-attempt validation-repair
    # parity across OpenAI, Anthropic, and Gemini while keeping strict json_schema for
    # smaller schemas (e.g. claim ledger, enrichment).
    if _is_gemini_model(model_name, provider) or _is_anthropic_model(model_name, provider):
        rf = body.get("response_format")
        if isinstance(rf, dict) and rf.get("type") == "json_schema":
            js = rf.get("json_schema")
            schema = js.get("schema") if isinstance(js, dict) else None
            if isinstance(schema, dict) and _count_schema_unions(schema) > 15:
                downgraded = downgrade_complex_json_schema(body, model=model)
                body.clear()
                body.update(downgraded)


def extract_raw_json_content(message: object) -> object:
    """Return raw JSON text (or tool-call dict) from an OpenAI/Anthropic/Gemini message."""

    content: object = message.get("content") if isinstance(message, dict) else None
    if (content is None or (isinstance(content, str) and not content.strip())) and isinstance(
        message, dict
    ):
        tool_calls = message.get("tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            preferred = [
                tc
                for tc in tool_calls
                if isinstance(tc, dict)
                and isinstance(tc.get("function"), dict)
                and tc["function"].get("name") in {"json_tool_call", "study_extraction"}
            ]
            candidate = (
                preferred[0]
                if preferred
                else (
                    tool_calls[0]
                    if len(tool_calls) == 1 and isinstance(tool_calls[0], dict)
                    else None
                )
            )
            if isinstance(candidate, dict) and isinstance(
                candidate.get("function"), dict
            ):
                args = candidate["function"].get("arguments")
                if isinstance(args, dict):
                    return args
                if isinstance(args, str) and args.strip():
                    return args
    if isinstance(content, list):
        return extract_message_text(content)
    return content


def _extract_fenced_blocks(text: str) -> list[tuple[bool, str]]:
    """Extract Markdown code blocks line-by-line without fence-parity desync.

    Returns ``(is_json_tagged, body)`` pairs.
    """

    blocks: list[tuple[bool, str]] = []
    in_fence = False
    is_json_tag = False
    buf: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not in_fence:
            if stripped.startswith("```"):
                lang = stripped[3:].strip().casefold()
                in_fence = True
                is_json_tag = lang in {"", "json"}
                buf = []
        else:
            if stripped == "```":
                blocks.append((is_json_tag, "\n".join(buf)))
                in_fence = False
                buf = []
            else:
                buf.append(line)
    return blocks


def parse_json_content(content: object) -> Any:
    """Parse structured JSON from raw text, tolerating prose preambles and Markdown fences."""

    if isinstance(content, dict):
        return content
    if not isinstance(content, (str, bytes, bytearray)):
        raise TypeError("response content is not JSON text")
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        text = (
            content.decode("utf-8", errors="replace")
            if isinstance(content, (bytes, bytearray))
            else content
        )
        match = _FENCED_JSON_RE.match(text)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
        # Schema-prompted models (e.g. Anthropic when strict json_schema exceeds
        # union caps) often emit a short preamble sentence before a ```json fence
        # or bare JSON object. Prefer the largest valid json/untagged fenced dict.
        best_fenced: Any = None
        best_fenced_rank = (-1, -1)
        for is_json_tag, candidate in _extract_fenced_blocks(text):
            if not is_json_tag:
                continue
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                rank = (1, len(candidate))
                if rank > best_fenced_rank:
                    best_fenced = parsed
                    best_fenced_rank = rank
        if best_fenced is not None:
            return best_fenced

        # Bare JSON object after prose preamble: scan only top-level '{' spans
        # and refuse to descend into an unclosed/truncated root JSON object.
        stripped = text.lstrip()
        if stripped.startswith("{"):
            # Root JSON itself failed json.loads (e.g. truncated output); never
            # step inside and return a nested child dict.
            raise
        decoder = json.JSONDecoder()
        best_obj: Any = None
        best_span = -1
        pos = text.find("{")
        while pos != -1:
            try:
                obj, end = decoder.raw_decode(text, pos)
                if isinstance(obj, dict) and (end - pos) > best_span:
                    best_obj = obj
                    best_span = end - pos
                pos = text.find("{", end)
            except json.JSONDecodeError as exc:
                # If the JSON object extends to the end of the text (truncation),
                # stop rather than descending into nested child dicts.
                if exc.pos >= len(text) - 2:
                    break
                pos = text.find("{", pos + 1)
        if best_obj is not None:
            return best_obj
        raise


def extract_message_text(content: object) -> str:
    """Normalize plain-string or content-block-list responses into plain text."""

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return str(content or "")
