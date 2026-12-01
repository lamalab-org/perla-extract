"""Publication figures styled with ``lamalab-org/lama-aesthetics``.

Uses ``lama_aesthetics.get_style("main")`` (CMU Sans Serif, Tufte-style open
frames, inward ticks, frameless legends, and the native LamaLab color cycle),
column-width constants (``ONE_COL_WIDTH`` / ``TWO_COL_WIDTH``), ``range_frame``,
and ``ylabel_top`` across four multi-panel Nature Energy figures:

- **Fig. 1**: Side-by-side 4-group Precision & Recall polar radar charts.
- **Fig. 2**: Per-paper violin + strip distributions of core-fact macro F1 and
  paired Δ macro F1 with shaded non-inferiority margin.
- **Fig. 3**: Cost–Quality Pareto frontier + lossless structural back-matter
  distillation reduction.
- **Fig. 4**: Strict vs. value-recovery F1, error-mode decomposition, and
  OCR/unit canonicalization audit.

Install plotting extras via ``pip install -e '.[analysis]'`` (or ``uv sync --extra analysis``).
"""

from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path
from typing import Any

GROUP_ORDER: tuple[str, ...] = (
    "performance",
    "material_device_identity",
    "processing",
    "stability",
)
GROUP_LABELS: dict[str, str] = {
    "performance": "Performance",
    "material_device_identity": "Material &\nDevice",
    "processing": "Processing",
    "stability": "Stability",
}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _flt(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _style_palette(plt: Any) -> list[str]:
    """Read the active color cycle configured by ``lama_aesthetics.get_style``."""

    colors = plt.rcParams["axes.prop_cycle"].by_key().get("color", [])
    return list(colors) or [
        "#1f77b4",
        "#ff7f0e",
        "#2ca02c",
        "#d62728",
        "#9467bd",
        "#7f7f7f",
    ]


def _arm_color(palette: list[str], index: int) -> str:
    return palette[index % len(palette)]


def _panel_label(ax: Any, letter: str, *, x: float = -0.10, y: float = 1.07) -> None:
    ax.text(
        x,
        y,
        letter,
        transform=ax.transAxes,
        fontsize=10.5,
        fontweight="bold",
        va="bottom",
        ha="left",
    )


def _save_all(fig: Any, out_dir: Path, stem: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        path = out_dir / f"{stem}.{ext}"
        fig.savefig(path, bbox_inches="tight", dpi=300)
        written.append(path)
    return written


def plot_fig1_radar(
    radar_csv: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """Fig. 1: Side-by-side 4-group Precision & Recall radar charts."""

    rows = _read_csv(radar_csv)
    palette = _style_palette(plt)
    arms_order: list[tuple[str, str]] = []
    by_arm: dict[str, dict[str, dict[str, str]]] = {}
    for row in rows:
        arm_id = row["arm_id"]
        if arm_id not in by_arm:
            arms_order.append((arm_id, row["arm_label"]))
            by_arm[arm_id] = {}
        by_arm[arm_id][row["group"]] = row

    angles = np.linspace(0, 2 * np.pi, len(GROUP_ORDER), endpoint=False).tolist()
    angles_closed = angles + [angles[0]]
    labels = [GROUP_LABELS[g] for g in GROUP_ORDER]

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.0))
    fig, axes = plt.subplots(
        1, 2, figsize=(width, width * 0.52), subplot_kw={"projection": "polar"}
    )
    fig.subplots_adjust(wspace=0.38, bottom=0.24, top=0.86)

    for panel_idx, (metric_col, title, letter) in enumerate(
        (("micro_precision", "Precision", "a"), ("micro_recall", "Recall", "b"))
    ):
        ax = axes[panel_idx]
        ax.set_theta_offset(np.pi / 2)
        ax.set_theta_direction(-1)
        ax.set_ylim(0.0, 1.05)
        ax.set_yticks([0.25, 0.5, 0.75, 1.0])
        ax.set_yticklabels(["", "0.5", "", "1.0"], fontsize=7.5)
        ax.set_rlabel_position(45)
        ax.set_xticks(angles)
        ax.set_xticklabels(labels)
        ax.tick_params(axis="x", pad=8)
        ax.grid(True, alpha=0.35, linewidth=0.6)
        ax.spines["polar"].set_linewidth(0.75)
        ax.set_title(title, pad=16, fontweight="bold")
        _panel_label(ax, letter, x=-0.16, y=1.10)

        for arm_idx, (arm_id, arm_label) in enumerate(arms_order):
            vals = [_flt(by_arm[arm_id][g].get(metric_col)) or 0.0 for g in GROUP_ORDER]
            vals_closed = vals + [vals[0]]
            color = _arm_color(palette, arm_idx)
            ax.plot(
                angles_closed,
                vals_closed,
                color=color,
                linewidth=1.5,
                marker="o",
                markersize=4.0,
                label=arm_label,
                zorder=3 + arm_idx,
            )
            ax.fill(angles_closed, vals_closed, color=color, alpha=0.06, zorder=2)

    handles, legend_labels = axes[0].get_legend_handles_labels()
    fig.legend(
        handles,
        legend_labels,
        loc="lower center",
        ncol=min(3, len(arms_order)),
        frameon=False,
        bbox_to_anchor=(0.5, 0.01),
    )
    written = _save_all(fig, out_dir, "fig1_radar_precision_recall")
    plt.close(fig)
    return written


def plot_fig2_distributions(
    arm_summary_csv: Path,
    per_paper_csv: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
    margin_f1: float = 0.015,
) -> list[Path]:
    """Fig. 2: Per-paper violin + strip F1 and paired ΔF1 with LamaLab range frames."""

    arm_rows = _read_csv(arm_summary_csv)
    paper_rows = _read_csv(per_paper_csv)
    palette = _style_palette(plt)
    arms = [(r["arm_id"], r["arm_label"]) for r in arm_rows]
    summary_by_id = {r["arm_id"]: r for r in arm_rows}

    f1_by_arm: dict[str, list[float]] = {aid: [] for aid, _ in arms}
    delta_by_arm: dict[str, list[float]] = {aid: [] for aid, _ in arms}
    for row in paper_rows:
        aid = row["arm_id"]
        if (val := _flt(row.get("core_macro_f1"))) is not None:
            f1_by_arm[aid].append(val)
        if (dval := _flt(row.get("delta_core_macro_f1"))) is not None:
            delta_by_arm[aid].append(dval)

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.0))
    fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(width, width * 0.48))
    fig.subplots_adjust(wspace=0.34, bottom=0.28, top=0.86)
    rng = np.random.default_rng(42)

    all_f1: list[float] = []
    positions = np.arange(len(arms))
    for idx, (arm_id, _) in enumerate(arms):
        vals = np.array(f1_by_arm[arm_id], dtype=float)
        all_f1.extend(vals.tolist())
        color = _arm_color(palette, idx)
        if len(vals) >= 2 and float(np.std(vals)) > 1e-6:
            vp = ax_a.violinplot(
                [vals],
                positions=[idx],
                widths=0.60,
                showmeans=False,
                showmedians=False,
                showextrema=False,
            )
            for body in vp["bodies"]:
                body.set_facecolor(color)
                body.set_edgecolor(color)
                body.set_alpha(0.24)
                body.set_linewidth(0.8)
        jitter = rng.uniform(-0.13, 0.13, size=len(vals))
        ax_a.scatter(
            np.full(len(vals), idx) + jitter,
            vals,
            s=13,
            color=color,
            alpha=0.78,
            zorder=4,
        )
        if len(vals):
            ax_a.hlines(
                float(np.mean(vals)),
                idx - 0.22,
                idx + 0.22,
                color="#111111",
                lw=1.6,
                zorder=5,
            )
    ax_a.set_xticks(positions)
    ax_a.set_xticklabels(
        [lbl.replace(" (", "\n(") for _, lbl in arms], rotation=24, ha="right"
    )
    if all_f1:
        lama.range_frame(ax_a, positions, np.array(all_f1))
    lama.ylabel_top("Core-fact macro F1", ax=ax_a)
    _panel_label(ax_a, "a")

    non_base = [
        (aid, lbl) for aid, lbl in arms if summary_by_id[aid]["is_baseline"] != "True"
    ]
    ax_b.axhspan(
        -margin_f1,
        0.0,
        color="#2ca02c",
        alpha=0.10,
        zorder=1,
        label=f"NI margin (−{margin_f1:.3f})",
    )
    ax_b.axhline(0.0, color="#444444", linestyle="--", linewidth=0.85, zorder=2)
    ax_b.axhline(-margin_f1, color="#2ca02c", linestyle=":", linewidth=0.95, zorder=2)

    all_deltas: list[float] = [-margin_f1, 0.0]
    for pos, (arm_id, _) in enumerate(non_base):
        orig_idx = [aid for aid, _ in arms].index(arm_id)
        color = _arm_color(palette, orig_idx)
        diffs = np.array(delta_by_arm[arm_id], dtype=float)
        all_deltas.extend(diffs.tolist())
        if len(diffs) >= 2 and float(np.std(diffs)) > 1e-6:
            vp = ax_b.violinplot(
                [diffs],
                positions=[pos],
                widths=0.56,
                showmeans=False,
                showmedians=False,
                showextrema=False,
            )
            for body in vp["bodies"]:
                body.set_facecolor(color)
                body.set_edgecolor(color)
                body.set_alpha(0.22)
                body.set_linewidth(0.8)
        jitter = rng.uniform(-0.12, 0.12, size=len(diffs))
        ax_b.scatter(
            np.full(len(diffs), pos) + jitter,
            diffs,
            s=13,
            color=color,
            alpha=0.75,
            zorder=4,
        )
        srow = summary_by_id[arm_id]
        dmean = _flt(srow.get("delta_macro_f1"))
        ci_lo = _flt(srow.get("delta_macro_f1_ci95_lower"))
        ci_hi = _flt(srow.get("delta_macro_f1_ci95_upper"))
        if dmean is not None and ci_lo is not None and ci_hi is not None:
            all_deltas.extend([ci_lo, ci_hi])
            ax_b.errorbar(
                pos,
                dmean,
                yerr=[[max(0.0, dmean - ci_lo)], [max(0.0, ci_hi - dmean)]],
                fmt="o",
                color="#111111",
                markersize=3.8,
                elinewidth=1.3,
                capsize=2.5,
                zorder=6,
            )

    non_base_pos = np.arange(len(non_base))
    ax_b.set_xticks(non_base_pos)
    ax_b.set_xticklabels(
        [lbl.replace(" (", "\n(") for _, lbl in non_base], rotation=24, ha="right"
    )
    if len(non_base_pos):
        lama.range_frame(ax_b, non_base_pos, np.array(all_deltas))
    lama.ylabel_top("Paired Δ macro F1", ax=ax_b)
    ax_b.legend(loc="lower left", frameon=False)
    _panel_label(ax_b, "b")

    written = _save_all(fig, out_dir, "fig2_per_paper_distributions")
    plt.close(fig)
    return written


