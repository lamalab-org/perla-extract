"""Resource-level Source Data exports for publication figures and domain audits.

Extracts tidy CSV tables from scored benchmark runs without altering the
``EvaluationReport`` schema:

- ``physical_parity.csv``: Canonicalized physical observable pairs (PCE, Voc,
  Jsc, FF, bandgap, T80) tagged by match mode (``strict``,
  ``attribution_mismatch``, or ``value_mismatch`` on aligned records) so parity
  plots and MAE/RMSE/R^2 metrics honestly include off-diagonal value errors.
- ``paper_complexity.csv``: Per-paper reference complexity (device families,
  individual devices, performance/population/stability counts, supplement flag,
  and tertile complexity tier) for stratified scaling analysis.
- ``stage_efficiency.csv``: Per-arm, per-stage wall-clock latency, cost, token,
  and live-call breakdown from ``report.json``.
- ``distillation_summary.csv``: Per-paper back-matter distillation savings from
  ``distillation.json`` (when present in the cohort runs).
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, TypeGuard

from .evaluation import EvaluationReport
from .models import ReportedValue, StudyExtraction
from .units import convert_reported_value

ObservableSpec = tuple[str, str, str]  # (canonical_id, display_unit, pint_target_unit)

PHYSICAL_OBSERVABLES: dict[str, ObservableSpec] = {
    "pce": ("PCE", "%", "percent"),
    "voc": ("Voc", "V", "V"),
    "jsc": ("Jsc", "mA cm-2", "mA / cm^2"),
    "ff": ("FF", "%", "percent"),
    "bandgap": ("Bandgap", "eV", "eV"),
    "t80": ("T80", "h", "h"),
}

_OBSERVABLE_ALIASES: dict[str, str] = {
    "pce": "pce",
    "powerconversionefficiency": "pce",
    "efficiency": "pce",
    "voc": "voc",
    "opencircuitvoltage": "voc",
    "jsc": "jsc",
    "shortcircuitcurrentdensity": "jsc",
    "ff": "ff",
    "fillfactor": "ff",
    "bandgap": "bandgap",
    "opticalbandgap": "bandgap",
    "electronicbandgap": "bandgap",
    "eg": "bandgap",
    "t80": "t80",
    "t80lifetime": "t80",
    "t80stability": "t80",
}


def _norm_key(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"[^a-z0-9]+", "", text.casefold())


def _observable_key(name: str | None, field: str | None = None) -> str | None:
    for candidate in (field, name):
        if not candidate:
            continue
        norm = _norm_key(candidate)
        if norm in _OBSERVABLE_ALIASES:
            return _OBSERVABLE_ALIASES[norm]
        low = re.sub(r"[_\-]+", " ", candidate.casefold())
        if any(
            skip in low
            for skip in (
                "difference",
                "deficit",
                "loss",
                "drop",
                "ratio",
                "change",
                "delta",
                "hysteresis",
                "deviation",
                "discrepancy",
                "mismatch",
                "relative",
            )
        ):
            continue
        if re.search(r"(?<![a-z0-9])pce(?![a-z0-9])", low) or "power conversion efficiency" in low:
            return "pce"
        if re.search(r"(?<![a-z0-9])voc(?![a-z0-9])", low) or "open circuit voltage" in low:
            return "voc"
        if re.search(r"(?<![a-z0-9])jsc(?![a-z0-9])", low) or "short circuit current" in low:
            return "jsc"
        if re.search(r"(?<![a-z0-9])ff(?![a-z0-9])", low) or "fill factor" in low:
            return "ff"
        if "bandgap" in norm or re.search(r"(?<![a-z0-9])eg(?![a-z0-9])", low):
            return "bandgap"
        if re.search(r"(?<![a-z0-9])t80(?![a-z0-9])", low):
            return "t80"
    return None


def _resolve_json_pointer(payload: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 JSON Pointer inside a nested dict/list payload."""

    if not pointer or pointer == "/":
        return payload
    cur = payload
    for raw_part in pointer.lstrip("/").split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            try:
                idx = int(part)
                cur = cur[idx]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        else:
            return None
    return cur


