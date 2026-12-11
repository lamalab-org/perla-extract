"""Production corpus extraction CLI (``perla-corpus``) with OpenAI Batch API support.

Subcommands:
  - ``perla-corpus preflight``: Verify PDF integrity, content-match Main <-> SI PDFs,
    merge multi-SI files, deduplicate by DOI/SHA-256/title, and populate SQLite WAL store.
  - ``perla-corpus parse``: Killable isolated subprocess Docling parsing pool with hard
    per-PDF timeout into shared ``document_cache_dir`` (keeps OOM/hang risk out of LLM workers).
  - ``perla-corpus run``: Execute corpus extraction in ``--mode batch`` (wave-synchronized
    OpenAI Batch API, 50% cost discount) or ``--mode live`` (parallel ThreadPoolExecutor),
    with global cost cap, circuit breaker, and automatic validation + PV-physics escalation.
  - ``perla-corpus status``: Inspect live corpus progress, quarantine counts, and spend.
"""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import re
import shutil
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import click

from .batch_api import (
    BatchInvalidResponseFallback,
    BatchStagePending,
    CapturedBatchRequest,
    OpenAIBatchClient,
    hydrate_batch_output_jsonl,
    make_capture_hook,
    write_batch_jsonl_chunks,
)
from .cli import _load_env
from .configuration import ExtractionConfig, resolve_config
from .corpus_store import CorpusCircuitBreaker, CorpusStore, PaperRow, classify_error
from .logging import configure_logging, logger
from .preflight import load_doi_set, scan_corpus
from .source import parse_documents
from .workflow import run_extraction

_COMPLETE_REPORT_STATUSES = frozenset({"complete", "complete_needs_review", "partial"})
_TERMINAL_BATCH_STATUSES = frozenset({"completed", "failed", "expired", "cancelled"})
_DIMENSIONLESS_UNITS = frozenset(
    {"", "1", "fraction", "ratio", "decimal", "-", "unitless", "none"}
)
_NON_1SUN_KEYWORDS = (
    "indoor",
    "lux",
    "led",
    "fluorescent",
    "dark",
    "am0",
    "am 0",
    "space",
    "module",
    "minimodule",
    "sub-module",
    "submodule",
    "series-connected",
    "series connected",
    "aperture area",
)
_SUNS_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*suns?\b", re.IGNORECASE)
_MW_CM2_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*mw\s*(?:/|·|\s)*cm\s*(?:\^?-?2|⁻²|²)", re.IGNORECASE
)
_W_M2_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*w\s*(?:/|·|\s)*m\s*(?:\^?-?2|⁻²|²)", re.IGNORECASE
)


