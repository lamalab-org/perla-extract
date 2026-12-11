"""Wave-synchronized OpenAI Batch API engine (50% cost discount, zero prompt duplication).

Intercepts cache misses inside ModelClient.complete() via ``on_cache_miss`` to collect the
exact canonical request payloads and SHA-256 cache keys across a corpus of papers, submits
chunked JSONL batches to OpenAI's ``/v1/batches`` endpoint (24h window, 50% discount), and
hydrates completed responses into ``model_cache_dir/<cache_key>.batch.json`` so subsequent
waves replay through the exact same Pydantic validators, span decoders, and monotonicity gates.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .artifacts import write_json_atomic
from .client import _PreparedCall
from .logging import logger

OPENAI_BATCH_MAX_REQUESTS = 50_000
OPENAI_BATCH_MAX_BYTES = 180 * 1024 * 1024  # 180 MB safety headroom under 200 MB limit
BATCH_DISCOUNT_FACTOR = 0.50

# LiteLLM-internal keys that OpenAI's /v1/chat/completions Batch API rejects
_LITELLM_ONLY_KEYS = {
    "stream",
    "timeout",
    "num_retries",
    "drop_params",
    "api_base",
    "api_key",
    "extra_body",
    "custom_llm_provider",
}

_MAX_COMPLETION_TOKENS_PREFIXES = ("gpt-5", "o1", "o3", "o4")


class BatchStagePending(Exception):
    """Sentinel raised by the wave collector once a paper's next uncached stage is captured."""

    def __init__(self, captured: CapturedBatchRequest) -> None:
        super().__init__(f"Batch request captured for {captured.slug}")
        self.captured = captured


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
        return "api.openai.com" in base_url.lower()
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
    """Create a deterministic, OpenAI-valid custom_id (<=64 ASCII chars)."""
    safe_pid = re.sub(r"[^A-Za-z0-9._-]+", "_", paper_id)[:28]
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug)[:18]
    return f"{safe_pid}__{safe_slug}__{cache_key[:12]}"


def make_capture_hook(paper_id: str, sink: list[CapturedBatchRequest]):
    """Build an ``on_cache_miss`` callback for ``run_extraction`` that captures one request."""

    def _hook(call: _PreparedCall) -> None:
        raw_model = str(call.body.get("model", ""))
        base_url = call.policy.deployment.base_url
        if not is_openai_batch_eligible(raw_model, base_url):
            raise ValueError(
                f"Stage {call.record.stage!r} model {raw_model!r} is not eligible for OpenAI Batch API"
            )
        openai_body = to_openai_batch_body(call.body)
        custom_id = make_custom_id(paper_id, call.record.slug, call.record.cache_key_sha256)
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
    """Serialize captured requests into size- and count-bounded OpenAI Batch JSONL files."""
    out_dir.mkdir(parents=True, exist_ok=True)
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
        tmp = path.with_suffix(".tmp.jsonl")
        with tmp.open("wb") as fh:
            for ln in cur_lines:
                fh.write(ln)
        tmp.replace(path)
        chunks.append((path, list(cur_items)))
        cur_items = []
        cur_lines = []
        cur_bytes = 0

    for req in requests:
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


def _estimate_batch_cost_usd(model: str, usage: dict[str, Any]) -> float | None:
    """Estimate 50%-discounted Batch API cost via LiteLLM pricing tables when available."""
    try:
        import litellm

        prompt_tok = int(usage.get("prompt_tokens") or 0)
        comp_tok = int(usage.get("completion_tokens") or 0)
        if prompt_tok == 0 and comp_tok == 0:
            return None
        p_cost, c_cost = litellm.cost_per_token(
            model=model, prompt_tokens=prompt_tok, completion_tokens=comp_tok
        )
        return round((float(p_cost) + float(c_cost)) * BATCH_DISCOUNT_FACTOR, 8)
    except Exception:
        return None


def hydrate_batch_output_jsonl(
    output_jsonl_text: str,
    items_by_custom_id: dict[str, dict[str, Any]],
    *,
    batch_id: str,
) -> dict[str, Any]:
    """Stage completed OpenAI Batch responses into ``<cache_key>.batch.json`` files.

    Returns counts of hydrated, failed, and total estimated discounted cost by paper_id.
    """
    hydrated = 0
    failed = 0
    cost_by_paper: dict[str, float] = {}
    errors_by_custom_id: dict[str, str] = {}

    for raw_line in output_jsonl_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec = json.loads(line)
        cid = str(rec.get("custom_id") or "")
        item = items_by_custom_id.get(cid)
        if item is None:
            continue

        err = rec.get("error")
        resp = rec.get("response") or {}
        status_code = int(resp.get("status_code") or 0)
        body = resp.get("body") or {}

        if err or status_code != 200:
            failed += 1
            errors_by_custom_id[cid] = json.dumps(err or {"status_code": status_code, "body": body})[:500]
            continue

        choices = body.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            failed += 1
            errors_by_custom_id[cid] = f"empty content (finish_reason={choice.get('finish_reason')})"
            continue

        usage = dict(body.get("usage") or {})
        resp_model = str(body.get("model") or "")
        est_cost = _estimate_batch_cost_usd(resp_model, usage)
        usage.update(
            {
                "response_received": True,
                "response_id": body.get("id"),
                "response_model": resp_model,
                "service_tier": "batch",
                "provider": "openai_batch",
                "cost": est_cost,
                "cost_source": "batch_50pct_discounted_estimate" if est_cost is not None else "unknown",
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
        hydrated += 1
        if est_cost is not None:
            pid = str(item["paper_id"])
            cost_by_paper[pid] = cost_by_paper.get(pid, 0.0) + est_cost

    return {
        "hydrated": hydrated,
        "failed": failed,
        "cost_by_paper": cost_by_paper,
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
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required for OpenAI Batch API mode")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.api_key}"}
        if content_type:
            h["Content-Type"] = content_type
        return h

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
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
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
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))

    def retrieve_batch(self, batch_id: str) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}/batches/{batch_id}",
            method="GET",
            headers=self._headers(),
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))

    def download_file_text(self, file_id: str) -> str:
        req = urllib.request.Request(
            f"{self.base_url}/files/{file_id}/content",
            method="GET",
            headers=self._headers(),
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            return resp.read().decode("utf-8")

    def wait_for_batches(
        self,
        batch_ids: list[str],
        *,
        poll_seconds: float = 60.0,
        on_poll: Any | None = None,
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
