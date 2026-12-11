"""Wave-synchronized OpenAI Batch API engine (50% cost discount, zero prompt duplication).

Intercepts cache misses inside ModelClient.complete() via ``on_cache_miss`` to collect the
exact canonical request payloads and SHA-256 cache keys across a corpus of papers, submits
chunked JSONL batches to OpenAI's ``/v1/batches`` endpoint (24h window, 50% discount), and
hydrates completed responses into ``model_cache_dir/<cache_key>.batch.json`` so subsequent
waves replay through the exact same Pydantic validators, span decoders, and monotonicity gates.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .artifacts import write_json_atomic
from .client import _PreparedCall
from .logging import logger

OPENAI_BATCH_MAX_REQUESTS = 50_000
OPENAI_BATCH_MAX_BYTES = 180 * 1024 * 1024  # 180 MB safety headroom under 200 MB limit
BATCH_DISCOUNT_FACTOR = 0.50

# LiteLLM-internal and live-only keys that OpenAI's /v1/chat/completions Batch API rejects
_LITELLM_ONLY_KEYS = {
    "stream",
    "timeout",
    "num_retries",
    "drop_params",
    "api_base",
    "api_key",
    "extra_body",
    "custom_llm_provider",
    "service_tier",
}

_MAX_COMPLETION_TOKENS_PREFIXES = ("gpt-5", "o1", "o3", "o4")

# Fallback standard (live, pre-50%-discount) USD per 1M tokens: (input, cached_input, output).
# Ordered longest-prefix-first so dated snapshots (e.g. gpt-5.4-2026-03-01) match cleanly.
_FALLBACK_OPENAI_LIVE_PRICING_PER_1M: tuple[
    tuple[str, tuple[float, float, float]], ...
] = (
    ("gpt-5.6-luna", (0.25, 0.025, 2.00)),
    ("gpt-5.4-mini", (0.25, 0.025, 2.00)),
    ("gpt-5.4-nano", (0.05, 0.005, 0.40)),
    ("gpt-5.4", (2.50, 0.25, 15.00)),
    ("gpt-5-mini", (0.25, 0.025, 2.00)),
    ("gpt-5-nano", (0.05, 0.005, 0.40)),
    ("gpt-5", (1.25, 0.125, 10.00)),
    ("gpt-4.1-mini", (0.40, 0.10, 1.60)),
    ("gpt-4.1-nano", (0.10, 0.025, 0.40)),
    ("gpt-4.1", (2.00, 0.50, 8.00)),
    ("gpt-4o-mini", (0.15, 0.075, 0.60)),
    ("gpt-4o", (2.50, 1.25, 10.00)),
    ("o4-mini", (1.10, 0.275, 4.40)),
    ("o3-mini", (1.10, 0.55, 4.40)),
    ("o3", (2.00, 0.50, 8.00)),
)

_RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class OpenAIBatchAPIError(RuntimeError):
    """HTTP error raised by OpenAIBatchClient with decoded response body preserved."""

    def __init__(self, status_code: int, body: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class BatchStagePending(Exception):
    """Sentinel raised by the wave collector once a paper's next uncached stage is captured."""

    _skip_failure_report = True

    def __init__(self, captured: CapturedBatchRequest) -> None:
        super().__init__(f"Batch request captured for {captured.slug}")
        self.captured = captured


class BatchInvalidResponseFallback(Exception):
    """Raised when a staged batch response already failed local validation for this cache_key.

    Prevents infinite re-submission of deterministic bad batch completions across waves so
    the paper can cleanly route to live validation-repair fallback.
    """

    _skip_failure_report = True

    def __init__(self, paper_id: str, slug: str, cache_key: str) -> None:
        super().__init__(
            f"Staged Batch API response for {paper_id}/{slug} ({cache_key[:12]}) previously "
            f"failed validation; deferring to live fallback"
        )
        self.paper_id = paper_id
        self.slug = slug
        self.cache_key = cache_key