def plot_fig3_pareto_and_distillation(
    arm_summary_csv: Path,
    distillation_csv: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
    margin_f1: float = 0.015,
) -> list[Path]:
    """Fig. 3: Cost–Quality Pareto frontier + empirical back-matter distillation."""

    arm_rows = _read_csv(arm_summary_csv)
    distill_rows = _read_csv(distillation_csv)
    palette = _style_palette(plt)

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.0))
    fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(width, width * 0.45))
    fig.subplots_adjust(wspace=0.36, bottom=0.18, top=0.86)

    base_f1 = next(
        (_flt(r["core_macro_f1"]) for r in arm_rows if r["is_baseline"] == "True"),
        None,
    )
    if base_f1 is not None:
        ax_a.axhspan(
            base_f1 - margin_f1,
            base_f1 + 0.004,
            color="#2ca02c",
            alpha=0.10,
            zorder=1,
            label=f"NI band (≥ {base_f1 - margin_f1:.3f})",
        )
        ax_a.axhline(base_f1, color="#555555", linestyle="--", linewidth=0.8, zorder=2)

    pareto_pts: list[tuple[float, float]] = []
    for idx, row in enumerate(arm_rows):
        cost = _flt(row.get("mean_cost_usd"))
        f1 = _flt(row.get("core_macro_f1"))
        if cost is None or f1 is None:
            continue
        ci_lo = _flt(row.get("core_macro_f1_ci95_lower"))
        ci_hi = _flt(row.get("core_macro_f1_ci95_upper"))
        color = _arm_color(palette, idx)
        is_pareto = row.get("pareto_optimal") == "True"
        marker = "D" if row.get("is_baseline") == "True" else ("o" if is_pareto else "s")
        yerr = (
            [[max(0.0, f1 - ci_lo)], [max(0.0, ci_hi - f1)]]
            if (ci_lo is not None and ci_hi is not None)
            else None
        )
        ax_a.errorbar(
            cost,
            f1,
            yerr=yerr,
            fmt=marker,
            color=color,
            markersize=5.6 if is_pareto else 4.6,
            elinewidth=1.0,
            capsize=2.2,
            label=row["arm_label"],
            zorder=5,
        )
        if is_pareto:
            pareto_pts.append((cost, f1))

    if len(pareto_pts) >= 2:
        pareto_pts.sort(key=lambda item: item[0])
        ax_a.plot(
            [p[0] for p in pareto_pts],
            [p[1] for p in pareto_pts],
            color="#333333",
            linestyle="-.",
            linewidth=0.95,
            alpha=0.75,
            zorder=3,
        )

    ax_a.set_xscale("log")
    ax_a.set_xlabel("Cost per paper / USD")
    lama.ylabel_top("Core-fact macro F1", ax=ax_a)
    ax_a.legend(loc="lower right", frameon=False, fontsize=6.5)
    _panel_label(ax_a, "a")

    y_pos = np.arange(len(distill_rows))
    reductions = np.array(
        [_flt(r["character_reduction_pct"]) or 0.0 for r in distill_rows], dtype=float
    )
    bars = ax_b.barh(
        y_pos,
        reductions,
        height=0.60,
        color=_arm_color(palette, 2),
        alpha=0.85,
        zorder=3,
    )
    for bar, row in zip(bars, distill_rows):
        val = bar.get_width()
        tok = int(row["approx_tokens_saved"])
        ax_b.text(
            val + 0.9,
            bar.get_y() + bar.get_height() / 2.0,
            f"{val:.1f}% (−{tok:,} tok)",
            va="center",
            ha="left",
            fontsize=7.2,
        )
    ax_b.set_yticks(y_pos)
    ax_b.set_yticklabels([r["document_id"][:12] for r in distill_rows])
    ax_b.invert_yaxis()
    ax_b.set_xlabel("Character reduction / %")
    ax_b.set_xlim(
        0, max(float(np.max(reductions)) if len(reductions) else 50.0, 50.0) * 1.42
    )
    lama.ylabel_top("Paper", ax=ax_b)
    _panel_label(ax_b, "b")

    written = _save_all(fig, out_dir, "fig3_pareto_and_distillation")
    plt.close(fig)
    return written


