"""Structured LLM paper relevance classifier with live and OpenAI Batch API execution.

Modernizes the historical PR #107 classifier with three key rigor improvements:
  1. Explicitly treats standard perovskite solar cell papers as single-junction by default
     unless tandem/multi-junction/module is stated (fixes prior false negatives).
  2. Preserves tandem, multi-junction, and module papers via an explicit ``architecture_scope``
     category instead of discarding them, matching the modern ``StudyExtraction`` schema.
  3. Supports 50%-discounted OpenAI Batch API execution and never silently maps API errors
     to ``include=False``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .batch_api import (
    OPENAI_BATCH_MAX_BYTES,
    OPENAI_BATCH_MAX_REQUESTS,
    OpenAIBatchClient,
    strip_openai_prefix,
)
from .deployment import strict_response_schema
from .logging import logger

ArchitectureScope = Literal[
    "single_junction",
    "tandem_or_multijunction",
    "module_or_minimodule",
    "review_or_editorial",
    "theoretical_only",
    "non_solar_perovskite",
    "non_perovskite_pv",
    "other_irrelevant",
]

DEFAULT_CLASSIFIER_MODEL = "openai/gpt-5.4-nano"

CLASSIFIER_SYSTEM_PROMPT = """Role: You are an expert photovoltaic materials science literature reviewer.

Task: Given a paper's Title, Journal, and Abstract, classify whether it reports original
experimental fabrication, characterization, or optimization of perovskite solar cells or
perovskite photovoltaic devices.

CRITICAL RULES:
1. Standard perovskite solar cell (PSC) papers are SINGLE-JUNCTION by default unless the
   title or abstract explicitly states tandem, multi-junction (2T/4T), or module/minimodule.
   NEVER reject a paper simply because it does not literally write the words "single-junction".
2. Set include_experimental_psc = true for ALL original experimental perovskite PV device papers:
   - architecture_scope = "single_junction": standard 3D, 2D, 2D/3D, n-i-p, p-i-n, carbon,
     flexible, semitransparent, indoor, or component/layer/stability optimization PSC studies.
   - architecture_scope = "tandem_or_multijunction": experimental perovskite/Si,
     perovskite/perovskite, perovskite/organic, or perovskite/CIGS tandem devices.
   - architecture_scope = "module_or_minimodule": experimental perovskite solar modules or
     minimodules (>1 cm2 series-connected subcells).
3. Set include_experimental_psc = false ONLY for:
   - "review_or_editorial": reviews, perspectives, news, comments, errata, corrigenda, retractions.
   - "theoretical_only": purely computational/simulation papers (DFT, SCAPS-1D, drift-diffusion,
     ML screening) with no experimental solar cell fabrication/measurement.
   - "non_solar_perovskite": perovskite LEDs (PeLEDs), photodetectors, X-ray detectors,
     lasers, memristors, photocatalysis, or batteries without solar cell device fabrication.
   - "non_perovskite_pv": organic solar cells (OPV/OSC, e.g. PM6:Y6), DSSC, quantum dot,
     CZTS, Sb2S3, CdTe, or silicon-only solar cells without a perovskite absorber.
   - "other_irrelevant": unrelated materials or fields.
4. Keep reason concise (< 15 words). If uncertain between including and excluding an
   experimental PSC study, lean toward include_experimental_psc = true with confidence = "low".