def _canonical_physical_value(
    raw_obj: Any, obs_key: str
) -> tuple[float, str] | None:
    """Convert a serialized ReportedValue into the canonical PV display unit."""

    if not isinstance(raw_obj, dict):
        return None
    try:
        rv = ReportedValue.model_validate(raw_obj)
    except Exception:  # noqa: BLE001
        return None
    if rv.value_number is None or not math.isfinite(rv.value_number):
        return None
    _, display_unit, pint_target = PHYSICAL_OBSERVABLES[obs_key]

    converted = convert_reported_value(rv, pint_target)
    if converted is not None and math.isfinite(converted):
        return float(converted), display_unit

    # Fill factor is frequently reported as a unitless ratio (0.78 -> 78%) or bare %.
    if obs_key == "ff" and (rv.unit is None or not rv.unit.strip()):
        val = float(rv.value_number)
        if 0.0 < val <= 1.0:
            return val * 100.0, display_unit
        if 1.0 < val <= 100.0:
            return val, display_unit
    return None


def _collect_record_observables(
    record: dict[str, Any],
    base_pointer: str,
) -> list[tuple[str, str, float, str]]:
    """Collect ``(obs_key, json_pointer, value, unit)`` from one record dict."""

    found: list[tuple[str, str, float, str]] = []

    def _visit_rv(obj: Any, ptr: str, fallback_field: str | None = None) -> None:
        if not isinstance(obj, dict):
            return
        obs_key = _observable_key(obj.get("name"), fallback_field)
        if obs_key is None:
            return
        conv = _canonical_physical_value(obj, obs_key)
        if conv is not None:
            found.append((obs_key, ptr, conv[0], conv[1]))

    for field_name in ("metrics", "outcomes", "values", "reported_properties"):
        items = record.get(field_name)
        if isinstance(items, list):
            for idx, item in enumerate(items):
                _visit_rv(item, f"{base_pointer}/{field_name}/{idx}")

    layers = record.get("layers")
    if isinstance(layers, list):
        for l_idx, ly in enumerate(layers):
            if not isinstance(ly, dict):
                continue
            rprops = ly.get("reported_properties")
            if isinstance(rprops, list):
                for p_idx, prop in enumerate(rprops):
                    _visit_rv(
                        prop,
                        f"{base_pointer}/layers/{l_idx}/reported_properties/{p_idx}",
                    )

    absorbers = record.get("absorbers")
    if isinstance(absorbers, list):
        for idx, ab in enumerate(absorbers):
            if not isinstance(ab, dict):
                continue
            if isinstance(ab.get("bandgap"), dict):
                _visit_rv(
                    ab["bandgap"],
                    f"{base_pointer}/absorbers/{idx}/bandgap",
                    fallback_field="bandgap",
                )
            props = ab.get("properties")
            if isinstance(props, list):
                for p_idx, prop in enumerate(props):
                    _visit_rv(
                        prop,
                        f"{base_pointer}/absorbers/{idx}/properties/{p_idx}",
                    )

    checkpoints = record.get("checkpoints")
    if isinstance(checkpoints, list):
        for c_idx, cp in enumerate(checkpoints):
            if not isinstance(cp, dict):
                continue
            outcomes = cp.get("outcomes")
            if isinstance(outcomes, list):
                for o_idx, item in enumerate(outcomes):
                    _visit_rv(
                        item, f"{base_pointer}/checkpoints/{c_idx}/outcomes/{o_idx}"
                    )
    return found