def plot_fig4_scorer_and_errors(
    arm_summary_csv: Path,
    error_decomp_csv: Path,
    scorer_audit_csv: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """Fig. 4: Strict vs. Recovery F1, Error decomposition, and Unit/OCR audit."""

    arm_rows = _read_csv(arm_summary_csv)
    err_rows = _read_csv(error_decomp_csv)
    audit_rows = _read_csv(scorer_audit_csv)
    palette = _style_palette(plt)

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.0)) * 1.25
    fig, (ax_a, ax_b, ax_c) = plt.subplots(1, 3, figsize=(width, width * 0.34))
    fig.subplots_adjust(wspace=0.38, bottom=0.28, top=0.84)

    x = np.arange(len(arm_rows))
    bw = 0.34
    strict_vals = [_flt(r["core_macro_f1"]) or 0.0 for r in arm_rows]
    rec_vals = [_flt(r["recovery_macro_f1"]) or 0.0 for r in arm_rows]
    ax_a.bar(
        x - bw / 2,
        strict_vals,
        bw,
        label="Strict core-fact",
        color=_arm_color(palette, 0),
    )
    ax_a.bar(
        x + bw / 2,
        rec_vals,
        bw,
        label="Value recovery",
        color=_arm_color(palette, 2),
    )
    ax_a.set_xticks(x)
    ax_a.set_xticklabels(
        [r["arm_id"].replace("_", "\n") for r in arm_rows], rotation=24, ha="right"
    )
    ax_a.set_ylim(0.0, 1.04)
    lama.ylabel_top("Macro F1", ax=ax_a)
    ax_a.legend(loc="lower left", frameon=False, fontsize=6.8)
    _panel_label(ax_a, "a")

    y = np.arange(len(err_rows))
    m_arr, a_arr, u_arr = [], [], []
    for row in err_rows:
        t = max(1, int(row["truth_facts"]))
        m_arr.append(int(row["strict_matched"]) / t * 100.0)
        a_arr.append(int(row["attribution_only_errors"]) / t * 100.0)
        u_arr.append(int(row["missing_or_value_errors"]) / t * 100.0)
    m_np, a_np, u_np = map(np.array, (m_arr, a_arr, u_arr))
    ax_b.barh(
        y, m_np, height=0.56, label="Strict matched", color=_arm_color(palette, 0)
    )
    ax_b.barh(
        y,
        a_np,
        left=m_np,
        height=0.56,
        label="Attribution error",
        color=_arm_color(palette, 1),
    )
    ax_b.barh(
        y,
        u_np,
        left=m_np + a_np,
        height=0.56,
        label="Omission / value error",
        color=_arm_color(palette, 3),
    )
    ax_b.set_yticks(y)
    ax_b.set_yticklabels([r["arm_id"].replace("_", " ") for r in err_rows])
    ax_b.invert_yaxis()
    ax_b.set_xlabel("Share of reference facts / %")
    ax_b.set_xlim(0, 100)
    ax_b.legend(loc="lower left", frameon=False, fontsize=6.5)
    _panel_label(ax_b, "b")

    audit_filtered = [
        r for r in audit_rows if r.get("cohort", "human_test_15") == "human_test_15"
    ] or audit_rows
    labels_map = {
        "pint_canonical_unit_coverage": "Pint canonical\nunits",
        "jv_physics_clean_rate": "J–V physics\nclean rate",
        "jv_swap_detection_rate": "J–V swap\ndetection",
    }
    cx = np.arange(len(audit_filtered))
    bar_w = 0.34
    before = [_flt(r["before_pct"]) or 0.0 for r in audit_filtered]
    after = [_flt(r["after_pct"]) or 0.0 for r in audit_filtered]
    ax_c.bar(cx - bar_w / 2, before, bar_w, label="Baseline", color="#8c8c8c")
    ax_c.bar(
        cx + bar_w / 2,
        after,
        bar_w,
        label="With OCR & physics",
        color=_arm_color(palette, 2),
    )
    for i, (a_val, row) in enumerate(zip(after, audit_filtered)):
        delta_n = int(row["delta_count"])
        if delta_n > 0:
            ax_c.text(
                i + bar_w / 2,
                a_val + 1.0,
                f"+{delta_n}",
                ha="center",
                va="bottom",
                fontsize=7.2,
                fontweight="bold",
            )
    ax_c.set_xticks(cx)
    ax_c.set_xticklabels(
        [labels_map.get(r["metric"], r["metric"]) for r in audit_filtered]
    )
    ax_c.set_ylim(0, 108)
    lama.ylabel_top("Coverage / %", ax=ax_c)
    ax_c.legend(loc="lower right", frameon=False, fontsize=6.8)
    _panel_label(ax_c, "c")

    written = _save_all(fig, out_dir, "fig4_scorer_and_error_diagnostics")
    plt.close(fig)
    return written


