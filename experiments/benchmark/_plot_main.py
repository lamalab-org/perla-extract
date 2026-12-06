"""Main benchmark publication figures (Figs. 2, 3, and 4)."""

from __future__ import annotations

import json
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
    GROUP_LABELS,
    GROUP_ORDER,
    HAIRLINE,
    INK,
    MUTED,
    NI_FILL,
    OBSERVABLE_DISPLAY,
    OBSERVABLE_ORDER,
    SUBINK,
    _clean_spines,
    _flt,
    _format_usd_tick,
    _is_adjudicated_label,
    _is_human_scratch_label,
    _panel_label,
    _r2_score,
    _read_csv,
    _save_all,
    _spread_label_ys,
    _style_palette,
)


def plot_fig2_physical_fidelity(
    group_csv: Path,
    parity_csv: Path | None,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
    focus_arm: str | None = None,
    human_scratch_arm: str | None = None,
    human_iaa_band: tuple[float, float, float] | None = None,
    negative_data_recovery: dict[str, dict[str, Any]] | None = None,
) -> list[Path]:
    """Fig. 2: Physical observable parity small multiples + horizontal domain P/R strip."""

    from matplotlib.lines import Line2D

    group_rows = _read_csv(group_csv)
    palette = _style_palette(plt)
    accent = palette[0]

    arm_ids_seen: list[str] = []
    arm_labels: dict[str, str] = {}
    by_arm_group: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    baseline_arm: str | None = None
    for row in group_rows:
        aid = row["arm_id"]
        if aid not in arm_labels:
            arm_ids_seen.append(aid)
            arm_labels[aid] = row["arm_label"]
        if row.get("is_baseline") == "True":
            baseline_arm = aid
        by_arm_group[aid][row["group"]] = row

    focal = (
        focus_arm
        if (focus_arm and focus_arm in by_arm_group)
        else (baseline_arm or arm_ids_seen[0])
    )
    scratch_arm = (
        human_scratch_arm
        if (human_scratch_arm and human_scratch_arm in by_arm_group)
        else next(
            (
                aid
                for aid in arm_ids_seen
                if aid != focal and _is_human_scratch_label(aid, arm_labels[aid])
            ),
            None,
        )
    )

    parity_by_obs: dict[str, list[dict[str, str]]] = defaultdict(list)
    if parity_csv is not None and parity_csv.is_file():
        for row in _read_csv(parity_csv):
            if row["arm_id"] == focal:
                parity_by_obs[row["observable"]].append(row)

    present_obs = [obs for obs in OBSERVABLE_ORDER if len(parity_by_obs.get(obs, [])) >= 1]
    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))

    has_neg = bool(negative_data_recovery)
    if present_obs:
        n_obs = min(len(present_obs), 6)
        shown_obs = present_obs[:n_obs]
        fig = plt.figure(figsize=(width * (1.28 if (has_neg or n_obs == 6) else 1.08), width * 0.72))
        gs = fig.add_gridspec(2, 1, height_ratios=[1.10, 1.0], hspace=0.58)
        gs_top = gs[0].subgridspec(1, n_obs, wspace=0.34)
        gs_bot = (
            gs[1].subgridspec(1, 3, width_ratios=[1.0, 1.0, 1.25], wspace=0.36)
            if has_neg
            else gs[1].subgridspec(1, 2, wspace=0.16)
        )
        for idx, obs in enumerate(shown_obs):
            ax = fig.add_subplot(gs_top[0, idx])
            rows = parity_by_obs[obs]
            xs_all: list[float] = []
            ys_all: list[float] = []
            for mode, color, fc, size, z in (
                ("strict", INK, INK, 14, 4),
                ("attribution_mismatch", AMBER, "none", 22, 5),
                ("value_mismatch", ALERT, ALERT, 24, 6),
            ):
                pts = [
                    (_flt(r["truth_value"]), _flt(r["predicted_value"]))
                    for r in rows
                    if r.get("match_mode", "strict") == mode
                ]
                pts_clean = [(x, y) for x, y in pts if x is not None and y is not None]
                if not pts_clean:
                    continue
                xs = [p[0] for p in pts_clean]
                ys = [p[1] for p in pts_clean]
                xs_all.extend(xs)
                ys_all.extend(ys)
                ax.scatter(
                    xs,
                    ys,
                    s=size,
                    facecolors=fc,
                    edgecolors=color,
                    linewidths=0.9,
                    alpha=0.82 if mode == "strict" else 0.95,
                    zorder=z,
                )
            if xs_all:
                lo = min(min(xs_all), min(ys_all))
                hi = max(max(xs_all), max(ys_all))
                span = max(hi - lo, abs(hi) * 0.1, 1e-3)
                pad = span * 0.09
                ax.plot(
                    [lo - pad, hi + pad],
                    [lo - pad, hi + pad],
                    color=HAIRLINE,
                    linestyle="--",
                    linewidth=0.9,
                    zorder=1,
                )
                ax.set_xlim(lo - pad, hi + pad)
                ax.set_ylim(lo - pad, hi + pad)
                ax.set_aspect("equal", adjustable="box")
                mae = sum(abs(yp - yt) for yt, yp in zip(xs_all, ys_all)) / len(xs_all)
                r2 = _r2_score(xs_all, ys_all)
                stats_txt = (
                    f"n = {len(xs_all)}\nMAE = {mae:.2g}"
                    + (f"\n$R^2$ = {r2:.2f}" if r2 is not None else "")
                )
                ax.text(
                    0.05,
                    0.96,
                    stats_txt,
                    transform=ax.transAxes,
                    va="top",
                    ha="left",
                    fontsize=6.7,
                    color=SUBINK,
                )
            ax.set_title(OBSERVABLE_DISPLAY.get(obs, obs), fontsize=8.4, color=INK, pad=6)
            ax.set_xlabel("Reference", fontsize=7.4, color=SUBINK)
            if idx == 0:
                ax.set_ylabel("Extracted", fontsize=7.4, color=SUBINK)
                _panel_label(ax, "a", x=-0.30, y=1.10)
            _clean_spines(ax)

        # Vector marker key between panels (zero missing Unicode glyphs)
        key_handles = [
            Line2D([], [], marker="o", linestyle="none", markersize=4.5, markerfacecolor=INK, markeredgecolor=INK, label="Exact match"),
            Line2D([], [], marker="o", linestyle="none", markersize=5.0, markerfacecolor="white", markeredgecolor=AMBER, markeredgewidth=1.1, label="Attribution mismatch"),
            Line2D([], [], marker="o", linestyle="none", markersize=5.0, markerfacecolor=ALERT, markeredgecolor=ALERT, label="Value error (off-diagonal)"),
        ]
        fig.legend(
            handles=key_handles,
            loc="center",
            ncol=3,
            frameon=False,
            fontsize=7.3,
            handletextpad=0.35,
            columnspacing=1.4,
            bbox_to_anchor=(0.52, 0.495),
        )
        ax_prec = fig.add_subplot(gs_bot[0, 0])
        ax_rec = fig.add_subplot(gs_bot[0, 1])
        prec_letter, rec_letter = "b", "c"
    else:
        fig, (ax_prec, ax_rec) = plt.subplots(1, 2, figsize=(width * 1.04, width * 0.40))
        fig.subplots_adjust(wspace=0.16)
        prec_letter, rec_letter = "a", "b"

    # Aligned Tufte small multiples: Precision (left) & Recall (right) across 4 layers
    y_pos = np.arange(len(GROUP_ORDER), dtype=float)
    lane_off = 0.16 if scratch_arm is not None else 0.0
    other_arms = [aid for aid in arm_ids_seen if aid not in {focal, scratch_arm}]

    all_pr: list[float] = []
    for aid in arm_ids_seen:
        for g in GROUP_ORDER:
            row = by_arm_group[aid].get(g, {})
            for k in (
                "macro_precision",
                "micro_precision",
                "macro_precision_ci95_lower",
                "macro_recall",
                "micro_recall",
                "macro_recall_ci95_lower",
            ):
                if (v := _flt(row.get(k))) is not None:
                    all_pr.append(v)
    min_v = min(all_pr) if all_pr else 0.0
    x_lo = 0.40 if min_v >= 0.46 else (0.20 if min_v >= 0.25 else 0.0)
    ticks = [t for t in (0.0, 0.2, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0) if t >= x_lo]

    for panel_idx, (ax_m, metric_kind, title_txt, letter) in enumerate(
        (
            (ax_prec, "precision", "Precision", prec_letter),
            (ax_rec, "recall", "Recall", rec_letter),
        )
    ):
        for o_aid in other_arms:
            for idx, g in enumerate(GROUP_ORDER):
                row = by_arm_group[o_aid].get(g, {})
                val = _flt(row.get(f"macro_{metric_kind}"))
                if val is None:
                    val = _flt(row.get(f"micro_{metric_kind}"))
                if val is not None:
                    ax_m.scatter(val, idx - lane_off, s=14, color=HAIRLINE, zorder=2)

        for idx, g in enumerate(GROUP_ORDER):
            # Focal automated pipeline (top sub-lane)
            row = by_arm_group[focal].get(g, {})
            val = _flt(row.get(f"macro_{metric_kind}"))
            lo = _flt(row.get(f"macro_{metric_kind}_ci95_lower"))
            hi = _flt(row.get(f"macro_{metric_kind}_ci95_upper"))
            if val is None:
                val = _flt(row.get(f"micro_{metric_kind}"))
            if val is not None:
                if lo is not None and hi is not None:
                    ax_m.hlines(idx - lane_off, lo, hi, color=accent, lw=1.7, zorder=4)
                ax_m.scatter(val, idx - lane_off, s=38, color=accent, zorder=5)
                ax_m.text(
                    (hi if hi is not None else val) + 0.014,
                    idx - lane_off,
                    f"{val:.2f}",
                    va="center",
                    ha="left",
                    fontsize=7.4,
                    color=accent,
                    fontweight="bold" if idx == 0 else "normal",
                )

            # Human-from-scratch benchmark (bottom sub-lane, warm amber diamond)
            if scratch_arm is not None:
                srow = by_arm_group[scratch_arm].get(g, {})
                sval = _flt(srow.get(f"macro_{metric_kind}"))
                slo = _flt(srow.get(f"macro_{metric_kind}_ci95_lower"))
                shi = _flt(srow.get(f"macro_{metric_kind}_ci95_upper"))
                if sval is None:
                    sval = _flt(srow.get(f"micro_{metric_kind}"))
                if sval is not None:
                    if slo is not None and shi is not None:
                        ax_m.hlines(idx + lane_off, slo, shi, color=AMBER, lw=1.5, zorder=4)
                    ax_m.scatter(
                        sval, idx + lane_off, s=32, marker="D", color=AMBER, zorder=5
                    )
                    ax_m.text(
                        (shi if shi is not None else sval) + 0.014,
                        idx + lane_off,
                        f"{sval:.2f}",
                        va="center",
                        ha="left",
                        fontsize=7.3,
                        color=AMBER,
                    )

        ax_m.set_yticks(y_pos)
        if panel_idx == 0:
            ax_m.set_yticklabels(
                [GROUP_LABELS[g] for g in GROUP_ORDER], fontsize=8.3, color=INK
            )
            _panel_label(ax_m, letter, x=-0.30, y=1.08)
        else:
            ax_m.set_yticklabels(["" for _ in GROUP_ORDER])
            _panel_label(ax_m, letter, x=-0.06, y=1.08)
        ax_m.set_ylim(len(GROUP_ORDER) - 0.42, -0.58)
        ax_m.set_xlim(x_lo, 1.11)
        ax_m.set_xticks(ticks)
        if human_iaa_band is not None:
            # Flat 4-metric human-human F1 IAA applies specifically to the Performance row (idx=0)
            iaa_q25, iaa_med, iaa_q75 = human_iaa_band
            ax_m.fill_betweenx([-0.38, 0.38], iaa_q25, iaa_q75, color=HAIRLINE, alpha=0.45, zorder=1)
            ax_m.plot([iaa_med, iaa_med], [-0.38, 0.38], color=MUTED, linestyle="--", lw=0.95, zorder=2)
        ax_m.set_title(title_txt, loc="left", fontsize=8.5, color=INK, pad=6)
        ax_m.set_xlabel(f"{title_txt} (95% bootstrap CI)", fontsize=7.6, color=SUBINK)
        ax_m.grid(axis="x", color=HAIRLINE, linewidth=0.5, alpha=0.6)
        _clean_spines(ax_m, keep_left=False, keep_bottom=True)
        ax_m.tick_params(axis="y", length=0)

    # Optional Panel d: Negative-data & suboptimal-device recovery (de-biasing champion survivorship)
    if has_neg and present_obs and negative_data_recovery is not None:
        ax_d = fig.add_subplot(gs_bot[0, 2])
        order = [
            ("human_individual", "Human\n(scratch)"),
            ("human_consensus", "Human\n(cons.)"),
            ("automated_llm_flat", "LLM\n(flat v1)"),
            ("perla_v2_devices", "PERLA v2\n(graph)"),
        ]
        present_neg = [
            (k, lbl, negative_data_recovery[k])
            for k, lbl in order
            if k in negative_data_recovery
        ]
        if present_neg:
            yd = np.arange(len(present_neg), dtype=float)
            max_tot = max(
                (float(d.get("devices_per_paper", 0.0)) for _, _, d in present_neg),
                default=1.0,
            )
            for idx, (k, _lbl, d) in enumerate(present_neg):
                c_b = float(d.get("champion_band_per_paper", 0.0))
                s_b = float(d.get("suboptimal_50_80_per_paper", 0.0))
                l_b = float(d.get("low_lt50_per_paper", 0.0))
                ax_d.barh(idx, c_b, height=0.52, color=HAIRLINE, label=r"$\geq$80% max" if idx == 0 else None)
                ax_d.barh(idx, s_b, left=c_b, height=0.52, color=AMBER, alpha=0.88, label="50-80%" if idx == 0 else None)
                ax_d.barh(idx, l_b, left=c_b + s_b, height=0.52, color=ALERT, alpha=0.92, label="<50% max" if idx == 0 else None)
                tot = c_b + s_b + l_b
                neg_n = s_b + l_b
                ax_d.text(
                    tot + max_tot * 0.03,
                    idx,
                    f"{neg_n:.1f} neg",
                    va="center",
                    ha="left",
                    fontsize=6.6,
                    color=ALERT if k == "perla_v2_devices" else SUBINK,
                    fontweight="bold" if k == "perla_v2_devices" else "normal",
                )
            ax_d.set_yticks(yd)
            ax_d.set_yticklabels([p[1] for p in present_neg], fontsize=7.0, color=INK)
            ax_d.set_ylim(len(present_neg) - 0.45, -0.55)
            ax_d.set_xlim(0.0, max_tot * 1.38)
            ax_d.set_xlabel("Unique devices / paper", fontsize=7.4, color=SUBINK)
            ax_d.set_title("Negative-data recovery", loc="left", fontsize=8.5, color=INK, pad=6)
            ax_d.legend(loc="upper right", frameon=False, fontsize=6.0, handlelength=0.9, handletextpad=0.3)
            _clean_spines(ax_d, keep_left=False, keep_bottom=True)
            ax_d.tick_params(axis="y", length=0)
            _panel_label(ax_d, "d", x=-0.30, y=1.08)

    # Compact vector legend above bottom row identifying focal arm vs Human (from scratch)
    dom_handles = [
        Line2D([], [], marker="o", linestyle="-", lw=1.6, markersize=5.0, color=accent, label=arm_labels.get(focal, focal)),
    ]
    if scratch_arm is not None:
        dom_handles.append(
            Line2D([], [], marker="D", linestyle="-", lw=1.5, markersize=4.6, color=AMBER, label=arm_labels[scratch_arm])
        )
    if human_iaa_band is not None:
        dom_handles.append(
            Line2D([], [], linestyle="--", lw=1.0, color=MUTED, label=f"Human-Human IAA (med {human_iaa_band[1]:.2f})")
        )
    if other_arms:
        dom_handles.append(
            Line2D([], [], marker="o", linestyle="none", markersize=4.0, color=MUTED, alpha=0.6, label="Other arms")
        )
    fig.legend(
        handles=dom_handles,
        loc="upper center",
        bbox_to_anchor=(0.53, 0.01),
        ncol=len(dom_handles),
        frameon=False,
        fontsize=7.3,
        handletextpad=0.38,
        columnspacing=1.4,
    )

    written = _save_all(fig, out_dir, "fig2_physical_fidelity")
    plt.close(fig)
    return written