def _safe_path_component(paper_id: str) -> str:
    """Sanitize a paper_id into a collision-resistant, single safe directory name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", paper_id).strip("._")
    if cleaned == paper_id and cleaned and len(cleaned) <= 120 and ".." not in cleaned:
        return cleaned
    digest = hashlib.sha256(paper_id.encode("utf-8")).hexdigest()[:10]
    prefix = (cleaned or "paper")[:80]
    return f"{prefix}__{digest}"


def _is_non_1sun_condition(obs: dict[str, Any]) -> bool:
    cond_text = json.dumps(
        {
            "conditions": obs.get("measurement_conditions") or [],
            "notes": obs.get("notes") or "",
            "device_type": obs.get("device_type") or "",
            "area_type": obs.get("area_type") or "",
        }
    ).lower()
    if any(w in cond_text for w in _NON_1SUN_KEYWORDS):
        return True
    for m in _SUNS_RE.finditer(cond_text):
        val = float(m.group(1))
        if val < 0.85 or val > 1.15:
            return True
    for m in _MW_CM2_RE.finditer(cond_text):
        val = float(m.group(1))
        if val < 85.0 or val > 115.0:
            return True
    for m in _W_M2_RE.finditer(cond_text):
        val = float(m.group(1))
        if val < 850.0 or val > 1150.0:
            return True
    return False


def _normalize_metric_key(raw_name: str) -> str | None:
    norm = re.sub(r"[^a-z0-9]+", "_", raw_name.strip().lower()).strip("_")
    if not norm:
        return None
    if (
        norm
        in {
            "pce",
            "power_conversion_efficiency",
            "efficiency",
            "eta",
            "conversion_efficiency",
        }
        or "power_conversion_efficiency" in norm
        or norm.startswith("pce_")
        or norm.endswith("_pce")
    ):
        return "pce"
    if (
        norm in {"voc", "v_oc", "open_circuit_voltage", "open_circuit_potential"}
        or "open_circuit_voltage" in norm
        or norm.startswith("voc_")
        or norm.endswith("_voc")
    ):
        return "voc"
    if (
        norm in {"jsc", "j_sc", "short_circuit_current_density", "photocurrent_density"}
        or "short_circuit_current_density" in norm
        or norm.startswith("jsc_")
        or norm.endswith("_jsc")
    ):
        return "jsc"
    if (
        norm in {"ff", "fill_factor", "fillfactor"}
        or "fill_factor" in norm
        or norm.startswith("ff_")
        or norm.endswith("_ff")
    ):
        return "ff"
    return None


def _convert_jsc_to_ma_cm2(val: float, raw_unit: str) -> float | None:
    u = raw_unit.strip().lower()
    u_norm = (
        u.replace("μ", "u")
        .replace("µ", "u")
        .replace("−", "-")
        .replace("⁻²", "-2")
        .replace("²", "2")
        .replace("·", "")
        .replace("^", "")
    )
    u_compact = re.sub(r"\s+", "", u_norm)
    if not u_compact:
        return val
    # Skip pure current units (Isc in mA / A / uA) that lack an area denominator
    if u_compact in {"ma", "a", "ua", "amp", "amps", "milliamp", "milliamps"}:
        return None
    if "ua/cm2" in u_compact or "uacm-2" in u_compact:
        return val / 1000.0
    if "ma/m2" in u_compact or "mam-2" in u_compact:
        return val / 10_000.0
    if "ma/cm2" in u_compact or "macm-2" in u_compact:
        return val
    if "a/cm2" in u_compact or "acm-2" in u_compact:
        return val * 1000.0
    if "a/m2" in u_compact or "am-2" in u_compact:
        return val / 10.0
    return val


def evaluate_pv_physics_max_error(extraction_path: Path) -> float | None:
    """Compute max |PCE - Voc*Jsc*FF/100| (pp) across 1-sun observations in an extraction."""
    if not extraction_path.is_file():
        return None
    try:
        data = json.loads(extraction_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    max_err: float | None = None
    for obs in data.get("performance_observations") or []:
        if not isinstance(obs, dict) or _is_non_1sun_condition(obs):
            continue
        vals: dict[str, float] = {}
        for m in obs.get("metrics") or []:
            if not isinstance(m, dict):
                continue
            key = _normalize_metric_key(str(m.get("name") or ""))
            if key is None:
                continue
            v = m.get("value_number")
            if v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            u = str(m.get("unit") or "").strip().lower()
            is_percent = "%" in u or "percent" in u or "pct" in u
            is_dimless = u in _DIMENSIONLESS_UNITS

            if key == "pce":
                vals["pce"] = (
                    fv * 100.0
                    if (not is_percent and is_dimless and 0.0 < fv <= 1.0)
                    else fv
                )
            elif key == "voc":
                vals["voc"] = fv / 1000.0 if ("mv" in u or "millivolt" in u) else fv
            elif key == "jsc":
                converted = _convert_jsc_to_ma_cm2(fv, u)
                if converted is not None:
                    vals["jsc"] = converted
            elif key == "ff":
                vals["ff"] = (
                    fv * 100.0
                    if (not is_percent and is_dimless and 0.0 < fv <= 1.0)
                    else fv
                )

        if len(vals) == 4:
            pce, voc, jsc, ff = vals["pce"], vals["voc"], vals["jsc"], vals["ff"]
            if (
                1.0 <= pce <= 40.0
                and 0.3 <= voc <= 2.5
                and 5.0 <= jsc <= 45.0
                and 20.0 <= ff <= 95.0
            ):
                err = abs(pce - (voc * jsc * ff / 100.0))
                max_err = err if max_err is None else max(max_err, err)
    return round(max_err, 4) if max_err is not None else None


def check_escalation_needed(
    run_dir: Path,
    *,
    max_physics_err_pp: float = 0.5,
    report_status: str | None = None,
) -> tuple[bool, int | None, float | None, str | None]:
    """Deterministic quality gate: escalate on partial run, validation issues > 0, or PV physics error."""
    val_issues: int | None = None
    val_path = run_dir / "validation.json"
    if val_path.is_file():
        try:
            vj = json.loads(val_path.read_text(encoding="utf-8"))
            val_issues = len(vj.get("issues") or [])
        except (OSError, json.JSONDecodeError):
            val_issues = None
    phys_err = evaluate_pv_physics_max_error(run_dir / "extraction.json")
    reasons: list[str] = []
    if report_status == "partial":
        reasons.append("report_status=partial")
    if val_issues is None or val_issues > 0:
        reasons.append(f"validation_issues={val_issues}")
    if phys_err is not None and phys_err > max_physics_err_pp:
        reasons.append(f"physics_max_err_pp={phys_err:.3f}>{max_physics_err_pp}")
    return (
        bool(reasons),
        val_issues,
        phys_err,
        ("; ".join(reasons) if reasons else None),
    )


def _extract_report_cost(report: dict[str, object]) -> float:
    usage = report.get("usage")
    if isinstance(usage, dict):
        for key in ("reported_cost_usd", "total_cost_usd", "known_cost_usd"):
            val = usage.get(key)
            if isinstance(val, (int, float)) and val >= 0:
                return float(val)
    budget = report.get("budget")
    if isinstance(budget, dict):
        val = budget.get("reported_cost_usd")
        if isinstance(val, (int, float)) and val >= 0:
            return float(val)
    return 0.0


def _read_report_cost_from_disk(run_dir: Path) -> float:
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        return 0.0
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return _extract_report_cost(data)
    except (OSError, json.JSONDecodeError):
        pass
    return 0.0


def _collect_report_errors(report: dict[str, object]) -> list[str]:
    """Extract all error strings recorded inside a workflow report, including failed calls/stages."""
    messages: list[str] = []
    for key in ("errors", "enrichment_errors"):
        vals = report.get(key)
        if isinstance(vals, list):
            for v in vals:
                if v:
                    messages.append(str(v))
    calls = report.get("calls")
    if isinstance(calls, list):
        for call in calls:
            if isinstance(call, dict) and call.get("status") == "failed":
                err = call.get("error") or call.get("last_error")
                if err:
                    messages.append(str(err))
    stages = report.get("stages")
    if isinstance(stages, list):
        for st in stages:
            if isinstance(st, dict) and st.get("status") in {"failed", "blocked"}:
                for err in st.get("errors") or []:
                    if err:
                        messages.append(str(err))
    return list(dict.fromkeys(messages))


def _parse_worker_entry(
    main_pdf_str: str,
    supplement_pdf_str: str | None,
    parser: str,
    doc_cache_dir_str: str,
    result_queue: Any,
) -> None:
    """Isolated spawn-process target for Docling/PyMuPDF parsing."""
    try:
        blocks, records = parse_documents(
            Path(main_pdf_str),
            Path(supplement_pdf_str) if supplement_pdf_str else None,
            parser=parser,
            cache_dir=Path(doc_cache_dir_str),
        )
        result_queue.put(
            {"ok": True, "block_count": len(blocks), "records": len(records)}
        )
    except Exception as exc:
        result_queue.put(
            {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        )


def parse_one_isolated(
    main_pdf: Path,
    supplement_pdf: Path | None,
    *,
    parser: str,
    doc_cache_dir: Path,
    timeout_seconds: float,
    worker_target: Callable[..., None] = _parse_worker_entry,
) -> dict[str, Any]:
    """Run PDF parsing in a killable spawned process so hangs/OOMs never poison other papers."""
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue(maxsize=1)
    proc = ctx.Process(
        target=worker_target,
        args=(
            str(main_pdf),
            str(supplement_pdf) if supplement_pdf else None,
            parser,
            str(doc_cache_dir),
            queue,
        ),
    )
    proc.start()
    proc.join(timeout=timeout_seconds)
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=5.0)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=5.0)
        raise TimeoutError(f"PDF parse timed out after {timeout_seconds:.0f}s")
    if not queue.empty():
        payload = queue.get_nowait()
        if payload.get("ok"):
            return dict(payload)
        raise RuntimeError(str(payload.get("error") or "unknown parse failure"))
    if proc.exitcode != 0:
        raise RuntimeError(f"parse subprocess crashed with exitcode={proc.exitcode}")
    return {"ok": True}


def run_parse_pool(
    store: CorpusStore,
    *,
    doc_cache_dir: Path,
    parser: str = "docling",
    workers: int = 2,
    pdf_timeout: float = 300.0,
    shard_index: int = 0,
    shard_count: int = 1,
    limit: int | None = None,
    parse_fn: Callable[[PaperRow], dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Parse pending papers using bounded threads driving killable isolated subprocesses."""
    doc_cache_dir.mkdir(parents=True, exist_ok=True)
    papers = store.select_papers(
        ("pending",), shard_index=shard_index, shard_count=shard_count, limit=limit
    )
    parsed_ok = 0
    quarantined = 0

    def _run_one(row: PaperRow) -> tuple[str, str | None]:
        try:
            if parse_fn is not None:
                parse_fn(row)
            else:
                parse_one_isolated(
                    row.main_pdf,
                    row.supplement_pdf,
                    parser=parser,
                    doc_cache_dir=doc_cache_dir,
                    timeout_seconds=pdf_timeout,
                )
            store.update_paper(row.paper_id, status="parsed", clear_error=True)
            return "parsed", None
        except TimeoutError as exc:
            store.update_paper(
                row.paper_id,
                status="quarantined",
                error_class="permanent_pdf_error",
                last_error=str(exc)[:300],
            )
            return "quarantined", str(exc)
        except Exception as exc:
            store.update_paper(
                row.paper_id,
                status="quarantined",
                error_class="permanent_pdf_error",
                last_error=f"parse error: {type(exc).__name__}: {str(exc)[:300]}",
            )
            return "quarantined", str(exc)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [pool.submit(_run_one, row) for row in papers]
        for fut in as_completed(futs):
            outcome, _ = fut.result()
            if outcome == "parsed":
                parsed_ok += 1
            else:
                quarantined += 1
    return {"parsed": parsed_ok, "quarantined": quarantined}


