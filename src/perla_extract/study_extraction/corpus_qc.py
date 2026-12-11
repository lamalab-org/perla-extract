"""Live operational monitoring, scientific quality control, and human-audit sampling.

Designed for supervising 1,000-50,000+ paper extraction runs in real time:
  - Operational telemetry: completion progress, rolling throughput, ETA, spend burn rate,
    projected total cost vs budget, and OpenAI Batch API stall detection.
  - Publisher-stratified health diagnostics: catches publisher-specific paywall/SI failures early.
  - Scientific quality audits: model-free PV physics error quantiles, physical-bound checks
    (PCE/Voc/Jsc/FF), empty-extraction rate, stability yield, and rolling-window drift checks.
  - Stratified human-audit sampling: deterministic CSV/JSON checklist mixing high-risk edge
    cases and clean controls stratified by publisher and tier.
  - Self-contained HTML dashboard and alert exit codes for cron / CI / SLURM supervision.
"""

from __future__ import annotations

import csv
import html
import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from .corpus_runner import (
    _convert_jsc_to_ma_cm2,
    _is_non_1sun_condition,
    _normalize_metric_key,
)
from .corpus_store import CorpusStore

_COMPLETED_STATUSES = frozenset({"verified", "escalated"})
_ACTIVE_BATCH_STATUSES = frozenset(
    {"submitted", "validating", "in_progress", "finalizing", "cancelling"}
)
_TANDEM_KEYWORDS = (
    "tandem",
    "multi-junction",
    "multijunction",
    "2-terminal",
    "4-terminal",
    "module",
)


@dataclass(frozen=True)
class QCThresholds:
    """Alert thresholds for automated corpus supervision."""

    max_quarantine_rate: float = 0.15
    critical_quarantine_rate: float = 0.30
    max_publisher_quarantine_rate: float = 0.30
    min_publisher_count_for_alert: int = 5
    max_failure_rate: float = 0.05
    critical_failure_rate: float = 0.15
    max_physics_fail_rate: float = 0.05
    max_validation_issue_rate: float = 0.10
    max_empty_extraction_rate: float = 0.10
    max_unphysical_rate: float = 0.05
    max_batch_age_hours: float = 18.0
    physics_threshold_pp: float = 0.5
    min_completed_for_rate_alerts: int = 10


@dataclass(frozen=True)
class QCAlert:
    severity: Literal["warning", "critical"]
    code: str
    message: str
    metric_value: float
    threshold: float


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 4)
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    val = sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
    return round(val, 4)