def plot_fig3_expert_ab(
    overview_json: Path,
    out_dir: Path,
    *,
    plt: Any,
    np: Any,
    lama: Any,
) -> list[Path]:
    """Fig. 3: Blinded expert Bradley-Terry ratings + pairwise win rates (Wilson CIs)."""

    payload = json.loads(overview_json.read_text(encoding="utf-8"))
    leaderboard = payload.get("leaderboard", []) or []
    matrix = payload.get("pairwise_matrix", []) or []
    totals = payload.get("totals", {}) or {}
    pos_bias = payload.get("position_bias", {}) or {}
    if not leaderboard:
        return []

    palette = _style_palette(plt)
    accent = palette[0]
    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    n_models = len(leaderboard)
    n_pairs = min(len(matrix), 8)

    # Stacked 2-row layout gives generous horizontal breathing room and zero label collisions
    if n_pairs > 0:
        h_a = max(1.85, 0.38 * n_models + 0.55)
        h_b = max(1.85, 0.38 * n_pairs + 0.55)
        fig, (ax_a, ax_b) = plt.subplots(
            2,
            1,
            figsize=(width * 0.92, h_a + h_b + 0.75),
            gridspec_kw={"height_ratios": [h_a, h_b]},
        )
        fig.subplots_adjust(hspace=0.58, bottom=0.14, top=0.93)
    else:
        fig, ax_a = plt.subplots(figsize=(width * 0.92, max(2.2, 0.40 * n_models + 0.9)))
        ax_b = None

    # Panel a: Horizontal Bradley-Terry preference forest plot
    ax_a.axvline(1000.0, color=HAIRLINE, linestyle="--", lw=0.9, zorder=1)
    bt_all: list[float] = [1000.0]
    y_m = np.arange(n_models, dtype=float)
    for idx, row in enumerate(leaderboard):
        bt = _flt(row.get("bradley_terry")) or 1000.0
        ci = row.get("bradley_terry_ci")
        lo = _flt(ci[0]) if isinstance(ci, list) and len(ci) == 2 else None
        hi = _flt(ci[1]) if isinstance(ci, list) and len(ci) == 2 else None
        bt_all.append(bt)
        if lo is not None and hi is not None:
            bt_all.extend([lo, hi])
        model_name = str(row["model"])
        is_manual = _is_human_scratch_label(model_name, model_name) or (
            "perovskite" in model_name.casefold() and "db" in model_name.casefold()
        )
        is_adj = _is_adjudicated_label(model_name)
        color = (
            MUTED
            if is_manual
            else (AMBER if is_adj else (accent if idx <= 1 else INK))
        )
        marker = "D" if is_adj else "o"
        if lo is not None and hi is not None:
            ax_a.hlines(idx, lo, hi, color=color, lw=1.7, zorder=3)
        ax_a.scatter(bt, idx, s=42 if (idx == 0 or is_adj) else 32, marker=marker, color=color, zorder=4)

    lo_x = min(bt_all)
    hi_x = max(bt_all)
    span_x = max(hi_x - lo_x, 80.0)
    text_x = hi_x + span_x * 0.06
    for idx, row in enumerate(leaderboard):
        bt = _flt(row.get("bradley_terry")) or 1000.0
        w = int(row.get("wins", 0))
        l_cnt = int(row.get("losses", 0))
        t_cnt = int(row.get("ties", 0))
        ax_a.text(
            text_x,
            idx,
            f"{bt:.0f}   ({w}W–{l_cnt}L–{t_cnt}T)",
            va="center",
            ha="left",
            fontsize=7.6,
            color=INK if idx == 0 else SUBINK,
            fontweight="bold" if idx == 0 else "normal",
        )
    ax_a.set_yticks(y_m)
    ax_a.set_yticklabels([str(r["model"]) for r in leaderboard], fontsize=8.3, color=INK)
    ax_a.set_ylim(n_models - 0.45, -0.55)
    ax_a.set_xlim(lo_x - span_x * 0.06, hi_x + span_x * 0.42)
    ax_a.set_xlabel("Bradley–Terry rating (95% bootstrap CI)", fontsize=8.0, color=SUBINK)
    _clean_spines(ax_a, keep_left=False, keep_bottom=True)
    ax_a.tick_params(axis="y", length=0)
    _panel_label(ax_a, "a", x=-0.28, y=1.06)

    # Panel b: Pairwise win rates with Wilson 95% CIs
    if ax_b is not None:
        shown_pairs = matrix[:n_pairs]
        ax_b.axvline(50.0, color=HAIRLINE, linestyle="--", lw=0.9, zorder=1)
        y_p = np.arange(len(shown_pairs), dtype=float)
        labels_p: list[str] = []
        for idx, row in enumerate(shown_pairs):
            left = str(row["left_model"])
            right = str(row["right_model"])
            labels_p.append(f"{left} vs. {right}")
            wr = _flt(row.get("left_win_rate"))
            ci = row.get("left_win_rate_ci")
            lo = (
                (_flt(ci[0]) * 100.0)
                if isinstance(ci, list) and len(ci) == 2 and _flt(ci[0]) is not None
                else None
            )
            hi = (
                (_flt(ci[1]) * 100.0)
                if isinstance(ci, list) and len(ci) == 2 and _flt(ci[1]) is not None
                else None
            )
            if wr is not None:
                pct = wr * 100.0
                color = (
                    accent
                    if (lo is not None and lo > 50.0)
                    else (ALERT if (hi is not None and hi < 50.0) else INK)
                )
                if lo is not None and hi is not None:
                    ax_b.hlines(idx, lo, hi, color=color, lw=1.7, zorder=3)
                ax_b.scatter(pct, idx, s=34, color=color, zorder=4)
                ax_b.text(
                    103.5,
                    idx,
                    f"{pct:.0f}%  (n = {int(row.get('total_votes', 0))})",
                    va="center",
                    ha="left",
                    fontsize=7.6,
                    color=color if color == accent else SUBINK,
                    fontweight="bold" if color == accent else "normal",
                )
        ax_b.set_yticks(y_p)
        ax_b.set_yticklabels(labels_p, fontsize=8.0, color=INK)
        ax_b.set_ylim(len(shown_pairs) - 0.45, -0.55)
        ax_b.set_xlim(0.0, 124.0)
        ax_b.set_xticks([0, 25, 50, 75, 100])
        ax_b.set_xlabel(
            "Left-model win rate (%) with Wilson 95% CI", fontsize=8.0, color=SUBINK
        )
        _clean_spines(ax_b, keep_left=False, keep_bottom=True)
        ax_b.tick_params(axis="y", length=0)
        _panel_label(ax_b, "b", x=-0.28, y=1.06)

    footer_parts: list[str] = []
    if totals.get("total_votes") is not None:
        footer_parts.append(f"n = {totals['total_votes']} votes")
    if totals.get("unique_participants") is not None:
        footer_parts.append(f"{totals['unique_participants']} experts")
    if totals.get("median_elapsed_seconds") is not None:
        footer_parts.append(f"median {totals['median_elapsed_seconds']} s/vote")
    if pos_bias.get("binomial_p") is not None:
        footer_parts.append(f"A-vs-B position bias p = {float(pos_bias['binomial_p']):.2f}")
    if footer_parts:
        fig.text(
            0.50,
            0.02,
            "  |  ".join(footer_parts),
            ha="center",
            va="bottom",
            fontsize=7.3,
            color=MUTED,
        )

    written = _save_all(fig, out_dir, "fig3_expert_ab")
    plt.close(fig)
    return written