def _build_paper_config(
    row: PaperRow,
    *,
    config_file: Path,
    run_dir: Path,
    doc_cache_dir: Path,
    model_cache_dir: Path,
) -> ExtractionConfig:
    return resolve_config(
        pdf=row.main_pdf,
        supplement=row.supplement_pdf,
        config_file=config_file,
        output_dir=run_dir,
        document_cache_dir=doc_cache_dir,
        model_cache_dir=model_cache_dir,
    )


def _finalize_completed_paper(
    store: CorpusStore,
    row: PaperRow,
    run_dir: Path,
    report: dict[str, object],
    *,
    tier: str,
    escalate_enabled: bool,
    max_physics_err_pp: float,
    breaker: CorpusCircuitBreaker | None = None,
    add_live_cost: bool = True,
) -> str:
    """Evaluate report status, feed provider errors into circuit breaker, and update SQLite."""
    report_status = str(report.get("status") or "")
    report_errors = _collect_report_errors(report)
    cost = _extract_report_cost(report) if add_live_cost else 0.0

    # Feed any caught provider/call errors into the circuit breaker
    severe_err_class: str | None = None
    severe_err_msg: str | None = None
    for msg in report_errors:
        ec = breaker.record_error(msg) if breaker is not None else classify_error(msg)
        if ec in {"circuit_breaker_credit", "circuit_breaker_auth"}:
            severe_err_class = ec
            severe_err_msg = msg
        elif severe_err_class is None:
            severe_err_class = ec
            severe_err_msg = msg

    # If extraction failed (e.g. assembly ModelCallError caught inside workflow) or hit credit/auth outage:
    if report_status not in _COMPLETE_REPORT_STATUSES or severe_err_class in {
        "circuit_breaker_credit",
        "circuit_breaker_auth",
    }:
        err_msg = (
            severe_err_msg
            or "; ".join(report_errors)
            or f"workflow status={report_status!r}"
        )
        err_class = severe_err_class or classify_error(err_msg)
        if err_class in {"circuit_breaker_credit", "circuit_breaker_auth"}:
            # Keep paper resumable (preserve row.status) so restarting after recharge picks it up!
            store.update_paper(
                row.paper_id,
                status=row.status,
                add_cost_usd=cost,
                error_class=err_class,
                last_error=err_msg[:500],
                run_dir=run_dir,
            )
            return "paused_breaker"
        store.update_paper(
            row.paper_id,
            status="failed",
            add_cost_usd=cost,
            increment_attempt=True,
            error_class=err_class,
            last_error=err_msg[:500],
            run_dir=run_dir,
        )
        return "failed"

    if breaker is not None and not report_errors:
        breaker.record_success()

    needs_esc, val_issues, phys_err, reason = check_escalation_needed(
        run_dir,
        max_physics_err_pp=max_physics_err_pp,
        report_status=report_status,
    )
    if tier == "primary" and escalate_enabled and needs_esc:
        store.update_paper(
            row.paper_id,
            status="needs_escalation",
            tier="escalated",
            add_cost_usd=cost,
            increment_attempt=True,
            validation_issues=val_issues,
            physics_max_err_pp=phys_err,
            error_class=None,
            last_error=reason,
            run_dir=run_dir,
            clear_error=(reason is None),
        )
        return "needs_escalation"

    final_status = "escalated" if tier == "escalated" else "verified"
    store.update_paper(
        row.paper_id,
        status=final_status,
        tier=tier,
        add_cost_usd=cost,
        increment_attempt=True,
        validation_issues=val_issues,
        physics_max_err_pp=phys_err,
        error_class=None,
        last_error=reason,
        run_dir=run_dir,
        clear_error=(reason is None),
    )
    return final_status


def _hydrate_single_batch(
    store: CorpusStore,
    client: OpenAIBatchClient,
    batch_row: dict[str, Any],
    info: dict[str, Any],
    *,
    max_corpus_cost_usd: float | None = None,
) -> dict[str, int]:
    """Download output & error files for one terminal batch and record atomically in SQLite."""
    bid = str(batch_row["batch_id"])
    items = store.batch_items(bid)
    out_id = info.get("output_file_id")
    err_id = info.get("error_file_id")
    out_text = client.download_file_text(str(out_id)) if out_id else ""
    err_text = client.download_file_text(str(err_id)) if err_id else None

    if out_id or err_id:
        res = hydrate_batch_output_jsonl(
            out_text,
            items,
            batch_id=bid,
            error_jsonl_text=err_text,
            fallback_model=str(batch_row.get("model") or ""),
        )
        item_updates: list[tuple[str, str, str | None, float]] = []
        for cid in res["hydrated_custom_ids"]:
            item_updates.append(
                (cid, "hydrated", None, float(res["cost_by_custom_id"].get(cid, 0.0)))
            )
        for cid in res["failed_custom_ids"]:
            item_updates.append(
                (cid, "failed", res["errors_by_custom_id"].get(cid), 0.0)
            )
        for cid in res["missing_custom_ids"]:
            item_updates.append(
                (cid, "missing", res["errors_by_custom_id"].get(cid), 0.0)
            )
        final_batch_status = (
            "hydrated" if out_id else str(info.get("status") or "failed")
        )
        store.record_batch_hydration(
            bid,
            item_updates=item_updates,
            batch_status=final_batch_status,
            output_file_id=str(out_id) if out_id else None,
            error_file_id=str(err_id) if err_id else None,
            completed_count=int(res["hydrated"]),
            failed_count=int(res["failed"]) + int(res["missing"]),
        )
        if res["unknown_cost_count"] > 0 and max_corpus_cost_usd is not None:
            logger.warning(
                "Batch {} had {} item(s) with unknown model pricing; global cost cap may be approximate",
                bid,
                res["unknown_cost_count"],
            )
        logger.info(
            "Hydrated batch {}: {} succeeded, {} failed, {} missing",
            bid,
            res["hydrated"],
            res["failed"],
            res["missing"],
        )
        return {
            "hydrated": int(res["hydrated"]),
            "failed": int(res["failed"]),
            "missing": int(res["missing"]),
        }

    # Batch reached failed/expired/cancelled with neither output nor error file
    terminal_status = str(info.get("status") or "failed")
    terminal_updates: list[tuple[str, str, str | None, float]] = [
        (cid, "failed", f"batch ended with status={terminal_status}", 0.0)
        for cid in items
    ]
    store.record_batch_hydration(
        bid,
        item_updates=terminal_updates,
        batch_status=terminal_status,
        output_file_id=None,
        error_file_id=None,
        completed_count=0,
        failed_count=len(items),
    )
    logger.warning(
        "Batch {} ended with status={} and no output file", bid, terminal_status
    )
    return {"hydrated": 0, "failed": len(items), "missing": 0}


