"""Extended Data benchmark figures (ED Figs. 2, 4, 5a, 5b, and 6)."""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _plot_helpers import (  # noqa: E402
    ALERT,
    AMBER,
    HAIRLINE,
    INK,
    MUTED,
    NI_FILL,
    STAGE_ORDER,
    STAGE_PALETTE,
    SUBINK,
    _clean_spines,
    _flt,
    _panel_label,
    _read_csv,
    _save_all,
    _spread_label_ys,
    _style_palette,
)


def plot_ed_fig1_per_paper_and_complexity(
    arm_summary_csv: Path,
    per_paper_csv: Path,
    complexity_csv: Path | None,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """ED Fig. 1: Horizontal per-paper dot-strip + complexity-stratified slope chart."""

    arm_rows = _read_csv(arm_summary_csv)
    paper_rows = _read_csv(per_paper_csv)
    palette = _style_palette(plt)
    accent = palette[0]

    tier_by_paper: dict[str, str] = {}
    if complexity_csv is not None and complexity_csv.is_file():
        for row in _read_csv(complexity_csv):
            tier_by_paper[row["paper_id"]] = row.get("complexity_tier", "moderate")

    tiers_present = [
        t for t in ("simple", "moderate", "complex") if t in set(tier_by_paper.values())
    ]
    has_complexity = len(tiers_present) >= 2

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    height = max(3.0, 0.44 * len(arm_rows) + 1.0)
    if has_complexity:
        fig, (ax_a, ax_b) = plt.subplots(
            1, 2, figsize=(width * 1.15, height), gridspec_kw={"width_ratios": [1.05, 1.12]}
        )
        fig.subplots_adjust(wspace=0.44, bottom=0.18, top=0.86)
    else:
        fig, ax_a = plt.subplots(figsize=(width * 0.78, height))
        ax_b = None

    sorted_arms = sorted(
        arm_rows,
        key=lambda r: -(
            v if (v := _flt(r.get("core_macro_f1"))) is not None else -1.0
        ),
    )
    f1_by_arm: dict[str, list[float]] = defaultdict(list)
    all_paper_vals: list[float] = []
    for row in paper_rows:
        if (val := _flt(row.get("core_macro_f1"))) is not None:
            f1_by_arm[row["arm_id"]].append(val)
            all_paper_vals.append(val)

    x_lo = 0.50 if (all_paper_vals and min(all_paper_vals) >= 0.55) else (
        0.25 if (all_paper_vals and min(all_paper_vals) >= 0.30) else 0.0
    )
    x_ticks = [t for t in (0.0, 0.25, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0) if t >= x_lo]

    rng = np.random.default_rng(42)
    y_a = np.arange(len(sorted_arms), dtype=float)
    for idx, row in enumerate(sorted_arms):
        aid = row["arm_id"]
        vals = np.array(f1_by_arm[aid], dtype=float)
        is_focal = row.get("is_baseline") == "True" or row.get("pareto_optimal") == "True"
        color = accent if row.get("is_baseline") == "True" else (INK if is_focal else MUTED)
        if len(vals):
            jitter = rng.uniform(-0.14, 0.14, size=len(vals))
            ax_a.scatter(
                vals,
                np.full(len(vals), idx) + jitter,
                s=14,
                color=color,
                alpha=0.42,
                zorder=3,
            )
            mean_v = float(np.mean(vals))
            ci_lo = _flt(row.get("core_macro_f1_ci95_lower"))
            ci_hi = _flt(row.get("core_macro_f1_ci95_upper"))
            if ci_lo is not None and ci_hi is not None:
                ax_a.hlines(idx, ci_lo, ci_hi, color=color, lw=1.9, zorder=4)
            ax_a.scatter(mean_v, idx, s=36, color=color, zorder=5)
            ax_a.text(
                1.015,
                idx,
                f"{mean_v:.3f}",
                va="center",
                ha="left",
                fontsize=7.4,
                color=color,
                fontweight="bold" if is_focal else "normal",
            )
    ax_a.set_yticks(y_a)
    ax_a.set_yticklabels([r["arm_label"] for r in sorted_arms], fontsize=7.8, color=INK)
    ax_a.set_ylim(len(sorted_arms) - 0.45, -0.55)
    ax_a.set_xlim(x_lo, 1.11)
    ax_a.set_xticks(x_ticks)
    ax_a.set_xlabel("Per-paper core-fact macro F1 (mean & 95% CI)", fontsize=7.9, color=SUBINK)
    ax_a.set_title("Per-paper distribution", loc="left", fontsize=8.4, color=SUBINK, pad=8)
    ax_a.grid(axis="x", color=HAIRLINE, lw=0.5, alpha=0.6)
    _clean_spines(ax_a, keep_left=False, keep_bottom=True)
    ax_a.tick_params(axis="y", length=0)
    _panel_label(ax_a, "a", x=-0.30, y=1.06)

    # Panel b: Complexity-stratified slope chart with full untruncated endpoint labels
    if ax_b is not None:
        xs = np.arange(len(tiers_present), dtype=float)
        endpoints: list[tuple[float, str, str, bool]] = []
        all_y: list[float] = []
        for row in sorted_arms:
            aid = row["arm_id"]
            by_tier: dict[str, list[float]] = defaultdict(list)
            for pr in paper_rows:
                if pr["arm_id"] != aid:
                    continue
                t = tier_by_paper.get(pr["paper_id"])
                val = _flt(pr.get("core_macro_f1"))
                if t in tiers_present and val is not None:
                    by_tier[t].append(val)
            ys = [
                (sum(by_tier[t]) / len(by_tier[t])) if by_tier[t] else math.nan
                for t in tiers_present
            ]
            finite_ys = [y for y in ys if math.isfinite(y)]
            if not finite_ys:
                continue
            all_y.extend(finite_ys)
            is_focal = row.get("is_baseline") == "True" or row.get("pareto_optimal") == "True"
            color = accent if row.get("is_baseline") == "True" else (INK if is_focal else MUTED)
            ax_b.plot(
                xs,
                ys,
                color=color,
                lw=1.8 if is_focal else 1.05,
                marker="o",
                markersize=4.2 if is_focal else 3.0,
                alpha=0.95 if is_focal else 0.68,
                zorder=5 if is_focal else 3,
            )
            if math.isfinite(ys[-1]):
                endpoints.append((ys[-1], row["arm_label"], color, is_focal))
        if all_y:
            lo_y = min(all_y)
            hi_y = max(all_y)
            span = max(hi_y - lo_y, 0.08)
            ax_b.set_ylim(lo_y - span * 0.14, hi_y + span * 0.14)
            placed = _spread_label_ys(
                [e[0] for e in endpoints],
                min_gap=span * 0.11,
                lo=lo_y - span * 0.08,
                hi=hi_y + span * 0.10,
            )
            for (end_y, lbl, color, is_focal), ly in zip(endpoints, placed):
                ax_b.annotate(
                    lbl,
                    xy=(xs[-1], end_y),
                    xytext=(xs[-1] + 0.14, ly),
                    va="center",
                    ha="left",
                    fontsize=6.9,
                    color=color,
                    fontweight="bold" if is_focal else "normal",
                    arrowprops=(
                        {"arrowstyle": "-", "color": HAIRLINE, "lw": 0.6}
                        if abs(ly - end_y) > span * 0.025
                        else None
                    ),
                )
        ax_b.set_xticks(xs)
        ax_b.set_xticklabels([t.capitalize() for t in tiers_present], fontsize=8.2, color=INK)
        ax_b.set_xlim(-0.15, xs[-1] + 1.85)
        ax_b.set_title("Mean macro F1 by complexity", loc="left", fontsize=8.4, color=SUBINK, pad=8)
        ax_b.set_xlabel("Paper complexity tier (reference facts)", fontsize=7.9, color=SUBINK)
        _clean_spines(ax_b)
        _panel_label(ax_b, "b", x=-0.16, y=1.06)

    written = _save_all(fig, out_dir, "ed_fig4_per_paper_and_complexity")
    plt.close(fig)
    return written


def plot_ed_fig2_errors_and_grounding(
    arm_summary_csv: Path,
    error_decomp_csv: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """ED Fig. 2: 3-way error decomposition + extra-fact & citation-verification rates."""

    from matplotlib.patches import Patch

    arm_rows = _read_csv(arm_summary_csv)
    err_rows = _read_csv(error_decomp_csv)
    summary_by_id = {r["arm_id"]: r for r in arm_rows}
    palette = _style_palette(plt)
    accent = palette[0]

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    height = max(3.0, 0.44 * len(err_rows) + 1.05)
    fig, (ax_a, ax_b) = plt.subplots(
        1, 2, figsize=(width * 1.08, height), gridspec_kw={"width_ratios": [1.35, 1.0]}
    )
    fig.subplots_adjust(wspace=0.38, bottom=0.18, top=0.82)

    y = np.arange(len(err_rows), dtype=float)
    labels: list[str] = []
    m_arr, a_arr, u_arr = [], [], []
    for row in err_rows:
        aid = row["arm_id"]
        labels.append(summary_by_id.get(aid, {}).get("arm_label", aid))
        t = max(1, int(row["truth_facts"]))
        m_arr.append(int(row["strict_matched"]) / t * 100.0)
        a_arr.append(int(row["attribution_only_errors"]) / t * 100.0)
        u_arr.append(int(row["missing_or_value_errors"]) / t * 100.0)
    m_np, a_np, u_np = map(np.array, (m_arr, a_arr, u_arr))

    ax_a.barh(y, m_np, height=0.52, color=accent, alpha=0.88)
    ax_a.barh(y, a_np, left=m_np, height=0.52, color=AMBER, alpha=0.86)
    ax_a.barh(y, u_np, left=m_np + a_np, height=0.52, color=HAIRLINE, alpha=0.95)
    for idx in range(len(err_rows)):
        if m_np[idx] >= 12.0:
            ax_a.text(
                m_np[idx] / 2.0,
                idx,
                f"{m_np[idx]:.0f}%",
                va="center",
                ha="center",
                fontsize=7.2,
                color="white",
                fontweight="bold",
            )
        if u_np[idx] >= 12.0:
            ax_a.text(
                m_np[idx] + a_np[idx] + u_np[idx] / 2.0,
                idx,
                f"{u_np[idx]:.0f}%",
                va="center",
                ha="center",
                fontsize=7.1,
                color=SUBINK,
            )
    ax_a.set_yticks(y)
    ax_a.set_yticklabels(labels, fontsize=7.8, color=INK)
    ax_a.set_ylim(len(err_rows) - 0.45, -0.55)
    ax_a.set_xlim(0.0, 100.0)
    ax_a.set_xlabel("Share of reference facts (%)", fontsize=7.9, color=SUBINK)
    ax_a.legend(
        handles=[
            Patch(facecolor=accent, alpha=0.88, label="Strict match"),
            Patch(facecolor=AMBER, alpha=0.86, label="Attribution error"),
            Patch(facecolor=HAIRLINE, alpha=0.95, label="Omission / value"),
        ],
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        ncol=3,
        frameon=False,
        fontsize=7.2,
        handlelength=1.0,
        columnspacing=1.0,
    )
    _clean_spines(ax_a, keep_left=False, keep_bottom=True)
    ax_a.tick_params(axis="y", length=0)
    _panel_label(ax_a, "a", x=-0.30, y=1.08)

    # Panel b: Extra-fact (over-extraction) rate & citation-verification rate
    for idx, row in enumerate(err_rows):
        aid = row["arm_id"]
        srow = summary_by_id.get(aid, {})
        pred_n = max(1, int(row["predicted_facts"]))
        extra_pct = int(row["extra_predictions"]) / pred_n * 100.0
        ver_rate = _flt(srow.get("mean_verified_rate"))

        ax_b.hlines(idx - 0.14, 0.0, extra_pct, color=ALERT, lw=2.2, alpha=0.82)
        ax_b.scatter(extra_pct, idx - 0.14, s=26, color=ALERT, zorder=5)
        ax_b.text(
            extra_pct + 3.2,
            idx - 0.14,
            f"{extra_pct:.0f}%" + (" unmatched" if idx == 0 else ""),
            va="center",
            ha="left",
            fontsize=7.0,
            color=ALERT if idx == 0 else SUBINK,
            fontweight="bold" if idx == 0 else "normal",
        )
        if ver_rate is not None:
            vpct = ver_rate * 100.0
            ax_b.hlines(idx + 0.14, 0.0, vpct, color=accent, lw=2.2, alpha=0.82)
            ax_b.scatter(vpct, idx + 0.14, s=26, color=accent, zorder=5)
            ax_b.text(
                vpct + 3.2,
                idx + 0.14,
                f"{vpct:.0f}%" + (" verified" if idx == 0 else ""),
                va="center",
                ha="left",
                fontsize=7.0,
                color=accent if idx == 0 else SUBINK,
                fontweight="bold" if idx == 0 else "normal",
            )

    ax_b.set_yticks(y)
    ax_b.set_yticklabels(["" for _ in err_rows])
    ax_b.set_ylim(len(err_rows) - 0.45, -0.55)
    ax_b.set_xlim(0.0, 142.0)
    ax_b.set_xticks([0, 25, 50, 75, 100])
    ax_b.set_xlabel("Rate (%)", fontsize=7.9, color=SUBINK)
    ax_b.set_title("Unmatched predictions (1 - prec.) vs. verified", loc="left", fontsize=7.8, color=SUBINK, pad=10)
    _clean_spines(ax_b, keep_left=False, keep_bottom=True)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.10, y=1.08)

    written = _save_all(fig, out_dir, "ed_fig5a_errors_and_grounding")
    plt.close(fig)
    return written


def plot_ed_fig3_stage_efficiency(
    stage_csv: Path,
    distill_csv: Path | None,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """ED Fig. 3: Horizontal stacked per-stage cost and latency breakdown."""

    rows = _read_csv(stage_csv)
    if not rows:
        return []

    arms_order: list[tuple[str, str]] = []
    seen_arms: set[str] = set()
    stages_seen: set[str] = set()
    cost_map: dict[tuple[str, str], float] = {}
    sec_map: dict[tuple[str, str], float] = {}
    for r in rows:
        aid = r["arm_id"]
        if aid not in seen_arms:
            seen_arms.add(aid)
            arms_order.append((aid, r["arm_label"]))
        st = r["stage"]
        stages_seen.add(st)
        cost_map[(aid, st)] = _flt(r.get("mean_cost_usd")) or 0.0
        sec_map[(aid, st)] = _flt(r.get("mean_elapsed_seconds")) or 0.0

    stages = [s for s in STAGE_ORDER if s in stages_seen] + sorted(
        stages_seen - set(STAGE_ORDER)
    )
    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    height = max(3.0, 0.44 * len(arms_order) + 1.15)
    fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(width * 1.06, height))
    fig.subplots_adjust(wspace=0.34, bottom=0.22, top=0.82)

    y = np.arange(len(arms_order), dtype=float)
    left_c = np.zeros(len(arms_order), dtype=float)
    left_s = np.zeros(len(arms_order), dtype=float)

    for s_idx, st in enumerate(stages):
        color = STAGE_PALETTE[s_idx % len(STAGE_PALETTE)]
        c_vals = np.array([cost_map.get((aid, st), 0.0) for aid, _ in arms_order])
        s_vals = np.array([sec_map.get((aid, st), 0.0) for aid, _ in arms_order])
        if float(np.sum(c_vals)) > 0:
            ax_a.barh(y, c_vals, left=left_c, height=0.52, color=color, alpha=0.90, label=st)
            left_c += c_vals
        if float(np.sum(s_vals)) > 0:
            ax_b.barh(y, s_vals, left=left_s, height=0.52, color=color, alpha=0.90, label=st)
            left_s += s_vals

    max_c = max(float(np.max(left_c)) if len(left_c) else 1.0, 1e-4)
    max_s = max(float(np.max(left_s)) if len(left_s) else 1.0, 1e-4)
    for idx in range(len(arms_order)):
        ax_a.text(
            left_c[idx] + max_c * 0.025,
            idx,
            f"${left_c[idx]:.2f}",
            va="center",
            ha="left",
            fontsize=7.4,
            color=SUBINK,
        )
        ax_b.text(
            left_s[idx] + max_s * 0.025,
            idx,
            f"{left_s[idx]:.0f} s",
            va="center",
            ha="left",
            fontsize=7.4,
            color=SUBINK,
        )

    ax_a.set_yticks(y)
    ax_a.set_yticklabels([lbl for _, lbl in arms_order], fontsize=7.8, color=INK)
    ax_a.set_ylim(len(arms_order) - 0.45, -0.55)
    ax_a.set_xlim(0.0, max_c * 1.26)
    ax_a.set_xlabel("Mean cost per paper (USD)", fontsize=7.9, color=SUBINK)
    _clean_spines(ax_a, keep_left=False, keep_bottom=True)
    ax_a.tick_params(axis="y", length=0)
    _panel_label(ax_a, "a", x=-0.30, y=1.08)

    ax_b.set_yticks(y)
    ax_b.set_yticklabels(["" for _ in arms_order])
    ax_b.set_ylim(len(arms_order) - 0.45, -0.55)
    ax_b.set_xlim(0.0, max_s * 1.26)
    ax_b.set_xlabel("Mean wall-clock time per paper (s)", fontsize=7.9, color=SUBINK)
    _clean_spines(ax_b, keep_left=False, keep_bottom=True)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.10, y=1.08)

    # Union legend handles across both cost and latency axes so no zero-time/zero-cost stage is dropped
    seen_leg: dict[str, Any] = {}
    for axis in (ax_a, ax_b):
        h_list, l_list = axis.get_legend_handles_labels()
        for handle, lbl in zip(h_list, l_list, strict=True):
            if lbl not in seen_leg:
                seen_leg[lbl] = handle
    handles = list(seen_leg.values())
    stage_labels = list(seen_leg.keys())
    if handles:
        fig.legend(
            handles,
            stage_labels,
            loc="upper center",
            ncol=min(len(handles), 6),
            frameon=False,
            fontsize=7.4,
            handlelength=1.1,
            bbox_to_anchor=(0.54, 0.96),
        )

    if distill_csv is not None and distill_csv.is_file():
        d_rows = _read_csv(distill_csv)
        pcts = [_flt(r.get("character_reduction_pct")) for r in d_rows]
        pcts_clean = [p for p in pcts if p is not None]
        if pcts_clean:
            med_red = float(np.median(pcts_clean))
            fig.text(
                0.50,
                0.03,
                f"Back-matter distillation: median {med_red:.1f}% character reduction across {len(pcts_clean)} runs",
                ha="center",
                va="bottom",
                fontsize=7.3,
                color=MUTED,
            )

    written = _save_all(fig, out_dir, "ed_fig5b_stage_efficiency")
    plt.close(fig)
    return written


