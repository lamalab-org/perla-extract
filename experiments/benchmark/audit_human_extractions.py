"""Zero-cost Human-Human IAA and Human-from-scratch vs. v2 Gold audit.

Quantifies two essential reference baselines directly from repository data without
spending any LLM API tokens:

1. **Human-Human Inter-Annotator Agreement (IAA)** across the 11 independent domain
   annotators in ``src/perla_extract/data/extractions/humans/`` using optimal
   bipartite matching of reported cells and physical-metric tolerance matching.
2. **Human (from scratch) vs. Human + LLM (adjudicated) v2 gold** across overlapping
   studies in ``data/study_extraction/ground_truth/v2/dev/``, measuring cell/metric
   recall, precision, stability/population coverage gaps, and unmatched-fact audit
   rates.

Exports Source Data CSV/JSON files and renders Extended Data Fig. 3
(``ed_fig3_human_iaa_and_omission.{pdf,png,svg}``).
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

import cyclopts

# Tolerances for physical-quantity agreement across annotators and schemas
METRIC_TOLERANCES: dict[str, float] = {
    "PCE": 0.25,  # percentage points
    "Voc": 0.025,  # V
    "Jsc": 0.35,  # mA cm^-2
    "FF": 1.2,  # percentage points
}

METRIC_ALIASES: dict[str, str] = {
    "pce": "PCE",
    "powerconversionefficiency": "PCE",
    "efficiency": "PCE",
    "voc": "Voc",
    "opencircuitvoltage": "Voc",
    "jsc": "Jsc",
    "shortcircuitcurrentdensity": "Jsc",
    "ff": "FF",
    "fillfactor": "FF",
}


@dataclass(frozen=True)
class CanonicalCell:
    """Normalized physical fingerprint of one extracted cell or observation."""

    pce: float | None
    voc: float | None
    jsc: float | None
    ff: float | None
    architecture: str | None
    formula: str | None
    has_stability: bool

    def metric_map(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for key, val in (
            ("PCE", self.pce),
            ("Voc", self.voc),
            ("Jsc", self.jsc),
            ("FF", self.ff),
        ):
            if val is not None and math.isfinite(val):
                out[key] = val
        return out


def _norm_key(text: str) -> str:
    cleaned = (
        text.casefold()
        .replace("µ", "u")
        .replace("μ", "u")
        .replace("²", "2")
        .replace("⁻", "-")
        .replace("−", "-")
    )
    return re.sub(r"[^a-z0-9]+", "", cleaned)


def _match_canonical_metric(raw_name: str) -> str | None:
    """Resolve both concise and verbose v2 metric names to canonical PV observables."""

    key = _norm_key(raw_name)
    if key in METRIC_ALIASES:
        return METRIC_ALIASES[key]
    low = raw_name.casefold()
    if any(
        skip in low
        for skip in (
            "difference",
            "threshold",
            "loss",
            "deficit",
            "drop",
            "ratio",
            "factor",
            "change",
            "delta",
            "retention",
            "slope",
            "rate",
            "hysteresis",
        )
    ):
        return None
    if (
        re.search(r"\bpce\b", low)
        or "power conversion efficiency" in low
        or "power-conversion efficiency" in low
    ):
        return "PCE"
    if (
        re.search(r"\bvoc\b", low)
        or "open-circuit voltage" in low
        or "open circuit voltage" in low
    ):
        return "Voc"
    if (
        re.search(r"\bjsc\b", low)
        or "short-circuit current" in low
        or "short circuit current" in low
    ):
        return "Jsc"
    if re.search(r"\bff\b", low) or "fill factor" in low or "fill-factor" in low:
        return "FF"
    return None


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        m = re.search(r"-?\d+(?:\.\d+)?", val.replace(",", "."))
        if m:
            f = float(m.group(0))
            return f if math.isfinite(f) else None
    return None


def _normalize_metric(name: str, val: float | None, unit: str | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    u = (unit or "").strip().casefold()
    if name == "Voc":
        if "mv" in u or val > 10.0:
            return val / 1000.0
        return val
    if name == "FF":
        if 0.0 < val <= 1.05 and "%" not in u:
            return val * 100.0
        return val
    if name == "PCE":
        if 0.0 < val <= 1.0 and "%" not in u:
            return val * 100.0
        return val
    if name == "Jsc":
        if "a cm" in u and "ma" not in u and val < 0.1:
            return val * 1000.0
        return val
    return val


def _extract_reduced_metric(cell: dict[str, Any], field: str, canonical: str) -> float | None:
    raw = cell.get(field)
    if isinstance(raw, dict):
        val = _to_float(raw.get("value"))
        unit = raw.get("unit") if isinstance(raw.get("unit"), str) else None
        return _normalize_metric(canonical, val, unit)
    return _normalize_metric(canonical, _to_float(raw), None)


def _norm_arch(val: Any) -> str | None:
    if not isinstance(val, str) or not val.strip():
        return None
    s = _norm_key(val)
    if "nip" in s or "regular" in s or "normal" in s or "mesoscopic" in s:
        return "n-i-p"
    if "pin" in s or "inverted" in s:
        return "p-i-n"
    if "tandem" in s:
        return "tandem"
    return s or None


def load_reduced_human_cells(path: Path) -> list[CanonicalCell]:
    """Load a reduced-schema human extraction JSON into canonical cell records."""

    data = json.loads(path.read_text(encoding="utf-8"))
    raw_cells = data.get("cells") or []
    cells: list[CanonicalCell] = []
    for cell in raw_cells:
        if not isinstance(cell, dict):
            continue
        comp = cell.get("perovskite_composition")
        formula = None
        if isinstance(comp, dict) and isinstance(comp.get("formula"), str):
            formula = comp["formula"].strip() or None
        stab = cell.get("stability")
        has_stab = False
        if isinstance(stab, dict):
            has_stab = any(v is not None for v in stab.values())
        elif isinstance(stab, list):
            has_stab = len(stab) > 0
        cells.append(
            CanonicalCell(
                pce=_extract_reduced_metric(cell, "pce", "PCE"),
                voc=_extract_reduced_metric(cell, "voc", "Voc"),
                jsc=_extract_reduced_metric(cell, "jsc", "Jsc"),
                ff=_extract_reduced_metric(cell, "ff", "FF"),
                architecture=_norm_arch(cell.get("device_architecture")),
                formula=formula,
                has_stability=has_stab,
            )
        )
    return cells


def load_v2_gold_cells(path: Path) -> tuple[list[CanonicalCell], dict[str, int]]:
    """Load a v2 StudyExtraction ground-truth JSON into canonical observations + summary counts."""

    data = json.loads(path.read_text(encoding="utf-8"))
    families = {
        str(f.get("family_id")): f
        for f in (data.get("device_families") or [])
        if isinstance(f, dict)
    }
    devices = {
        str(d.get("device_id")): d
        for d in (data.get("individual_devices") or [])
        if isinstance(d, dict)
    }
    stab_device_ids = {
        str(s.get("device_id"))
        for s in (data.get("stability_tests") or [])
        if isinstance(s, dict) and s.get("device_id")
    }
    stab_family_ids = {
        str(s.get("family_id"))
        for s in (data.get("stability_tests") or [])
        if isinstance(s, dict) and s.get("family_id")
    }

    # Build one CanonicalCell per performance observation (plus population statistics if distinct)
    cells: list[CanonicalCell] = []
    for obs in data.get("performance_observations") or []:
        if not isinstance(obs, dict):
            continue
        metrics: dict[str, float] = {}
        for m in obs.get("metrics") or []:
            if not isinstance(m, dict):
                continue
            cname = _match_canonical_metric(str(m.get("name", "")))
            if cname is None:
                continue
            val = m.get("value_number")
            if val is None:
                val = _to_float(m.get("raw_value"))
            unit = m.get("unit") if isinstance(m.get("unit"), str) else None
            norm_v = _normalize_metric(cname, _to_float(val), unit)
            if norm_v is not None and cname not in metrics:
                metrics[cname] = norm_v
        if not metrics:
            continue
        dev_id = str(obs.get("device_id") or "")
        dev = devices.get(dev_id, {})
        fam_id = str(dev.get("family_id") or "")
        fam = families.get(fam_id, {})
        formula = None
        for abs_c in fam.get("absorbers") or []:
            if isinstance(abs_c, dict) and isinstance(abs_c.get("formula"), dict):
                formula = str(abs_c["formula"].get("raw_value") or "").strip() or None
                if formula:
                    break
        cells.append(
            CanonicalCell(
                pce=metrics.get("PCE"),
                voc=metrics.get("Voc"),
                jsc=metrics.get("Jsc"),
                ff=metrics.get("FF"),
                architecture=_norm_arch(fam.get("polarity") or fam.get("architecture")),
                formula=formula,
                has_stability=(dev_id in stab_device_ids or fam_id in stab_family_ids),
            )
        )

    counts = {
        "device_families": len(data.get("device_families") or []),
        "individual_devices": len(data.get("individual_devices") or []),
        "performance_observations": len(data.get("performance_observations") or []),
        "population_statistics": len(data.get("population_statistics") or []),
        "stability_tests": len(data.get("stability_tests") or []),
    }
    return cells, counts


def _cell_pair_metric_hits(a: CanonicalCell, b: CanonicalCell) -> tuple[int, int, int]:
    """Return (matched_metrics, total_a, total_b) between two canonical cells."""

    ma = a.metric_map()
    mb = b.metric_map()
    matched = 0
    for key, tol in METRIC_TOLERANCES.items():
        if key in ma and key in mb and abs(ma[key] - mb[key]) <= tol:
            matched += 1
    return matched, len(ma), len(mb)


def score_cell_sets(
    pred: list[CanonicalCell],
    ref: list[CanonicalCell],
) -> dict[str, float]:
    """Compute optimal bipartite metric-level precision, recall, and F1 between two cell sets."""

    total_pred = sum(len(c.metric_map()) for c in pred)
    total_ref = sum(len(c.metric_map()) for c in ref)
    if total_pred == 0 and total_ref == 0:
        return {
            "precision": 1.0,
            "recall": 1.0,
            "f1": 1.0,
            "matched_metrics": 0.0,
            "pred_metrics": 0.0,
            "ref_metrics": 0.0,
            "pred_cells": float(len(pred)),
            "ref_cells": float(len(ref)),
            "unmatched_pred_metrics": 0.0,
        }
    if total_pred == 0 or total_ref == 0:
        return {
            "precision": 0.0,
            "recall": 0.0,
            "f1": 0.0,
            "matched_metrics": 0.0,
            "pred_metrics": float(total_pred),
            "ref_metrics": float(total_ref),
            "pred_cells": float(len(pred)),
            "ref_cells": float(len(ref)),
            "unmatched_pred_metrics": float(total_pred),
        }

    import numpy as np
    from scipy.optimize import linear_sum_assignment

    n_p, n_r = len(pred), len(ref)
    score_mat = np.zeros((n_p, n_r), dtype=float)
    for i, cp in enumerate(pred):
        for j, cr in enumerate(ref):
            hits, _, _ = _cell_pair_metric_hits(cp, cr)
            # Small tie-breaker favoring architecture match when metric hits tie
            arch_bonus = (
                0.05
                if cp.architecture and cr.architecture and cp.architecture == cr.architecture
                else 0.0
            )
            score_mat[i, j] = hits + arch_bonus

    row_ind, col_ind = linear_sum_assignment(-score_mat)
    matched = 0
    for i, j in zip(row_ind, col_ind, strict=True):
        hits, _, _ = _cell_pair_metric_hits(pred[i], ref[j])
        if hits > 0:
            matched += hits

    precision = matched / total_pred if total_pred else 0.0
    recall = matched / total_ref if total_ref else 0.0
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else 0.0
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "matched_metrics": float(matched),
        "pred_metrics": float(total_pred),
        "ref_metrics": float(total_ref),
        "pred_cells": float(len(pred)),
        "ref_cells": float(len(ref)),
        "unmatched_pred_metrics": float(max(total_pred - matched, 0)),
    }


def _load_v2_unique_device_pces(path: Path) -> list[float]:
    """Return one best PCE per IndividualDevice in a v2 StudyExtraction JSON."""

    data = json.loads(path.read_text(encoding="utf-8"))
    by_dev: dict[str, float] = {}
    for obs in data.get("performance_observations") or []:
        if not isinstance(obs, dict):
            continue
        did = str(obs.get("device_id") or "")
        for m in obs.get("metrics") or []:
            if not isinstance(m, dict):
                continue
            if _match_canonical_metric(str(m.get("name", ""))) != "PCE":
                continue
            raw_v = m.get("value_number") if m.get("value_number") is not None else m.get("raw_value")
            unit = m.get("unit") if isinstance(m.get("unit"), str) else None
            val = _normalize_metric("PCE", _to_float(raw_v), unit)
            if val is not None:
                by_dev[did] = max(by_dev.get(did, -1.0), val)
    return list(by_dev.values())


def _summarize_negative_data(per_paper_pces: list[list[float]]) -> dict[str, Any]:
    """Quantify champion-survivorship bias vs. suboptimal/low-PCE recovery."""

    import numpy as np

    non_empty = [vs for vs in per_paper_pces if vs]
    n_evals = max(len(non_empty), 1)
    all_pces = [v for vs in non_empty for v in vs]
    mins = [min(vs) for vs in non_empty]
    ranges = [max(vs) - min(vs) for vs in non_empty]

    n_champ_band = 0
    n_subopt_band = 0
    n_low_band = 0
    rel_values: list[float] = []
    for vs in non_empty:
        mx = max(vs)
        if mx <= 0:
            continue
        for v in vs:
            ratio = v / mx
            rel_values.append(ratio)
            if ratio >= 0.80:
                n_champ_band += 1
            elif ratio >= 0.50:
                n_subopt_band += 1
            else:
                n_low_band += 1
    total_rel = max(len(rel_values), 1)
    return {
        "n_paper_evals": len(non_empty),
        "devices_per_paper": round(len(all_pces) / n_evals, 2),
        "champion_band_per_paper": round(n_champ_band / n_evals, 2),
        "suboptimal_50_80_per_paper": round(n_subopt_band / n_evals, 2),
        "low_lt50_per_paper": round(n_low_band / n_evals, 2),
        "suboptimal_lt80_per_paper": round((n_subopt_band + n_low_band) / n_evals, 2),
        "suboptimal_lt80_pct": round(100.0 * (n_subopt_band + n_low_band) / total_rel, 1),
        "low_lt50_pct": round(100.0 * n_low_band / total_rel, 1),
        "median_paper_min_pce": round(float(np.median(mins)), 2) if mins else None,
        "mean_within_paper_range_pp": round(float(np.mean(ranges)), 2) if ranges else None,
    }


def run_human_audit(
    humans_dir: Path,
    v2_gold_dir: Path | None,
    output_dir: Path,
    *,
    v1_llm_dir: Path | None = None,
    render_figure: bool = True,
) -> dict[str, Any]:
    """Compute pairwise Human-Human IAA and Human-from-scratch vs. v2 Gold audit."""

    output_dir.mkdir(parents=True, exist_ok=True)
    annotator_dirs = sorted(
        d for d in humans_dir.iterdir() if d.is_dir() and d.name != "Consensus"
    )
    annotators = [d.name for d in annotator_dirs]

    # Load all human extractions keyed by annotator -> paper_id -> list[CanonicalCell]
    loaded: dict[str, dict[str, list[CanonicalCell]]] = {}
    for d in annotator_dirs:
        loaded[d.name] = {
            p.stem: load_reduced_human_cells(p) for p in sorted(d.glob("*.json"))
        }

    consensus_dir = humans_dir / "Consensus"
    consensus_loaded: dict[str, list[CanonicalCell]] = {}
    if consensus_dir.is_dir():
        consensus_loaded = {
            p.stem: load_reduced_human_cells(p)
            for p in sorted(consensus_dir.glob("*.json"))
        }

    # 1. Pairwise Human-Human IAA across all shared papers
    pair_rows: list[dict[str, Any]] = []
    matrix: dict[tuple[str, str], float] = {}
    shared_counts: dict[tuple[str, str], int] = {}
    all_pair_f1s: list[float] = []

    for a, b in combinations(annotators, 2):
        shared = sorted(set(loaded[a]) & set(loaded[b]))
        if not shared:
            continue
        f1s: list[float] = []
        for pid in shared:
            sc = score_cell_sets(loaded[a][pid], loaded[b][pid])
            f1s.append(sc["f1"])
            pair_rows.append(
                {
                    "annotator_a": a,
                    "annotator_b": b,
                    "paper_id": pid,
                    "pairwise_f1": round(sc["f1"], 4),
                    "precision": round(sc["precision"], 4),
                    "recall": round(sc["recall"], 4),
                    "cells_a": int(sc["pred_cells"]),
                    "cells_b": int(sc["ref_cells"]),
                }
            )
        mean_f1 = sum(f1s) / len(f1s)
        matrix[(a, b)] = matrix[(b, a)] = mean_f1
        shared_counts[(a, b)] = shared_counts[(b, a)] = len(shared)
        all_pair_f1s.extend(f1s)

    # Export pairwise IAA rows & square matrix CSV
    with (output_dir / "human_human_iaa_pairs.csv").open(
        "w", encoding="utf-8", newline=""
    ) as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "annotator_a",
                "annotator_b",
                "paper_id",
                "pairwise_f1",
                "precision",
                "recall",
                "cells_a",
                "cells_b",
            ],
        )
        writer.writeheader()
        writer.writerows(pair_rows)

    with (output_dir / "human_human_iaa_matrix.csv").open(
        "w", encoding="utf-8", newline=""
    ) as fh:
        writer = csv.writer(fh)
        writer.writerow(["annotator", *annotators])
        for a in annotators:
            row_vals = []
            for b in annotators:
                if a == b:
                    row_vals.append("1.0000")
                elif (a, b) in matrix:
                    row_vals.append(f"{matrix[(a, b)]:.4f}")
                else:
                    row_vals.append("")
            writer.writerow([a, *row_vals])

    # 2. Human (from scratch) vs. Human + LLM (adjudicated) v2 gold + negative-data audit
    gold_rows: list[dict[str, Any]] = []
    neg_human_indiv: list[list[float]] = []
    neg_human_cons: list[list[float]] = []
    neg_v1_llm: list[list[float]] = []
    neg_v2_devs: list[list[float]] = []
    neg_paper_rows: list[dict[str, Any]] = []

    if v2_gold_dir is not None and v2_gold_dir.is_dir():
        for paper_dir in sorted(v2_gold_dir.iterdir()):
            gt_file = paper_dir / "ground_truth.json"
            if not gt_file.is_file():
                continue
            pid = paper_dir.name
            gold_cells, gold_counts = load_v2_gold_cells(gt_file)
            v2_dev_pces = _load_v2_unique_device_pces(gt_file)
            has_any_human = any(pid in loaded[ann] for ann in annotators)
            if has_any_human and v2_dev_pces:
                neg_v2_devs.append(v2_dev_pces)
                if v1_llm_dir is not None and (v1_llm_dir / f"{pid}.json").is_file():
                    llm_pces = [
                        c.pce
                        for c in load_reduced_human_cells(v1_llm_dir / f"{pid}.json")
                        if c.pce is not None
                    ]
                    if llm_pces:
                        neg_v1_llm.append(llm_pces)

            # Evaluate every individual annotator who extracted this paper
            for ann in annotators:
                if pid not in loaded[ann]:
                    continue
                h_cells = loaded[ann][pid]
                h_pces = [c.pce for c in h_cells if c.pce is not None]
                if h_pces:
                    neg_human_indiv.append(h_pces)
                sc = score_cell_sets(h_cells, gold_cells)
                gold_rows.append(
                    {
                        "paper_id": pid,
                        "source": "human_individual",
                        "annotator": ann,
                        "precision_vs_v2": round(sc["precision"], 4),
                        "recall_vs_v2": round(sc["recall"], 4),
                        "f1_vs_v2": round(sc["f1"], 4),
                        "human_cells": int(sc["pred_cells"]),
                        "v2_observations": int(sc["ref_cells"]),
                        "human_metrics": int(sc["pred_metrics"]),
                        "v2_metrics": int(sc["ref_metrics"]),
                        "matched_metrics": int(sc["matched_metrics"]),
                        "unmatched_human_metrics": int(sc["unmatched_pred_metrics"]),
                        "human_has_stability": int(any(c.has_stability for c in h_cells)),
                        "v2_stability_tests": gold_counts["stability_tests"],
                        "v2_population_statistics": gold_counts["population_statistics"],
                    }
                )
            if pid in consensus_loaded:
                c_cells = consensus_loaded[pid]
                c_pces = [c.pce for c in c_cells if c.pce is not None]
                if c_pces:
                    neg_human_cons.append(c_pces)
                sc = score_cell_sets(c_cells, gold_cells)
                gold_rows.append(
                    {
                        "paper_id": pid,
                        "source": "human_consensus",
                        "annotator": "Consensus",
                        "precision_vs_v2": round(sc["precision"], 4),
                        "recall_vs_v2": round(sc["recall"], 4),
                        "f1_vs_v2": round(sc["f1"], 4),
                        "human_cells": int(sc["pred_cells"]),
                        "v2_observations": int(sc["ref_cells"]),
                        "human_metrics": int(sc["pred_metrics"]),
                        "v2_metrics": int(sc["ref_metrics"]),
                        "matched_metrics": int(sc["matched_metrics"]),
                        "unmatched_human_metrics": int(sc["unmatched_pred_metrics"]),
                        "human_has_stability": int(any(c.has_stability for c in c_cells)),
                        "v2_stability_tests": gold_counts["stability_tests"],
                        "v2_population_statistics": gold_counts["population_statistics"],
                    }
                )
            if has_any_human and v2_dev_pces:
                cons_pces = (
                    [c.pce for c in consensus_loaded[pid] if c.pce is not None]
                    if pid in consensus_loaded
                    else []
                )
                v2_max = max(v2_dev_pces)
                neg_paper_rows.append(
                    {
                        "paper_id": pid,
                        "v2_devices": len(v2_dev_pces),
                        "v2_min_pce": round(min(v2_dev_pces), 2),
                        "v2_max_pce": round(v2_max, 2),
                        "v2_lt80_count": sum(1 for v in v2_dev_pces if v2_max > 0 and v < 0.80 * v2_max),
                        "v2_lt50_count": sum(1 for v in v2_dev_pces if v2_max > 0 and v < 0.50 * v2_max),
                        "human_consensus_cells": len(cons_pces),
                        "human_consensus_min_pce": round(min(cons_pces), 2) if cons_pces else "",
                        "human_consensus_lt80_count": (
                            sum(1 for v in cons_pces if max(cons_pces) > 0 and v < 0.80 * max(cons_pces))
                            if cons_pces
                            else 0
                        ),
                    }
                )

    if gold_rows:
        with (output_dir / "human_vs_v2_gold.csv").open(
            "w", encoding="utf-8", newline=""
        ) as fh:
            writer = csv.DictWriter(fh, fieldnames=list(gold_rows[0].keys()))
            writer.writeheader()
            writer.writerows(gold_rows)

    if neg_paper_rows:
        with (output_dir / "negative_data_recovery.csv").open(
            "w", encoding="utf-8", newline=""
        ) as fh:
            writer = csv.DictWriter(fh, fieldnames=list(neg_paper_rows[0].keys()))
            writer.writeheader()
            writer.writerows(neg_paper_rows)

    import numpy as np

    indiv_gold = [r for r in gold_rows if r["source"] == "human_individual"]
    cons_gold = [r for r in gold_rows if r["source"] == "human_consensus"]
    negative_summary: dict[str, Any] = {}
    if neg_human_indiv:
        negative_summary["human_individual"] = _summarize_negative_data(neg_human_indiv)
    if neg_human_cons:
        negative_summary["human_consensus"] = _summarize_negative_data(neg_human_cons)
    if neg_v1_llm:
        negative_summary["automated_llm_flat"] = _summarize_negative_data(neg_v1_llm)
    if neg_v2_devs:
        negative_summary["perla_v2_devices"] = _summarize_negative_data(neg_v2_devs)

    summary: dict[str, Any] = {
        "n_annotators": len(annotators),
        "annotators": annotators,
        "n_shared_paper_pairs": len(pair_rows),
        "iaa_median_f1": round(float(np.median(all_pair_f1s)), 4) if all_pair_f1s else None,
        "iaa_mean_f1": round(float(np.mean(all_pair_f1s)), 4) if all_pair_f1s else None,
        "iaa_iqr_f1": (
            [
                round(float(np.percentile(all_pair_f1s, 25)), 4),
                round(float(np.percentile(all_pair_f1s, 75)), 4),
            ]
            if all_pair_f1s
            else None
        ),
        "overlap_v2_papers": len({r["paper_id"] for r in gold_rows}),
        "human_individual_vs_v2": (
            {
                "n_evaluations": len(indiv_gold),
                "mean_precision": round(float(np.mean([r["precision_vs_v2"] for r in indiv_gold])), 4),
                "mean_recall": round(float(np.mean([r["recall_vs_v2"] for r in indiv_gold])), 4),
                "mean_f1": round(float(np.mean([r["f1_vs_v2"] for r in indiv_gold])), 4),
                "mean_human_cells": round(float(np.mean([r["human_cells"] for r in indiv_gold])), 2),
                "mean_v2_observations": round(float(np.mean([r["v2_observations"] for r in indiv_gold])), 2),
                "stability_recall_on_v2_stab_papers": round(
                    float(
                        np.mean(
                            [
                                r["human_has_stability"]
                                for r in indiv_gold
                                if r["v2_stability_tests"] > 0
                            ]
                        )
                    ),
                    4,
                )
                if any(r["v2_stability_tests"] > 0 for r in indiv_gold)
                else None,
            }
            if indiv_gold
            else None
        ),
        "human_consensus_vs_v2": (
            {
                "n_papers": len(cons_gold),
                "mean_precision": round(float(np.mean([r["precision_vs_v2"] for r in cons_gold])), 4),
                "mean_recall": round(float(np.mean([r["recall_vs_v2"] for r in cons_gold])), 4),
                "mean_f1": round(float(np.mean([r["f1_vs_v2"] for r in cons_gold])), 4),
            }
            if cons_gold
            else None
        ),
        "negative_data_recovery": negative_summary or None,
    }
    (output_dir / "human_audit_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )

    if render_figure and all_pair_f1s:
        _plot_ed_fig3_human_iaa(annotators, matrix, indiv_gold, cons_gold, summary, output_dir)

    return summary


def _plot_ed_fig3_human_iaa(
    annotators: list[str],
    matrix: dict[tuple[str, str], float],
    indiv_gold: list[dict[str, Any]],
    cons_gold: list[dict[str, Any]],
    summary: dict[str, Any],
    output_dir: Path,
) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    try:
        import lama_aesthetics

        lama_aesthetics.get_style("main")
    except ImportError:
        pass

    ink, sub, muted, line = "#1a1f24", "#4b5563", "#8c959f", "#d4dce3"
    blue, amber, teal, red = "#1d5685", "#c47424", "#26798e", "#b44644"

    neg_sum = summary.get("negative_data_recovery") or {}
    has_neg = bool(neg_sum)
    if has_neg:
        fig, (ax_a, ax_b, ax_c) = plt.subplots(
            1, 3, figsize=(11.2, 4.0), gridspec_kw={"width_ratios": [1.02, 1.05, 1.08]}
        )
        fig.subplots_adjust(wspace=0.58, top=0.78, bottom=0.17, left=0.055, right=0.98)
    else:
        fig, (ax_a, ax_b) = plt.subplots(
            1, 2, figsize=(9.4, 4.2), gridspec_kw={"width_ratios": [1.08, 1.12]}
        )
        fig.subplots_adjust(wspace=0.52, top=0.80, bottom=0.16, left=0.07, right=0.97)
        ax_c = None

    # Panel a: Lower-triangular pairwise Human-Human IAA heatmap
    n = len(annotators)
    mat = np.full((n, n), np.nan)
    for i, a in enumerate(annotators):
        mat[i, i] = 1.0
        for j in range(i):
            b = annotators[j]
            if (a, b) in matrix:
                mat[i, j] = matrix[(a, b)]

    im = ax_a.imshow(mat, cmap="Blues", vmin=0.35, vmax=1.0)
    ax_a.set_xticks(np.arange(n))
    ax_a.set_yticks(np.arange(n))
    ax_a.set_xticklabels(annotators, fontsize=5.6)
    ax_a.set_yticklabels(annotators, fontsize=6.4)
    med = summary.get("iaa_median_f1") or 0.0
    iqr = summary.get("iaa_iqr_f1") or [0.0, 0.0]
    ax_a.set_title(
        f"Human-human IAA (med {med:.2f})",
        loc="left",
        fontsize=8.0,
        color=ink,
        pad=8,
    )
    for s in ("top", "right", "left", "bottom"):
        ax_a.spines[s].set_visible(False)
    ax_a.tick_params(length=2.0, colors=sub)

    cax = ax_a.inset_axes([0.50, 0.80, 0.44, 0.055])
    cb = fig.colorbar(im, cax=cax, orientation="horizontal")
    cb.set_ticks([0.4, 0.7, 1.0])
    cb.ax.tick_params(labelsize=6.1, length=2.0)
    cb.set_label("Pairwise F1", fontsize=6.5, color=sub, labelpad=2)
    cb.outline.set_linewidth(0.5)
    cb.outline.set_edgecolor(sub)
    ax_a.text(-0.20, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    # Panel b: Human (from scratch) vs. Human+LLM v2 Gold (Precision vs Recall gap)
    if indiv_gold:
        by_paper: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in indiv_gold:
            by_paper[row["paper_id"]].append(row)
        metrics_spec = [
            ("Individual\nPrecision", [r["precision_vs_v2"] for r in indiv_gold], blue),
            ("Individual\nRecall", [r["recall_vs_v2"] for r in indiv_gold], amber),
            ("Consensus\nPrecision", [r["precision_vs_v2"] for r in cons_gold], teal),
            ("Consensus\nRecall", [r["recall_vs_v2"] for r in cons_gold], muted),
        ]
        rng = np.random.default_rng(7)
        yb = np.arange(len(metrics_spec))
        ax_b.axvspan(iqr[0], iqr[1], color=line, alpha=0.35, zorder=1)
        ax_b.axvline(med, color=muted, ls="--", lw=0.85, zorder=2)
        for idx, (_lbl, vals, col) in enumerate(metrics_spec):
            if not vals:
                continue
            arr = np.asarray(vals, dtype=float)
            jitter = rng.uniform(-0.14, 0.14, size=len(arr))
            ax_b.scatter(arr, idx + jitter, s=13, color=col, alpha=0.45, zorder=3)
            q25, mval, q75 = np.percentile(arr, [25, 50, 75])
            ax_b.hlines(idx, q25, q75, color=col, lw=2.2, zorder=4)
            ax_b.scatter(mval, idx, s=40, color=col, zorder=5)
            ax_b.text(1.03, idx, f"{mval:.2f}", va="center", ha="left", fontsize=7.0, color=col, fontweight="bold")
        ax_b.set_yticks(yb)
        ax_b.set_yticklabels([m[0] for m in metrics_spec], fontsize=7.1, color=ink)
        ax_b.set_ylim(len(metrics_spec) - 0.45, -0.55)
        ax_b.set_xlim(0.0, 1.20)
        ax_b.set_xticks([0.0, 0.25, 0.50, 0.75, 1.0])
        ax_b.set_xlabel("Core metric agreement vs. v2 gold", fontsize=7.2, color=sub)
        ax_b.set_title(
            f"Human scratch vs. v2 gold (n={len(by_paper)})",
            loc="left",
            fontsize=8.0,
            color=ink,
            pad=8,
        )
        ax_b.spines["top"].set_visible(False)
        ax_b.spines["right"].set_visible(False)
        ax_b.spines["left"].set_visible(False)
        ax_b.tick_params(axis="y", length=0)
        ax_b.text(med, -0.45, "IAA med", fontsize=6.0, color=muted, ha="center", va="bottom")
    ax_b.text(-0.34, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    # Panel c: Negative-data & suboptimal-device recovery (de-biasing champion survivorship!)
    if ax_c is not None:
        order = [
            ("human_individual", "Human\n(individual)"),
            ("human_consensus", "Human\n(consensus)"),
            ("automated_llm_flat", "LLM\n(flat v1)"),
            ("perla_v2_devices", "PERLA v2\n(relational)"),
        ]
        present = [(k, lbl, neg_sum[k]) for k, lbl in order if k in neg_sum]
        yc = np.arange(len(present))
        max_tot = max((d["devices_per_paper"] for _, _, d in present), default=1.0)
        for idx, (_k, _lbl, d) in enumerate(present):
            c_band = d["champion_band_per_paper"]
            s_band = d["suboptimal_50_80_per_paper"]
            l_band = d["low_lt50_per_paper"]
            ax_c.barh(idx, c_band, height=0.52, color=line, label=r"Near-champion ($\geq$80%)" if idx == 0 else None)
            ax_c.barh(idx, s_band, left=c_band, height=0.52, color=amber, alpha=0.88, label="Suboptimal (50-80%)" if idx == 0 else None)
            ax_c.barh(idx, l_band, left=c_band + s_band, height=0.52, color=red, alpha=0.92, label="Low / failed (<50%)" if idx == 0 else None)
            tot = c_band + s_band + l_band
            neg_n = s_band + l_band
            ax_c.text(
                tot + max_tot * 0.03,
                idx,
                f"{neg_n:.1f} neg\n({d['suboptimal_lt80_pct']:.0f}%)",
                va="center",
                ha="left",
                fontsize=6.5,
                color=red if _k == "perla_v2_devices" else sub,
                fontweight="bold" if _k == "perla_v2_devices" else "normal",
            )
        ax_c.set_yticks(yc)
        ax_c.set_yticklabels([p[1] for p in present], fontsize=7.0, color=ink)
        ax_c.set_ylim(len(present) - 0.45, -0.55)
        ax_c.set_xlim(0.0, max_tot * 1.40)
        ax_c.set_xlabel("Extracted unique devices / paper", fontsize=7.2, color=sub)
        ax_c.set_title("Negative-data recovery (<80% & <50% max)", loc="left", fontsize=8.0, color=ink, pad=8)
        ax_c.legend(
            loc="upper right",
            frameon=False,
            fontsize=6.2,
            handlelength=0.9,
            handletextpad=0.35,
        )
        ax_c.spines["top"].set_visible(False)
        ax_c.spines["right"].set_visible(False)
        ax_c.spines["left"].set_visible(False)
        ax_c.tick_params(axis="y", length=0)
        ax_c.text(-0.34, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        out = output_dir / f"ed_fig3_human_iaa_and_omission.{ext}"
        fig.savefig(out, dpi=300 if ext == "png" else None, bbox_inches="tight", facecolor="white")
        written.append(out)
    plt.close(fig)
    return written


app = cyclopts.App(
    name="perla-human-audit",
    help="Compute zero-cost Human-Human IAA, v2 gold gap, and negative-data recovery audit.",
)


@app.default
def main(
    humans_dir: Path = Path("src/perla_extract/data/extractions/humans"),
    v2_gold_dir: Path = Path("data/study_extraction/ground_truth/v2/dev"),
    output_dir: Path = Path("experiments/benchmark/human_audit"),
    *,
    v1_llm_dir: Path | None = Path("src/perla_extract/data/extractions/gpt-5-2025-08-07"),
    render_figure: bool = True,
) -> None:
    summary = run_human_audit(
        humans_dir,
        v2_gold_dir if v2_gold_dir.is_dir() else None,
        output_dir,
        v1_llm_dir=v1_llm_dir if (v1_llm_dir is not None and v1_llm_dir.is_dir()) else None,
        render_figure=render_figure,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    app()