def inspect_extraction_qc(run_dir: Path | None) -> dict[str, Any]:
    """Inspect one completed paper's ``extraction.json`` and ``report.json`` for scientific QC."""
    base: dict[str, Any] = {
        "extraction_exists": False,
        "n_device_families": 0,
        "n_individual_devices": 0,
        "n_observations": 0,
        "n_population_statistics": 0,
        "n_stability_tests": 0,
        "n_unresolved_notes": 0,
        "empty_extraction": False,
        "unphysical_flags": [],
        "report_status": None,
        "citation_repair_count": 0,
        "conservative_removal_count": 0,
    }
    if run_dir is None:
        return base

    report_path = run_dir / "report.json"
    if report_path.is_file():
        try:
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(rep, dict):
                base["report_status"] = rep.get("status")
                base["citation_repair_count"] = int(
                    rep.get("citation_repair_count") or 0
                )
                base["conservative_removal_count"] = int(
                    rep.get("conservative_removal_count") or 0
                )
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass

    ext_path = run_dir / "extraction.json"
    if not ext_path.is_file():
        return base

    try:
        data = json.loads(ext_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return base
    if not isinstance(data, dict):
        return base

    base["extraction_exists"] = True
    families = data.get("device_families") or []
    devices = data.get("individual_devices") or []
    observations = data.get("performance_observations") or []
    pop_stats = data.get("population_statistics") or []
    stability = data.get("stability_tests") or []
    unresolved = data.get("unresolved_notes") or []

    base["n_device_families"] = len(families)
    base["n_individual_devices"] = len(devices)
    base["n_observations"] = len(observations)
    base["n_population_statistics"] = len(pop_stats)
    base["n_stability_tests"] = len(stability)
    base["n_unresolved_notes"] = len(unresolved)
    base["empty_extraction"] = len(observations) == 0 and len(pop_stats) == 0

    # Detect whether the paper describes tandem / multi-junction / module devices
    arch_blob = json.dumps(
        [
            (
                f.get("architecture") or "",
                f.get("label") or "",
                f.get("full_stack_raw") or "",
            )
            for f in families
            if isinstance(f, dict)
        ]
    ).lower()
    is_tandem_or_module = any(k in arch_blob for k in _TANDEM_KEYWORDS)
    pce_upper = 48.0 if is_tandem_or_module else 36.0
    voc_upper = 4.5 if is_tandem_or_module else 2.4

    flags: list[dict[str, Any]] = []
    for obs in observations:
        if not isinstance(obs, dict) or _is_non_1sun_condition(obs):
            continue
        for m in obs.get("metrics") or []:
            if not isinstance(m, dict):
                continue
            key = _normalize_metric_key(str(m.get("name") or ""))
            if key is None:
                continue
            raw_v = m.get("value_number")
            if raw_v is None:
                continue
            try:
                fv = float(raw_v)
            except (TypeError, ValueError):
                continue
            u = str(m.get("unit") or "").strip().lower()
            is_pct = "%" in u or "percent" in u or "pct" in u
            is_dimless = u in {"", "1", "fraction", "ratio", "decimal", "-"}

            if key == "pce":
                pce = (
                    fv * 100.0
                    if (not is_pct and is_dimless and 0.0 < fv <= 1.0)
                    else fv
                )
                if pce <= 0.0 or pce > pce_upper:
                    flags.append(
                        {
                            "metric": "PCE",
                            "value": round(pce, 4),
                            "unit": "%",
                            "reason": f"outside physical range (0, {pce_upper}]%",
                        }
                    )
            elif key == "voc":
                voc = fv / 1000.0 if ("mv" in u or "millivolt" in u) else fv
                if voc <= 0.0 or voc > voc_upper:
                    flags.append(
                        {
                            "metric": "Voc",
                            "value": round(voc, 4),
                            "unit": "V",
                            "reason": f"outside physical range (0, {voc_upper}] V",
                        }
                    )
            elif key == "jsc":
                jsc = _convert_jsc_to_ma_cm2(fv, u)
                if jsc is not None and (jsc <= 0.0 or jsc > 50.0):
                    flags.append(
                        {
                            "metric": "Jsc",
                            "value": round(jsc, 4),
                            "unit": "mA/cm2",
                            "reason": "outside physical range (0, 50] mA/cm2",
                        }
                    )
            elif key == "ff":
                ff = (
                    fv * 100.0
                    if (not is_pct and is_dimless and 0.0 < fv <= 1.0)
                    else fv
                )
                if ff <= 0.0 or ff > 95.0:
                    flags.append(
                        {
                            "metric": "FF",
                            "value": round(ff, 4),
                            "unit": "%",
                            "reason": "outside physical range (0, 95]%",
                        }
                    )

    base["unphysical_flags"] = flags
    return base


def _select_stratified_audit_sample(
    completed_enriched: list[dict[str, Any]],
    *,
    sample_size: int,
    seed: int,
    physics_threshold_pp: float,
) -> list[dict[str, Any]]:
    """Draw a deterministic stratified sample mixing high-risk edge cases & clean controls."""
    if not completed_enriched or sample_size <= 0:
        return []
    rng = random.Random(seed)
    n_target = min(sample_size, len(completed_enriched))

    high_risk: list[dict[str, Any]] = []
    clean_controls: list[dict[str, Any]] = []
    for item in completed_enriched:
        phys = item.get("physics_max_err_pp")
        val_iss = item.get("validation_issues")
        is_risky = (
            bool(item.get("unphysical_flags"))
            or bool(item.get("empty_extraction"))
            or (phys is not None and phys > physics_threshold_pp)
            or (val_iss is not None and val_iss > 0)
            or item.get("tier") == "escalated"
        )
        if is_risky:
            high_risk.append(item)
        else:
            clean_controls.append(item)

    # Sort high-risk deterministically by severity (unphysical -> physics err -> validation -> paper_id)
    high_risk.sort(
        key=lambda x: (
            -len(x.get("unphysical_flags") or []),
            -(
                float(x["physics_max_err_pp"])
                if x.get("physics_max_err_pp") is not None
                else -1.0
            ),
            -(
                int(x["validation_issues"])
                if x.get("validation_issues") is not None
                else -1
            ),
            0 if x.get("empty_extraction") else 1,
            str(x["paper_id"]),
        )
    )

    n_risk = min(len(high_risk), max(1, int(round(n_target * 0.4)))) if high_risk else 0
    chosen: list[dict[str, Any]] = []
    chosen_ids: set[str] = set()

    for item in high_risk[:n_risk]:
        chosen.append({**item, "stratum": "high_risk_edge_case"})
        chosen_ids.add(str(item["paper_id"]))

    # Stratify clean controls round-robin across publishers
    remaining_slots = n_target - len(chosen)
    by_pub: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in clean_controls:
        by_pub[str(item.get("publisher") or "Other")].append(item)
    for pub_items in by_pub.values():
        pub_items.sort(key=lambda x: str(x["paper_id"]))
        rng.shuffle(pub_items)

    pubs = sorted(by_pub.keys())
    idx = 0
    while remaining_slots > 0 and pubs:
        pub = pubs[idx % len(pubs)]
        bucket = by_pub[pub]
        if bucket:
            picked = bucket.pop()
            if str(picked["paper_id"]) not in chosen_ids:
                chosen.append({**picked, "stratum": f"clean_control:{pub}"})
                chosen_ids.add(str(picked["paper_id"]))
                remaining_slots -= 1
            idx += 1
        else:
            pubs.remove(pub)

    # Backfill from remaining high-risk items if clean controls ran out
    for item in high_risk[n_risk:]:
        if remaining_slots <= 0:
            break
        if str(item["paper_id"]) not in chosen_ids:
            chosen.append({**item, "stratum": "high_risk_edge_case"})
            chosen_ids.add(str(item["paper_id"]))
            remaining_slots -= 1

    return [
        {
            "paper_id": c["paper_id"],
            "doi": c.get("doi"),
            "publisher": c.get("publisher"),
            "tier": c.get("tier"),
            "status": c.get("status"),
            "stratum": c["stratum"],
            "si_match_status": c.get("si_match_status"),
            "validation_issues": c.get("validation_issues"),
            "physics_max_err_pp": c.get("physics_max_err_pp"),
            "n_observations": c.get("n_observations", 0),
            "empty_extraction": bool(c.get("empty_extraction")),
            "unphysical_flag_count": len(c.get("unphysical_flags") or []),
            "run_dir": c.get("run_dir"),
        }
        for c in chosen
    ]


def run_corpus_qc(
    store: CorpusStore,
    *,
    audit_sample_size: int = 25,
    audit_seed: int = 42,
    budget_usd: float | None = None,
    thresholds: QCThresholds | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute a full operational + scientific quality control report for a corpus store."""
    th = thresholds or QCThresholds()
    now_dt = now or datetime.now(timezone.utc)
    papers = store.fetch_all_papers()
    batches = store.fetch_all_batches()

    n_total = len(papers)
    by_status: Counter[str] = Counter(str(p["status"]) for p in papers)
    by_tier: Counter[str] = Counter(str(p["tier"]) for p in papers)
    by_si: Counter[str] = Counter(str(p["si_match_status"]) for p in papers)

    non_dup = [p for p in papers if p["status"] != "duplicate_skipped"]
    n_non_dup = len(non_dup)
    completed = [p for p in papers if p["status"] in _COMPLETED_STATUSES]
    n_completed = len(completed)
    n_failed = by_status.get("failed", 0)
    n_quarantined = by_status.get("quarantined", 0)
    n_remaining = (
        by_status.get("pending", 0)
        + by_status.get("parsed", 0)
        + by_status.get("needs_escalation", 0)
    )
    n_eligible = max(0, n_non_dup - n_quarantined)
    completion_pct = (
        round(100.0 * n_completed / n_eligible, 2) if n_eligible > 0 else 0.0
    )

    # Throughput & ETA over completed timestamps (prefer last 6h rolling window if >= 2 points)
    comp_times = sorted(
        dt for p in completed if (dt := _parse_iso(p.get("updated_at"))) is not None
    )
    recent_times = [
        dt for dt in comp_times if (now_dt - dt).total_seconds() <= 6 * 3600
    ]
    throughput_pph: float | None = None
    eta_hours: float | None = None
    ref_times = recent_times if len(recent_times) >= 2 else comp_times
    if len(ref_times) >= 2:
        span_hours = (ref_times[-1] - ref_times[0]).total_seconds() / 3600.0
        if span_hours > 1e-4:
            throughput_pph = round((len(ref_times) - 1) / span_hours, 2)
            if throughput_pph > 0 and n_remaining > 0:
                eta_hours = round(n_remaining / throughput_pph, 2)

    # Spend & projection
    total_cost = round(sum(float(p.get("cost_usd") or 0.0) for p in papers), 4)
    completed_cost = sum(float(p.get("cost_usd") or 0.0) for p in completed)
    mean_cost = round(completed_cost / n_completed, 4) if n_completed > 0 else None
    projected_total_cost = (
        round(total_cost + (mean_cost * n_remaining), 2)
        if mean_cost is not None
        else None
    )
    budget_util_pct = (
        round(100.0 * total_cost / budget_usd, 2)
        if budget_usd is not None and budget_usd > 0
        else None
    )

    # Active OpenAI batches & stall detection
    active_batches_info: list[dict[str, Any]] = []
    stalled_batches: list[dict[str, Any]] = []
    batches_by_status: Counter[str] = Counter(str(b["status"]) for b in batches)
    for b in batches:
        if b["status"] not in _ACTIVE_BATCH_STATUSES:
            continue
        created_dt = _parse_iso(b.get("created_at"))
        age_h = (
            round(max(0.0, (now_dt - created_dt).total_seconds() / 3600.0), 2)
            if created_dt is not None
            else 0.0
        )
        is_stalled = age_h >= th.max_batch_age_hours
        entry = {
            "batch_id": b["batch_id"],
            "tier": b["tier"],
            "wave": int(b["wave"]),
            "shard": f"{b.get('shard_index', 0)}/{b.get('shard_count', 1)}",
            "model": b["model"],
            "status": b["status"],
            "completed_count": int(b.get("completed_count") or 0),
            "failed_count": int(b.get("failed_count") or 0),
            "request_count": int(b.get("request_count") or 0),
            "age_hours": age_h,
            "stalled": is_stalled,
        }
        active_batches_info.append(entry)
        if is_stalled:
            stalled_batches.append(entry)

    # Publisher-stratified breakdown
    pub_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in papers:
        pub_groups[str(p.get("publisher") or "Other")].append(p)
    by_publisher: dict[str, dict[str, Any]] = {}
    for pub, rows in sorted(pub_groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        pub_non_dup = [r for r in rows if r["status"] != "duplicate_skipped"]
        pub_comp = [r for r in rows if r["status"] in _COMPLETED_STATUSES]
        pub_quar = sum(1 for r in rows if r["status"] == "quarantined")
        pub_fail = sum(1 for r in rows if r["status"] == "failed")
        pub_si_ok = sum(
            1 for r in pub_non_dup if str(r["si_match_status"]).startswith("verified_")
        )
        pub_zero_iss = sum(1 for r in pub_comp if r.get("validation_issues") == 0)
        pub_phys_checked = [
            r for r in pub_comp if r.get("physics_max_err_pp") is not None
        ]
        pub_phys_ok = sum(
            1
            for r in pub_phys_checked
            if float(r["physics_max_err_pp"]) <= th.physics_threshold_pp
        )
        pub_cost = sum(float(r.get("cost_usd") or 0.0) for r in rows)
        by_publisher[pub] = {
            "total": len(rows),
            "non_duplicate": len(pub_non_dup),
            "completed": len(pub_comp),
            "failed": pub_fail,
            "quarantined": pub_quar,
            "quarantine_rate": round(pub_quar / len(pub_non_dup), 4)
            if pub_non_dup
            else 0.0,
            "si_verified_rate": round(pub_si_ok / len(pub_non_dup), 4)
            if pub_non_dup
            else 0.0,
            "zero_issue_rate": round(pub_zero_iss / len(pub_comp), 4)
            if pub_comp
            else None,
            "physics_pass_rate": (
                round(pub_phys_ok / len(pub_phys_checked), 4)
                if pub_phys_checked
                else None
            ),
            "total_cost_usd": round(pub_cost, 4),
        }

    # Scientific QC over completed paper artifacts
    completed_enriched: list[dict[str, Any]] = []
    physics_errors: list[float] = []
    unphysical_samples: list[dict[str, Any]] = []
    n_inspected = 0
    n_missing_ext = 0
    n_empty = 0
    n_unphysical_papers = 0
    n_with_stability = 0
    sum_families = 0
    sum_devices = 0
    sum_obs = 0
    sum_cit_repairs = 0
    sum_cons_removals = 0
    n_zero_issue = 0
    n_with_val_issues = 0

    for p in completed:
        run_dir = Path(p["run_dir"]) if p.get("run_dir") else None
        ext_qc = inspect_extraction_qc(run_dir)
        enriched = {**p, **ext_qc}
        completed_enriched.append(enriched)

        if p.get("validation_issues") == 0:
            n_zero_issue += 1
        elif p.get("validation_issues") is not None and int(p["validation_issues"]) > 0:
            n_with_val_issues += 1

        if p.get("physics_max_err_pp") is not None:
            physics_errors.append(float(p["physics_max_err_pp"]))

        if ext_qc["extraction_exists"]:
            n_inspected += 1
            sum_families += ext_qc["n_device_families"]
            sum_devices += ext_qc["n_individual_devices"]
            sum_obs += ext_qc["n_observations"]
            sum_cit_repairs += ext_qc["citation_repair_count"]
            sum_cons_removals += ext_qc["conservative_removal_count"]
            if ext_qc["n_stability_tests"] > 0:
                n_with_stability += 1
            if ext_qc["empty_extraction"]:
                n_empty += 1
            if ext_qc["unphysical_flags"]:
                n_unphysical_papers += 1
                for fl in ext_qc["unphysical_flags"]:
                    if len(unphysical_samples) < 25:
                        unphysical_samples.append(
                            {
                                "paper_id": p["paper_id"],
                                "publisher": p.get("publisher"),
                                "tier": p.get("tier"),
                                **fl,
                            }
                        )
        else:
            n_missing_ext += 1

    physics_errors_sorted = sorted(physics_errors)
    n_phys_checked = len(physics_errors_sorted)
    n_phys_pass = sum(1 for e in physics_errors_sorted if e <= th.physics_threshold_pp)
    n_phys_fail = n_phys_checked - n_phys_pass
    phys_pass_rate = (
        round(n_phys_pass / n_phys_checked, 4) if n_phys_checked > 0 else None
    )
    phys_fail_rate = (
        round(n_phys_fail / n_phys_checked, 4) if n_phys_checked > 0 else None
    )
    zero_issue_rate = round(n_zero_issue / n_completed, 4) if n_completed > 0 else None
    val_issue_rate = (
        round(n_with_val_issues / n_completed, 4) if n_completed > 0 else None
    )
    empty_rate = round(n_empty / n_inspected, 4) if n_inspected > 0 else None
    unphysical_rate = (
        round(n_unphysical_papers / n_inspected, 4) if n_inspected > 0 else None
    )

    # Rolling drift check (latest window vs earlier baseline)
    rolling_drift: dict[str, Any] | None = None
    ordered_comp = sorted(
        completed_enriched,
        key=lambda x: (str(x.get("updated_at") or ""), str(x["paper_id"])),
    )
    if len(ordered_comp) >= 10:
        win = min(50, len(ordered_comp) // 2)
        baseline = ordered_comp[:-win]
        recent = ordered_comp[-win:]

        def _window_stats(rows: list[dict[str, Any]]) -> dict[str, float | None]:
            n = len(rows)
            zi = sum(1 for r in rows if r.get("validation_issues") == 0)
            ph = [
                float(r["physics_max_err_pp"])
                for r in rows
                if r.get("physics_max_err_pp") is not None
            ]
            insp = [r for r in rows if r.get("extraction_exists")]
            emp = sum(1 for r in insp if r.get("empty_extraction"))
            return {
                "count": float(n),
                "zero_issue_rate": round(zi / n, 4) if n else None,
                "physics_pass_rate": (
                    round(
                        sum(1 for e in ph if e <= th.physics_threshold_pp) / len(ph), 4
                    )
                    if ph
                    else None
                ),
                "empty_extraction_rate": round(emp / len(insp), 4) if insp else None,
                "mean_observations": (
                    round(
                        sum(int(r.get("n_observations") or 0) for r in insp)
                        / len(insp),
                        2,
                    )
                    if insp
                    else None
                ),
            }

        rolling_drift = {
            "window_size": win,
            "baseline": _window_stats(baseline),
            "recent": _window_stats(recent),
        }

    # Error & outlier diagnostics
    errors_by_class: Counter[str] = Counter(
        str(p["error_class"]) for p in papers if p.get("error_class")
    )
    top_error_msgs: Counter[str] = Counter(
        str(p["last_error"])[:140]
        for p in papers
        if p["status"] in {"failed", "quarantined"} and p.get("last_error")
    )
    worst_physics_outliers = [
        {
            "paper_id": p["paper_id"],
            "publisher": p.get("publisher"),
            "tier": p.get("tier"),
            "status": p.get("status"),
            "physics_max_err_pp": round(float(p["physics_max_err_pp"]), 4),
            "validation_issues": p.get("validation_issues"),
            "run_dir": p.get("run_dir"),
        }
        for p in sorted(
            (r for r in completed if r.get("physics_max_err_pp") is not None),
            key=lambda r: -float(r["physics_max_err_pp"]),
        )[:15]
        if float(p["physics_max_err_pp"]) > th.physics_threshold_pp
    ]

    # Automated QC alerts
    alerts: list[QCAlert] = []
    quarantine_rate = (n_quarantined / n_non_dup) if n_non_dup > 0 else 0.0
    if n_non_dup >= th.min_completed_for_rate_alerts:
        if quarantine_rate >= th.critical_quarantine_rate:
            alerts.append(
                QCAlert(
                    "critical",
                    "high_quarantine_rate",
                    f"Quarantine rate is {quarantine_rate:.1%} ({n_quarantined}/{n_non_dup})",
                    round(quarantine_rate, 4),
                    th.critical_quarantine_rate,
                )
            )
        elif quarantine_rate >= th.max_quarantine_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "elevated_quarantine_rate",
                    f"Quarantine rate is {quarantine_rate:.1%} ({n_quarantined}/{n_non_dup})",
                    round(quarantine_rate, 4),
                    th.max_quarantine_rate,
                )
            )

    for pub, pstats in by_publisher.items():
        if (
            pstats["non_duplicate"] >= th.min_publisher_count_for_alert
            and pstats["quarantine_rate"] >= th.max_publisher_quarantine_rate
        ):
            alerts.append(
                QCAlert(
                    "warning",
                    "publisher_quarantine_spike",
                    f"Publisher '{pub}' quarantine rate is {pstats['quarantine_rate']:.1%} "
                    f"({pstats['quarantined']}/{pstats['non_duplicate']})",
                    pstats["quarantine_rate"],
                    th.max_publisher_quarantine_rate,
                )
            )

    attempted = n_completed + n_failed
    failure_rate = (n_failed / attempted) if attempted > 0 else 0.0
    if attempted >= th.min_completed_for_rate_alerts:
        if failure_rate >= th.critical_failure_rate:
            alerts.append(
                QCAlert(
                    "critical",
                    "high_failure_rate",
                    f"Extraction failure rate is {failure_rate:.1%} ({n_failed}/{attempted})",
                    round(failure_rate, 4),
                    th.critical_failure_rate,
                )
            )
        elif failure_rate >= th.max_failure_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "elevated_failure_rate",
                    f"Extraction failure rate is {failure_rate:.1%} ({n_failed}/{attempted})",
                    round(failure_rate, 4),
                    th.max_failure_rate,
                )
            )

    if (
        n_phys_checked >= th.min_completed_for_rate_alerts
        and phys_fail_rate is not None
    ):
        if phys_fail_rate > th.max_physics_fail_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "physics_consistency_drift",
                    f"PV physics error >{th.physics_threshold_pp} pp on {phys_fail_rate:.1%} "
                    f"({n_phys_fail}/{n_phys_checked}) of checked papers",
                    phys_fail_rate,
                    th.max_physics_fail_rate,
                )
            )

    if n_completed >= th.min_completed_for_rate_alerts and val_issue_rate is not None:
        if val_issue_rate > th.max_validation_issue_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "validation_issue_spike",
                    f"Validation issues present on {val_issue_rate:.1%} "
                    f"({n_with_val_issues}/{n_completed}) of completed papers",
                    val_issue_rate,
                    th.max_validation_issue_rate,
                )
            )

    if n_inspected >= th.min_completed_for_rate_alerts and empty_rate is not None:
        if empty_rate > th.max_empty_extraction_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "empty_extraction_spike",
                    f"{empty_rate:.1%} ({n_empty}/{n_inspected}) of completed papers have 0 PV observations",
                    empty_rate,
                    th.max_empty_extraction_rate,
                )
            )

    if n_inspected >= th.min_completed_for_rate_alerts and unphysical_rate is not None:
        if unphysical_rate > th.max_unphysical_rate:
            alerts.append(
                QCAlert(
                    "warning",
                    "unphysical_values_spike",
                    f"{unphysical_rate:.1%} ({n_unphysical_papers}/{n_inspected}) of papers flagged for out-of-bounds PV values",
                    unphysical_rate,
                    th.max_unphysical_rate,
                )
            )

    for sb in stalled_batches:
        alerts.append(
            QCAlert(
                "critical",
                "stalled_openai_batch",
                f"OpenAI batch {sb['batch_id']} (tier={sb['tier']}, wave={sb['wave']}) "
                f"has been {sb['status']} for {sb['age_hours']:.1f}h (approaching 24h expiry)",
                sb["age_hours"],
                th.max_batch_age_hours,
            )
        )

    if (
        budget_usd is not None
        and projected_total_cost is not None
        and projected_total_cost > budget_usd
    ):
        alerts.append(
            QCAlert(
                "warning",
                "projected_budget_overrun",
                f"Projected total spend (${projected_total_cost:.2f}) exceeds budget cap (${budget_usd:.2f})",
                projected_total_cost,
                budget_usd,
            )
        )

    overall_health: Literal["healthy", "warning", "critical"] = "healthy"
    if any(a.severity == "critical" for a in alerts):
        overall_health = "critical"
    elif alerts:
        overall_health = "warning"

    audit_sample = _select_stratified_audit_sample(
        completed_enriched,
        sample_size=audit_sample_size,
        seed=audit_seed,
        physics_threshold_pp=th.physics_threshold_pp,
    )

    return {
        "generated_at": now_dt.isoformat(),
        "overall_health": overall_health,
        "alerts": [asdict(a) for a in alerts],
        "operations": {
            "total_papers": n_total,
            "non_duplicate_papers": n_non_dup,
            "eligible_papers": n_eligible,
            "completed_papers": n_completed,
            "remaining_papers": n_remaining,
            "failed_papers": n_failed,
            "quarantined_papers": n_quarantined,
            "completion_pct": completion_pct,
            "throughput_papers_per_hour": throughput_pph,
            "eta_hours": eta_hours,
            "total_cost_usd": total_cost,
            "mean_cost_per_completed_usd": mean_cost,
            "projected_total_cost_usd": projected_total_cost,
            "budget_usd": budget_usd,
            "budget_utilization_pct": budget_util_pct,
            "by_status": dict(by_status),
            "by_tier": dict(by_tier),
            "by_si_match": dict(by_si),
            "batches_by_status": dict(batches_by_status),
            "active_batches": active_batches_info,
        },
        "scientific_qc": {
            "inspected_extractions": n_inspected,
            "missing_extraction_files": n_missing_ext,
            "zero_issue_papers": n_zero_issue,
            "zero_issue_rate": zero_issue_rate,
            "physics_checked_papers": n_phys_checked,
            "physics_pass_papers": n_phys_pass,
            "physics_pass_rate": phys_pass_rate,
            "physics_error_pp": {
                "median": _quantile(physics_errors_sorted, 0.50),
                "p90": _quantile(physics_errors_sorted, 0.90),
                "p95": _quantile(physics_errors_sorted, 0.95),
                "max": round(physics_errors_sorted[-1], 4)
                if physics_errors_sorted
                else None,
            },
            "empty_extraction_papers": n_empty,
            "empty_extraction_rate": empty_rate,
            "unphysical_papers": n_unphysical_papers,
            "unphysical_rate": unphysical_rate,
            "unphysical_flags_sample": unphysical_samples,
            "mean_device_families_per_paper": (
                round(sum_families / n_inspected, 2) if n_inspected else None
            ),
            "mean_individual_devices_per_paper": (
                round(sum_devices / n_inspected, 2) if n_inspected else None
            ),
            "mean_observations_per_paper": (
                round(sum_obs / n_inspected, 2) if n_inspected else None
            ),
            "stability_yield_rate": (
                round(n_with_stability / n_inspected, 4) if n_inspected else None
            ),
            "mean_citation_repairs": (
                round(sum_cit_repairs / n_inspected, 2) if n_inspected else None
            ),
            "mean_conservative_removals": (
                round(sum_cons_removals / n_inspected, 2) if n_inspected else None
            ),
            "rolling_drift": rolling_drift,
        },
        "by_publisher": by_publisher,
        "diagnostics": {
            "errors_by_class": dict(errors_by_class),
            "top_errors": [
                {"error": msg, "count": cnt}
                for msg, cnt in top_error_msgs.most_common(10)
            ],
            "worst_physics_outliers": worst_physics_outliers,
        },
        "audit_sample": audit_sample,
    }


def export_audit_sample_csv(audit_sample: list[dict[str, Any]], out_path: Path) -> None:
    """Write a deterministic stratified human-audit checklist CSV ready for domain experts."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "paper_id",
        "doi",
        "publisher",
        "tier",
        "status",
        "stratum",
        "si_match_status",
        "validation_issues",
        "physics_max_err_pp",
        "n_observations",
        "empty_extraction",
        "unphysical_flag_count",
        "run_dir",
        "expert_verdict",
        "expert_notes",
    ]
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in audit_sample:
            writer.writerow(
                {
                    **{k: row.get(k, "") for k in fieldnames[:-2]},
                    "expert_verdict": "",
                    "expert_notes": "",
                }
            )


def format_qc_terminal_summary(report: dict[str, Any]) -> str:
    """Format a concise operational + scientific QC digest for terminal / cron logs."""
    ops = report["operations"]
    sci = report["scientific_qc"]
    alerts = report["alerts"]
    phys = sci["physics_error_pp"]
    lines = [
        f"PERLA Corpus QC [{report['overall_health'].upper()}] @ {report['generated_at']}",
        f"  Progress : {ops['completed_papers']}/{ops['eligible_papers']} eligible "
        f"({ops['completion_pct']:.1f}%) | remaining={ops['remaining_papers']} | "
        f"failed={ops['failed_papers']} | quarantined={ops['quarantined_papers']}",
        f"  Spend    : ${ops['total_cost_usd']:.2f} total"
        + (
            f" (${ops['mean_cost_per_completed_usd']:.3f}/paper, proj=${ops['projected_total_cost_usd']:.2f})"
            if ops["mean_cost_per_completed_usd"] is not None
            else ""
        )
        + (
            f" | rate={ops['throughput_papers_per_hour']:.1f} p/h, ETA={ops['eta_hours']:.1f}h"
            if ops["eta_hours"]
            else ""
        ),
        f"  Quality  : zero_issues={sci['zero_issue_rate'] if sci['zero_issue_rate'] is not None else 'n/a'} | "
        f"physics_ok={sci['physics_pass_rate'] if sci['physics_pass_rate'] is not None else 'n/a'} "
        f"(med={phys['median']}, p95={phys['p95']} pp) | "
        f"empty={sci['empty_extraction_papers']} | unphysical={sci['unphysical_papers']}",
        f"  Batches  : {len(ops['active_batches'])} active | summary={ops['batches_by_status']}",
    ]
    if alerts:
        lines.append(f"  Alerts ({len(alerts)}):")
        for a in alerts:
            lines.append(f"    - [{a['severity'].upper()}] {a['code']}: {a['message']}")
    return "\n".join(lines)


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100.0:.1f}%" if val is not None else "—"