"""

CLASSIFIER_USER_TEMPLATE = """Title: {title}
Journal: {journal}
Abstract: {abstract}
"""

_OBVIOUS_EDITORIAL_RE = re.compile(
    r"^(?:corrigendum|erratum|retraction|retracted|editorial|correction to|reply to|comment on)\b",
    re.IGNORECASE,
)


class PaperClassification(BaseModel):
    """Structured relevance and architecture classification for one paper."""

    include_experimental_psc: bool = Field(
        description="True when the paper reports original experimental perovskite solar cell/PV device work."
    )
    architecture_scope: ArchitectureScope = Field(
        description="Device architecture or exclusion category."
    )
    confidence: Literal["high", "medium", "low"] = Field(
        description="Reviewer confidence given the available title and abstract."
    )
    reason: str = Field(
        min_length=1,
        max_length=240,
        description="Short (<15 words) justification.",
    )


def is_obvious_editorial_or_corrigendum(title: str) -> bool:
    """Return True for unambiguous errata/corrigenda/retractions that need no LLM call."""
    return bool(_OBVIOUS_EDITORIAL_RE.match(title.strip()))


def build_classifier_messages(paper: dict[str, Any]) -> list[dict[str, str]]:
    title = str(paper.get("title") or "").strip() or "Not Available"
    journal = str(paper.get("journal") or "").strip() or "Not Available"
    abstract = str(paper.get("abstract") or "").strip() or "Not Available"
    return [
        {"role": "system", "content": CLASSIFIER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": CLASSIFIER_USER_TEMPLATE.format(
                title=title, journal=journal, abstract=abstract[:4000]
            ),
        },
    ]


def classify_paper(
    paper: dict[str, Any],
    *,
    model: str = DEFAULT_CLASSIFIER_MODEL,
    timeout: float = 60.0,
) -> PaperClassification:
    """Classify one paper synchronously via LiteLLM (raises on provider error; never defaults False)."""
    import litellm

    title = str(paper.get("title") or "").strip()
    if title and is_obvious_editorial_or_corrigendum(title):
        return PaperClassification(
            include_experimental_psc=False,
            architecture_scope="review_or_editorial",
            confidence="high",
            reason="Title indicates editorial, corrigendum, erratum, or retraction",
        )

    messages = build_classifier_messages(paper)
    resp = litellm.completion(
        model=model,
        messages=messages,
        response_format=PaperClassification,
        timeout=timeout,
    )
    content = resp.choices[0].message.content
    if isinstance(content, str):
        return PaperClassification.model_validate_json(content)
    return PaperClassification.model_validate(content)


def _classifier_custom_id(doi: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", doi)[:36]
    digest = hashlib.sha256(doi.encode("utf-8")).hexdigest()[:12]
    return f"cls__{safe}__{digest}"


def build_classifier_batch_jsonl(
    records: list[dict[str, Any]],
    out_dir: Path,
    *,
    model: str = DEFAULT_CLASSIFIER_MODEL,
    prefix: str = "classify",
    max_requests: int = OPENAI_BATCH_MAX_REQUESTS,
    max_bytes: int = OPENAI_BATCH_MAX_BYTES,
) -> tuple[list[Path], dict[str, str]]:
    """Serialize paper metadata rows into OpenAI Batch API JSONL chunks with strict JSON schema."""
    out_dir.mkdir(parents=True, exist_ok=True)
    native_model = strip_openai_prefix(model)
    schema = strict_response_schema(PaperClassification)
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "PaperClassification",
            "strict": True,
            "schema": schema,
        },
    }

    cid_to_doi: dict[str, str] = {}
    chunks: list[Path] = []
    cur_lines: list[bytes] = []
    cur_bytes = 0

    def _flush() -> None:
        nonlocal cur_lines, cur_bytes
        if not cur_lines:
            return
        idx = len(chunks) + 1
        path = out_dir / f"{prefix}.chunk-{idx:03d}.jsonl"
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
        chunks.append(path)
        cur_lines = []
        cur_bytes = 0

    for rec in records:
        doi = str(rec.get("doi") or "").strip().lower()
        if not doi:
            continue
        cid = _classifier_custom_id(doi)
        if cid in cid_to_doi:
            continue
        cid_to_doi[cid] = doi

        body: dict[str, Any] = {
            "model": native_model,
            "messages": build_classifier_messages(rec),
            "response_format": response_format,
            "max_completion_tokens": 256,
        }
        payload = {
            "custom_id": cid,
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": body,
        }
        encoded = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if cur_lines and (
            len(cur_lines) >= max_requests or cur_bytes + len(encoded) > max_bytes
        ):
            _flush()
        cur_lines.append(encoded)
        cur_bytes += len(encoded)

    _flush()
    return chunks, cid_to_doi


def parse_classifier_batch_output(
    output_jsonl_text: str,
    cid_to_doi: dict[str, str],
    *,
    error_jsonl_text: str | None = None,
) -> tuple[dict[str, PaperClassification], dict[str, str]]:
    """Parse completed OpenAI Batch output JSONL into validated ``PaperClassification`` objects."""
    parsed: dict[str, PaperClassification] = {}
    errors: dict[str, str] = {}
    seen_cids: set[str] = set()

    for raw_line in output_jsonl_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec = json.loads(line)
        cid = str(rec.get("custom_id") or "")
        doi = cid_to_doi.get(cid)
        if not doi:
            continue
        seen_cids.add(cid)

        err = rec.get("error")
        resp = rec.get("response") or {}
        code = int(resp.get("status_code") or 0)
        body = resp.get("body") or {}
        if err or code != 200:
            errors[doi] = json.dumps(err or {"status_code": code, "body": body})[:300]
            continue

        choices = body.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        msg = choice.get("message") or {}
        content = msg.get("content")
        if not isinstance(content, str) or not content.strip():
            refusal = msg.get("refusal")
            errors[doi] = (
                f"refusal: {refusal}"
                if refusal
                else f"empty content (finish_reason={choice.get('finish_reason')})"
            )
            continue
        try:
            parsed[doi] = PaperClassification.model_validate_json(content)
        except Exception as exc:
            errors[doi] = f"validation error: {type(exc).__name__}: {str(exc)[:200]}"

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
            doi = cid_to_doi.get(cid)
            if doi and cid not in seen_cids:
                seen_cids.add(cid)
                errors[doi] = json.dumps(rec.get("error") or rec)[:300]

    for cid, doi in cid_to_doi.items():
        if cid not in seen_cids and doi not in parsed and doi not in errors:
            errors[doi] = "missing from OpenAI batch output"

    return parsed, errors


def run_classifier_batch(
    records: list[dict[str, Any]],
    work_dir: Path,
    *,
    model: str = DEFAULT_CLASSIFIER_MODEL,
    poll_seconds: float = 30.0,
    submit_only: bool = False,
    batch_client: OpenAIBatchClient | None = None,
) -> dict[str, Any]:
    """Classify a batch of papers via OpenAI ``/v1/batches`` (50% discount)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, PaperClassification] = {}
    to_submit: list[dict[str, Any]] = []

    # Fast zero-cost pre-screen for unambiguous errata/corrigenda/retractions
    for rec in records:
        doi = str(rec.get("doi") or "").strip().lower()
        if not doi:
            continue
        title = str(rec.get("title") or "").strip()
        if title and is_obvious_editorial_or_corrigendum(title):
            results[doi] = PaperClassification(
                include_experimental_psc=False,
                architecture_scope="review_or_editorial",
                confidence="high",
                reason="Title indicates editorial, corrigendum, erratum, or retraction",
            )
        else:
            to_submit.append(rec)

    if not to_submit:
        return {"results": results, "errors": {}, "batch_ids": []}

    chunks, cid_to_doi = build_classifier_batch_jsonl(
        to_submit, work_dir, model=model, prefix="paper_classifier"
    )
    (work_dir / "custom_id_map.json").write_text(
        json.dumps(cid_to_doi, indent=2), encoding="utf-8"
    )

    client = batch_client or OpenAIBatchClient()
    batch_ids: list[str] = []
    for chunk_path in chunks:
        fid = client.upload_jsonl(chunk_path)
        info = client.create_batch(
            fid,
            metadata={"purpose": "perla_paper_classifier", "chunk": chunk_path.name},
        )
        bid = str(info["id"])
        batch_ids.append(bid)
        logger.info("Submitted classifier OpenAI Batch {} ({})", bid, chunk_path.name)

    if submit_only:
        return {"results": results, "errors": {}, "batch_ids": batch_ids}

    states = client.wait_for_batches(batch_ids, poll_seconds=poll_seconds)
    errors: dict[str, str] = {}
    for bid, info in states.items():
        out_id = info.get("output_file_id")
        err_id = info.get("error_file_id")
        out_text = client.download_file_text(str(out_id)) if out_id else ""
        err_text = client.download_file_text(str(err_id)) if err_id else None
        chunk_parsed, chunk_errors = parse_classifier_batch_output(
            out_text, cid_to_doi, error_jsonl_text=err_text
        )
        results.update(chunk_parsed)
        errors.update(chunk_errors)
    return {"results": results, "errors": errors, "batch_ids": batch_ids}