def extract_physical_parity_rows(
    *,
    arm_id: str,
    arm_label: str,
    paper_id: str,
    repeat: int,
    truth: StudyExtraction,
    prediction: StudyExtraction,
    report: EvaluationReport,
) -> list[dict[str, object]]:
    """Extract matched and aligned-mismatch physical observable pairs for one run."""

    truth_dump = truth.model_dump(mode="json")
    pred_dump = prediction.model_dump(mode="json")
    rows: list[dict[str, object]] = []

    seen_truth_paths: set[str] = set()
    seen_pred_paths: set[str] = set()

    def _append_pair(
        obs_key: str,
        t_val: float,
        p_val: float,
        unit: str,
        t_path: str,
        p_path: str,
        match_mode: str,
    ) -> None:
        obs_name = PHYSICAL_OBSERVABLES[obs_key][0]
        signed = p_val - t_val
        abs_err = abs(signed)
        rel_pct = (abs_err / abs(t_val) * 100.0) if abs(t_val) > 1e-12 else None
        rows.append(
            {
                "arm_id": arm_id,
                "arm_label": arm_label,
                "paper_id": paper_id,
                "repeat": repeat,
                "observable": obs_name,
                "unit": unit,
                "match_mode": match_mode,
                "truth_value": round(t_val, 6),
                "predicted_value": round(p_val, 6),
                "signed_error": round(signed, 6),
                "abs_error": round(abs_err, 6),
                "rel_error_pct": round(rel_pct, 4) if rel_pct is not None else None,
                "truth_path": t_path,
                "predicted_path": p_path,
            }
        )

    # 1. Strict core-fact matches, then recovery-only (attribution mismatch) matches.
    for match_mode, matches in (
        ("strict", report.core_facts.matches),
        ("attribution_mismatch", report.core_facts.recovery.matches),
    ):
        for match in matches:
            if (
                match.truth_path in seen_truth_paths
                or match.predicted_path in seen_pred_paths
            ):
                continue
            t_obj = _resolve_json_pointer(truth_dump, match.truth_path)
            p_obj = _resolve_json_pointer(pred_dump, match.predicted_path)
            t_name = t_obj.get("name") if isinstance(t_obj, dict) else None
            obs_key = _observable_key(t_name, match.field)
            if obs_key is None:
                continue
            t_conv = _canonical_physical_value(t_obj, obs_key)
            p_conv = _canonical_physical_value(p_obj, obs_key)
            if t_conv is None or p_conv is None:
                continue
            seen_truth_paths.add(match.truth_path)
            seen_pred_paths.add(match.predicted_path)
            _append_pair(
                obs_key,
                t_conv[0],
                p_conv[0],
                t_conv[1],
                match.truth_path,
                match.predicted_path,
                match_mode,
            )

    # 2. Honest off-diagonal numeric value errors on aligned records.
    id_fields = {
        "device_families": "family_id",
        "individual_devices": "device_id",
        "performance_observations": "observation_id",
        "population_statistics": "population_id",
        "stability_tests": "test_id",
    }
    truth_by_kind_id: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    pred_by_kind_id: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for kind, id_field in id_fields.items():
        for idx, rec in enumerate(truth_dump.get(kind, [])):
            if isinstance(rec, dict) and rec.get(id_field):
                truth_by_kind_id[(kind, str(rec[id_field]))] = (idx, rec)
        for idx, rec in enumerate(pred_dump.get(kind, [])):
            if isinstance(rec, dict) and rec.get(id_field):
                pred_by_kind_id[(kind, str(rec[id_field]))] = (idx, rec)

    for rec_match in report.matches:
        t_entry = truth_by_kind_id.get((rec_match.kind, rec_match.truth_id))
        p_entry = pred_by_kind_id.get((rec_match.kind, rec_match.predicted_id))
        if t_entry is None or p_entry is None:
            continue
        t_idx, t_rec = t_entry
        p_idx, p_rec = p_entry
        t_obs = [
            item
            for item in _collect_record_observables(t_rec, f"/{rec_match.kind}/{t_idx}")
            if item[1] not in seen_truth_paths
        ]
        p_obs = [
            item
            for item in _collect_record_observables(p_rec, f"/{rec_match.kind}/{p_idx}")
            if item[1] not in seen_pred_paths
        ]
        if not t_obs or not p_obs:
            continue
        # Greedy nearest-value pairing within the same observable on the aligned record.
        t_by_obs: dict[str, list[tuple[str, str, float, str]]] = defaultdict(list)
        p_by_obs: dict[str, list[tuple[str, str, float, str]]] = defaultdict(list)
        for item in t_obs:
            t_by_obs[item[0]].append(item)
        for item in p_obs:
            p_by_obs[item[0]].append(item)
        for obs_key, t_items in t_by_obs.items():
            p_items = list(p_by_obs.get(obs_key, []))
            if not p_items:
                continue
            # Optimal minimum-L1-cost bipartite pairing on aligned record
            t_sorted = sorted(t_items, key=lambda x: x[2])
            p_sorted = sorted(p_items, key=lambda x: x[2])
            if len(t_sorted) == len(p_sorted):
                pairs = list(zip(t_sorted, p_sorted, strict=True))
            else:
                from scipy.optimize import linear_sum_assignment

                cost_mat = [
                    [abs(p_it[2] - t_it[2]) for p_it in p_sorted]
                    for t_it in t_sorted
                ]
                r_ind, c_ind = linear_sum_assignment(cost_mat)
                pairs = [(t_sorted[i], p_sorted[j]) for i, j in zip(r_ind, c_ind, strict=True)]
            for (_, t_path, t_val, unit), (_, p_path, p_val, _) in pairs:
                seen_truth_paths.add(t_path)
                seen_pred_paths.add(p_path)
                _append_pair(
                    obs_key,
                    t_val,
                    p_val,
                    unit,
                    t_path,
                    p_path,
                    "value_mismatch",
                )

    return rows