def render_qc_html(report: dict[str, Any], *, auto_refresh_seconds: int = 0) -> str:
    """Render a self-contained, zero-CDN Tufte-style HTML dashboard for live corpus QC."""
    ops = report["operations"]
    sci = report["scientific_qc"]
    alerts = report["alerts"]
    pubs = report["by_publisher"]
    outliers = report["diagnostics"]["worst_physics_outliers"]
    audit = report["audit_sample"]
    health = str(report["overall_health"])

    badge_colors = {
        "healthy": ("#0f5132", "#d1e7dd"),
        "warning": ("#664d03", "#fff3cd"),
        "critical": ("#842029", "#f8d7da"),
    }
    fg, bg = badge_colors.get(health, ("#1f2937", "#e5e7eb"))
    refresh_meta = (
        f'<meta http-equiv="refresh" content="{int(auto_refresh_seconds)}">'
        if auto_refresh_seconds > 0
        else ""
    )

    alert_html = ""
    if alerts:
        items = []
        for a in alerts:
            sev = str(a["severity"])
            afg, abg = badge_colors.get(sev, ("#1f2937", "#e5e7eb"))
            items.append(
                f'<div class="alert" style="background:{abg};color:{afg};border-left:4px solid {afg};">'
                f"<strong>[{html.escape(sev.upper())}] {html.escape(str(a['code']))}</strong>: "
                f"{html.escape(str(a['message']))}</div>"
            )
        alert_html = (
            "<section><h2>Active QC Alerts</h2>" + "".join(items) + "</section>"
        )

    pub_rows = []
    for pub, ps in pubs.items():
        pub_rows.append(
            "<tr>"
            f"<td>{html.escape(pub)}</td>"
            f"<td class='num'>{ps['total']}</td>"
            f"<td class='num'>{ps['completed']}</td>"
            f"<td class='num'>{ps['failed']}</td>"
            f"<td class='num'>{ps['quarantined']} ({_fmt_pct(ps['quarantine_rate'])})</td>"
            f"<td class='num'>{_fmt_pct(ps['si_verified_rate'])}</td>"
            f"<td class='num'>{_fmt_pct(ps['zero_issue_rate'])}</td>"
            f"<td class='num'>{_fmt_pct(ps['physics_pass_rate'])}</td>"
            f"<td class='num'>${ps['total_cost_usd']:.2f}</td>"
            "</tr>"
        )

    batch_rows = []
    for b in ops["active_batches"]:
        stalled_tag = (
            " <strong style='color:#842029'>[STALLED]</strong>" if b["stalled"] else ""
        )
        batch_rows.append(
            "<tr>"
            f"<td><code>{html.escape(str(b['batch_id']))}</code>{stalled_tag}</td>"
            f"<td>{html.escape(str(b['tier']))} / w{b['wave']} ({html.escape(str(b['shard']))})</td>"
            f"<td>{html.escape(str(b['model']))}</td>"
            f"<td>{html.escape(str(b['status']))}</td>"
            f"<td class='num'>{b['completed_count']}/{b['request_count']} (fail {b['failed_count']})</td>"
            f"<td class='num'>{b['age_hours']:.1f} h</td>"
            "</tr>"
        )

    outlier_rows = []
    for o in outliers:
        outlier_rows.append(
            "<tr>"
            f"<td><code>{html.escape(str(o['paper_id']))}</code></td>"
            f"<td>{html.escape(str(o.get('publisher') or ''))}</td>"
            f"<td>{html.escape(str(o.get('tier') or ''))}</td>"
            f"<td class='num'>{o['physics_max_err_pp']:.3f} pp</td>"
            f"<td class='num'>{o.get('validation_issues')}</td>"
            "</tr>"
        )

    audit_rows = []
    for a in audit[:25]:
        audit_rows.append(
            "<tr>"
            f"<td><code>{html.escape(str(a['paper_id']))}</code></td>"
            f"<td>{html.escape(str(a.get('publisher') or ''))}</td>"
            f"<td>{html.escape(str(a['stratum']))}</td>"
            f"<td>{html.escape(str(a.get('si_match_status') or ''))}</td>"
            f"<td class='num'>{a.get('validation_issues')}</td>"
            f"<td class='num'>{a.get('physics_max_err_pp') if a.get('physics_max_err_pp') is not None else '—'}</td>"
            f"<td class='num'>{a.get('n_observations', 0)}</td>"
            "</tr>"
        )

    phys = sci["physics_error_pp"]
    pct_bar = max(0.0, min(100.0, float(ops["completion_pct"])))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
{refresh_meta}
<title>PERLA Corpus QC Dashboard</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1a1a1a; background: #fafafa; margin: 24px auto; max-width: 1180px; padding: 0 20px; line-height: 1.45; }}
  header {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1.5px solid #222; padding-bottom: 10px; margin-bottom: 20px; }}
  h1 {{ font-size: 22px; margin: 0; font-weight: 600; }}
  h2 {{ font-size: 15px; text-transform: uppercase; letter-spacing: 0.04em; color: #444; border-bottom: 1px solid #ddd; padding-bottom: 4px; margin-top: 26px; }}
  .badge {{ padding: 4px 10px; border-radius: 4px; font-weight: 600; font-size: 13px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 12px; margin-bottom: 18px; }}
  .kpi {{ background: #fff; border: 1px solid #e2e2e2; border-radius: 6px; padding: 12px 14px; }}
  .kpi .label {{ font-size: 11px; text-transform: uppercase; color: #666; letter-spacing: 0.04em; }}
  .kpi .val {{ font-size: 22px; font-weight: 600; margin-top: 2px; }}
  .kpi .sub {{ font-size: 12px; color: #666; margin-top: 2px; }}
  .progress {{ height: 10px; background: #e5e7eb; border-radius: 5px; overflow: hidden; margin: 8px 0 18px 0; }}
  .progress > div {{ height: 100%; background: #1d4ed8; width: {pct_bar:.1f}%; }}
  .alert {{ padding: 10px 12px; border-radius: 4px; margin: 6px 0; font-size: 13px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; font-size: 13px; border: 1px solid #e2e2e2; }}
  th, td {{ padding: 7px 10px; border-bottom: 1px solid #eee; text-align: left; }}
  th {{ background: #f3f4f6; font-weight: 600; color: #333; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>PERLA Production Corpus Monitor &amp; Scientific QC</h1>
    <div style="font-size:12px;color:#666;">Generated {html.escape(str(report["generated_at"]))}</div>
  </div>
  <span class="badge" style="background:{bg};color:{fg};">{html.escape(health.upper())}</span>
</header>

<div class="progress"><div></div></div>

<div class="kpis">
  <div class="kpi">
    <div class="label">Progress</div>
    <div class="val">{ops["completed_papers"]} / {ops["eligible_papers"]}</div>
    <div class="sub">{ops["completion_pct"]:.1f}% done &middot; {ops["remaining_papers"]} left</div>
  </div>
  <div class="kpi">
    <div class="label">Total Spend</div>
    <div class="val">${ops["total_cost_usd"]:.2f}</div>
    <div class="sub">{(f"${ops['mean_cost_per_completed_usd']:.3f}/p &middot; proj ${ops['projected_total_cost_usd']:.2f}" if ops["mean_cost_per_completed_usd"] is not None else "awaiting completions")}</div>
  </div>
  <div class="kpi">
    <div class="label">Zero-Issue Validation</div>
    <div class="val">{_fmt_pct(sci["zero_issue_rate"])}</div>
    <div class="sub">{sci["zero_issue_papers"]} / {ops["completed_papers"]} papers</div>
  </div>
  <div class="kpi">
    <div class="label">PV Physics (&le;0.5 pp)</div>
    <div class="val">{_fmt_pct(sci["physics_pass_rate"])}</div>
    <div class="sub">med {phys["median"] if phys["median"] is not None else "—"} &middot; p95 {phys["p95"] if phys["p95"] is not None else "—"} pp</div>
  </div>
  <div class="kpi">
    <div class="label">Scientific Yield</div>
    <div class="val">{sci["mean_observations_per_paper"] if sci["mean_observations_per_paper"] is not None else "—"} obs/p</div>
    <div class="sub">stability {_fmt_pct(sci["stability_yield_rate"])} &middot; empty {sci["empty_extraction_papers"]} &middot; flags {sci["unphysical_papers"]}</div>
  </div>
  <div class="kpi">
    <div class="label">Quarantined / Failed</div>
    <div class="val">{ops["quarantined_papers"]} / {ops["failed_papers"]}</div>
    <div class="sub">{len(ops["active_batches"])} active OpenAI batch(es)</div>
  </div>
</div>

{alert_html}

<section>
  <h2>Publisher Health Breakdown</h2>
  <table>
    <thead><tr><th>Publisher</th><th class="num">Total</th><th class="num">Completed</th><th class="num">Failed</th><th class="num">Quarantined</th><th class="num">SI Verified</th><th class="num">Zero Issues</th><th class="num">Physics OK</th><th class="num">Spend</th></tr></thead>
    <tbody>{"".join(pub_rows) or "<tr><td colspan='9'>No papers recorded yet.</td></tr>"}</tbody>
  </table>
</section>

<section>
  <h2>Active OpenAI Batches</h2>
  <table>
    <thead><tr><th>Batch ID</th><th>Tier / Wave</th><th>Model</th><th>Status</th><th class="num">Requests</th><th class="num">Age</th></tr></thead>
    <tbody>{"".join(batch_rows) or "<tr><td colspan='6'>No active batches.</td></tr>"}</tbody>
  </table>
</section>

<section>
  <h2>Worst PV Physics Outliers (&gt;0.5 pp)</h2>
  <table>
    <thead><tr><th>Paper ID</th><th>Publisher</th><th>Tier</th><th class="num">Max Error</th><th class="num">Val Issues</th></tr></thead>
    <tbody>{"".join(outlier_rows) or "<tr><td colspan='5'>No PV physics outliers detected.</td></tr>"}</tbody>
  </table>
</section>

<section>
  <h2>Stratified Human-Audit Sample ({len(audit)} papers)</h2>
  <table>
    <thead><tr><th>Paper ID</th><th>Publisher</th><th>Stratum</th><th>SI Match</th><th class="num">Val Issues</th><th class="num">Physics Err</th><th class="num">Obs</th></tr></thead>
    <tbody>{"".join(audit_rows) or "<tr><td colspan='7'>No completed papers available for sampling yet.</td></tr>"}</tbody>
  </table>
</section>

</body>
</html>
"""