def generate_all_figures(
    data_dir: Path,
    output_dir: Path,
    *,
    arms_dir: Path | None = None,
    style: str = "main",
    margin_f1: float = 0.015,
) -> list[Path]:
    """Render all four Nature Energy figures using ``lama-aesthetics``."""

    try:
        import lama_aesthetics
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            "matplotlib and lama-aesthetics are required; install with "
            "`pip install -e '.[analysis]'`."
        ) from exc

    lama_aesthetics.get_style(style)
    resolved_arms = arms_dir if arms_dir is not None else data_dir
    required = resolved_arms / "arm_summary.csv"
    if not required.exists():
        raise FileNotFoundError(
            f"Missing {required}. Run `campaign.py analyze` on scored live extraction "
            "runs before rendering multi-arm model comparison figures."
        )
    written: list[Path] = []
    written.extend(
        plot_fig1_radar(
            resolved_arms / "group_radar_metrics.csv",
            output_dir,
            plt=plt,
            np=np,
            lama=lama_aesthetics,
        )
    )
    written.extend(
        plot_fig2_distributions(
            resolved_arms / "arm_summary.csv",
            resolved_arms / "per_paper_scores.csv",
            output_dir,
            plt=plt,
            np=np,
            lama=lama_aesthetics,
            margin_f1=margin_f1,
        )
    )
    written.extend(
        plot_fig3_pareto_and_distillation(
            resolved_arms / "arm_summary.csv",
            data_dir / "distillation_study.csv",
            output_dir,
            plt=plt,
            np=np,
            lama=lama_aesthetics,
            margin_f1=margin_f1,
        )
    )
    written.extend(
        plot_fig4_scorer_and_errors(
            resolved_arms / "arm_summary.csv",
            resolved_arms / "error_decomposition.csv",
            data_dir / "scorer_upgrade_audit.csv",
            output_dir,
            plt=plt,
            np=np,
            lama=lama_aesthetics,
        )
    )
    return written


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render LamaLab-styled Nature Energy figures from live Source Data CSVs."
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("experiments/nature_energy/data"),
        help="Directory holding distillation_study.csv and scorer_upgrade_audit.csv.",
    )
    parser.add_argument(
        "--arms-dir",
        type=Path,
        default=None,
        help="Directory written by `campaign.py analyze` (arm_summary.csv, group_radar_metrics.csv, etc.).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("experiments/nature_energy/figures"),
    )
    parser.add_argument(
        "--style",
        choices=("main", "presentation", "dark"),
        default="main",
        help="lama-aesthetics style sheet to apply.",
    )
    parser.add_argument("--margin-f1", type=float, default=0.015)
    args = parser.parse_args()
    written = generate_all_figures(
        args.data_dir,
        args.output_dir,
        arms_dir=args.arms_dir,
        style=args.style,
        margin_f1=args.margin_f1,
    )
    print(f"Wrote {len(written)} figure files to {args.output_dir}")


if __name__ == "__main__":
    main()
