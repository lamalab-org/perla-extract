"""Production corpus extraction CLI (``perla-corpus``) with OpenAI Batch API support.

Subcommands:
  - ``perla-corpus preflight``: Verify PDF integrity, content-match Main <-> SI PDFs,
    merge multi-SI files, deduplicate by DOI/SHA-256/title, and populate SQLite WAL store.
  - ``perla-corpus parse``: Subprocess-isolated Docling parsing pool with per-PDF timeout
    into shared ``document_cache_dir`` (keeps OOM/hang risk out of LLM workers).
  - ``perla-corpus run``: Execute corpus extraction in ``--mode batch`` (wave-synchronized
    OpenAI Batch API, 50% cost discount) or ``--mode live`` (parallel ThreadPoolExecutor),
    with global cost cap, circuit breaker, and automatic validation + PV-physics escalation.
  - ``perla-corpus status``: Inspect live corpus progress, quarantine counts, and spend.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from concurrent.futures import (
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    TimeoutError,
    as_completed,
)
from pathlib import Path
from typing import Any

import click

from .batch_api import (
    BatchStagePending,
    CapturedBatchRequest,
    OpenAIBatchClient,
    hydrate_batch_output_jsonl,
    make_capture_hook,
    write_batch_jsonl_chunks,
)
from .cli import _load_env
from .configuration import ExtractionConfig, resolve_config
from .corpus_store import CorpusCircuitBreaker, CorpusStore, PaperRow
from .logging import configure_logging, logger
from .preflight import scan_corpus
from .source import parse_documents
from .workflow import run_extraction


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
        cond_text = json.dumps(obs.get("measurement_conditions") or []).lower()
        if any(w in cond_text for w in ("indoor", "lux", "led", "fluorescent", "0.1 sun", "0.5 sun", "2 sun", "dark")):
            continue
        vals: dict[str, float] = {}
        for m in obs.get("metrics") or []:
            nm = (m.get("name") or "").strip().lower()
            v = m.get("value_number")
            if v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            u = (m.get("unit") or "").strip().lower()
            if nm in ("pce", "power_conversion_efficiency", "efficiency"):
                vals["pce"] = fv * 100.0 if fv <= 0.5 else fv
            elif nm in ("voc", "open_circuit_voltage", "v_oc"):
                vals["voc"] = fv / 1000.0 if "mv" in u else fv
            elif nm in ("jsc", "short_circuit_current_density", "j_sc"):
                vals["jsc"] = fv / 10.0 if ("a/m" in u or "a m-2" in u) else fv
            elif nm in ("ff", "fill_factor"):
                vals["ff"] = fv * 100.0 if fv <= 1.0 else fv
        if len(vals) == 4:
            pce, voc, jsc, ff = vals["pce"], vals["voc"], vals["jsc"], vals["ff"]
            if 1.0 <= pce <= 40.0 and 0.3 <= voc <= 2.5 and 5.0 <= jsc <= 45.0 and 20.0 <= ff <= 95.0:
                err = abs(pce - (voc * jsc * ff / 100.0))
                max_err = err if max_err is None else max(max_err, err)
    return round(max_err, 4) if max_err is not None else None


def check_escalation_needed(
    run_dir: Path,
    *,
    max_physics_err_pp: float = 0.5,
) -> tuple[bool, int | None, float | None, str | None]:
    """Deterministic quality gate: escalate if validation issues > 0 or PV physics error > threshold."""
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
    if val_issues is None or val_issues > 0:
        reasons.append(f"validation_issues={val_issues}")
    if phys_err is not None and phys_err > max_physics_err_pp:
        reasons.append(f"physics_max_err_pp={phys_err:.3f}>{max_physics_err_pp}")
    return bool(reasons), val_issues, phys_err, ("; ".join(reasons) if reasons else None)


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


def _parse_one_subprocess(
    main_pdf_str: str,
    supplement_pdf_str: str | None,
    parser: str,
    doc_cache_dir_str: str,
) -> dict[str, Any]:
    """Top-level picklable worker for subprocess-isolated Docling parsing."""
    blocks, records = parse_documents(
        Path(main_pdf_str),
        Path(supplement_pdf_str) if supplement_pdf_str else None,
        parser=parser,
        cache_dir=Path(doc_cache_dir_str),
    )
    return {"block_count": len(blocks), "records": len(records)}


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
) -> str:
    cost = _extract_report_cost(report)
    needs_esc, val_issues, phys_err, reason = check_escalation_needed(
        run_dir, max_physics_err_pp=max_physics_err_pp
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
            last_error=reason,
            run_dir=run_dir,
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
    )
    return final_status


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
    max_waves: int = 8,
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
    counts: dict[str, int] = {"completed": 0, "escalated": 0, "submitted_batches": 0, "failed": 0}

    # First: resume & hydrate any previously submitted active OpenAI batches
    active = store.active_batches()
    if active:
        logger.info("Resuming {} active OpenAI batch(es) from SQLite store", len(active))
        if submit_only:
            for b in active:
                info = client.retrieve_batch(b["batch_id"])
                store.update_batch_status(
                    b["batch_id"],
                    status=str(info.get("status") or "in_progress"),
                    output_file_id=info.get("output_file_id"),
                    error_file_id=info.get("error_file_id"),
                )
        else:
            _poll_and_hydrate(store, client, [b["batch_id"] for b in active], poll_seconds=poll_seconds)

    for wave in range(1, max_waves + 1):
        if max_corpus_cost_usd is not None and store.total_cost_usd() >= max_corpus_cost_usd:
            logger.warning(
                "Global corpus cost budget reached (${:.2f} >= ${:.2f}); stopping before wave {}",
                store.total_cost_usd(),
                max_corpus_cost_usd,
                wave,
            )
            break

        papers = store.select_papers(
            statuses, tier=tier, shard_index=shard_index, shard_count=shard_count, limit=limit
        )
        if not papers:
            break

        captured: list[CapturedBatchRequest] = []
        logger.info("Batch wave {} (tier={}): probing {} pending paper(s)", wave, tier, len(papers))

        for row in papers:
            probe_dir = Path(tempfile.mkdtemp(prefix=f"perla_wave_{wave}_", dir=batch_work_dir))
            sink: list[CapturedBatchRequest] = []
            try:
                cfg = _build_paper_config(
                    row,
                    config_file=config_file,
                    run_dir=probe_dir,
                    doc_cache_dir=doc_cache_dir,
                    model_cache_dir=model_cache_dir,
                )
                report = run_extraction(cfg, on_cache_miss=make_capture_hook(row.paper_id, sink))
                # Paper completed 100% from cache/hydrated batch responses! Promote probe_dir atomically.
                final_dir = output_dir / tier / row.paper_id
                final_dir.parent.mkdir(parents=True, exist_ok=True)
                if final_dir.exists():
                    shutil.rmtree(final_dir)
                shutil.move(str(probe_dir), str(final_dir))
                st = _finalize_completed_paper(
                    store,
                    row,
                    final_dir,
                    report,
                    tier=tier,
                    escalate_enabled=escalate_enabled,
                    max_physics_err_pp=max_physics_err_pp,
                )
                if st == "needs_escalation":
                    counts["escalated"] += 1
                else:
                    counts["completed"] += 1
            except BatchStagePending as pending:
                captured.append(pending.captured)
                shutil.rmtree(probe_dir, ignore_errors=True)
            except Exception as exc:
                shutil.rmtree(probe_dir, ignore_errors=True)
                logger.warning("Wave {} probe error for {}: {}", wave, row.paper_id, exc)
                store.update_paper(
                    row.paper_id,
                    status="failed",
                    error_class="pipeline_error",
                    last_error=str(exc)[:500],
                )
                counts["failed"] += 1

        if not captured:
            break

        chunks = write_batch_jsonl_chunks(
            captured,
            batch_work_dir / f"wave-{wave:02d}-{tier}",
            prefix=f"wave-{wave:02d}-{tier}",
        )
        submitted_ids: list[str] = []
        for jsonl_path, chunk_items in chunks:
            file_id = client.upload_jsonl(jsonl_path)
            info = client.create_batch(
                file_id,
                metadata={"wave": str(wave), "tier": tier, "chunk": jsonl_path.name},
            )
            bid = str(info["id"])
            submitted_ids.append(bid)
            counts["submitted_batches"] += 1
            store.register_batch(
                batch_id=bid,
                wave=wave,
                tier=tier,
                model=chunk_items[0].model,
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
            logger.info(
                "Submitted OpenAI Batch {} (wave {}, {} requests, file {})",
                bid,
                wave,
                len(chunk_items),
                jsonl_path.name,
            )

        if submit_only:
            logger.info("Submit-only mode: exiting after submitting {} batch(es)", len(submitted_ids))
            break

        _poll_and_hydrate(store, client, submitted_ids, poll_seconds=poll_seconds)

    # Optional live fallback for any rare papers that had invalid batch JSON after max_waves
    if live_fallback and not submit_only:
        remaining = store.select_papers(
            statuses, tier=tier, shard_index=shard_index, shard_count=shard_count, limit=limit
        )
        if remaining:
            logger.info("Running live fallback for {} remaining paper(s)", len(remaining))
            run_live_pool(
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
    return counts


def _poll_and_hydrate(
    store: CorpusStore,
    client: OpenAIBatchClient,
    batch_ids: list[str],
    *,
    poll_seconds: float,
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

    states = client.wait_for_batches(batch_ids, poll_seconds=poll_seconds, on_poll=_on_poll)
    for bid, info in states.items():
        items = store.batch_items(bid)
        out_id = info.get("output_file_id")
        if out_id:
            text = client.download_file_text(str(out_id))
            res = hydrate_batch_output_jsonl(text, items, batch_id=bid)
            for pid, cost in res["cost_by_paper"].items():
                store.update_paper(pid, status="parsed", add_cost_usd=cost)
            for cid, err in res["errors_by_custom_id"].items():
                store.mark_batch_item(bid, cid, "failed", error=err)
            for cid in items:
                if cid not in res["errors_by_custom_id"]:
                    store.mark_batch_item(bid, cid, "hydrated")
            store.update_batch_status(
                bid,
                status="hydrated",
                output_file_id=str(out_id),
                error_file_id=info.get("error_file_id"),
                completed_count=res["hydrated"],
                failed_count=res["failed"],
            )
            logger.info(
                "Hydrated batch {}: {} succeeded, {} failed",
                bid,
                res["hydrated"],
                res["failed"],
            )
        else:
            store.update_batch_status(
                bid,
                status=str(info.get("status") or "failed"),
                error_file_id=info.get("error_file_id"),
            )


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
        statuses, tier=tier, shard_index=shard_index, shard_count=shard_count, limit=limit
    )
    breaker = CorpusCircuitBreaker()
    counts = {"completed": 0, "escalated": 0, "failed": 0, "skipped_breaker": 0}

    def _run_one(row: PaperRow) -> str:
        if breaker.tripped:
            return "skipped_breaker"
        if max_corpus_cost_usd is not None and store.total_cost_usd() >= max_corpus_cost_usd:
            return "skipped_budget"
        run_dir = output_dir / tier / f"{row.paper_id}.attempt-{row.attempt_count + 1}"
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
            breaker.record_success()
            return _finalize_completed_paper(
                store,
                row,
                run_dir,
                report,
                tier=tier,
                escalate_enabled=escalate_enabled,
                max_physics_err_pp=max_physics_err_pp,
            )
        except Exception as exc:
            err_class = breaker.record_error(exc)
            store.update_paper(
                row.paper_id,
                status="failed",
                increment_attempt=True,
                error_class=err_class,
                last_error=str(exc)[:500],
                run_dir=run_dir,
            )
            return "failed"

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_run_one, row): row for row in papers}
        for fut in as_completed(futs):
            res = fut.result()
            if res in ("verified", "escalated"):
                counts["completed"] += 1
            elif res == "needs_escalation":
                counts["escalated"] += 1
            elif res == "failed":
                counts["failed"] += 1
            else:
                counts["skipped_breaker"] += 1
            if breaker.tripped:
                logger.error("Circuit breaker tripped: {}", breaker.reason)
                for f in futs:
                    f.cancel()
                break
    return counts


@click.group(context_settings={"show_default": True})
def main() -> None:
    """Production large-scale corpus extraction runner with OpenAI Batch API support."""


@main.command("preflight")
@click.option("--pdf-root", type=click.Path(path_type=Path, exists=True, file_okay=False), required=True)
@click.option("--db", "db_path", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.option("--merged-si-dir", type=click.Path(path_type=Path, file_okay=False), default=None)
@click.option("--require-si/--allow-main-only", default=False)
@click.option("--verify-si-content/--no-verify-si-content", default=True)
@click.option("--log-level", default="INFO")
def cmd_preflight(
    pdf_root: Path,
    db_path: Path,
    merged_si_dir: Path | None,
    require_si: bool,
    verify_si_content: bool,
    log_level: str,
) -> None:
    """Verify PDF readability, content-match Main <-> SI, deduplicate, and populate SQLite."""
    configure_logging(level=log_level)
    si_dir = merged_si_dir or (db_path.parent / "merged_supplements")
    records = scan_corpus(
        pdf_root,
        merged_si_dir=si_dir,
        require_supplement=require_si,
        verify_si_content=verify_si_content,
    )
    store = CorpusStore(db_path)
    counts = store.upsert_preflight(records)
    click.echo(json.dumps({"scanned": len(records), "store_counts": counts, "summary": store.summary()}, indent=2))


@main.command("parse")
@click.option("--db", "db_path", type=click.Path(path_type=Path, exists=True, dir_okay=False), required=True)
@click.option("--doc-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True)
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
    """Subprocess-isolated Docling parsing pool with per-PDF timeout into shared cache."""
    configure_logging(level=log_level)
    store = CorpusStore(db_path)
    doc_cache_dir.mkdir(parents=True, exist_ok=True)
    papers = store.select_papers(("pending",), shard_index=shard_index, shard_count=shard_count, limit=limit)
    parsed_ok = 0
    failed = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(
                _parse_one_subprocess,
                str(r.main_pdf),
                str(r.supplement_pdf) if r.supplement_pdf else None,
                parser,
                str(doc_cache_dir),
            ): r
            for r in papers
        }
        for fut, row in futs.items():
            try:
                fut.result(timeout=pdf_timeout)
                store.update_paper(row.paper_id, status="parsed")
                parsed_ok += 1
            except TimeoutError:
                store.update_paper(
                    row.paper_id,
                    status="quarantined",
                    error_class="permanent_pdf_error",
                    last_error=f"Docling parse timed out after {pdf_timeout:.0f}s",
                )
                failed += 1
            except Exception as exc:
                store.update_paper(
                    row.paper_id,
                    status="quarantined",
                    error_class="permanent_pdf_error",
                    last_error=f"parse error: {type(exc).__name__}: {str(exc)[:300]}",
                )
                failed += 1
    click.echo(json.dumps({"parsed": parsed_ok, "quarantined": failed}, indent=2))


@main.command("run")
@click.option("--db", "db_path", type=click.Path(path_type=Path, exists=True, dir_okay=False), required=True)
@click.option("--config", "config_file", type=click.Path(path_type=Path, exists=True, dir_okay=False), required=True)
@click.option("--escalate-config", type=click.Path(path_type=Path, exists=True, dir_okay=False), default=None)
@click.option("--output-dir", type=click.Path(path_type=Path, file_okay=False), required=True)
@click.option("--doc-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True)
@click.option("--model-cache-dir", type=click.Path(path_type=Path, file_okay=False), required=True)
@click.option("--mode", type=click.Choice(("batch", "live")), default="batch")
@click.option("--workers", type=click.IntRange(min=1), default=6)
@click.option("--max-corpus-cost-usd", type=click.FloatRange(min=0.01), default=None)
@click.option("--max-physics-err-pp", type=click.FloatRange(min=0.05), default=0.5)
@click.option("--poll-seconds", type=click.FloatRange(min=5.0), default=60.0)
@click.option("--shard-index", type=click.IntRange(min=0), default=0)
@click.option("--shard-count", type=click.IntRange(min=1), default=1)
@click.option("--limit", type=click.IntRange(min=1), default=None)
@click.option("--live-fallback/--no-live-fallback", default=True)
@click.option("--submit-only", is_flag=True, help="Submit current wave to OpenAI Batch API and exit.")
@click.option("--env-file", type=click.Path(path_type=Path, dir_okay=False), default=None)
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
            max_corpus_cost_usd=max_corpus_cost_usd,
            poll_seconds=poll_seconds,
            escalate_enabled=escalate_enabled,
            max_physics_err_pp=max_physics_err_pp,
            live_fallback=live_fallback,
            submit_only=submit_only,
        )
        esc_res: dict[str, int] = {}
        if escalate_config is not None and not submit_only:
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

    click.echo(json.dumps({"primary": primary_res, "escalated": esc_res, "summary": store.summary()}, indent=2))


@main.command("status")
@click.option("--db", "db_path", type=click.Path(path_type=Path, exists=True, dir_okay=False), required=True)
def cmd_status(db_path: Path) -> None:
    """Print live corpus progress, quarantine counts, physics checks, and spend."""
    store = CorpusStore(db_path)
    click.echo(json.dumps(store.summary(), indent=2))


if __name__ == "__main__":
    main()