def plot_fig4_cost_quality_and_ofat(
    arm_summary_csv: Path,
    out_dir: Path,
    *,
    ofat_arm_summary_csv: Path | None = None,
    plt: Any,
    np: Any,
    lama: Any,
    margin_f1: float = 0.01,
) -> list[Path]:
    """Fig. 4: Tufte Cost-Quality Pareto frontier + horizontal paired ΔF1 / Δcost forest.

    When ``ofat_arm_summary_csv`` is supplied, Panel a renders strictly from
    ``arm_summary_csv`` (cross-family model & hybrid routing sweep) and Panel b
    renders strictly from ``ofat_arm_summary_csv`` (controlled OFAT pipeline levers).
    """

    from matplotlib.ticker import FixedLocator, FuncFormatter, NullFormatter

    arm_rows = _read_csv(arm_summary_csv)
    ofat_rows = _read_csv(ofat_arm_summary_csv) if ofat_arm_summary_csv is not None else arm_rows
    palette = _style_palette(plt)
    accent = palette[0]

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    non_base = [r for r in ofat_rows if r.get("is_baseline") != "True"]
    height = max(3.4, 0.42 * max(len(non_base), 5) + 1.2)
    fig, (ax_a, ax_b) = plt.subplots(
        1, 2, figsize=(width * 1.18, height), gridspec_kw={"width_ratios": [1.18, 1.0]}
    )
    fig.subplots_adjust(wspace=0.72, bottom=0.18, top=0.86)

    # Panel a: Cost-Quality Pareto frontier with optional Human-from-scratch reference line
    base_row = next((r for r in arm_rows if r.get("is_baseline") == "True"), None)
    base_f1 = _flt(base_row["core_macro_f1"]) if base_row else None
    if base_f1 is not None:
        ax_a.axhspan(base_f1 - margin_f1, base_f1, color=NI_FILL, alpha=0.08, zorder=1)
        ax_a.axhline(base_f1, color=HAIRLINE, linestyle="--", lw=0.85, zorder=2)

    scratch_ref_row = next(
        (
            r
            for r in arm_rows
            if _is_human_scratch_label(r["arm_id"], r["arm_label"])
            and _flt(r.get("mean_cost_usd")) is None
            and _flt(r.get("core_macro_f1")) is not None
        ),
        None,
    )
    scratch_f1 = (
        _flt(scratch_ref_row["core_macro_f1"]) if scratch_ref_row is not None else None
    )

    pareto_pts: list[tuple[float, float]] = []
    all_costs: list[float] = []
    all_f1s: list[float] = []
    if scratch_f1 is not None:
        all_f1s.append(scratch_f1)
    label_items: list[tuple[float, float, str, str, bool]] = []

    for row in arm_rows:
        cost = _flt(row.get("mean_cost_usd"))
        f1 = _flt(row.get("core_macro_f1"))
        if cost is None or cost <= 0 or f1 is None:
            continue
        ci_lo = _flt(row.get("core_macro_f1_ci95_lower"))
        ci_hi = _flt(row.get("core_macro_f1_ci95_upper"))
        is_base = row.get("is_baseline") == "True"
        is_pareto = row.get("pareto_optimal") == "True"
        verdict = row.get("non_inferiority_verdict", "")
        color = (
            accent
            if (is_pareto and verdict == "pass")
            else (INK if (is_base or is_pareto) else MUTED)
        )
        marker = "D" if is_base else ("o" if is_pareto else "s")
        all_costs.append(cost)
        all_f1s.append(f1)
        yerr = (
            [[max(0.0, f1 - ci_lo)], [max(0.0, ci_hi - f1)]]
            if (ci_lo is not None and ci_hi is not None)
            else None
        )
        if ci_lo is not None:
            all_f1s.append(ci_lo)
        if ci_hi is not None:
            all_f1s.append(ci_hi)
        ax_a.errorbar(
            cost,
            f1,
            yerr=yerr,
            fmt=marker,
            color=color,
            markersize=5.6 if (is_pareto or is_base) else 4.2,
            elinewidth=1.05,
            capsize=2.2,
            alpha=0.95 if (is_pareto or is_base) else 0.72,
            zorder=5 if (is_pareto or is_base) else 3,
        )
        if is_pareto:
            pareto_pts.append((cost, f1))
        label_items.append((cost, f1, row["arm_label"], color, is_pareto or is_base))

    if len(pareto_pts) >= 2:
        pareto_pts.sort(key=lambda item: item[0])
        ax_a.plot(
            [p[0] for p in pareto_pts],
            [p[1] for p in pareto_pts],
            color=INK,
            linestyle="-",
            lw=1.1,
            alpha=0.55,
            zorder=3,
        )

    ax_a.set_xscale("log")
    if all_costs and all_f1s:
        lo_y = min(all_f1s)
        hi_y = max(all_f1s)
        span_y = max(hi_y - lo_y, 0.05)
        max_c = max(all_costs)
        min_c = min(all_costs)
        ax_a.set_ylim(lo_y - span_y * 0.16, hi_y + span_y * 0.14)
        # Right callout rail sits cleanly past max_c so labels never cross error bars!
        rail_x = max_c * 1.48
        ax_a.set_xlim(min_c * 0.68, max_c * 6.4)

        if scratch_f1 is not None and scratch_ref_row is not None:
            ax_a.axhline(scratch_f1, color=AMBER, linestyle="--", lw=1.1, alpha=0.85, zorder=2)
            ax_a.text(
                min_c * 0.72,
                scratch_f1 + span_y * 0.025,
                f"{scratch_ref_row['arm_label']} (F1 = {scratch_f1:.3f})",
                fontsize=6.9,
                color=AMBER,
                fontweight="bold",
                va="bottom",
                ha="left",
            )

        cand_ticks = [0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0]
        visible_ticks = [t for t in cand_ticks if min_c * 0.65 <= t <= max_c * 1.45]
        if visible_ticks:
            ax_a.xaxis.set_major_locator(FixedLocator(visible_ticks))
            ax_a.xaxis.set_major_formatter(FuncFormatter(_format_usd_tick))
            ax_a.xaxis.set_minor_formatter(NullFormatter())

        placed_ys = _spread_label_ys(
            [item[1] for item in label_items],
            min_gap=span_y * 0.125,
            lo=lo_y - span_y * 0.04,
            hi=hi_y + span_y * 0.09,
        )
        for (cost, f1, lbl, color, is_focal), ly in zip(label_items, placed_ys):
            ax_a.annotate(
                lbl,
                xy=(cost, f1),
                xytext=(rail_x, ly),
                fontsize=6.9,
                color=color,
                fontweight="bold" if is_focal else "normal",
                va="center",
                ha="left",
                arrowprops={
                    "arrowstyle": "-",
                    "color": HAIRLINE,
                    "lw": 0.65,
                    "shrinkA": 2,
                    "shrinkB": 4,
                },
            )

        ni_winners = [
            r
            for r in arm_rows
            if r.get("non_inferiority_verdict") == "pass"
            and r.get("pareto_optimal") == "True"
            and (_flt(r.get("mean_cost_usd")) or 0.0) > 0.0
        ]
        if ni_winners:
            best_cheap = min(ni_winners, key=lambda r: float(r["mean_cost_usd"]))
            c_10k = float(best_cheap["mean_cost_usd"]) * 10_000.0
            ax_a.text(
                0.03,
                0.04,
                f"Best non-inferior: 10k papers ~${c_10k:,.0f}",
                transform=ax_a.transAxes,
                fontsize=7.1,
                color=accent,
                fontweight="bold",
            )
    ax_a.set_xlabel("Cost per paper (USD, log scale)", fontsize=8.0, color=SUBINK)
    ax_a.set_title("Core-fact macro F1", loc="left", fontsize=8.4, color=SUBINK, pad=8)
    _clean_spines(ax_a)
    _panel_label(ax_a, "a", x=-0.16, y=1.06)

    # Panel b: Horizontal paired ΔF1 forest plot with aligned Δcost right column
    ax_b.axvspan(-margin_f1, 0.0, color=NI_FILL, alpha=0.09, zorder=1)
    ax_b.axvline(0.0, color=SUBINK, linestyle="--", lw=0.85, zorder=2)
    ax_b.axvline(-margin_f1, color=NI_FILL, linestyle=":", lw=0.95, zorder=2)

    all_dx: list[float] = [-margin_f1, 0.0]
    y_nb = np.arange(len(non_base), dtype=float)
    for idx, row in enumerate(non_base):
        dx = _flt(row.get("delta_macro_f1"))
        lo = _flt(row.get("delta_macro_f1_ci95_lower"))
        hi = _flt(row.get("delta_macro_f1_ci95_upper"))
        verdict = row.get("non_inferiority_verdict", "")
        color = accent if verdict == "pass" else (ALERT if verdict == "fail" else SUBINK)
        if dx is None:
            continue
        all_dx.append(dx)
        if lo is not None and hi is not None:
            all_dx.extend([lo, hi])
            ax_b.hlines(idx, lo, hi, color=color, lw=1.7, zorder=4)
        ax_b.scatter(dx, idx, s=36, color=color, zorder=5)

    lo_dx = min(all_dx)
    hi_dx = max(all_dx)
    span_dx = max(hi_dx - lo_dx, margin_f1 * 3.0)
    col_x = hi_dx + span_dx * 0.12
    for idx, row in enumerate(non_base):
        dx = _flt(row.get("delta_macro_f1"))
        red = _flt(row.get("cost_reduction_pct"))
        if dx is None:
            continue
        parts = [f"{dx:+.3f}"]
        if red is not None:
            parts.append(f"({-red:+.0f}% $)" if red < 0 else f"(-{red:.0f}% $)")
        ax_b.text(
            col_x,
            idx,
            "  ".join(parts),
            va="center",
            ha="left",
            fontsize=7.2,
            color=SUBINK,
        )
    ax_b.set_yticks(y_nb)
    ax_b.set_yticklabels([r["arm_label"] for r in non_base], fontsize=7.8, color=INK)
    ax_b.set_ylim(len(non_base) - 0.45, -0.55)
    ax_b.set_xlim(lo_dx - span_dx * 0.08, hi_dx + span_dx * 0.72)
    ax_b.set_xlabel(
        f"Paired $\\Delta$ macro F1 vs. baseline (NI margin -{margin_f1:.2f})",
        fontsize=7.9,
        color=SUBINK,
    )
    ax_b.set_title("Paired change vs. baseline", loc="left", fontsize=8.4, color=SUBINK, pad=8)
    _clean_spines(ax_b, keep_left=False, keep_bottom=True)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.34, y=1.06)

    written = _save_all(fig, out_dir, "fig4_cost_quality_and_ofat")
    plt.close(fig)
    return written


