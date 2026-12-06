"""Extract and plot relational photovoltaic science uniquely enabled by PERLA v2.

Operates directly on any directory of validated ``StudyExtraction`` JSON records
(``extraction.json`` or ``ground_truth.json``) and exports four Source Data CSVs
corresponding to analyses structurally impossible in flat single-champion databases:

- ``paired_intervention_gains.csv``: within-study treated vs. control delta-PCE / delta-Voc.
- ``measurement_integrity_gaps.csv``: same-cell multi-protocol discrepancies
  (JV rev-fwd hysteresis, JV-SPO steady-state drop, Lab-Certified gap, Jsc JV-EQE).
- ``champion_vs_batch.csv``: champion PCE vs. batch mean PCE (``PopulationStatistic``)
  by polarity (p-i-n vs. n-i-p).
- ``stability_attribution.csv``: T80 vs. champion PCE stratified by
  ``StabilityTest.link_status`` (explicit champion device, same family, separate specimen).

Renders ``fig5_pv_insights.{pdf,png,svg}`` using ``lama-aesthetics``.
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import cyclopts

METRIC_ALIASES: dict[str, str] = {
    "pce": "PCE",
    "powerconversionefficiency": "PCE",
    "efficiency": "PCE",
    "stabilizedpce": "PCE",
    "steadystatepce": "PCE",
    "stabilizedpoweroutput": "PCE",
    "spo": "PCE",
    "voc": "Voc",
    "opencircuitvoltage": "Voc",
    "jsc": "Jsc",
    "shortcircuitcurrentdensity": "Jsc",
    "integratedjsc": "Jsc",
    "eqejsc": "Jsc",
    "ff": "FF",
    "fillfactor": "FF",
}

CONTROL_KEYWORDS = ("control", "reference", "pristine", "unmodified", "untreated", "bare", "baseline", "w/o", "without")


def _norm(text: str) -> str:
    cleaned = (
        text.casefold()
        .replace("µ", "u")
        .replace("μ", "u")
        .replace("²", "2")
        .replace("⁻", "-")
        .replace("−", "-")
    )
    return re.sub(r"[^a-z0-9]+", "", cleaned)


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


def _metric_value(rv: dict[str, Any]) -> tuple[str | None, float | None]:
    cname = METRIC_ALIASES.get(_norm(str(rv.get("name", ""))))
    if cname is None:
        return None, None
    val = _to_float(rv.get("value_number"))
    if val is None:
        val = _to_float(rv.get("raw_value"))
    if val is None:
        return cname, None
    unit = str(rv.get("unit") or "").casefold()
    if cname == "Voc" and ("mv" in unit or val > 10.0):
        val = val / 1000.0
    elif cname in {"PCE", "FF"} and 0.0 < val <= 1.0 and "%" not in unit:
        val = val * 100.0
    elif cname == "Jsc" and "a cm" in unit and "ma" not in unit and val < 0.1:
        val = val * 1000.0
    return cname, val


def _extract_metrics(items: list[dict[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for rv in items or []:
        if not isinstance(rv, dict):
            continue
        cname, val = _metric_value(rv)
        if cname and val is not None and cname not in out:
            out[cname] = val
    return out


def _hours_from_value(rv: dict[str, Any] | None) -> float | None:
    if not isinstance(rv, dict):
        return None
    val = _to_float(rv.get("value_number"))
    if val is None:
        val = _to_float(rv.get("raw_value"))
    if val is None or val <= 0:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    if "day" in unit or re.search(r"\bd\b", unit):
        return val * 24.0
    if "min" in unit:
        return val / 60.0
    if "sec" in unit or re.search(r"\bs\b", unit):
        return val / 3600.0
    if "week" in unit:
        return val * 168.0
    if "month" in unit:
        return val * 720.0
    if "year" in unit:
        return val * 8760.0
    return val


def _classify_intervention(text: str) -> str:
    low = text.casefold()
    if any(k in low for k in ("sam", "pacz", "2pacz", "4pacz", "buried", "self-assembled")):
        return "SAM / buried interface"
    if any(k in low for k in ("passiv", "2d", "peai", "oai", "bai", "babr", "surface", "interlayer")):
        return "2D/3D surface passivation"
    if any(k in low for k in ("additive", "dop", "macl", "bulk", "excess", "alloy")):
        return "Bulk / additive eng."
    if any(k in low for k in ("anneal", "antisolvent", "solvent", "thermal", "aging", "spin")):
        return "Process / anneal"
    if any(k in low for k in ("htl", "etl", "spiro", "ptaa", "sno2", "tio2", "nio", "c60", "pcbm")):
        return "Transport layer swap"
    return "Other modification"


def _is_control_label(text: str) -> bool:
    low = text.casefold()
    return any(tok in low for tok in CONTROL_KEYWORDS)


def discover_study_jsons(root: Path) -> list[tuple[str, Path]]:
    """Find all StudyExtraction JSON files under root (extraction.json or ground_truth.json)."""

    found: list[tuple[str, Path]] = []
    for fname in ("extraction.json", "ground_truth.json"):
        for path in sorted(root.rglob(fname)):
            paper_id = path.parent.name
            found.append((paper_id, path))
    # Deduplicate by path preserving order
    seen: set[Path] = set()
    unique: list[tuple[str, Path]] = []
    for pid, p in found:
        if p not in seen:
            seen.add(p)
            unique.append((pid, p))
    return unique


def extract_pv_insights(studies_dir: Path, output_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Compute all four relational PV insight datasets from v2 StudyExtraction JSONs."""

    output_dir.mkdir(parents=True, exist_ok=True)
    files = discover_study_jsons(studies_dir)

    paired_rows: list[dict[str, Any]] = []
    integrity_rows: list[dict[str, Any]] = []
    repro_rows: list[dict[str, Any]] = []
    stability_rows: list[dict[str, Any]] = []

    for paper_id, path in files:
        try:
            study = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(study, dict) or "performance_observations" not in study:
            continue

        families = {
            str(f.get("family_id")): f
            for f in (study.get("device_families") or [])
            if isinstance(f, dict)
        }
        devices = {
            str(d.get("device_id")): d
            for d in (study.get("individual_devices") or [])
            if isinstance(d, dict)
        }
        obs_by_device: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for obs in study.get("performance_observations") or []:
            if isinstance(obs, dict) and obs.get("device_id"):
                obs_by_device[str(obs["device_id"])].append(obs)

        # Best PCE & Voc per individual device and per family
        dev_best_pce: dict[str, float] = {}
        dev_best_voc: dict[str, float] = {}
        fam_best_pce: dict[str, float] = {}
        study_best_pce: float | None = None

        for dev_id, obs_list in obs_by_device.items():
            # 2. Same-cell measurement-integrity discrepancies
            rev_pce: float | None = None
            fwd_pce: float | None = None
            lab_jv_pce: float | None = None
            spo_pce: float | None = None
            cert_pce: float | None = None
            jv_jsc: float | None = None
            eqe_jsc: float | None = None

            for obs in obs_list:
                mtype = str(obs.get("measurement_type") or "")
                sdir = str(obs.get("scan_direction") or "")
                metrics = _extract_metrics(obs.get("metrics") or [])
                pce = metrics.get("PCE")
                voc = metrics.get("Voc")
                jsc = metrics.get("Jsc")

                if pce is not None:
                    dev_best_pce[dev_id] = max(dev_best_pce.get(dev_id, -1.0), pce)
                    if study_best_pce is None or pce > study_best_pce:
                        study_best_pce = pce
                if voc is not None:
                    dev_best_voc[dev_id] = max(dev_best_voc.get(dev_id, -1.0), voc)

                if mtype == "jv_scan":
                    if pce is not None:
                        lab_jv_pce = max(lab_jv_pce or -1.0, pce)
                        if sdir == "reverse":
                            rev_pce = max(rev_pce or -1.0, pce)
                        elif sdir == "forward":
                            fwd_pce = max(fwd_pce or -1.0, pce)
                    if jsc is not None:
                        jv_jsc = max(jv_jsc or -1.0, jsc)
                elif mtype == "stabilized_power_output" and pce is not None:
                    spo_pce = max(spo_pce or -1.0, pce)
                elif mtype == "certified_measurement" and pce is not None:
                    cert_pce = max(cert_pce or -1.0, pce)
                elif mtype == "eqe_integrated_current" and jsc is not None:
                    eqe_jsc = max(eqe_jsc or -1.0, jsc)

            if rev_pce is not None and fwd_pce is not None:
                integrity_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": dev_id,
                        "gap_type": "jv_rev_minus_fwd",
                        "delta": round(rev_pce - fwd_pce, 4),
                        "val_a": round(rev_pce, 4),
                        "val_b": round(fwd_pce, 4),
                        "unit": "pp",
                    }
                )
            if lab_jv_pce is not None and spo_pce is not None:
                integrity_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": dev_id,
                        "gap_type": "jv_minus_spo",
                        "delta": round(lab_jv_pce - spo_pce, 4),
                        "val_a": round(lab_jv_pce, 4),
                        "val_b": round(spo_pce, 4),
                        "unit": "pp",
                    }
                )
            if lab_jv_pce is not None and cert_pce is not None:
                integrity_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": dev_id,
                        "gap_type": "lab_minus_certified",
                        "delta": round(lab_jv_pce - cert_pce, 4),
                        "val_a": round(lab_jv_pce, 4),
                        "val_b": round(cert_pce, 4),
                        "unit": "pp",
                    }
                )
            if jv_jsc is not None and eqe_jsc is not None:
                integrity_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": dev_id,
                        "gap_type": "jsc_jv_minus_eqe",
                        "delta": round(jv_jsc - eqe_jsc, 4),
                        "val_a": round(jv_jsc, 4),
                        "val_b": round(eqe_jsc, 4),
                        "unit": "mA cm^-2",
                    }
                )

            fam_id = str(devices.get(dev_id, {}).get("family_id") or "")
            if fam_id and dev_id in dev_best_pce:
                fam_best_pce[fam_id] = max(fam_best_pce.get(fam_id, -1.0), dev_best_pce[dev_id])

        # 1. Within-paper paired control vs. treated intervention gains
        control_devs: list[tuple[str, float, float | None]] = []
        treated_devs: list[tuple[str, float, float | None, str]] = []
        for dev_id, pce in dev_best_pce.items():
            dev = devices.get(dev_id, {})
            fam = families.get(str(dev.get("family_id") or ""), {})
            desc = " ".join(
                str(x or "")
                for x in (
                    dev.get("label"),
                    dev.get("variant"),
                    fam.get("label"),
                    fam.get("variant"),
                )
            )
            voc = dev_best_voc.get(dev_id)
            if _is_control_label(desc):
                control_devs.append((dev_id, pce, voc))
            else:
                treated_devs.append((dev_id, pce, voc, desc))

        if control_devs and treated_devs:
            ctrl_id, ctrl_pce, ctrl_voc = max(control_devs, key=lambda x: x[1])
            tr_id, tr_pce, tr_voc, tr_desc = max(treated_devs, key=lambda x: x[1])
            paired_rows.append(
                {
                    "paper_id": paper_id,
                    "control_device_id": ctrl_id,
                    "treated_device_id": tr_id,
                    "intervention_category": _classify_intervention(tr_desc),
                    "control_pce": round(ctrl_pce, 4),
                    "treated_pce": round(tr_pce, 4),
                    "delta_pce": round(tr_pce - ctrl_pce, 4),
                    "delta_voc_mv": (
                        round((tr_voc - ctrl_voc) * 1000.0, 2)
                        if (tr_voc is not None and ctrl_voc is not None)
                        else ""
                    ),
                }
            )

        # 3. Champion vs. batch mean reproducibility gap (PopulationStatistic)
        for pop in study.get("population_statistics") or []:
            if not isinstance(pop, dict):
                continue
            if str(pop.get("statistic_type") or "") not in {"mean", "median"}:
                continue
            metrics = _extract_metrics(pop.get("metrics") or [])
            batch_pce = metrics.get("PCE")
            if batch_pce is None:
                continue
            fam_id = str(pop.get("family_id") or "")
            champ_pce = fam_best_pce.get(fam_id) if fam_id else study_best_pce
            if champ_pce is None:
                continue
            pol = str(families.get(fam_id, {}).get("polarity") or "not_reported")
            repro_rows.append(
                {
                    "paper_id": paper_id,
                    "family_id": fam_id,
                    "polarity": pol,
                    "statistic_type": str(pop.get("statistic_type") or ""),
                    "sample_size": pop.get("sample_size") or "",
                    "batch_pce": round(batch_pce, 4),
                    "champion_pce": round(champ_pce, 4),
                    "champion_gap_pp": round(champ_pce - batch_pce, 4),
                }
            )

        # 4. Stability attribution (StabilityTest.link_status + T80)
        for st in study.get("stability_tests") or []:
            if not isinstance(st, dict):
                continue
            link_status = str(st.get("link_status") or "not_reported")
            dev_id = str(st.get("device_id") or "")
            fam_id = str(st.get("family_id") or "")
            ref_pce = (
                dev_best_pce.get(dev_id)
                if dev_id
                else fam_best_pce.get(fam_id)
                if fam_id
                else study_best_pce
            )
            # Look for T80 or longest checkpoint time
            best_t_hours: float | None = None
            is_t80 = False
            for ck in st.get("checkpoints") or []:
                if not isinstance(ck, dict):
                    continue
                t_hr = _hours_from_value(ck.get("time"))
                for out_v in ck.get("outcomes") or []:
                    if not isinstance(out_v, dict):
                        continue
                    oname = _norm(str(out_v.get("name") or ""))
                    if "t80" in oname or "t90" in oname:
                        cand = _hours_from_value(out_v)
                        if cand is not None:
                            best_t_hours = max(best_t_hours or 0.0, cand)
                            is_t80 = True
                if t_hr is not None and not is_t80:
                    best_t_hours = max(best_t_hours or 0.0, t_hr)
            if best_t_hours is not None and ref_pce is not None:
                stability_rows.append(
                    {
                        "paper_id": paper_id,
                        "test_id": str(st.get("test_id") or ""),
                        "link_status": link_status,
                        "champion_pce": round(ref_pce, 4),
                        "duration_hours": round(best_t_hours, 2),
                        "is_explicit_t80": int(is_t80),
                    }
                )

    datasets = {
        "paired_intervention_gains": paired_rows,
        "measurement_integrity_gaps": integrity_rows,
        "champion_vs_batch": repro_rows,
        "stability_attribution": stability_rows,
    }
    for name, rows in datasets.items():
        if not rows:
            continue
        with (output_dir / f"{name}.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    return datasets


def plot_fig5_pv_insights(
    datasets: dict[str, list[dict[str, Any]]],
    output_dir: Path,
) -> list[Path]:
    """Render 4-panel Fig. 5 directly from extracted relational PV datasets."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.lines import Line2D

    try:
        import lama_aesthetics

        lama_aesthetics.get_style("main")
    except ImportError:
        pass

    ink, sub, muted, line = "#1a1f24", "#4b5563", "#8c959f", "#d4dce3"
    blue, teal, amber, red, plum = "#1d5685", "#26798e", "#c47424", "#b44644", "#66548c"

    def clean(ax, left=True):
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(left)
        ax.tick_params(colors=sub, width=0.7, length=3.0)

    fig, axes = plt.subplots(2, 2, figsize=(9.4, 6.2))
    fig.subplots_adjust(hspace=0.46, wspace=0.40, top=0.90, bottom=0.09, left=0.16, right=0.97)
    ax_a, ax_b, ax_c, ax_d = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]
    rng = np.random.default_rng(13)

    # Panel a: Within-paper paired intervention gains
    paired = datasets.get("paired_intervention_gains") or []
    by_cat: dict[str, list[float]] = defaultdict(list)
    for row in paired:
        by_cat[str(row["intervention_category"])].append(float(row["delta_pce"]))
    cats = sorted(by_cat.items(), key=lambda kv: float(np.median(kv[1])), reverse=True)
    ax_a.axvline(0.0, color=sub, ls="--", lw=0.85)
    cat_cols = [blue, blue, teal, sub, muted, muted]
    if cats:
        all_vals = [v for _, vs in cats for v in vs]
        x_lo = min(-0.5, min(all_vals) - 0.5)
        x_hi = max(3.5, max(all_vals) + 1.8)
        for i, (cat, vals) in enumerate(cats):
            col = cat_cols[min(i, len(cat_cols) - 1)]
            arr = np.asarray(vals, dtype=float)
            ax_a.scatter(arr, i + rng.uniform(-0.14, 0.14, size=len(arr)), s=12, color=col, alpha=0.42, zorder=3)
            q25, med, q75 = np.percentile(arr, [25, 50, 75])
            ax_a.hlines(i, q25, q75, color=col, lw=2.0, zorder=4)
            ax_a.scatter(med, i, s=36, color=col, zorder=5)
            ax_a.text(x_hi - 0.1, i, f"{med:+.1f}% (n={len(arr)})", va="center", ha="right", fontsize=6.8, color=col, fontweight="bold" if i < 2 else "normal")
        ax_a.set_yticks(np.arange(len(cats)))
        ax_a.set_yticklabels([c[0] for c in cats], fontsize=7.4, color=ink)
        ax_a.set_ylim(len(cats) - 0.45, -0.55)
        ax_a.set_xlim(x_lo, x_hi + 0.3)
    else:
        ax_a.text(0.5, 0.5, "No paired control/treated arms", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.5, color=muted)
    ax_a.set_xlabel(r"Within-paper $\Delta$PCE (treated $-$ control, pp)", fontsize=7.4, color=sub)
    ax_a.set_title("De-confounded within-lab gains", loc="left", fontsize=8.3, color=ink, pad=6)
    clean(ax_a, left=False)
    ax_a.tick_params(axis="y", length=0)
    ax_a.text(-0.42, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    # Panel b: Same-cell measurement-integrity discrepancies
    integrity = datasets.get("measurement_integrity_gaps") or []
    gap_spec = [
        ("jv_rev_minus_fwd", r"JV reverse $-$ forward" + "\n(hysteresis)", blue),
        ("jv_minus_spo", r"JV $-$ Stabilized (SPO)" + "\n(steady-state drop)", teal),
        ("lab_minus_certified", r"Lab JV $-$ Certified" + "\n(certification gap)", amber),
        ("jsc_jv_minus_eqe", r"$J_{\mathrm{sc}}$ (JV) $-$ $J_{\mathrm{sc}}$ (EQE)" + "\n" + r"(mA cm$^{-2}$)", red),
    ]
    by_gap: dict[str, list[float]] = defaultdict(list)
    for row in integrity:
        by_gap[str(row["gap_type"])].append(float(row["delta"]))
    ax_b.axvline(0.0, color=sub, ls="--", lw=0.85)
    gap_vals_all = [v for vs in by_gap.values() for v in vs]
    gx_lo = min(-0.6, min(gap_vals_all) - 0.5) if gap_vals_all else -0.8
    gx_data_hi = max(2.2, max(gap_vals_all) + 0.5) if gap_vals_all else 2.5
    gx_span = max(gx_data_hi - gx_lo, 2.5)
    gx_rail = gx_data_hi + 0.42 * gx_span
    for i, (gkey, glbl, col) in enumerate(gap_spec):
        vals = by_gap.get(gkey) or []
        if vals:
            arr = np.asarray(vals, dtype=float)
            ax_b.scatter(arr, i + rng.uniform(-0.14, 0.14, size=len(arr)), s=12, color=col, alpha=0.42, zorder=3)
            q25, med, q75 = np.percentile(arr, [25, 50, 75])
            ax_b.hlines(i, q25, q75, color=col, lw=2.1, zorder=4)
            ax_b.scatter(med, i, s=36, color=col, zorder=5)
            ax_b.text(gx_rail, i, f"med {med:+.2f} (n={len(arr)})", va="center", ha="right", fontsize=6.7, color=col, fontweight="bold")
        else:
            ax_b.text(0.15, i, "n=0 in corpus", va="center", fontsize=6.6, color=muted)
    ax_b.set_yticks(np.arange(len(gap_spec)))
    ax_b.set_yticklabels([g[1] for g in gap_spec], fontsize=7.1, color=ink)
    ax_b.set_ylim(len(gap_spec) - 0.45, -0.55)
    ax_b.set_xlim(gx_lo, gx_rail + 0.04 * gx_span)
    ax_b.set_xlabel(r"Same-cell measurement discrepancy (pp or mA cm$^{-2}$)", fontsize=7.3, color=sub)
    ax_b.set_title("Measurement-integrity gaps (same cell)", loc="left", fontsize=8.3, color=ink, pad=6)
    clean(ax_b, left=False)
    ax_b.tick_params(axis="y", length=0)
    ax_b.text(-0.42, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    # Panel c: Champion vs. batch mean reproducibility gap
    repro = datasets.get("champion_vs_batch") or []
    if repro:
        all_p = [float(r["batch_pce"]) for r in repro] + [float(r["champion_pce"]) for r in repro]
        lo, hi = max(0.0, min(all_p) - 1.0), max(all_p) + 1.2
        ax_c.plot([lo, hi], [lo, hi], color=line, ls="--", lw=0.9)
        for pol, col in (("n-i-p", muted), ("p-i-n", plum), ("other", teal)):
            sub_rows = [
                r
                for r in repro
                if (r["polarity"] == pol if pol != "other" else r["polarity"] not in {"n-i-p", "p-i-n"})
            ]
            if not sub_rows:
                continue
            bx = [float(r["batch_pce"]) for r in sub_rows]
            cy = [float(r["champion_pce"]) for r in sub_rows]
            ax_c.scatter(bx, cy, s=20, color=col, alpha=0.72, label=f"{pol} (med {np.median([c - b for b, c in zip(bx, cy, strict=True)]):+.1f} pp)")
        ax_c.set_xlim(lo, hi)
        ax_c.set_ylim(lo, hi)
        ax_c.legend(loc="lower right", frameon=False, fontsize=6.6)
    else:
        ax_c.text(0.5, 0.5, "No PopulationStatistic pairs", transform=ax_c.transAxes, ha="center", va="center", fontsize=7.5, color=muted)
    ax_c.set_xlabel("Batch mean PCE (%, PopulationStatistic)", fontsize=7.4, color=sub)
    ax_c.set_ylabel("Champion PCE (%)", fontsize=7.4, color=sub)
    ax_c.set_title("Champion inflation & reproducibility", loc="left", fontsize=8.3, color=ink, pad=6)
    clean(ax_c)
    ax_c.text(-0.18, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=ink)

    # Panel d: Stability attribution stratified by link_status
    stab = datasets.get("stability_attribution") or []
    style_map = {
        "explicit_device_link": ("D", amber, amber, "Explicit champion device"),
        "explicit_family_link": ("o", teal, teal, "Same family (SI/main)"),
        "stability_specimen_only": ("o", "white", muted, "Separate specimen"),
        "not_reported": ("s", "white", line, "Unattributed"),
    }
    if stab:
        for lstat, (mk, fc, ec, lbl) in style_map.items():
            sub_s = [r for r in stab if r["link_status"] == lstat]
            if not sub_s:
                continue
            ax_d.scatter(
                [float(r["champion_pce"]) for r in sub_s],
                [float(r["duration_hours"]) for r in sub_s],
                s=24 if mk == "D" else 18,
                marker=mk,
                facecolors=fc,
                edgecolors=ec,
                lw=0.9,
                alpha=0.85,
                label=f"{lbl} (n={len(sub_s)})",
            )
        ax_d.set_yscale("log")
        ax_d.legend(loc="lower left", frameon=False, fontsize=6.4, handletextpad=0.3)
    else:
        ax_d.text(0.5, 0.5, "No stability tracks with duration", transform=ax_d.transAxes, ha="center", va="center", fontsize=7.5, color=muted)
    ax_d.set_xlabel("Champion PCE (%)", fontsize=7.4, color=sub)
    ax_d.set_ylabel(r"Stability duration / $T_{80}$ (h, log scale)", fontsize=7.4, color=sub)
    ax_d.set_title("Stability attribution (link_status + SI)", loc="left", fontsize=8.3, color=ink, pad=6)
    clean(ax_d)
    ax_d.text(-0.18, 1.08, "d", transform=ax_d.transAxes, fontsize=10.5, fontweight="bold", color=ink)
    _ = Line2D

    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        out = output_dir / f"fig5_pv_insights.{ext}"
        fig.savefig(out, dpi=300 if ext == "png" else None, bbox_inches="tight", facecolor="white")
        written.append(out)
    plt.close(fig)
    return written


def _extract_year(paper_id: str, metadata_years: dict[str, int]) -> int | None:
    if paper_id in metadata_years:
        return metadata_years[paper_id]
    m = re.search(r"(20[12]\d)", paper_id)
    return int(m.group(1)) if m else None


def _area_cm2(rv: dict[str, Any]) -> float | None:
    name = _norm(str(rv.get("name") or ""))
    if "area" not in name:
        return None
    val = _to_float(rv.get("value_number"))
    if val is None:
        val = _to_float(rv.get("raw_value"))
    if val is None or val <= 0:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    if "mm" in unit:
        return val / 100.0
    if "m2" in _norm(unit) and "cm" not in unit and "mm" not in unit:
        return val * 10000.0
    return val


def _temp_c(rv: dict[str, Any]) -> float | None:
    name = _norm(str(rv.get("name") or ""))
    if "temp" not in name and "anneal" not in name:
        return None
    val = _to_float(rv.get("value_number"))
    if val is None:
        val = _to_float(rv.get("raw_value"))
    if val is None:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    if "k" in unit and "c" not in unit and val > 200:
        return val - 273.15
    return val if 20.0 <= val <= 600.0 else None


def _minutes_from_value(rv: dict[str, Any]) -> float | None:
    name = _norm(str(rv.get("name") or ""))
    if not any(k in name for k in ("time", "duration")):
        return None
    val = _to_float(rv.get("value_number"))
    if val is None:
        val = _to_float(rv.get("raw_value"))
    if val is None or val <= 0:
        return None
    unit = str(rv.get("unit") or rv.get("raw_value") or "").casefold()
    if "h" in unit or "hour" in unit:
        return val * 60.0
    if "s" in unit and "min" not in unit:
        return val / 60.0
    return val


def _classify_isos(text: str) -> str:
    low = text.casefold()
    if "isos-d-2" in low or "isos-d-3" in low or ("85" in low and ("rh" in low or "humidity" in low or "damp" in low)):
        return "ISOS-D-2/3 (heat/RH)"
    if "isos-l-2" in low or "isos-l-3" in low or (("mpp" in low or "illumination" in low or "sun" in low) and any(t in low for t in ("65", "85", "60", "55", "elevated"))):
        return "ISOS-L-2/3 (light+heat)"
    if "isos-l-1" in low or "mpp" in low or "1 sun" in low or "1-sun" in low or "illumination" in low or "light" in low:
        return "ISOS-L-1 (1-sun MPP)"
    return "ISOS-D-1 (dark/shelf)"


def extract_scientific_extended_datasets(
    studies_dir: Path,
    output_dir: Path,
    *,
    metadata_csv: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Extract corpus-level PV physics datasets powering Extended Data Figs. 7-9."""

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata_years: dict[str, int] = {}
    if metadata_csv is not None and metadata_csv.is_file():
        with metadata_csv.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                doi = str(row.get("doi") or "").replace("https://doi.org/", "").replace("/", "--").strip()
                yr = _to_float(row.get("publication_year") or row.get("year"))
                if doi and yr is not None:
                    metadata_years[doi] = int(yr)

    pv_phys_rows: list[dict[str, Any]] = []
    tandem_rows: list[dict[str, Any]] = []
    area_rows: list[dict[str, Any]] = []
    anneal_rows: list[dict[str, Any]] = []
    isos_rows: list[dict[str, Any]] = []

    for paper_id, path in discover_study_jsons(studies_dir):
        try:
            study = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(study, dict):
            continue

        year = _extract_year(paper_id, metadata_years)
        families = {str(f.get("family_id")): f for f in (study.get("device_families") or []) if isinstance(f, dict)}
        devices = {str(d.get("device_id")): d for d in (study.get("individual_devices") or []) if isinstance(d, dict)}

        dev_metrics: dict[str, dict[str, float]] = defaultdict(dict)
        dev_certified: dict[str, bool] = defaultdict(bool)
        dev_area: dict[str, float] = {}
        fam_best_pce: dict[str, float] = {}

        for obs in study.get("performance_observations") or []:
            if not isinstance(obs, dict) or not obs.get("device_id"):
                continue
            did = str(obs["device_id"])
            if str(obs.get("measurement_type") or "") == "certified_measurement":
                dev_certified[did] = True
            for k, v in _extract_metrics(obs.get("metrics") or []).items():
                dev_metrics[did][k] = max(dev_metrics[did].get(k, -1.0), v)
            for cond in obs.get("measurement_conditions") or []:
                if isinstance(cond, dict):
                    ar = _area_cm2(cond)
                    if ar is not None and did not in dev_area:
                        dev_area[did] = ar

        for did, d in devices.items():
            for prop in d.get("reported_properties") or []:
                if isinstance(prop, dict):
                    ar = _area_cm2(prop)
                    if ar is not None and did not in dev_area:
                        dev_area[did] = ar
            fid = str(d.get("family_id") or "")
            pce = dev_metrics[did].get("PCE")
            if fid and pce is not None:
                fam_best_pce[fid] = max(fam_best_pce.get(fid, -1.0), pce)
            if did in dev_area and pce is not None:
                area_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": did,
                        "active_area_cm2": round(dev_area[did], 4),
                        "champion_pce": round(pce, 4),
                        "is_certified": int(dev_certified[did]),
                    }
                )

        # Family-level bandgap, SAM/FA flags, tandem subcell pairs, annealing corridors
        fam_egs: dict[str, list[float]] = defaultdict(list)
        for fid, fam in families.items():
            layers = fam.get("layers") or []
            layer_text = " ".join(str(ly.get("material") or "") + " " + str(ly.get("material_form") or "") for ly in layers if isinstance(ly, dict)).casefold()
            has_sam = int(any(k in layer_text for k in ("self_assembled_monolayer", "pacz", "sam")))
            formulas: list[str] = []
            for ab in fam.get("absorbers") or []:
                if not isinstance(ab, dict):
                    continue
                if isinstance(ab.get("formula"), dict):
                    formulas.append(str(ab["formula"].get("raw_value") or ""))
                for prop in ab.get("properties") or []:
                    if not isinstance(prop, dict):
                        continue
                    pname = _norm(str(prop.get("name") or ""))
                    if "bandgap" in pname or pname == "eg":
                        eg_v = _to_float(prop.get("value_number") if prop.get("value_number") is not None else prop.get("raw_value"))
                        if eg_v is not None and 0.8 <= eg_v <= 3.0:
                            fam_egs[fid].append(eg_v)
            f_txt = " ".join(formulas)
            is_fa = int("fa" in f_txt.casefold())
            chem_cls = "Inorganic Cs" if ("cs" in f_txt.casefold() and "fa" not in f_txt.casefold() and "ma" not in f_txt.casefold()) else ("FA-rich" if is_fa else "MAPbI3 / other")

            # Layer-scoped tandem pair if >= 2 distinct bandgaps
            unique_egs = sorted(set(round(e, 3) for e in fam_egs[fid]))
            if len(unique_egs) >= 2 and fid in fam_best_pce:
                tandem_rows.append(
                    {
                        "paper_id": paper_id,
                        "family_id": fid,
                        "eg_bottom_ev": unique_egs[0],
                        "eg_top_ev": unique_egs[-1],
                        "champion_pce": round(fam_best_pce[fid], 4),
                    }
                )

            # Annealing corridor from ordered ProcessingStep records
            for step in fam.get("processing_steps") or []:
                if not isinstance(step, dict):
                    continue
                op = str(step.get("operation") or "").casefold()
                if "anneal" not in op and "heat" not in op and "bake" not in op:
                    continue
                temp_v: float | None = None
                dur_v: float | None = None
                for cond in step.get("conditions") or []:
                    if not isinstance(cond, dict):
                        continue
                    if temp_v is None:
                        temp_v = _temp_c(cond)
                    if dur_v is None:
                        dur_v = _minutes_from_value(cond)
                if temp_v is not None and dur_v is not None:
                    anneal_rows.append(
                        {
                            "paper_id": paper_id,
                            "family_id": fid,
                            "chemistry_class": chem_cls,
                            "temp_c": round(temp_v, 1),
                            "duration_min": round(dur_v, 2),
                            "champion_pce": round(fam_best_pce[fid], 4) if fid in fam_best_pce else "",
                        }
                    )

            # Device-level Voc deficit & FF rows for ED Fig. 7
            fam_eg = unique_egs[0] if len(unique_egs) == 1 else None
            for did, d in devices.items():
                if str(d.get("family_id") or "") != fid:
                    continue
                m = dev_metrics[did]
                if not m:
                    continue
                voc = m.get("Voc")
                deficit = round(fam_eg - voc, 4) if (fam_eg is not None and voc is not None) else ""
                pv_phys_rows.append(
                    {
                        "paper_id": paper_id,
                        "year": year or "",
                        "polarity": str(fam.get("polarity") or "not_reported"),
                        "has_sam": has_sam,
                        "is_fa_rich": is_fa,
                        "bandgap_ev": fam_eg if fam_eg is not None else "",
                        "voc_v": round(voc, 4) if voc is not None else "",
                        "voc_deficit_v": deficit,
                        "ff_pct": round(m["FF"], 2) if "FF" in m else "",
                        "pce_pct": round(m["PCE"], 2) if "PCE" in m else "",
                    }
                )

        # ISOS stability protocol stratification for ED Fig. 9c
        for st in study.get("stability_tests") or []:
            if not isinstance(st, dict):
                continue
            cond_txt = " ".join(
                str(c.get("name") or "") + " " + str(c.get("raw_value") or "")
                for c in (st.get("conditions") or [])
                if isinstance(c, dict)
            )
            best_t: float | None = None
            for ck in st.get("checkpoints") or []:
                if not isinstance(ck, dict):
                    continue
                t_hr = _hours_from_value(ck.get("time"))
                if t_hr is not None:
                    best_t = max(best_t or 0.0, t_hr)
            if best_t is not None:
                fid = str(st.get("family_id") or "")
                isos_rows.append(
                    {
                        "paper_id": paper_id,
                        "test_id": str(st.get("test_id") or ""),
                        "isos_regime": _classify_isos(cond_txt),
                        "encapsulated": int("encap" in cond_txt.casefold() and "unencap" not in cond_txt.casefold()),
                        "duration_hours": round(best_t, 2),
                        "champion_pce": round(fam_best_pce[fid], 4) if fid in fam_best_pce else "",
                    }
                )

    ext_datasets = {
        "pv_bandgap_voc_ff": pv_phys_rows,
        "tandem_subcell_pairs": tandem_rows,
        "active_area_scaling": area_rows,
        "annealing_corridors": anneal_rows,
        "isos_stability_regimes": isos_rows,
    }
    for name, rows in ext_datasets.items():
        if not rows:
            continue
        with (output_dir / f"{name}.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    return ext_datasets


def plot_scientific_ed_figs(
    datasets: dict[str, list[dict[str, Any]]],
    ext_datasets: dict[str, list[dict[str, Any]]],
    output_dir: Path,
) -> list[Path]:
    """Render scientific Extended Data Figs. 7, 8, and 9 from real extracted v2 tables."""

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
    blue, teal, amber, plum = "#1d5685", "#26798e", "#c47424", "#66548c"
    written: list[Path] = []
    rng = np.random.default_rng(29)

    def clean(ax, left=True):
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(left)
        ax.tick_params(colors=sub, width=0.7, length=3.0)

    def save_fig(fig, stem: str):
        for ext in ("pdf", "png", "svg"):
            p = output_dir / f"{stem}.{ext}"
            fig.savefig(p, dpi=300 if ext == "png" else None, bbox_inches="tight", facecolor="white")
            written.append(p)
        plt.close(fig)

    # ED Fig. 7: Field evolution, Voltage deficit vs Eg, and FF headroom
    phys = ext_datasets.get("pv_bandgap_voc_ff") or []
    if phys:
        fig, (ax_a, ax_b, ax_c) = plt.subplots(1, 3, figsize=(10.0, 3.4))
        fig.subplots_adjust(wspace=0.40, top=0.84, bottom=0.19, left=0.06, right=0.98)

        by_yr: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for r in phys:
            if r["year"] != "":
                by_yr[int(r["year"])].append(r)
        yrs = sorted(by_yr)
        if len(yrs) >= 2:
            pin_s = [100.0 * sum(1 for r in by_yr[y] if r["polarity"] == "p-i-n") / len(by_yr[y]) for y in yrs]
            sam_s = [100.0 * sum(int(r["has_sam"]) for r in by_yr[y]) / len(by_yr[y]) for y in yrs]
            fa_s = [100.0 * sum(int(r["is_fa_rich"]) for r in by_yr[y]) / len(by_yr[y]) for y in yrs]
            ax_a.plot(yrs, fa_s, color=teal, lw=1.6, marker="o", ms=3.5, label="FA-rich")
            ax_a.plot(yrs, pin_s, color=blue, lw=1.6, marker="o", ms=3.5, label="p-i-n")
            ax_a.plot(yrs, sam_s, color=amber, lw=1.6, marker="D", ms=3.5, label="SAM HTL")
            ax_a.legend(loc="upper left", frameon=False, fontsize=6.4)
        else:
            ax_a.text(0.5, 0.5, "Needs >=2 publication years", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_a.set_xlabel("Publication year", fontsize=7.3, color=sub)
        ax_a.set_ylabel("Share of devices (%)", fontsize=7.3, color=sub)
        ax_a.set_title("Architecture & SAM shift", loc="left", fontsize=8.1, color=ink, pad=6)
        clean(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=ink)

        def_rows = [r for r in phys if r["bandgap_ev"] != "" and r["voc_deficit_v"] != ""]
        if def_rows:
            eg_g = np.linspace(1.2, 1.85, 50)
            ax_b.plot(eg_g, 0.065 * eg_g + 0.185, color=ink, ls="--", lw=0.9, label="SQ floor")
            for pol, col in (("p-i-n", blue), ("n-i-p", muted)):
                sub_r = [r for r in def_rows if r["polarity"] == pol]
                if sub_r:
                    ax_b.scatter([float(r["bandgap_ev"]) for r in sub_r], [float(r["voc_deficit_v"]) for r in sub_r], s=18, color=col, alpha=0.75, label=pol)
            ax_b.legend(loc="upper left", frameon=False, fontsize=6.4)
        else:
            ax_b.text(0.5, 0.5, "No bandgap+Voc pairs", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_b.set_xlabel(r"Bandgap $E_{\mathrm{g}}$ (eV)", fontsize=7.3, color=sub)
        ax_b.set_ylabel(r"$E_{\mathrm{g}}/q - V_{\mathrm{oc}}$ (V)", fontsize=7.3, color=sub)
        ax_b.set_title("Voltage-deficit convergence", loc="left", fontsize=8.1, color=ink, pad=6)
        clean(ax_b)
        ax_b.text(-0.18, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=ink)

        ff_groups = [
            ("p-i-n", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] == "p-i-n"], blue),
            ("n-i-p", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] == "n-i-p"], muted),
            ("Other", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] not in {"p-i-n", "n-i-p"}], plum),
        ]
        present_ff = [(lbl, vs, col) for lbl, vs, col in ff_groups if vs]
        if present_ff:
            for i, (_lbl, vs, col) in enumerate(present_ff):
                arr = np.asarray(vs, dtype=float)
                ax_c.scatter(arr, i + rng.uniform(-0.14, 0.14, len(arr)), s=12, color=col, alpha=0.45)
                q25, med, q75 = np.percentile(arr, [25, 50, 75])
                ax_c.hlines(i, q25, q75, color=col, lw=2.0)
                ax_c.scatter(med, i, s=34, color=col)
            ax_c.set_yticks(np.arange(len(present_ff)))
            ax_c.set_yticklabels([x[0] for x in present_ff], fontsize=7.2, color=ink)
            ax_c.set_ylim(len(present_ff) - 0.45, -0.55)
        ax_c.set_xlabel("Fill factor FF (%)", fontsize=7.3, color=sub)
        ax_c.set_title("FF headroom by polarity", loc="left", fontsize=8.1, color=ink, pad=6)
        clean(ax_c, left=False)
        ax_c.tick_params(axis="y", length=0)
        ax_c.text(-0.28, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=ink)
        save_fig(fig, "ed_fig7_pv_physics")

    # ED Fig. 8: Layer-scoped tandems & Active-area scaling
    tandems = ext_datasets.get("tandem_subcell_pairs") or []
    areas = ext_datasets.get("active_area_scaling") or []
    if tandems or areas:
        fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(8.8, 3.5))
        fig.subplots_adjust(wspace=0.38, top=0.84, bottom=0.19, left=0.08, right=0.97)
        if tandems:
            ax_a.scatter([float(r["eg_bottom_ev"]) for r in tandems], [float(r["eg_top_ev"]) for r in tandems], s=26, color=blue, alpha=0.82)
        else:
            ax_a.text(0.5, 0.5, "No multi-absorber tandems in slice", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_a.set_xlabel(r"Bottom-subcell $E_{\mathrm{g}}$ (eV)", fontsize=7.4, color=sub)
        ax_a.set_ylabel(r"Top-subcell $E_{\mathrm{g}}$ (eV)", fontsize=7.4, color=sub)
        ax_a.set_title("Scoped tandem subcell pairs", loc="left", fontsize=8.2, color=ink, pad=6)
        clean(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=ink)

        if areas:
            lab_a = [r for r in areas if not int(r["is_certified"])]
            cert_a = [r for r in areas if int(r["is_certified"])]
            if lab_a:
                ax_b.scatter([float(r["active_area_cm2"]) for r in lab_a], [float(r["champion_pce"]) for r in lab_a], s=18, color=muted, alpha=0.58, label="Lab JV")
            if cert_a:
                ax_b.scatter([float(r["active_area_cm2"]) for r in cert_a], [float(r["champion_pce"]) for r in cert_a], s=30, marker="D", color=blue, label="Certified")
            ax_b.set_xscale("log")
            ax_b.legend(loc="upper right", frameon=False, fontsize=6.5)
        else:
            ax_b.text(0.5, 0.5, "No active-area records", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_b.set_xlabel(r"Active area (cm$^2$, log scale)", fontsize=7.4, color=sub)
        ax_b.set_ylabel("Champion PCE (%)", fontsize=7.4, color=sub)
        ax_b.set_title("Active-area scaling penalty", loc="left", fontsize=8.2, color=ink, pad=6)
        clean(ax_b)
        ax_b.text(-0.18, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=ink)
        save_fig(fig, "ed_fig8_tandems_and_area")

    # ED Fig. 9: Annealing corridors & ISOS stability stratification
    anneals = ext_datasets.get("annealing_corridors") or []
    isos = ext_datasets.get("isos_stability_regimes") or []
    if anneals or isos:
        fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(9.0, 3.5))
        fig.subplots_adjust(wspace=0.48, top=0.84, bottom=0.19, left=0.08, right=0.97)
        if anneals:
            for cls, col in (("FA-rich", blue), ("MAPbI3 / other", muted), ("Inorganic Cs", amber)):
                sub_a = [r for r in anneals if r["chemistry_class"] == cls]
                if sub_a:
                    ax_a.scatter([float(r["duration_min"]) for r in sub_a], [float(r["temp_c"]) for r in sub_a], s=20, color=col, alpha=0.75, label=cls)
            ax_a.set_xscale("log")
            ax_a.legend(loc="upper right", frameon=False, fontsize=6.4)
        else:
            ax_a.text(0.5, 0.5, "No annealing temp+duration steps", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_a.set_xlabel("Annealing duration (min, log)", fontsize=7.4, color=sub)
        ax_a.set_ylabel(r"Annealing temperature ($^{\circ}$C)", fontsize=7.4, color=sub)
        ax_a.set_title("Ordered SI annealing corridors", loc="left", fontsize=8.2, color=ink, pad=6)
        clean(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=ink)

        if isos:
            regimes = ["ISOS-D-1 (dark/shelf)", "ISOS-L-1 (1-sun MPP)", "ISOS-L-2/3 (light+heat)", "ISOS-D-2/3 (heat/RH)"]
            rcols = [muted, blue, teal, amber]
            present_r = [(r, c, [float(x["duration_hours"]) for x in isos if x["isos_regime"] == r]) for r, c in zip(regimes, rcols, strict=True)]
            present_r = [x for x in present_r if x[2]]
            for i, (_r, col, vals) in enumerate(present_r):
                arr = np.asarray(vals, dtype=float)
                ax_b.scatter(arr, i + rng.uniform(-0.14, 0.14, len(arr)), s=13, color=col, alpha=0.45)
                q25, med, q75 = np.percentile(arr, [25, 50, 75])
                ax_b.hlines(i, q25, q75, color=col, lw=2.1)
                ax_b.scatter(med, i, s=36, color=col)
            ax_b.set_xscale("log")
            ax_b.set_yticks(np.arange(len(present_r)))
            ax_b.set_yticklabels([x[0] for x in present_r], fontsize=6.8, color=ink)
            ax_b.set_ylim(len(present_r) - 0.45, -0.55)
        else:
            ax_b.text(0.5, 0.5, "No ISOS stability tracks", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=muted)
        ax_b.set_xlabel(r"Stability duration / $T_{80}$ (h, log)", fontsize=7.4, color=sub)
        ax_b.set_title("ISOS stress-regime stratification", loc="left", fontsize=8.2, color=ink, pad=6)
        clean(ax_b, left=False)
        ax_b.tick_params(axis="y", length=0)
        ax_b.text(-0.40, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=ink)
        save_fig(fig, "ed_fig9_process_and_isos")
        _ = line

    return written


app = cyclopts.App(
    name="perla-pv-insights",
    help="Extract relational PV insights and render Fig. 5 + scientific ED Figs. 7-9 from v2 JSONs.",
)


@app.default
def main(
    studies_dir: Path = Path("data/study_extraction/ground_truth/v2/dev"),
    output_dir: Path = Path("experiments/benchmark/pv_insights"),
    *,
    metadata_csv: Path | None = None,
    render_figure: bool = True,
) -> None:
    datasets = extract_pv_insights(studies_dir, output_dir)
    ext_datasets = extract_scientific_extended_datasets(
        studies_dir, output_dir, metadata_csv=metadata_csv
    )
    summary = {
        **{k: len(v) for k, v in datasets.items()},
        **{k: len(v) for k, v in ext_datasets.items()},
    }
    print(json.dumps(summary, indent=2))
    if render_figure:
        written = plot_fig5_pv_insights(datasets, output_dir)
        written.extend(plot_scientific_ed_figs(datasets, ext_datasets, output_dir))
        for p in written:
            print(f"  - {p}")


if __name__ == "__main__":
    app()