def _poll_and_hydrate(
    store: CorpusStore,
    client: OpenAIBatchClient,
    batch_rows: list[dict[str, Any]],
    *,
    poll_seconds: float,
    max_corpus_cost_usd: float | None = None,
) -> None:
    def _on_poll(bid: str, info: dict[str, Any]) -> None:
        rc = info.get("request_counts") or {}
        store.update_batch_status(
            bid,
            status=str(info.get("status") or "in_progress"),
            output_file_id=info.get("output_file_id"),
            error_file_id=info.get("error_file_id"),
            completed_count=int(rc.get("completed") or 0),
            failed_count=int(rc.get("failed") or 0),
        )

    by_id = {str(b["batch_id"]): b for b in batch_rows}
    states = client.wait_for_batches(
        list(by_id.keys()), poll_seconds=poll_seconds, on_poll=_on_poll
    )
    for bid, info in states.items():
        _hydrate_single_batch(
            store,
            client,
            by_id[bid],
            info,
            max_corpus_cost_usd=max_corpus_cost_usd,
        )


def run_batch_waves(
    store: CorpusStore,
    *,
    config_file: Path,
    output_dir: Path,
    doc_cache_dir: Path,
    model_cache_dir: Path,
    batch_work_dir: Path,
    tier: str = "primary",
    statuses: tuple[str, ...] = ("parsed", "pending"),
    shard_index: int = 0,
    shard_count: int = 1,
    limit: int | None = None,
    max_waves: int = 16,
    probe_workers: int = 4,
    max_corpus_cost_usd: float | None = None,
    poll_seconds: float = 60.0,
    escalate_enabled: bool = False,
    max_physics_err_pp: float = 0.5,
    live_fallback: bool = True,
    submit_only: bool = False,
    batch_client: OpenAIBatchClient | None = None,
) -> dict[str, int]:
    """Execute wave-synchronized OpenAI Batch API extraction across a corpus shard."""
    client = batch_client or OpenAIBatchClient()
    batch_work_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {
        "completed": 0,
        "escalated": 0,
        "submitted_batches": 0,
        "failed": 0,
        "deferred_live": 0,
        "active_batches": 0,
    }

    # 1. Resume & hydrate any previously submitted active OpenAI batches for this (tier, shard)
    active = store.active_batches(
        tier=tier, shard_index=shard_index, shard_count=shard_count
    )
    if active:
        logger.info(
            "Resuming {} active OpenAI batch(es) for tier={} shard={}/{}",
            len(active),
            tier,
            shard_index,
            shard_count,
        )
        if submit_only:
            still_active = 0
            for b in active:
                bid = str(b["batch_id"])
                info = client.retrieve_batch(bid)
                b_status = str(info.get("status") or "in_progress")
                if b_status in _TERMINAL_BATCH_STATUSES:
                    _hydrate_single_batch(
                        store,
                        client,
                        b,
                        info,
                        max_corpus_cost_usd=max_corpus_cost_usd,
                    )
                else:
                    rc = info.get("request_counts") or {}
                    store.update_batch_status(
                        bid,
                        status=b_status,
                        output_file_id=info.get("output_file_id"),
                        error_file_id=info.get("error_file_id"),
                        completed_count=int(rc.get("completed") or 0),
                        failed_count=int(rc.get("failed") or 0),
                    )
                    still_active += 1
            if still_active > 0:
                counts["active_batches"] = still_active
                logger.info(
                    "Submit-only mode: {} batch(es) still in progress; exiting without duplicate submission",
                    still_active,
                )
                return counts
        else:
            _poll_and_hydrate(
                store,
                client,
                active,
                poll_seconds=poll_seconds,
                max_corpus_cost_usd=max_corpus_cost_usd,
            )

    deferred_live_ids: set[str] = set()

    for _ in range(max_waves):
        if (
            max_corpus_cost_usd is not None
            and store.total_cost_usd() >= max_corpus_cost_usd
        ):
            logger.warning(
                "Global corpus cost budget reached (${:.2f} >= ${:.2f}); stopping batch waves",
                store.total_cost_usd(),
                max_corpus_cost_usd,
            )
            break

        papers = [
            p
            for p in store.select_papers(
                statuses,
                tier=tier,
                shard_index=shard_index,
                shard_count=shard_count,
                limit=limit,
            )
            if p.paper_id not in deferred_live_ids
        ]
        if not papers:
            break

        wave_num = store.next_wave(
            tier=tier, shard_index=shard_index, shard_count=shard_count
        )
        logger.info(
            "Batch wave {} (tier={}, shard={}/{}): probing {} pending paper(s)",
            wave_num,
            tier,
            shard_index,
            shard_count,
            len(papers),
        )

        def _probe_one(row: PaperRow) -> tuple[str, Any]:
            # Write directly to the final output directory so completed runs seal true paths
            final_dir = output_dir / tier / _safe_path_component(row.paper_id)
            if final_dir.exists():
                shutil.rmtree(final_dir)
            final_dir.mkdir(parents=True, exist_ok=True)
            try:
                cfg = _build_paper_config(
                    row,
                    config_file=config_file,
                    run_dir=final_dir,
                    doc_cache_dir=doc_cache_dir,
                    model_cache_dir=model_cache_dir,
                )
                report = run_extraction(
                    cfg, on_cache_miss=make_capture_hook(row.paper_id)
                )
                # Completed 100% from cache/hydrated batch responses (cost already accounted on hydration)
                st = _finalize_completed_paper(
                    store,
                    row,
                    final_dir,
                    report,
                    tier=tier,
                    escalate_enabled=escalate_enabled,
                    max_physics_err_pp=max_physics_err_pp,
                    add_live_cost=False,
                )
                return st, None
            except BatchStagePending as pending:
                shutil.rmtree(final_dir, ignore_errors=True)
                return "pending_batch", pending.captured
            except BatchInvalidResponseFallback as invalid_fb:
                shutil.rmtree(final_dir, ignore_errors=True)
                logger.warning("{}", invalid_fb)
                return "deferred_live", row.paper_id
            except Exception as exc:
                shutil.rmtree(final_dir, ignore_errors=True)
                logger.warning(
                    "Wave {} probe error for {}: {}", wave_num, row.paper_id, exc
                )
                store.update_paper(
                    row.paper_id,
                    status="failed",
                    error_class=classify_error(exc),
                    last_error=str(exc)[:500],
                )
                return "failed", None

        captured: list[CapturedBatchRequest] = []
        with ThreadPoolExecutor(max_workers=max(1, probe_workers)) as pool:
            futs = [pool.submit(_probe_one, row) for row in papers]
            for fut in as_completed(futs):
                st, payload = fut.result()
                if st == "pending_batch" and isinstance(payload, CapturedBatchRequest):
                    captured.append(payload)
                elif st == "deferred_live" and isinstance(payload, str):
                    deferred_live_ids.add(payload)
                    counts["deferred_live"] += 1
                elif st == "needs_escalation":
                    counts["escalated"] += 1
                elif st in ("verified", "escalated"):
                    counts["completed"] += 1
                else:
                    counts["failed"] += 1

        if not captured:
            break

        # Deterministic ordering before chunking
        captured.sort(key=lambda r: (r.paper_id, r.slug, r.cache_key))
        wave_tag = f"wave-{wave_num:03d}-{tier}-s{shard_index}of{shard_count}"
        chunks = write_batch_jsonl_chunks(
            captured,
            batch_work_dir / wave_tag,
            prefix=wave_tag,
        )
        submitted_rows: list[dict[str, Any]] = []
        for jsonl_path, chunk_items in chunks:
            file_id = client.upload_jsonl(jsonl_path)
            info = client.create_batch(
                file_id,
                metadata={
                    "wave": str(wave_num),
                    "tier": tier,
                    "shard": f"{shard_index}/{shard_count}",
                    "chunk": jsonl_path.name,
                },
            )
            bid = str(info["id"])
            counts["submitted_batches"] += 1
            model_name = chunk_items[0].model
            store.register_batch(
                batch_id=bid,
                wave=wave_num,
                tier=tier,
                shard_index=shard_index,
                shard_count=shard_count,
                model=model_name,
                jsonl_path=jsonl_path,
                input_file_id=file_id,
                items=[
                    {
                        "custom_id": it.custom_id,
                        "paper_id": it.paper_id,
                        "cache_key": it.cache_key,
                        "cache_path": str(it.cache_path),
                        "slug": it.slug,
                        "stage": it.stage,
                    }
                    for it in chunk_items
                ],
            )
            submitted_rows.append({"batch_id": bid, "model": model_name})
            logger.info(
                "Submitted OpenAI Batch {} (wave {}, {} requests, file {})",
                bid,
                wave_num,
                len(chunk_items),
                jsonl_path.name,
            )

        if submit_only:
            logger.info(
                "Submit-only mode: exiting after submitting {} batch(es)",
                len(submitted_rows),
            )
            break

        _poll_and_hydrate(
            store,
            client,
            submitted_rows,
            poll_seconds=poll_seconds,
            max_corpus_cost_usd=max_corpus_cost_usd,
        )

    # Optional live fallback for any rare papers that had invalid batch JSON or remained after max_waves
    if live_fallback and not submit_only:
        remaining = store.select_papers(
            statuses,
            tier=tier,
            shard_index=shard_index,
            shard_count=shard_count,
            limit=limit,
        )
        if remaining:
            logger.info(
                "Running live fallback for {} remaining paper(s)", len(remaining)
            )
            fb_counts = run_live_pool(
                store,
                config_file=config_file,
                output_dir=output_dir,
                doc_cache_dir=doc_cache_dir,
                model_cache_dir=model_cache_dir,
                tier=tier,
                statuses=statuses,
                workers=4,
                shard_index=shard_index,
                shard_count=shard_count,
                limit=limit,
                max_corpus_cost_usd=max_corpus_cost_usd,
                escalate_enabled=escalate_enabled,
                max_physics_err_pp=max_physics_err_pp,
            )
            counts["completed"] += fb_counts["completed"]
            counts["escalated"] += fb_counts["escalated"]
            counts["failed"] += fb_counts["failed"]
    return counts