def plot_ed_fig6_ab_telemetry_and_bias(
    overview_json: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
    filtered_overview_json: Path | None = None,
) -> list[Path]:
    """ED Fig. 6: Blinded /compare vote-time telemetry, fast-click sensitivity & position bias."""

    payload = json.loads(overview_json.read_text(encoding="utf-8"))
    pos_bias = payload.get("position_bias") or {}
    totals = payload.get("totals") or {}
    leaderboard = payload.get("leaderboard") or []
    filtered_payload = (
        json.loads(filtered_overview_json.read_text(encoding="utf-8"))
        if (filtered_overview_json is not None and filtered_overview_json.is_file())
        else None
    )

    palette = _style_palette(plt)
    accent = palette[0]
    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    fig, (ax_a, ax_b, ax_c) = plt.subplots(1, 3, figsize=(width * 1.25, 3.2))
    fig.subplots_adjust(wspace=0.46, top=0.80, bottom=0.20, left=0.07, right=0.98)

    # Panel a: Vote decision-time telemetry (raw durations if exported, else summary bars)
    durations = [
        float(v)
        for v in (payload.get("vote_durations_seconds") or [])
        if _flt(v) is not None and float(v) > 0
    ]
    if durations:
        bins = np.logspace(np.log10(max(min(durations), 1.0)), np.log10(max(max(durations), 30.0)), 18)
        ax_a.hist(durations, bins=bins, color=accent, alpha=0.72, edgecolor="white", lw=0.4)
        ax_a.axvline(15.0, color=ALERT, ls="--", lw=1.0)
        ax_a.set_xscale("log")
        ax_a.set_xlabel("Decision time per vote (s, log)", fontsize=7.4, color=SUBINK)
        ax_a.set_ylabel("Votes", fontsize=7.4, color=SUBINK)
    else:
        n_total = int(totals.get("raw_total_votes") or totals.get("total_votes") or 0)
        n_fast = int(totals.get("fast_votes_under_15s") or totals.get("fast_clicks_under_15s") or 0)
        n_valid = max(n_total - n_fast, 0)
        ax_a.bar([0, 1], [n_valid, n_fast], width=0.52, color=[accent, ALERT], alpha=0.85)
        ax_a.set_xticks([0, 1])
        ax_a.set_xticklabels([r"$\geq$15 s", "<15 s"], fontsize=7.5)
        ax_a.set_ylabel("Votes", fontsize=7.4, color=SUBINK)
        for idx, count in enumerate((n_valid, n_fast)):
            ax_a.text(idx, count + max(n_total * 0.03, 0.3), str(count), ha="center", va="bottom", fontsize=7.2, color=INK)
    ax_a.set_title("Decision-time telemetry", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_a)
    _panel_label(ax_a, "a", x=-0.20, y=1.08)

    # Panel b: Bradley-Terry rating sensitivity (All votes vs >=15s filtered if supplied)
    if leaderboard:
        names = [
            str(r.get("model") or r.get("display_name") or r.get("model_id") or "")
            for r in leaderboard
        ]
        bt_all = [
            float(
                r.get("bradley_terry")
                if r.get("bradley_terry") is not None
                else r.get("bt_rating", 1000.0)
            )
            for r in leaderboard
        ]
        filt_map = (
            {
                str(r.get("model") or r.get("model_id") or r.get("display_name") or ""): float(
                    r.get("bradley_terry")
                    if r.get("bradley_terry") is not None
                    else r.get("bt_rating", 1000.0)
                )
                for r in (filtered_payload.get("leaderboard") or [])
            }
            if filtered_payload is not None
            else {}
        )
        yb = np.arange(len(names), dtype=float)
        ax_b.axvline(1000.0, color=HAIRLINE, ls="--", lw=0.8)
        for idx, (row, rating) in enumerate(zip(leaderboard, bt_all, strict=True)):
            key = str(row.get("model") or row.get("model_id") or row.get("display_name") or "")
            ax_b.scatter(rating, idx, s=34, color=MUTED if filt_map else accent, zorder=4, label="All votes" if idx == 0 else None)
            if key in filt_map:
                ax_b.plot([rating, filt_map[key]], [idx, idx], color=HAIRLINE, lw=1.4, zorder=3)
                ax_b.scatter(filt_map[key], idx, s=34, color=accent, zorder=5, label=r"$\geq$15 s only" if idx == 0 else None)
        ax_b.set_yticks(yb)
        ax_b.set_yticklabels(names, fontsize=7.2, color=INK)
        ax_b.set_ylim(len(names) - 0.45, -0.55)
        if filt_map:
            ax_b.legend(loc="lower right", frameon=False, fontsize=6.6)
    ax_b.set_xlabel("Bradley-Terry rating", fontsize=7.4, color=SUBINK)
    ax_b.set_title("Fast-click sensitivity", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_b, keep_left=False)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.34, y=1.08)

    # Panel c: A-vs-B position-bias check (Wilson 95% CI + exact binomial p)
    rows_c: list[tuple[str, float, float, float, float | None, str]] = []
    for lbl, pb, col in (
        ("All votes", pos_bias, MUTED if filtered_payload else accent),
        (r"$\geq$15 s only", (filtered_payload or {}).get("position_bias") or {}, accent),
    ):
        rate = _flt(pb.get("a_rate") if pb.get("a_rate") is not None else pb.get("a_win_rate"))
        if rate is None:
            continue
        ci_pair = pb.get("a_rate_ci")
        if isinstance(ci_pair, (list, tuple)) and len(ci_pair) == 2:
            lo, hi = _flt(ci_pair[0]), _flt(ci_pair[1])
        else:
            lo = _flt(pb.get("a_win_rate_ci95_lower"))
            hi = _flt(pb.get("a_win_rate_ci95_upper"))
        pval = _flt(pb.get("binomial_p") if pb.get("binomial_p") is not None else pb.get("binomial_p_value"))
        rows_c.append(
            (
                lbl,
                rate * 100.0,
                (lo * 100.0) if lo is not None else rate * 100.0,
                (hi * 100.0) if hi is not None else rate * 100.0,
                pval,
                col,
            )
        )
    ax_c.axvline(50.0, color=SUBINK, ls="--", lw=0.9, zorder=1)
    if rows_c:
        for idx, (lbl, pt, lo, hi, pval, col) in enumerate(rows_c):
            ax_c.hlines(idx, lo, hi, color=col, lw=2.2, zorder=3)
            ax_c.scatter(pt, idx, s=46, color=col, zorder=4)
            ptxt = f"\n(p={pval:.2f})" if pval is not None else ""
            ax_c.text(hi + 1.5, idx, f"{pt:.1f}%{ptxt}", va="center", ha="left", fontsize=6.6, color=col, fontweight="bold")
        ax_c.set_yticks(np.arange(len(rows_c)))
        ax_c.set_yticklabels([r[0] for r in rows_c], fontsize=7.2, color=INK)
        ax_c.set_ylim(len(rows_c) - 0.35, -0.65)
    ax_c.set_xlim(28, 76)
    ax_c.set_xlabel("Left-panel (A) selection rate (%)", fontsize=7.4, color=SUBINK)
    ax_c.set_title("A-vs-B position-bias check", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_c, keep_left=False)
    ax_c.tick_params(axis="y", length=0)
    _panel_label(ax_c, "c", x=-0.26, y=1.08)

    written = _save_all(fig, out_dir, "ed_fig6_ab_telemetry_and_bias")
    plt.close(fig)
    return written


