"""Zero-cost Human-Human IAA, v2 Gold Recall, and Negative-Data Recovery audit.

Quantifies three reference baselines directly from repository data without
spending any LLM API tokens:

1. **Human-Human Inter-Annotator Agreement (IAA)** across the 11 independent
   domain annotators in ``src/perla_extract/data/extractions/humans/`` using
   optimal bipartite matching of reported cells and physical-metric tolerances.
2. **Apples-to-apples Human (from scratch) vs. Human + LLM (adjudicated) v2 gold**
   across overlapping studies in ``data/study_extraction/ground_truth/v2/dev/``.
   Crucially, multi-protocol v2 observations (reverse/forward JV, SPO, EQE) are
   collapsed per unique ``IndividualDevice`` so one device with multiple scan
   protocols is never double-counted against a single human cell row.
3. **Negative-Data Recovery (champion-survivorship bias audit)** measuring how
   many suboptimal (<80% of paper champion PCE) and low/failed (<50%) unique
   devices per paper are captured by humans vs. automated LLMs vs. PERLA v2.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

import cyclopts

# Ensure sibling _common.py is importable whether invoked as a script or via importlib
_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _common import (  # noqa: E402
    AMBER,
    BLUE,
    INK,
    LINE,
    MUTED,
    RED,
    SUB,
    TEAL,
    extract_pv_metrics,
    init_style,
    norm_key,
    normalize_pv_metric,
    save_figure_all,
    to_float,
)

# Physical-quantity agreement tolerances across annotators and schemas
METRIC_TOLERANCES: dict[str, float] = {
    "PCE": 0.25,  # percentage points
    "Voc": 0.025,  # V
    "Jsc": 0.35,  # mA cm^-2
    "FF": 1.2,  # percentage points
}


@dataclass(frozen=True)
class CanonicalCell:
    """Normalized physical fingerprint of one unique device/cell."""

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
            if val is not None:
                out[key] = val
        return out


def _extract_reduced_metric(cell: dict[str, Any], field: str, canonical: str) -> float | None:
    raw = cell.get(field)
    if isinstance(raw, dict):
        val = to_float(raw.get("value"))
        unit = raw.get("unit") if isinstance(raw.get("unit"), str) else None
        return normalize_pv_metric(canonical, val, unit)
    return normalize_pv_metric(canonical, to_float(raw), None)


def _norm_arch(val: Any) -> str | None:
    if not isinstance(val, str) or not val.strip():
        return None
    s = norm_key(val)
    if "nip" in s or "regular" in s or "normal" in s or "mesoscopic" in s:
        return "n-i-p"
    if "pin" in s or "inverted" in s:
        return "p-i-n"
    if "tandem" in s:
        return "tandem"
    return s or None


def load_reduced_human_cells(path: Path) -> list[CanonicalCell]:
    """Load a reduced-schema human or flat-LLM JSON into canonical cell records."""

    data = json.loads(path.read_text(encoding="utf-8"))
    cells: list[CanonicalCell] = []
    for cell in data.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        comp = cell.get("perovskite_composition")
        formula = (
            comp["formula"].strip() or None
            if isinstance(comp, dict) and isinstance(comp.get("formula"), str)
            else None
        )
        stab = cell.get("stability")
        has_stab = (
            any(v is not None for v in stab.values())
            if isinstance(stab, dict)
            else (len(stab) > 0 if isinstance(stab, list) else False)
        )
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


def load_v2_unique_device_cells(path: Path) -> tuple[list[CanonicalCell], dict[str, int]]:
    """Collapse a v2 StudyExtraction into ONE CanonicalCell per unique IndividualDevice.

    Prefers ``jv_scan`` (reverse over forward) over secondary protocols (SPO/EQE)
    when selecting the representative metrics for a device, ensuring a strictly
    apples-to-apples 1-device-per-cell comparison against flat human extractions.
    """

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

    obs_by_dev: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for obs in data.get("performance_observations") or []:
        if isinstance(obs, dict) and obs.get("device_id"):
            obs_by_dev[str(obs["device_id"])].append(obs)

    def _obs_priority(obs: dict[str, Any]) -> tuple[int, int]:
        mtype = str(obs.get("measurement_type") or "")
        sdir = str(obs.get("scan_direction") or "")
        type_rank = {
            "jv_scan": 0,
            "certified_measurement": 1,
            "stabilized_power_output": 2,
            "eqe_integrated_current": 3,
        }.get(mtype, 4)
        dir_rank = 0 if sdir == "reverse" else (1 if sdir != "forward" else 2)
        return (type_rank, dir_rank)

    cells: list[CanonicalCell] = []
    for dev_id, obs_list in obs_by_dev.items():
        merged: dict[str, float] = {}
        for obs in sorted(obs_list, key=_obs_priority):
            for k, v in extract_pv_metrics(obs.get("metrics") or []).items():
                if k not in merged:
                    merged[k] = v
        if not merged:
            continue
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
                pce=merged.get("PCE"),
                voc=merged.get("Voc"),
                jsc=merged.get("Jsc"),
                ff=merged.get("FF"),
                architecture=_norm_arch(fam.get("polarity") or fam.get("architecture")),
                formula=formula,
                has_stability=(dev_id in stab_device_ids or fam_id in stab_family_ids),
            )
        )

    counts = {
        "device_families": len(families),
        "individual_devices": len(devices),
        "unique_measured_devices": len(cells),
        "performance_observations": len(data.get("performance_observations") or []),
        "population_statistics": len(data.get("population_statistics") or []),
        "stability_tests": len(data.get("stability_tests") or []),
    }
    return cells, counts


def _cell_pair_metric_hits(a: CanonicalCell, b: CanonicalCell) -> tuple[int, int, int]:
    ma = a.metric_map()
    mb = b.metric_map()
    matched = sum(
        1
        for key, tol in METRIC_TOLERANCES.items()
        if key in ma and key in mb and abs(ma[key] - mb[key]) <= tol
    )
    return matched, len(ma), len(mb)


def score_cell_sets(
    pred: list[CanonicalCell],
    ref: list[CanonicalCell],
) -> dict[str, float]:
    """Optimal bipartite metric-level precision, recall, and F1 between two cell sets."""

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

    score_mat = np.zeros((len(pred), len(ref)), dtype=float)
    for i, cp in enumerate(pred):
        for j, cr in enumerate(ref):
            hits, _, _ = _cell_pair_metric_hits(cp, cr)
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
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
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


def _summarize_negative_data(
    per_paper_records: list[tuple[str, list[float], float]],
) -> dict[str, Any]:
    """Quantify champion-survivorship bias using each paper's true v2 gold champion.

    ``per_paper_records`` contains ``(paper_id, extracted_pces, gold_champion_pce)``
    with equal weight per paper (averaging across annotators within a paper first)
    and including 0-device papers in ``n_papers`` so omitting a paper never inflates
    ``devices_per_paper``.
    """

    import numpy as np

    by_paper: dict[str, list[tuple[list[float], float]]] = defaultdict(list)
    for pid, pces, ref_max in per_paper_records:
        if ref_max > 0:
            by_paper[pid].append((pces, ref_max))
    if not by_paper:
        return {}

    per_paper_tot: list[float] = []
    per_paper_champ: list[float] = []
    per_paper_subopt: list[float] = []
    per_paper_low: list[float] = []
    per_paper_mins: list[float] = []
    per_paper_ranges: list[float] = []

    for entries in by_paper.values():
        eval_tots, eval_champs, eval_subs, eval_lows, eval_mins, eval_ranges = [], [], [], [], [], []
        for pces, ref_max in entries:
            eval_tots.append(float(len(pces)))
            c_cnt = sum(1 for v in pces if v >= 0.80 * ref_max)
            s_cnt = sum(1 for v in pces if 0.50 * ref_max <= v < 0.80 * ref_max)
            l_cnt = sum(1 for v in pces if v < 0.50 * ref_max)
            eval_champs.append(float(c_cnt))
            eval_subs.append(float(s_cnt))
            eval_lows.append(float(l_cnt))
            if pces:
                eval_mins.append(min(pces))
                eval_ranges.append(max(pces) - min(pces))
        per_paper_tot.append(float(np.mean(eval_tots)))
        per_paper_champ.append(float(np.mean(eval_champs)))
        per_paper_subopt.append(float(np.mean(eval_subs)))
        per_paper_low.append(float(np.mean(eval_lows)))
        if eval_mins:
            per_paper_mins.append(float(np.mean(eval_mins)))
            per_paper_ranges.append(float(np.mean(eval_ranges)))

    mean_tot = float(np.mean(per_paper_tot))
    mean_champ = float(np.mean(per_paper_champ))
    mean_sub = float(np.mean(per_paper_subopt))
    mean_low = float(np.mean(per_paper_low))
    denom = max(mean_tot, 1e-9)
    return {
        "n_papers": len(by_paper),
        "devices_per_paper": round(mean_tot, 2),
        "champion_band_per_paper": round(mean_champ, 2),
        "suboptimal_50_80_per_paper": round(mean_sub, 2),
        "low_lt50_per_paper": round(mean_low, 2),
        "suboptimal_lt80_per_paper": round(mean_sub + mean_low, 2),
        "suboptimal_lt80_pct": round(100.0 * (mean_sub + mean_low) / denom, 1),
        "low_lt50_pct": round(100.0 * mean_low / denom, 1),
        "median_paper_min_pce": round(float(np.median(per_paper_mins)), 2) if per_paper_mins else None,
        "mean_within_paper_range_pp": round(float(np.mean(per_paper_ranges)), 2) if per_paper_ranges else None,
    }


def run_human_audit(
    humans_dir: Path,
    v2_gold_dir: Path | None,
    output_dir: Path,
    *,
    v1_llm_dir: Path | None = None,
    render_figure: bool = True,
) -> dict[str, Any]:
    """Compute pairwise Human-Human IAA, apples-to-apples v2 recall, and negative-data recovery."""

    import numpy as np

    output_dir.mkdir(parents=True, exist_ok=True)
    annotator_dirs = sorted(
        d for d in humans_dir.iterdir() if d.is_dir() and d.name != "Consensus"
    )
    annotators = [d.name for d in annotator_dirs]
    loaded: dict[str, dict[str, list[CanonicalCell]]] = {
        d.name: {p.stem: load_reduced_human_cells(p) for p in sorted(d.glob("*.json"))}
        for d in annotator_dirs
    }
    consensus_dir = humans_dir / "Consensus"
    consensus_loaded = (
        {p.stem: load_reduced_human_cells(p) for p in sorted(consensus_dir.glob("*.json"))}
        if consensus_dir.is_dir()
        else {}
    )

    # 1. Pairwise Human-Human IAA
    pair_rows: list[dict[str, Any]] = []
    matrix: dict[tuple[str, str], float] = {}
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
        matrix[(a, b)] = matrix[(b, a)] = sum(f1s) / len(f1s)
        all_pair_f1s.extend(f1s)

    with (output_dir / "human_human_iaa_pairs.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["annotator_a", "annotator_b", "paper_id", "pairwise_f1", "precision", "recall", "cells_a", "cells_b"],
        )
        writer.writeheader()
        writer.writerows(pair_rows)

    with (output_dir / "human_human_iaa_matrix.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["annotator", *annotators])
        for a in annotators:
            writer.writerow(
                [
                    a,
                    *[
                        "1.0000" if a == b else (f"{matrix[(a, b)]:.4f}" if (a, b) in matrix else "")
                        for b in annotators
                    ],
                ]
            )

    # 2. Apples-to-apples unique-device comparison vs. v2 gold + negative-data recovery
    gold_rows: list[dict[str, Any]] = []
    neg_human_indiv: list[tuple[str, list[float], float]] = []
    neg_human_cons: list[tuple[str, list[float], float]] = []
    neg_v1_llm: list[tuple[str, list[float], float]] = []
    neg_v2_devs: list[tuple[str, list[float], float]] = []
    neg_paper_rows: list[dict[str, Any]] = []

    if v2_gold_dir is not None and v2_gold_dir.is_dir():
        for paper_dir in sorted(v2_gold_dir.iterdir()):
            gt_file = paper_dir / "ground_truth.json"
            if not gt_file.is_file():
                continue
            pid = paper_dir.name
            gold_devices, gold_counts = load_v2_unique_device_cells(gt_file)
            v2_dev_pces = [c.pce for c in gold_devices if c.pce is not None]
            has_any_human = any(pid in loaded[ann] for ann in annotators)
            gold_max = max(v2_dev_pces) if v2_dev_pces else 0.0

            if has_any_human and gold_max > 0:
                neg_v2_devs.append((pid, v2_dev_pces, gold_max))
                if v1_llm_dir is not None and (v1_llm_dir / f"{pid}.json").is_file():
                    llm_pces = [
                        c.pce
                        for c in load_reduced_human_cells(v1_llm_dir / f"{pid}.json")
                        if c.pce is not None
                    ]
                    neg_v1_llm.append((pid, llm_pces, gold_max))

            for ann in annotators:
                if pid not in loaded[ann]:
                    continue
                h_cells = loaded[ann][pid]
                h_pces = [c.pce for c in h_cells if c.pce is not None]
                if gold_max > 0:
                    neg_human_indiv.append((pid, h_pces, gold_max))
                sc = score_cell_sets(h_cells, gold_devices)
                gold_rows.append(
                    {
                        "paper_id": pid,
                        "source": "human_individual",
                        "annotator": ann,
                        "precision_vs_v2": round(sc["precision"], 4),
                        "recall_vs_v2_unique_devices": round(sc["recall"], 4),
                        "f1_vs_v2": round(sc["f1"], 4),
                        "human_cells": int(sc["pred_cells"]),
                        "v2_unique_devices": int(sc["ref_cells"]),
                        "v2_observations": gold_counts["performance_observations"],
                        "human_has_stability": int(any(c.has_stability for c in h_cells)),
                        "v2_stability_tests": gold_counts["stability_tests"],
                    }
                )
            if pid in consensus_loaded:
                c_cells = consensus_loaded[pid]
                c_pces = [c.pce for c in c_cells if c.pce is not None]
                if has_any_human and gold_max > 0:
                    neg_human_cons.append((pid, c_pces, gold_max))
                sc = score_cell_sets(c_cells, gold_devices)
                gold_rows.append(
                    {
                        "paper_id": pid,
                        "source": "human_consensus",
                        "annotator": "Consensus",
                        "precision_vs_v2": round(sc["precision"], 4),
                        "recall_vs_v2_unique_devices": round(sc["recall"], 4),
                        "f1_vs_v2": round(sc["f1"], 4),
                        "human_cells": int(sc["pred_cells"]),
                        "v2_unique_devices": int(sc["ref_cells"]),
                        "v2_observations": gold_counts["performance_observations"],
                        "human_has_stability": int(any(c.has_stability for c in c_cells)),
                        "v2_stability_tests": gold_counts["stability_tests"],
                    }
                )
            if has_any_human and gold_max > 0:
                cons_pces = (
                    [c.pce for c in consensus_loaded[pid] if c.pce is not None]
                    if pid in consensus_loaded
                    else []
                )
                neg_paper_rows.append(
                    {
                        "paper_id": pid,
                        "v2_devices": len(v2_dev_pces),
                        "v2_min_pce": round(min(v2_dev_pces), 2),
                        "v2_max_pce": round(gold_max, 2),
                        "v2_lt80_count": sum(1 for v in v2_dev_pces if v < 0.80 * gold_max),
                        "v2_lt50_count": sum(1 for v in v2_dev_pces if v < 0.50 * gold_max),
                        "human_consensus_cells": len(cons_pces),
                        "human_consensus_min_pce": round(min(cons_pces), 2) if cons_pces else "",
                        "human_consensus_lt80_count": sum(
                            1 for v in cons_pces if v < 0.80 * gold_max
                        ),
                    }
                )

    for fname, rows in (
        ("human_vs_v2_gold.csv", gold_rows),
        ("negative_data_recovery.csv", neg_paper_rows),
    ):
        if rows:
            with (output_dir / fname).open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)

    indiv_gold = [r for r in gold_rows if r["source"] == "human_individual"]
    cons_gold = [r for r in gold_rows if r["source"] == "human_consensus"]
    negative_summary = {
        k: _summarize_negative_data(v)
        for k, v in (
            ("human_individual", neg_human_indiv),
            ("human_consensus", neg_human_cons),
            ("automated_llm_flat", neg_v1_llm),
            ("perla_v2_devices", neg_v2_devs),
        )
        if v
    }

    summary: dict[str, Any] = {
        "n_annotators": len(annotators),
        "annotators": annotators,
        "n_shared_paper_pairs": len(pair_rows),
        "iaa_median_f1": round(float(np.median(all_pair_f1s)), 4) if all_pair_f1s else None,
        "iaa_mean_f1": round(float(np.mean(all_pair_f1s)), 4) if all_pair_f1s else None,
        "iaa_iqr_f1": (
            [round(float(np.percentile(all_pair_f1s, 25)), 4), round(float(np.percentile(all_pair_f1s, 75)), 4)]
            if all_pair_f1s
            else None
        ),
        "overlap_v2_papers": len({r["paper_id"] for r in gold_rows}),
        "human_individual_vs_v2": (
            {
                "n_evaluations": len(indiv_gold),
                "mean_precision": round(float(np.mean([r["precision_vs_v2"] for r in indiv_gold])), 4),
                "mean_recall": round(float(np.mean([r["recall_vs_v2_unique_devices"] for r in indiv_gold])), 4),
                "mean_f1": round(float(np.mean([r["f1_vs_v2"] for r in indiv_gold])), 4),
                "mean_human_cells": round(float(np.mean([r["human_cells"] for r in indiv_gold])), 2),
                "mean_v2_unique_devices": round(float(np.mean([r["v2_unique_devices"] for r in indiv_gold])), 2),
            }
            if indiv_gold
            else None
        ),
        "human_consensus_vs_v2": (
            {
                "n_papers": len(cons_gold),
                "mean_precision": round(float(np.mean([r["precision_vs_v2"] for r in cons_gold])), 4),
                "mean_recall": round(float(np.mean([r["recall_vs_v2_unique_devices"] for r in cons_gold])), 4),
                "mean_f1": round(float(np.mean([r["f1_vs_v2"] for r in cons_gold])), 4),
            }
            if cons_gold
            else None
        ),
        "negative_data_recovery": negative_summary or None,
    }
    (output_dir / "human_audit_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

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

    init_style("main")
    neg_sum = summary.get("negative_data_recovery") or {}
    has_neg = bool(neg_sum)
    if has_neg:
        fig, (ax_a, ax_b, ax_c) = plt.subplots(
            1, 3, figsize=(11.2, 4.0), gridspec_kw={"width_ratios": [1.02, 1.05, 1.08]}
        )
        fig.subplots_adjust(wspace=0.58, top=0.78, bottom=0.17, left=0.055, right=0.98)
    else:
        fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(9.4, 4.2), gridspec_kw={"width_ratios": [1.08, 1.12]})
        fig.subplots_adjust(wspace=0.52, top=0.80, bottom=0.16, left=0.07, right=0.97)
        ax_c = None

    # Panel a: Human-human pairwise IAA heatmap
    n = len(annotators)
    mat = np.full((n, n), np.nan)
    for i, a in enumerate(annotators):
        mat[i, i] = 1.0
        for j in range(i):
            if (a, annotators[j]) in matrix:
                mat[i, j] = matrix[(a, annotators[j])]
    im = ax_a.imshow(mat, cmap="Blues", vmin=0.35, vmax=1.0)
    ax_a.set_xticks(np.arange(n))
    ax_a.set_yticks(np.arange(n))
    ax_a.set_xticklabels(annotators, fontsize=5.6)
    ax_a.set_yticklabels(annotators, fontsize=6.4)
    med = summary.get("iaa_median_f1") or 0.0
    iqr = summary.get("iaa_iqr_f1") or [0.0, 0.0]
    ax_a.set_title(f"Human-human IAA (med {med:.2f})", loc="left", fontsize=8.0, color=INK, pad=8)
    for s in ("top", "right", "left", "bottom"):
        ax_a.spines[s].set_visible(False)
    ax_a.tick_params(length=2.0, colors=SUB)
    cax = ax_a.inset_axes([0.50, 0.80, 0.44, 0.055])
    cb = fig.colorbar(im, cax=cax, orientation="horizontal")
    cb.set_ticks([0.4, 0.7, 1.0])
    cb.ax.tick_params(labelsize=6.1, length=2.0)
    cb.set_label("Pairwise F1", fontsize=6.5, color=SUB, labelpad=2)
    cb.outline.set_linewidth(0.5)
    cb.outline.set_edgecolor(SUB)
    ax_a.text(-0.20, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel b: Unique-device Precision vs Recall against v2 gold
    if indiv_gold:
        n_papers = len({r["paper_id"] for r in indiv_gold})
        metrics_spec = [
            ("Individual\nPrecision", [r["precision_vs_v2"] for r in indiv_gold], BLUE),
            ("Individual\nRecall", [r["recall_vs_v2_unique_devices"] for r in indiv_gold], AMBER),
            ("Consensus\nPrecision", [r["precision_vs_v2"] for r in cons_gold], TEAL),
            ("Consensus\nRecall", [r["recall_vs_v2_unique_devices"] for r in cons_gold], MUTED),
        ]
        rng = np.random.default_rng(7)
        ax_b.axvspan(iqr[0], iqr[1], color=LINE, alpha=0.35, zorder=1)
        ax_b.axvline(med, color=MUTED, ls="--", lw=0.85, zorder=2)
        for idx, (_lbl, vals, col) in enumerate(metrics_spec):
            if not vals:
                continue
            arr = np.asarray(vals, dtype=float)
            ax_b.scatter(arr, idx + rng.uniform(-0.14, 0.14, size=len(arr)), s=13, color=col, alpha=0.45, zorder=3)
            q25, mval, q75 = np.percentile(arr, [25, 50, 75])
            ax_b.hlines(idx, q25, q75, color=col, lw=2.2, zorder=4)
            ax_b.scatter(mval, idx, s=40, color=col, zorder=5)
            ax_b.text(1.03, idx, f"{mval:.2f}", va="center", ha="left", fontsize=7.0, color=col, fontweight="bold")
        ax_b.set_yticks(np.arange(len(metrics_spec)))
        ax_b.set_yticklabels([m[0] for m in metrics_spec], fontsize=7.1, color=INK)
        ax_b.set_ylim(len(metrics_spec) - 0.45, -0.55)
        ax_b.set_xlim(0.0, 1.20)
        ax_b.set_xticks([0.0, 0.25, 0.50, 0.75, 1.0])
        ax_b.set_xlabel("Unique-device metric agreement vs. v2 gold", fontsize=7.1, color=SUB)
        ax_b.set_title(f"Human scratch vs. v2 gold (n={n_papers})", loc="left", fontsize=8.0, color=INK, pad=8)
        for s in ("top", "right", "left"):
            ax_b.spines[s].set_visible(False)
        ax_b.tick_params(axis="y", length=0)
        ax_b.text(med, -0.45, "IAA med", fontsize=6.0, color=MUTED, ha="center", va="bottom")
    else:
        ax_b.text(0.5, 0.5, "No overlapping v2 gold papers", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.2, color=MUTED)
        for s in ("top", "right", "left", "bottom"):
            ax_b.spines[s].set_visible(False)
        ax_b.set_xticks([])
        ax_b.set_yticks([])
    ax_b.text(-0.34, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel c: Negative-data recovery
    if ax_c is not None:
        order = [
            ("human_individual", "Human\n(individual)"),
            ("human_consensus", "Human\n(consensus)"),
            ("automated_llm_flat", "LLM\n(flat v1)"),
            ("perla_v2_devices", "PERLA v2\n(relational)"),
        ]
        present = [(k, lbl, neg_sum[k]) for k, lbl in order if k in neg_sum]
        max_tot = max((d["devices_per_paper"] for _, _, d in present), default=1.0)
        for idx, (k, _lbl, d) in enumerate(present):
            c_b, s_b, l_b = d["champion_band_per_paper"], d["suboptimal_50_80_per_paper"], d["low_lt50_per_paper"]
            ax_c.barh(idx, c_b, height=0.52, color=LINE, label=r"Near-champion ($\geq$80%)" if idx == 0 else None)
            ax_c.barh(idx, s_b, left=c_b, height=0.52, color=AMBER, alpha=0.88, label="Suboptimal (50-80%)" if idx == 0 else None)
            ax_c.barh(idx, l_b, left=c_b + s_b, height=0.52, color=RED, alpha=0.92, label="Low / failed (<50%)" if idx == 0 else None)
            tot = c_b + s_b + l_b
            ax_c.text(
                tot + max_tot * 0.03,
                idx,
                f"{s_b + l_b:.1f} neg\n({d['suboptimal_lt80_pct']:.0f}%)",
                va="center",
                ha="left",
                fontsize=6.5,
                color=RED if k == "perla_v2_devices" else SUB,
                fontweight="bold" if k == "perla_v2_devices" else "normal",
            )
        ax_c.set_yticks(np.arange(len(present)))
        ax_c.set_yticklabels([p[1] for p in present], fontsize=7.0, color=INK)
        ax_c.set_ylim(len(present) - 0.45, -0.55)
        ax_c.set_xlim(0.0, max_tot * 1.40)
        ax_c.set_xlabel("Extracted unique devices / paper", fontsize=7.2, color=SUB)
        ax_c.set_title("Negative-data recovery (<80% & <50% max)", loc="left", fontsize=8.0, color=INK, pad=8)
        ax_c.legend(loc="upper right", frameon=False, fontsize=6.2, handlelength=0.9, handletextpad=0.35)
        for s in ("top", "right", "left"):
            ax_c.spines[s].set_visible(False)
        ax_c.tick_params(axis="y", length=0)
        ax_c.text(-0.34, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    return save_figure_all(fig, output_dir, "ed_fig3_human_iaa_and_omission")


app = cyclopts.App(
    name="perla-human-audit",
    help="Compute zero-cost Human-Human IAA, apples-to-apples v2 recall, and negative-data recovery.",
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