@dataclass(frozen=True)
class CapturedBatchRequest:
    paper_id: str
    custom_id: str
    cache_key: str
    cache_path: Path
    request_sha256: str
    slug: str
    stage: str
    model: str
    openai_body: dict[str, Any]


def strip_openai_prefix(model: str) -> str:
    """Convert LiteLLM ``openai/<model>`` names to native OpenAI model IDs."""
    return model.removeprefix("openai/").strip()


def is_openai_batch_eligible(model: str, base_url: str | None = None) -> bool:
    """Return True when a deployment targets native OpenAI (eligible for /v1/batches)."""
    if base_url:
        host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
        return host == "api.openai.com"
    low = model.lower().strip()
    if low.startswith(("openrouter/", "anthropic/", "google/", "gemini/")):
        return False
    return low.startswith(("openai/", "gpt-", "o1", "o3", "o4"))


def to_openai_batch_body(litellm_body: dict[str, Any]) -> dict[str, Any]:
    """Transform a canonical ModelClient request dict into an OpenAI Batch API chat body."""
    body: dict[str, Any] = {
        k: v for k, v in litellm_body.items() if k not in _LITELLM_ONLY_KEYS
    }
    raw_model = str(body.get("model", ""))
    native_model = strip_openai_prefix(raw_model)
    body["model"] = native_model

    if "max_tokens" in body and native_model.lower().startswith(
        _MAX_COMPLETION_TOKENS_PREFIXES
    ):
        body["max_completion_tokens"] = body.pop("max_tokens")
    return body


def make_custom_id(paper_id: str, slug: str, cache_key: str) -> str:
    """Create a deterministic, collision-resistant OpenAI custom_id (<=64 ASCII chars)."""
    safe_pid = re.sub(r"[^A-Za-z0-9._-]+", "_", paper_id)[:22]
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug)[:14]
    uniq = hashlib.sha256(f"{paper_id}|{slug}|{cache_key}".encode("utf-8")).hexdigest()[
        :8
    ]
    return f"{safe_pid}__{safe_slug}__{uniq}__{cache_key[:12]}"


def make_capture_hook(
    paper_id: str,
    sink: list[CapturedBatchRequest] | None = None,
) -> Callable[[_PreparedCall], None]:
    """Build an ``on_cache_miss`` callback for ``run_extraction`` that captures one request."""

    def _hook(call: _PreparedCall) -> None:
        raw_model = str(call.body.get("model", ""))
        base_url = call.policy.deployment.base_url
        if not is_openai_batch_eligible(raw_model, base_url):
            raise ValueError(
                f"Stage {call.record.stage!r} model {raw_model!r} is not eligible for OpenAI Batch API"
            )
        invalid_marker = call.cache_path.with_suffix(".batch.invalid.json")
        if invalid_marker.exists():
            raise BatchInvalidResponseFallback(
                paper_id=paper_id,
                slug=call.record.slug,
                cache_key=call.record.cache_key_sha256,
            )
        openai_body = to_openai_batch_body(call.body)
        custom_id = make_custom_id(
            paper_id, call.record.slug, call.record.cache_key_sha256
        )
        captured = CapturedBatchRequest(
            paper_id=paper_id,
            custom_id=custom_id,
            cache_key=call.record.cache_key_sha256,
            cache_path=call.cache_path,
            request_sha256=call.record.request_sha256,
            slug=call.record.slug,
            stage=call.record.stage,
            model=openai_body["model"],
            openai_body=openai_body,
        )
        if sink is not None:
            sink.append(captured)
        raise BatchStagePending(captured)

    return _hook