def run_live_pool(
    store: CorpusStore,
    *,
    config_file: Path,
    output_dir: Path,
    doc_cache_dir: Path,
    model_cache_dir: Path,
    tier: str = "primary",
    statuses: tuple[str, ...] = ("parsed", "pending"),
    workers: int = 6,
    shard_index: int = 0,
    shard_count: int = 1,
    limit: int | None = None,
    max_corpus_cost_usd: float | None = None,
    escalate_enabled: bool = False,
    max_physics_err_pp: float = 0.5,
) -> dict[str, int]:
    """Execute parallel live extraction with global budget guard and provider circuit breaker."""
    papers = store.select_papers(
        statuses,
        tier=tier,
        shard_index=shard_index,
        shard_count=shard_count,
        limit=limit,
    )
    breaker = CorpusCircuitBreaker()
    counts = {
        "completed": 0,
        "escalated": 0,
        "failed": 0,
        "paused_breaker": 0,
        "skipped_breaker": 0,
        "skipped_budget": 0,
    }

    def _run_one(row: PaperRow) -> str:
        if breaker.tripped:
            return "skipped_breaker"
        if (
            max_corpus_cost_usd is not None
            and store.total_cost_usd() >= max_corpus_cost_usd
        ):
            return "skipped_budget"
        run_dir = output_dir / tier / _safe_path_component(row.paper_id)
        if run_dir.exists():
            shutil.rmtree(run_dir)
        cfg = _build_paper_config(
            row,
            config_file=config_file,
            run_dir=run_dir,
            doc_cache_dir=doc_cache_dir,
            model_cache_dir=model_cache_dir,
        )
        try:
            report = run_extraction(cfg)
            return _finalize_completed_paper(
                store,
                row,
                run_dir,
                report,
                tier=tier,
                escalate_enabled=escalate_enabled,
                max_physics_err_pp=max_physics_err_pp,
                breaker=breaker,
                add_live_cost=True,
            )
        except Exception as exc:
            err_class = breaker.record_error(exc)
            incurred_cost = _read_report_cost_from_disk(run_dir)
            if err_class in {"circuit_breaker_credit", "circuit_breaker_auth"}:
                store.update_paper(
                    row.paper_id,
                    status=row.status,
                    add_cost_usd=incurred_cost,
                    error_class=err_class,
                    last_error=str(exc)[:500],
                    run_dir=run_dir,
                )
                return "paused_breaker"
            store.update_paper(
                row.paper_id,
                status="failed",
                add_cost_usd=incurred_cost,
                increment_attempt=True,
                error_class=err_class,
                last_error=str(exc)[:500],
                run_dir=run_dir,
            )
            return "failed"

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_run_one, row): row for row in papers}
        breaker_logged = False
        for fut in as_completed(futs):
            if fut.cancelled():
                continue
            res = fut.result()
            if res in ("verified", "escalated"):
                counts["completed"] += 1
            elif res == "needs_escalation":
                counts["escalated"] += 1
            elif res == "failed":
                counts["failed"] += 1
            elif res == "paused_breaker":
                counts["paused_breaker"] += 1
            elif res == "skipped_budget":
                counts["skipped_budget"] += 1
            else:
                counts["skipped_breaker"] += 1
            if breaker.tripped and not breaker_logged:
                breaker_logged = True
                logger.error("Circuit breaker tripped: {}", breaker.reason)
                for f in futs:
                    if f.cancel():
                        counts["skipped_breaker"] += 1
    return counts