def plot_ed_fig2_teacher_and_repeatability(
    out_dir: Path,
    *,
    primary_ofat_csv: Path | None = None,
    alt_ofat_csv: Path | None = None,
    repeatability_scores_csv: Path | None = None,
    teacher_calibration_csv: Path | None = None,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """ED Fig. 2: Teacher proxy calibration, 2nd-family invariance & 10x3 repeatability."""

    palette = _style_palette(plt)
    accent = palette[0]
    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    fig, (ax_a, ax_b, ax_c) = plt.subplots(1, 3, figsize=(width * 1.28, 3.3))
    fig.subplots_adjust(wspace=0.44, top=0.80, bottom=0.20, left=0.07, right=0.98)

    # Panel a: Teacher-proxy calibration scatter (teacher F1 vs. Human+LLM gold F1)
    if teacher_calibration_csv is not None and teacher_calibration_csv.is_file():
        cal_rows = _read_csv(teacher_calibration_csv)
        xs = [_flt(r.get("teacher_f1")) for r in cal_rows]
        ys = [_flt(r.get("gold_f1")) for r in cal_rows]
        pts = [
            (x, y, str(r.get("arm_label") or r.get("arm_id") or ""))
            for r, x, y in zip(cal_rows, xs, ys, strict=True)
            if x is not None and y is not None
        ]
        if pts:
            ax_a.scatter([p[0] for p in pts], [p[1] for p in pts], s=36, color=accent, zorder=4)
            for x, y, lbl in pts:
                ax_a.annotate(lbl, xy=(x, y), xytext=(4, 4), textcoords="offset points", fontsize=6.4, color=INK)
            if len(pts) >= 2:
                xarr = np.asarray([p[0] for p in pts])
                yarr = np.asarray([p[1] for p in pts])
                if float(np.ptp(xarr)) > 1e-12:
                    coef = np.polyfit(xarr, yarr, 1)
                    grid = np.linspace(xarr.min() - 0.01, xarr.max() + 0.01, 40)
                    ax_a.plot(grid, np.polyval(coef, grid), color=HAIRLINE, ls="--", lw=1.0)
    else:
        ax_a.text(0.5, 0.5, "Supply --teacher-calibration-csv", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
    ax_a.set_xlabel("Agreement vs. frontier teacher (F1)", fontsize=7.3, color=SUBINK)
    ax_a.set_ylabel("True F1 vs. Human+LLM gold", fontsize=7.3, color=SUBINK)
    ax_a.set_title("Teacher proxy calibration", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_a)
    _panel_label(ax_a, "a", x=-0.22, y=1.08)

    # Panel b: Cross-family teacher invariance (paired ΔF1 under primary vs 2nd teacher)
    if (
        primary_ofat_csv is not None
        and primary_ofat_csv.is_file()
        and alt_ofat_csv is not None
        and alt_ofat_csv.is_file()
    ):
        p_rows = {r["arm_id"]: r for r in _read_csv(primary_ofat_csv) if r.get("is_baseline") != "True"}
        a_rows = {r["arm_id"]: r for r in _read_csv(alt_ofat_csv) if r.get("is_baseline") != "True"}
        shared = [aid for aid in p_rows if aid in a_rows]
        ax_b.axvline(0.0, color=HAIRLINE, ls="--", lw=0.8)
        for idx, aid in enumerate(shared):
            dp = _flt(p_rows[aid].get("delta_macro_f1"))
            da = _flt(a_rows[aid].get("delta_macro_f1"))
            if dp is None or da is None:
                continue
            ax_b.plot([dp, da], [idx, idx], color=HAIRLINE, lw=1.5)
            ax_b.scatter(dp, idx, s=34, color=accent, zorder=5, label="Primary teacher" if idx == 0 else None)
            ax_b.scatter(da, idx, s=32, marker="D", color=AMBER, zorder=5, label="2nd-family teacher" if idx == 0 else None)
        if shared:
            ax_b.set_yticks(np.arange(len(shared)))
            ax_b.set_yticklabels([p_rows[a]["arm_label"] for a in shared], fontsize=7.2, color=INK)
            ax_b.set_ylim(len(shared) - 0.45, -0.55)
            ax_b.legend(loc="lower left", frameon=False, fontsize=6.5)
    else:
        ax_b.text(0.5, 0.5, "Supply --alt-ofat-arms-dir", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
    ax_b.set_xlabel(r"Paired $\Delta$ F1 across teachers", fontsize=7.3, color=SUBINK)
    ax_b.set_title("Teacher-family invariance", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_b, keep_left=False)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.28, y=1.08)

    # Panel c: 1-way random-effects ANOVA variance decomposition (single arm, >=2 repeats/paper)
    if repeatability_scores_csv is not None and repeatability_scores_csv.is_file():
        rep_rows = _read_csv(repeatability_scores_csv)
        # Filter to a single arm so cross-arm variation never masquerades as run-to-run noise
        arm_ids_rep = sorted({str(r.get("arm_id") or "") for r in rep_rows if r.get("arm_id")})
        target_arm = arm_ids_rep[0] if arm_ids_rep else None
        by_paper: dict[str, list[float]] = defaultdict(list)
        for r in rep_rows:
            if target_arm is not None and str(r.get("arm_id") or "") != target_arm:
                continue
            v = _flt(r.get("core_macro_f1"))
            if v is not None:
                by_paper[str(r.get("paper_id") or "")].append(v)
        groups = [vs for vs in by_paper.values() if len(vs) >= 2]
        if len(groups) >= 2:
            # 1-way random-effects ANOVA (unbiased within-paper MS_w and between-paper MS_b)
            n_total = sum(len(g) for g in groups)
            k_papers = len(groups)
            grand_mean = sum(sum(g) for g in groups) / n_total
            ss_within = sum(sum((x - float(np.mean(g))) ** 2 for x in g) for g in groups)
            ss_between = sum(len(g) * (float(np.mean(g)) - grand_mean) ** 2 for g in groups)
            ms_within = ss_within / max(n_total - k_papers, 1)
            ms_between = ss_between / max(k_papers - 1, 1)
            n0 = (n_total - sum(len(g) ** 2 for g in groups) / n_total) / max(k_papers - 1, 1)
            run_sd = math.sqrt(max(ms_within, 0.0))
            between_sd = math.sqrt(max((ms_between - ms_within) / max(n0, 1.0), 0.0))
            comps = ["Paper-to-paper\nSD (random-eff.)", "Run-to-run LLM\nSD (within-paper)"]
            vals = [between_sd, run_sd]
            cols = [MUTED, NI_FILL]
            yc = np.arange(len(comps))
            ax_c.barh(yc, vals, height=0.45, color=cols, alpha=0.88)
            for i, v in enumerate(vals):
                ax_c.text(v + 0.002, i, f"{v:.4f}", va="center", fontsize=7.1, color=cols[i], fontweight="bold")
            ax_c.set_yticks(yc)
            ax_c.set_yticklabels(comps, fontsize=7.2, color=INK)
            ax_c.set_ylim(len(comps) - 0.45, -0.55)
            ax_c.set_xlim(0.0, max(max(vals) * 1.40, 0.02))
        else:
            ax_c.text(0.5, 0.5, "Needs >=2 papers with >=2 repeats\n(per_repeat_scores.csv)", transform=ax_c.transAxes, ha="center", va="center", fontsize=6.8, color=MUTED)
    else:
        ax_c.text(0.5, 0.5, "Supply --repeatability-dir", transform=ax_c.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
    ax_c.set_xlabel("Core-fact macro F1 scale", fontsize=7.3, color=SUBINK)
    ax_c.set_title("Repeatability (10 x 3 runs)", loc="left", fontsize=8.2, color=INK, pad=6)
    _clean_spines(ax_c, keep_left=False)
    ax_c.tick_params(axis="y", length=0)
    _panel_label(ax_c, "c", x=-0.38, y=1.08)

    written = _save_all(fig, out_dir, "ed_fig2_teacher_and_repeatability")
    plt.close(fig)
    return written