def write_batch_jsonl_chunks(
    requests: list[CapturedBatchRequest],
    out_dir: Path,
    *,
    prefix: str,
    max_requests: int = OPENAI_BATCH_MAX_REQUESTS,
    max_bytes: int = OPENAI_BATCH_MAX_BYTES,
) -> list[tuple[Path, list[CapturedBatchRequest]]]:
    """Serialize captured requests into deduplicated, bounded OpenAI Batch JSONL files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # Deduplicate by cache_key and custom_id so identical prompts are never paid twice
    deduped: list[CapturedBatchRequest] = []
    seen_keys: set[str] = set()
    seen_cids: set[str] = set()
    for req in requests:
        if req.cache_key in seen_keys or req.custom_id in seen_cids:
            continue
        seen_keys.add(req.cache_key)
        seen_cids.add(req.custom_id)
        deduped.append(req)

    chunks: list[tuple[Path, list[CapturedBatchRequest]]] = []
    cur_items: list[CapturedBatchRequest] = []
    cur_lines: list[bytes] = []
    cur_bytes = 0

    def _flush() -> None:
        nonlocal cur_items, cur_lines, cur_bytes
        if not cur_items:
            return
        chunk_idx = len(chunks) + 1
        path = out_dir / f"{prefix}.chunk-{chunk_idx:03d}.jsonl"
        tmp = out_dir / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.jsonl"
        try:
            with tmp.open("wb") as fh:
                for ln in cur_lines:
                    fh.write(ln)
            tmp.replace(path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        chunks.append((path, list(cur_items)))
        cur_items = []
        cur_lines = []
        cur_bytes = 0

    for req in deduped:
        payload = {
            "custom_id": req.custom_id,
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": req.openai_body,
        }
        encoded = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if cur_items and (
            len(cur_items) >= max_requests or cur_bytes + len(encoded) > max_bytes
        ):
            _flush()
        cur_items.append(req)
        cur_lines.append(encoded)
        cur_bytes += len(encoded)
    _flush()
    return chunks


def _estimate_batch_cost_usd(
    model: str,
    usage: dict[str, Any],
    *,
    fallback_model: str | None = None,
) -> float | None:
    """Estimate 50%-discounted Batch API cost with cached-token & snapshot-model support."""
    prompt_tok = int(usage.get("prompt_tokens") or 0)
    comp_tok = int(usage.get("completion_tokens") or 0)
    if prompt_tok == 0 and comp_tok == 0:
        return None
    details = usage.get("prompt_tokens_details")
    cached_tok = (
        int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    )
    cached_tok = max(0, min(cached_tok, prompt_tok))
    uncached_tok = prompt_tok - cached_tok

    candidates = [
        m
        for m in (strip_openai_prefix(model), strip_openai_prefix(fallback_model or ""))
        if m
    ]

    # 1. Try LiteLLM's live pricing registry first (with cached prompt tokens when supported)
    try:
        import litellm

        for cand in candidates:
            try:
                p_cost, c_cost = litellm.cost_per_token(
                    model=cand,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                    cache_read_input_tokens=cached_tok,
                )
                return round((float(p_cost) + float(c_cost)) * BATCH_DISCOUNT_FACTOR, 8)
            except TypeError:
                p_cost, c_cost = litellm.cost_per_token(
                    model=cand,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                )
                return round((float(p_cost) + float(c_cost)) * BATCH_DISCOUNT_FACTOR, 8)
            except Exception:
                continue
    except Exception:
        pass

    # 2. Fallback prefix pricing table for new/snapshot OpenAI models (e.g. gpt-5.6-luna)
    for cand in candidates:
        low = cand.lower()
        for prefix, (
            in_per_1m,
            cached_per_1m,
            out_per_1m,
        ) in _FALLBACK_OPENAI_LIVE_PRICING_PER_1M:
            if low == prefix or low.startswith(f"{prefix}-"):
                live_cost = (
                    (uncached_tok * in_per_1m)
                    + (cached_tok * cached_per_1m)
                    + (comp_tok * out_per_1m)
                ) / 1_000_000.0
                return round(live_cost * BATCH_DISCOUNT_FACTOR, 8)
    return None


def hydrate_batch_output_jsonl(
    output_jsonl_text: str,
    items_by_custom_id: dict[str, dict[str, Any]],
    *,
    batch_id: str,
    error_jsonl_text: str | None = None,
    fallback_model: str | None = None,
) -> dict[str, Any]:
    """Stage completed OpenAI Batch responses into ``<cache_key>.batch.json`` files.

    Also parses ``error_jsonl_text`` (if provided) and reports any items missing from both
    output and error files so nothing is falsely marked hydrated.
    """
    hydrated_ids: list[str] = []
    failed_ids: list[str] = []
    cost_by_custom_id: dict[str, float] = {}
    cost_by_paper: dict[str, float] = {}
    errors_by_custom_id: dict[str, str] = {}
    seen_ids: set[str] = set()
    unknown_cost_count = 0

    for raw_line in output_jsonl_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec = json.loads(line)
        cid = str(rec.get("custom_id") or "")
        item = items_by_custom_id.get(cid)
        if item is None:
            continue
        seen_ids.add(cid)

        err = rec.get("error")
        resp = rec.get("response") or {}
        status_code = int(resp.get("status_code") or 0)
        body = resp.get("body") or {}

        if err or status_code != 200:
            failed_ids.append(cid)
            errors_by_custom_id[cid] = json.dumps(
                err or {"status_code": status_code, "body": body}
            )[:500]
            continue

        choices = body.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        content = message.get("content")
        refusal = message.get("refusal")
        if not isinstance(content, str) or not content.strip():
            failed_ids.append(cid)
            reason = (
                f"model refusal: {str(refusal)[:300]}"
                if refusal
                else f"empty content (finish_reason={choice.get('finish_reason')})"
            )
            errors_by_custom_id[cid] = reason
            continue

        usage = dict(body.get("usage") or {})
        resp_model = str(body.get("model") or fallback_model or "")
        est_cost = _estimate_batch_cost_usd(
            resp_model, usage, fallback_model=fallback_model
        )
        if est_cost is None:
            unknown_cost_count += 1
        usage.update(
            {
                "response_received": True,
                "response_id": body.get("id"),
                "response_model": resp_model,
                "service_tier": "batch",
                "provider": "openai_batch",
                "cost": est_cost,
                "cost_source": (
                    "batch_50pct_discounted_estimate"
                    if est_cost is not None
                    else "unknown"
                ),
                "finish_reason": choice.get("finish_reason"),
            }
        )
        cache_path = Path(item["cache_path"])
        batch_stage_path = cache_path.with_suffix(".batch.json")
        write_json_atomic(
            batch_stage_path,
            {
                "cache_key_sha256": item["cache_key"],
                "raw_batch_content": content,
                "usage": usage,
                "origin": {
                    "source": "openai_batch_api",
                    "batch_id": batch_id,
                    "custom_id": cid,
                },
            },
        )
        hydrated_ids.append(cid)
        if est_cost is not None:
            cost_by_custom_id[cid] = est_cost
            pid = str(item["paper_id"])
            cost_by_paper[pid] = cost_by_paper.get(pid, 0.0) + est_cost

    if error_jsonl_text:
        for raw_line in error_jsonl_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            cid = str(rec.get("custom_id") or "")
            if cid not in items_by_custom_id or cid in seen_ids:
                continue
            seen_ids.add(cid)
            failed_ids.append(cid)
            err_obj = rec.get("error") or rec.get("response") or rec
            errors_by_custom_id[cid] = json.dumps(err_obj)[:500]

    missing_ids = [cid for cid in items_by_custom_id if cid not in seen_ids]
    for cid in missing_ids:
        errors_by_custom_id[cid] = (
            "missing from OpenAI batch output_file and error_file"
        )

    return {
        "hydrated": len(hydrated_ids),
        "failed": len(failed_ids),
        "missing": len(missing_ids),
        "hydrated_custom_ids": hydrated_ids,
        "failed_custom_ids": failed_ids,
        "missing_custom_ids": missing_ids,
        "cost_by_custom_id": cost_by_custom_id,
        "cost_by_paper": cost_by_paper,
        "unknown_cost_count": unknown_cost_count,
        "errors_by_custom_id": errors_by_custom_id,
    }


class OpenAIBatchClient:
    """Zero-extra-dependency REST client for OpenAI Files & Batches (``/v1/batches``)."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 120.0,
        max_retries: int = 4,
        backoff_base_seconds: float = 2.0,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required for OpenAI Batch API mode")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.api_key}"}
        if content_type:
            h["Content-Type"] = content_type
        return h

    def _request_bytes(self, req: urllib.request.Request) -> bytes:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    return bytes(resp.read())
            except urllib.error.HTTPError as exc:
                raw_body = ""
                try:
                    raw_body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                code = int(exc.code)
                msg = (
                    f"OpenAI Batch API HTTP {code} on {req.get_method()} {req.full_url}: "
                    f"{raw_body[:500] or exc.reason}"
                )
                if code in _RETRYABLE_HTTP_STATUS and attempt < self.max_retries:
                    delay = self.backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "Transient {}; retrying in {:.1f}s ({}/{})",
                        msg[:160],
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    time.sleep(delay)
                    last_exc = OpenAIBatchAPIError(code, raw_body, msg)
                    continue
                raise OpenAIBatchAPIError(code, raw_body, msg) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    delay = self.backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "Transient network error on {} {}: {}; retrying in {:.1f}s ({}/{})",
                        req.get_method(),
                        req.full_url,
                        exc,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    time.sleep(delay)
                    last_exc = exc
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def upload_jsonl(self, path: Path) -> str:
        """Upload a batch input JSONL file via multipart/form-data to ``/v1/files``."""
        boundary = f"----perla-batch-{uuid.uuid4().hex}"
        file_bytes = path.read_bytes()
        parts = [
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="purpose"\r\n\r\n'
            f"batch\r\n".encode("utf-8"),
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: application/jsonl\r\n\r\n".encode("utf-8"),
            file_bytes,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
        payload = b"".join(parts)
        req = urllib.request.Request(
            f"{self.base_url}/files",
            data=payload,
            method="POST",
            headers=self._headers(f"multipart/form-data; boundary={boundary}"),
        )
        data = json.loads(self._request_bytes(req).decode("utf-8"))
        return str(data["id"])

    def create_batch(
        self,
        input_file_id: str,
        *,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "input_file_id": input_file_id,
            "endpoint": "/v1/chat/completions",
            "completion_window": "24h",
        }
        if metadata:
            body["metadata"] = metadata
        req = urllib.request.Request(
            f"{self.base_url}/batches",
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers=self._headers("application/json"),
        )
        return dict(json.loads(self._request_bytes(req).decode("utf-8")))

    def retrieve_batch(self, batch_id: str) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}/batches/{batch_id}",
            method="GET",
            headers=self._headers(),
        )
        return dict(json.loads(self._request_bytes(req).decode("utf-8")))

    def download_file_text(self, file_id: str) -> str:
        req = urllib.request.Request(
            f"{self.base_url}/files/{file_id}/content",
            method="GET",
            headers=self._headers(),
        )
        return self._request_bytes(req).decode("utf-8")

    def wait_for_batches(
        self,
        batch_ids: list[str],
        *,
        poll_seconds: float = 60.0,
        on_poll: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Poll OpenAI until all submitted batches reach a terminal state."""
        terminal = {"completed", "failed", "expired", "cancelled"}
        states: dict[str, dict[str, Any]] = {}
        pending = list(batch_ids)
        while pending:
            still_pending: list[str] = []
            for bid in pending:
                info = self.retrieve_batch(bid)
                states[bid] = info
                if on_poll is not None:
                    on_poll(bid, info)
                if info.get("status") not in terminal:
                    still_pending.append(bid)
            if not still_pending:
                break
            logger.info(
                "Waiting for {} active OpenAI batch(es); polling again in {:.0f}s",
                len(still_pending),
                poll_seconds,
            )
            time.sleep(poll_seconds)
            pending = still_pending
        return states