@click.group(context_settings={"show_default": True})
def main() -> None:
    """Production large-scale corpus extraction runner with OpenAI Batch API support."""


@main.command("preflight")
@click.option(
    "--pdf-root",
    "pdf_roots",
    type=click.Path(path_type=Path, exists=True, file_okay=False),
    required=True,
    multiple=True,
    help="Corpus PDF directory (repeat to scan and merge across multiple directories).",
)
@click.option(
    "--db", "db_path", type=click.Path(path_type=Path, dir_okay=False), required=True
)
@click.option(
    "--merged-si-dir", type=click.Path(path_type=Path, file_okay=False), default=None
)
@click.option(
    "--include-dois-file",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help="Optional TXT/CSV file of DOIs to include exclusively.",
)
@click.option(
    "--exclude-dois-file",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help="Optional TXT/CSV file of DOIs to exclude (e.g. non-perovskite papers).",
)
@click.option("--require-si/--allow-main-only", default=False)
@click.option("--verify-si-content/--no-verify-si-content", default=True)
@click.option("--log-level", default="INFO")
def cmd_preflight(
    pdf_roots: tuple[Path, ...],
    db_path: Path,
    merged_si_dir: Path | None,
    include_dois_file: Path | None,
    exclude_dois_file: Path | None,
    require_si: bool,
    verify_si_content: bool,
    log_level: str,
) -> None:
    """Verify PDF/DOCX readability, content-match Main <-> SI, deduplicate, and populate SQLite."""
    configure_logging(level=log_level)
    si_dir = merged_si_dir or (db_path.parent / "merged_supplements")
    inc = load_doi_set(include_dois_file) if include_dois_file else None
    exc = load_doi_set(exclude_dois_file) if exclude_dois_file else None
    records = scan_corpus(
        list(pdf_roots),
        merged_si_dir=si_dir,
        require_supplement=require_si,
        verify_si_content=verify_si_content,
        include_dois=inc,
        exclude_dois=exc,
    )
    store = CorpusStore(db_path)
    counts = store.upsert_preflight(records)
    click.echo(
        json.dumps(
            {
                "scanned": len(records),
                "store_counts": counts,
                "summary": store.summary(),
            },
            indent=2,
        )
    )


@main.command("parse")
@click.option(
    "--db",
    "db_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option(
    "--doc-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True
)
@click.option("--parser", type=click.Choice(("docling", "pymupdf")), default="docling")
@click.option("--workers", type=click.IntRange(min=1), default=2)
@click.option("--pdf-timeout", type=click.FloatRange(min=10.0), default=300.0)
@click.option("--shard-index", type=click.IntRange(min=0), default=0)
@click.option("--shard-count", type=click.IntRange(min=1), default=1)
@click.option("--limit", type=click.IntRange(min=1), default=None)
@click.option("--log-level", default="INFO")
def cmd_parse(
    db_path: Path,
    doc_cache_dir: Path,
    parser: str,
    workers: int,
    pdf_timeout: float,
    shard_index: int,
    shard_count: int,
    limit: int | None,
    log_level: str,
) -> None:
    """Killable subprocess-isolated Docling parsing pool with per-PDF timeout into shared cache."""
    configure_logging(level=log_level)
    store = CorpusStore(db_path)
    result = run_parse_pool(
        store,
        doc_cache_dir=doc_cache_dir,
        parser=parser,
        workers=workers,
        pdf_timeout=pdf_timeout,
        shard_index=shard_index,
        shard_count=shard_count,
        limit=limit,
    )
    click.echo(json.dumps(result, indent=2))