def build_paper_complexity_rows(
    paper_truths: Sequence[tuple[str, bool, StudyExtraction, int]],
) -> list[dict[str, object]]:
    """Summarize structural complexity per paper and assign tertile tiers."""

    if not paper_truths:
        return []
    fact_counts = sorted(item[3] for item in paper_truths)
    n = len(fact_counts)
    low_cut = fact_counts[(n - 1) // 3] if n >= 3 else fact_counts[0]
    high_cut = fact_counts[(2 * n) // 3] if n >= 3 else fact_counts[-1]

    rows: list[dict[str, object]] = []
    for paper_id, has_supp, truth, truth_facts in sorted(
        paper_truths, key=lambda x: x[0]
    ):
        if n < 3 or low_cut == high_cut:
            tier = "moderate"
        elif truth_facts <= low_cut:
            tier = "simple"
        elif truth_facts >= high_cut:
            tier = "complex"
        else:
            tier = "moderate"
        rows.append(
            {
                "paper_id": paper_id,
                "has_supplement": has_supp,
                "truth_fact_count": truth_facts,
                "device_family_count": len(truth.device_families),
                "individual_device_count": len(truth.individual_devices),
                "performance_obs_count": len(truth.performance_observations),
                "population_stat_count": len(truth.population_statistics),
                "stability_test_count": len(truth.stability_tests),
                "complexity_tier": tier,
            }
        )
    return rows


def aggregate_stage_efficiency_rows(
    run_specs: Iterable[tuple[str, str, str, int, Path]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Aggregate per-arm per-stage cost/tokens/latency and cohort distillation stats."""

    stage_acc: dict[tuple[str, str, str], dict[str, Any]] = {}
    arm_run_counts: dict[tuple[str, str], int] = defaultdict(int)
    distill_rows: list[dict[str, object]] = []

    def _is_finite_num(v: Any) -> TypeGuard[int | float]:
        return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)

    for arm_id, arm_label, paper_id, repeat, run_dir in run_specs:
        report_path = run_dir / "report.json"
        if report_path.is_file():
            try:
                payload = json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = None
            if isinstance(payload, dict):
                arm_run_counts[(arm_id, arm_label)] += 1
                per_stage_sec: dict[str, float] = defaultdict(float)
                for st in payload.get("stages", []) or []:
                    if isinstance(st, dict) and st.get("stage"):
                        sec = st.get("elapsed_seconds")
                        if _is_finite_num(sec):
                            per_stage_sec[str(st["stage"])] += float(sec)

                per_stage_cost: dict[str, float] = defaultdict(float)
                per_stage_prompt: dict[str, float] = defaultdict(float)
                per_stage_comp: dict[str, float] = defaultdict(float)
                per_stage_total: dict[str, float] = defaultdict(float)
                per_stage_calls: dict[str, int] = defaultdict(int)
                per_stage_hits: dict[str, int] = defaultdict(int)

                for call in payload.get("calls", []) or []:
                    if not isinstance(call, dict) or not call.get("stage"):
                        continue
                    sname = str(call["stage"])
                    if call.get("cache_hit"):
                        per_stage_hits[sname] += 1
                    else:
                        per_stage_calls[sname] += 1
                    usage = call.get("usage")
                    if isinstance(usage, dict):
                        cost = usage.get("cost")
                        if _is_finite_num(cost):
                            per_stage_cost[sname] += float(cost)
                        ptok = usage.get("prompt_tokens")
                        if _is_finite_num(ptok):
                            per_stage_prompt[sname] += float(ptok)
                        ctok = usage.get("completion_tokens")
                        if _is_finite_num(ctok):
                            per_stage_comp[sname] += float(ctok)
                        ttok = usage.get("total_tokens")
                        if _is_finite_num(ttok):
                            per_stage_total[sname] += float(ttok)

                stages_seen = (
                    set(per_stage_sec)
                    | set(per_stage_cost)
                    | set(per_stage_calls)
                    | set(per_stage_hits)
                )
                for sname in sorted(stages_seen):
                    key = (arm_id, arm_label, sname)
                    bucket = stage_acc.setdefault(
                        key,
                        {
                            "runs": 0,
                            "elapsed_seconds": 0.0,
                            "cost_usd": 0.0,
                            "prompt_tokens": 0.0,
                            "completion_tokens": 0.0,
                            "total_tokens": 0.0,
                            "live_calls": 0,
                            "cache_hits": 0,
                        },
                    )
                    bucket["runs"] += 1
                    bucket["elapsed_seconds"] += per_stage_sec.get(sname, 0.0)
                    bucket["cost_usd"] += per_stage_cost.get(sname, 0.0)
                    bucket["prompt_tokens"] += per_stage_prompt.get(sname, 0.0)
                    bucket["completion_tokens"] += per_stage_comp.get(sname, 0.0)
                    bucket["total_tokens"] += per_stage_total.get(sname, 0.0)
                    bucket["live_calls"] += per_stage_calls.get(sname, 0)
                    bucket["cache_hits"] += per_stage_hits.get(sname, 0)

        distill_path = run_dir / "distillation.json"
        if distill_path.is_file():
            try:
                d_payload = json.loads(distill_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                d_payload = None
            if isinstance(d_payload, dict):
                chars_before = d_payload.get("original_characters") or d_payload.get(
                    "total_characters"
                )
                chars_after = d_payload.get("kept_characters")
                approx_saved = None
                if isinstance(chars_before, (int, float)) and isinstance(
                    chars_after, (int, float)
                ):
                    approx_saved = max(0, int((chars_before - chars_after) / 4))
                distill_rows.append(
                    {
                        "arm_id": arm_id,
                        "arm_label": arm_label,
                        "paper_id": paper_id,
                        "repeat": repeat,
                        "total_blocks": d_payload.get("total_blocks"),
                        "kept_blocks": d_payload.get("kept_blocks"),
                        "character_reduction_pct": d_payload.get(
                            "character_reduction_pct"
                        ),
                        "approx_tokens_saved": approx_saved,
                    }
                )

    stage_rows: list[dict[str, object]] = []
    for (arm_id, arm_label, sname), bucket in sorted(stage_acc.items()):
        # Amortize across all runs of this arm so stacked per-stage costs sum to true per-paper totals
        n_total_runs = max(1, int(arm_run_counts.get((arm_id, arm_label), bucket["runs"])))
        stage_rows.append(
            {
                "arm_id": arm_id,
                "arm_label": arm_label,
                "stage": sname,
                "run_count": n_total_runs,
                "triggered_runs": int(bucket["runs"]),
                "mean_elapsed_seconds": round(bucket["elapsed_seconds"] / n_total_runs, 3),
                "mean_cost_usd": round(bucket["cost_usd"] / n_total_runs, 6),
                "mean_prompt_tokens": round(bucket["prompt_tokens"] / n_total_runs, 1),
                "mean_completion_tokens": round(
                    bucket["completion_tokens"] / n_total_runs, 1
                ),
                "mean_total_tokens": round(bucket["total_tokens"] / n_total_runs, 1),
                "mean_live_calls": round(bucket["live_calls"] / n_total_runs, 2),
                "mean_cache_hits": round(bucket["cache_hits"] / n_total_runs, 2),
            }
        )

    return stage_rows, distill_rows


def write_tidy_csv(
    path: Path, fieldnames: Sequence[str], rows: Sequence[dict[str, object]]
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames}
            )
    return path