@main.command("run")
@click.option(
    "--db",
    "db_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option(
    "--config",
    "config_file",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option(
    "--escalate-config",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
)
@click.option(
    "--output-dir", type=click.Path(path_type=Path, file_okay=False), required=True
)
@click.option(
    "--doc-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True
)
@click.option(
    "--model-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True
)
@click.option("--mode", type=click.Choice(("batch", "live")), default="batch")
@click.option("--workers", type=click.IntRange(min=1), default=6)
@click.option("--probe-workers", type=click.IntRange(min=1), default=4)
@click.option("--max-waves", type=click.IntRange(min=1), default=16)
@click.option("--max-corpus-cost-usd", type=click.FloatRange(min=0.01), default=None)
@click.option("--max-physics-err-pp", type=click.FloatRange(min=0.05), default=0.5)
@click.option("--poll-seconds", type=click.FloatRange(min=5.0), default=60.0)
@click.option("--shard-index", type=click.IntRange(min=0), default=0)
@click.option("--shard-count", type=click.IntRange(min=1), default=1)
@click.option("--limit", type=click.IntRange(min=1), default=None)
@click.option("--live-fallback/--no-live-fallback", default=True)
@click.option(
    "--submit-only",
    is_flag=True,
    help="Submit current wave to OpenAI Batch API and exit.",
)
@click.option(
    "--env-file", type=click.Path(path_type=Path, dir_okay=False), default=None
)
@click.option("--log-level", default="INFO")
def cmd_run(
    db_path: Path,
    config_file: Path,
    escalate_config: Path | None,
    output_dir: Path,
    doc_cache_dir: Path,
    model_cache_dir: Path,
    mode: str,
    workers: int,
    probe_workers: int,
    max_waves: int,
    max_corpus_cost_usd: float | None,
    max_physics_err_pp: float,
    poll_seconds: float,
    shard_index: int,
    shard_count: int,
    limit: int | None,
    live_fallback: bool,
    submit_only: bool,
    env_file: Path | None,
    log_level: str,
) -> None:
    """Run corpus extraction in OpenAI Batch API (50% discount) or live parallel mode."""
    configure_logging(level=log_level)
    discovered = Path(".env.local")
    _load_env(env_file if env_file else discovered if discovered.is_file() else None)
    store = CorpusStore(db_path)
    escalate_enabled = escalate_config is not None

    if mode == "batch":
        primary_res = run_batch_waves(
            store,
            config_file=config_file,
            output_dir=output_dir,
            doc_cache_dir=doc_cache_dir,
            model_cache_dir=model_cache_dir,
            batch_work_dir=output_dir / "_batches",
            tier="primary",
            statuses=("parsed", "pending"),
            shard_index=shard_index,
            shard_count=shard_count,
            limit=limit,
            max_waves=max_waves,
            probe_workers=probe_workers,
            max_corpus_cost_usd=max_corpus_cost_usd,
            poll_seconds=poll_seconds,
            escalate_enabled=escalate_enabled,
            max_physics_err_pp=max_physics_err_pp,
            live_fallback=live_fallback,
            submit_only=submit_only,
        )
        esc_res: dict[str, int] = {}
        if escalate_config is not None and (
            not submit_only
            or (
                primary_res.get("active_batches", 0) == 0
                and primary_res.get("submitted_batches", 0) == 0
            )
        ):
            esc_res = run_batch_waves(
                store,
                config_file=escalate_config,
                output_dir=output_dir,
                doc_cache_dir=doc_cache_dir,
                model_cache_dir=model_cache_dir,
                batch_work_dir=output_dir / "_batches",
                tier="escalated",
                statuses=("needs_escalation",),
                shard_index=shard_index,
                shard_count=shard_count,
                limit=limit,
                max_waves=max_waves,
                probe_workers=probe_workers,
                max_corpus_cost_usd=max_corpus_cost_usd,
                poll_seconds=poll_seconds,
                escalate_enabled=False,
                max_physics_err_pp=max_physics_err_pp,
                live_fallback=live_fallback,
                submit_only=submit_only,
            )
    else:
        primary_res = run_live_pool(
            store,
            config_file=config_file,
            output_dir=output_dir,
            doc_cache_dir=doc_cache_dir,
            model_cache_dir=model_cache_dir,
            tier="primary",
            statuses=("parsed", "pending"),
            workers=workers,
            shard_index=shard_index,
            shard_count=shard_count,
            limit=limit,
            max_corpus_cost_usd=max_corpus_cost_usd,
            escalate_enabled=escalate_enabled,
            max_physics_err_pp=max_physics_err_pp,
        )
        esc_res = {}
        if escalate_config is not None:
            esc_res = run_live_pool(
                store,
                config_file=escalate_config,
                output_dir=output_dir,
                doc_cache_dir=doc_cache_dir,
                model_cache_dir=model_cache_dir,
                tier="escalated",
                statuses=("needs_escalation",),
                workers=workers,
                shard_index=shard_index,
                shard_count=shard_count,
                limit=limit,
                max_corpus_cost_usd=max_corpus_cost_usd,
                escalate_enabled=False,
                max_physics_err_pp=max_physics_err_pp,
            )

    click.echo(
        json.dumps(
            {"primary": primary_res, "escalated": esc_res, "summary": store.summary()},
            indent=2,
        )
    )


@main.command("status")
@click.option(
    "--db",
    "db_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
def cmd_status(db_path: Path) -> None:
    """Print live corpus progress, quarantine counts, physics checks, and spend."""
    store = CorpusStore(db_path)
    click.echo(json.dumps(store.summary(), indent=2))


@main.command("qc")
@click.option(
    "--db",
    "db_path",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
)
@click.option(
    "--json-out",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Write full JSON QC report atomically to this path.",
)
@click.option(
    "--html-out",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Write standalone HTML QC dashboard atomically to this path.",
)
@click.option(
    "--audit-csv",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Export stratified human-audit checklist CSV to this path.",
)
@click.option("--audit-size", type=click.IntRange(min=0), default=25)
@click.option("--audit-seed", type=int, default=42)
@click.option("--budget-usd", type=click.FloatRange(min=0.01), default=None)
@click.option(
    "--watch",
    "watch_seconds",
    type=click.FloatRange(min=5.0),
    default=None,
    help="Continuously refresh QC outputs every N seconds until interrupted.",
)
@click.option(
    "--fail-on-alert",
    type=click.Choice(("none", "warning", "critical")),
    default="none",
    help="Exit non-zero when overall health meets or exceeds this alert severity.",
)
@click.option("--compact/--json", "compact_stdout", default=False)
def cmd_qc(
    db_path: Path,
    json_out: Path | None,
    html_out: Path | None,
    audit_csv: Path | None,
    audit_size: int,
    audit_seed: int,
    budget_usd: float | None,
    watch_seconds: float | None,
    fail_on_alert: str,
    compact_stdout: bool,
) -> None:
    """Run live operational monitoring, scientific quality control, and audit sampling."""
    import os
    import time
    import uuid

    from .artifacts import write_json_atomic
    from .corpus_qc import (
        export_audit_sample_csv,
        format_qc_terminal_summary,
        render_qc_html,
        run_corpus_qc,
    )

    store = CorpusStore(db_path)

    def _run_once() -> dict[str, Any]:
        report = run_corpus_qc(
            store,
            audit_sample_size=audit_size,
            audit_seed=audit_seed,
            budget_usd=budget_usd,
        )
        if json_out is not None:
            write_json_atomic(json_out, report)
        if html_out is not None:
            html_out.parent.mkdir(parents=True, exist_ok=True)
            html_text = render_qc_html(
                report,
                auto_refresh_seconds=int(watch_seconds) if watch_seconds else 0,
            )
            tmp_html = (
                html_out.parent
                / f".{html_out.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.html"
            )
            try:
                tmp_html.write_text(html_text, encoding="utf-8")
                tmp_html.replace(html_out)
            finally:
                if tmp_html.exists():
                    try:
                        tmp_html.unlink()
                    except OSError:
                        pass
        if audit_csv is not None:
            export_audit_sample_csv(report["audit_sample"], audit_csv)
        if compact_stdout:
            click.echo(format_qc_terminal_summary(report))
        else:
            click.echo(json.dumps(report, indent=2))
        return report

    if watch_seconds is not None:
        try:
            while True:
                _run_once()
                time.sleep(watch_seconds)
        except KeyboardInterrupt:
            return
    else:
        report = _run_once()
        health = str(report["overall_health"])
        if fail_on_alert == "critical" and health == "critical":
            raise click.exceptions.Exit(2)
        if fail_on_alert == "warning" and health in {"warning", "critical"}:
            raise click.exceptions.Exit(2)


@main.command("discover")
@click.option(
    "--output-dir",
    type=click.Path(path_type=Path, file_okay=False),
    required=True,
    help="Destination directory for master_catalog.csv and publisher-split harvest queues.",
)
@click.option(
    "--perovskite-db",
    "perovskite_db_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Path to Perovskite Database CSV or Zenodo ZIP (downloads Zenodo 5837035 if omitted).",
)
@click.option(
    "--from-date", default="2020-01-01", help="OpenAlex start date (YYYY-MM-DD)."
)
@click.option(
    "--to-date", default=None, help="Optional OpenAlex end date (YYYY-MM-DD)."
)
@click.option("--email", default=None, help="Polite-pool contact email for OpenAlex.")
@click.option(
    "--openalex-api-key",
    default=None,
    help="Optional OpenAlex API key (enables cursor paging; otherwise year-windowed page=1..50 is used).",
)
@click.option(
    "--disk-dois",
    "disk_dois_files",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    multiple=True,
    help="TXT/CSV file(s) of DOIs already acquired on disk.",
)
@click.option(
    "--existing-labels",
    "existing_labels_files",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    multiple=True,
    help="Prior classification CSV file(s) to merge (Error/false-negative rows are auto-cleared).",
)
@click.option("--chunk-size", type=click.IntRange(min=10), default=500)
@click.option(
    "--skip-openalex",
    is_flag=True,
    help="Only load Old Perovskite DB without querying OpenAlex.",
)
@click.option("--log-level", default="INFO")
def cmd_discover(
    output_dir: Path,
    perovskite_db_path: Path | None,
    from_date: str,
    to_date: str | None,
    email: str | None,
    openalex_api_key: str | None,
    disk_dois_files: tuple[Path, ...],
    existing_labels_files: tuple[Path, ...],
    chunk_size: int,
    skip_openalex: bool,
    log_level: str,
) -> None:
    """Build the unified Old Perovskite DB + OpenAlex master catalog and harvest queues."""
    from .corpus_catalog import (
        build_master_catalog,
        download_perovskite_database_archive,
        export_master_catalog,
        fetch_openalex_perovskite_catalog,
        load_existing_labels_csv,
        load_perovskite_database_dois,
    )

    configure_logging(level=log_level)
    output_dir.mkdir(parents=True, exist_ok=True)
    pdb_file = perovskite_db_path or download_perovskite_database_archive(
        output_dir / "perovskitedatabase_v1.0.1.zip"
    )
    pdb_map = load_perovskite_database_dois(pdb_file)

    oa_map: dict[str, dict[str, Any]] = {}
    if not skip_openalex:
        oa_map = fetch_openalex_perovskite_catalog(
            from_date=from_date,
            to_date=to_date,
            email=email,
            api_key=openalex_api_key,
            cache_jsonl=output_dir / "openalex_raw_cache.jsonl",
        )

    disk_dois: set[str] = set()
    for df in disk_dois_files:
        disk_dois |= load_doi_set(df)

    existing_labels: dict[str, dict[str, Any]] = {}
    for lf in existing_labels_files:
        existing_labels.update(load_existing_labels_csv(lf))

    rows = build_master_catalog(
        perovskite_db=pdb_map,
        openalex_works=oa_map,
        disk_dois=disk_dois,
        existing_labels=existing_labels,
    )
    summary = export_master_catalog(rows, output_dir, chunk_size=chunk_size)
    click.echo(json.dumps(summary, indent=2))


@main.command("classify")
@click.option(
    "--catalog",
    "catalog_csv",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    required=True,
    help="Input master_catalog.csv produced by ``perla-corpus discover``.",
)
@click.option(
    "--output-dir",
    type=click.Path(path_type=Path, file_okay=False),
    required=True,
    help="Output directory for classified master catalog and updated harvest queues.",
)
@click.option("--model", default="openai/gpt-5.4-nano")
@click.option("--mode", type=click.Choice(("batch", "live")), default="batch")
@click.option("--poll-seconds", type=click.FloatRange(min=5.0), default=30.0)
@click.option("--submit-only", is_flag=True)
@click.option("--chunk-size", type=click.IntRange(min=10), default=500)
@click.option(
    "--env-file", type=click.Path(path_type=Path, dir_okay=False), default=None
)
@click.option("--log-level", default="INFO")
def cmd_classify(
    catalog_csv: Path,
    output_dir: Path,
    model: str,
    mode: str,
    poll_seconds: float,
    submit_only: bool,
    chunk_size: int,
    env_file: Path | None,
    log_level: str,
) -> None:
    """Screen unclassified rows in master_catalog.csv via OpenAI Batch API or live LiteLLM."""
    import csv

    from .corpus_catalog import export_master_catalog
    from .paper_classifier import classify_paper, run_classifier_batch

    configure_logging(level=log_level)
    discovered = Path(".env.local")
    _load_env(env_file if env_file else discovered if discovered.is_file() else None)

    with catalog_csv.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        rows: list[dict[str, Any]] = [dict(r) for r in csv.DictReader(fh)]

    unclassified = [
        r for r in rows if (r.get("include_experimental_psc") or "").strip() == ""
    ]
    logger.info(
        "Found {}/{} unclassified catalog rows to screen via {} ({})",
        len(unclassified),
        len(rows),
        mode,
        model,
    )

    if mode == "batch":
        res = run_classifier_batch(
            unclassified,
            output_dir / "_classifier_batches",
            model=model,
            poll_seconds=poll_seconds,
            submit_only=submit_only,
        )
        if submit_only:
            click.echo(json.dumps({"submitted_batches": res["batch_ids"]}, indent=2))
            return
        classified_map = res["results"]
        error_count = len(res["errors"])
    else:
        classified_map = {}
        error_count = 0
        for r in unclassified:
            doi = str(r.get("doi") or "").strip().lower()
            try:
                classified_map[doi] = classify_paper(r, model=model)
            except Exception as exc:
                error_count += 1
                logger.warning("Classifier error for {}: {}", doi, exc)

    # Apply updated classifications cleanly
    for r in rows:
        doi = str(r.get("doi") or "").strip().lower()
        cls = classified_map.get(doi)
        if cls is None:
            continue
        r["include_experimental_psc"] = str(cls.include_experimental_psc)
        r["architecture_scope"] = cls.architecture_scope
        r["classification_reason"] = cls.reason
        r["classification_source"] = f"classifier:{model}"
        on_disk = str(r.get("on_disk") or "").lower() == "true"
        if not cls.include_experimental_psc:
            r["acquisition_status"] = "excluded_irrelevant"
        elif on_disk:
            r["acquisition_status"] = "already_on_disk"
        else:
            r["acquisition_status"] = "need_to_acquire_confirmed"
            r["priority_rank"] = (
                "1" if str(r.get("in_old_perovskite_db")).lower() == "true" else "2"
            )

    summary = export_master_catalog(rows, output_dir, chunk_size=chunk_size)
    summary["newly_classified"] = len(classified_map)
    summary["classifier_errors"] = error_count
    click.echo(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
