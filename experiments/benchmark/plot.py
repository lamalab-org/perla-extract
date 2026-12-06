"""Resource publication figures styled to Tufte & Jean-Luc Doumont standards.

Built on ``lamalab-org/lama-aesthetics`` (CMU Sans Serif, open frames, inward ticks,
range frames) with strict visual-design rules:

- Zero radar charts and zero rotated axis labels (horizontal layouts throughout).
- Direct inline labeling instead of eye-ping-pong corner legends.
- Restrained visual hierarchy (muted grey context/baselines; 1-2 focal accent hues).
- Zero missing font glyphs (mathtext for subscripts/superscripts; vector handles for keys).
- Physical-quantity small multiples (PCE, Voc, Jsc, FF, Bandgap, T80) alongside
  statistical rigor (95% bootstrap CIs, Wilson CIs, non-inferiority bands).

Figures rendered automatically whenever their Source Data CSV/JSON is present:
- **Fig. 2** (``fig2_physical_fidelity``): Physical parity small multiples + horizontal
  4-domain Precision & Recall dot-and-CI strip.
- **Fig. 3** (``fig3_expert_ab``): Blinded expert Bradley-Terry ratings (95% bootstrap CIs)
  + pairwise win rates (Wilson 95% CIs) from ``/compare-admin`` JSON export.
- **Fig. 4** (``fig4_cost_quality_and_ofat``): Tufte Cost-Quality Pareto frontier +
  horizontal paired delta-F1 / delta-cost forest plot.
- **ED Fig. 2** (``ed_fig2_teacher_and_repeatability``): Teacher-vs-human rank
  calibration, second-family teacher invariance, and 10x3 stochastic repeatability ANOVA.
- **ED Fig. 4** (``ed_fig4_per_paper_and_complexity``): Horizontal per-paper strip +
  paper-complexity stratified slope chart (Simple -> Moderate -> Complex).
- **ED Fig. 5a** (``ed_fig5a_errors_and_grounding``): Reference-fact error decomposition +
  unmatched-prediction / citation-verification rates.
- **ED Fig. 5b** (``ed_fig5b_stage_efficiency``): Per-stage amortized cost and wall-clock
  latency breakdown across pipeline stages.
- **ED Fig. 6** (``ed_fig6_ab_telemetry_and_bias``): Blinded `/compare` fast-vote sensitivity
  and A/B position-bias audit.
"""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

import cyclopts

GROUP_ORDER: tuple[str, ...] = (
    "performance",
    "material_device_identity",
    "processing",
    "stability",
)
GROUP_LABELS: dict[str, str] = {
    "performance": "Performance",
    "material_device_identity": "Material & device",
    "processing": "Processing",
    "stability": "Stability",
}

OBSERVABLE_ORDER: tuple[str, ...] = ("PCE", "Voc", "Jsc", "FF", "Bandgap", "T80")
OBSERVABLE_DISPLAY: dict[str, str] = {
    "PCE": "PCE (%)",
    "Voc": r"$V_{\mathrm{oc}}$ (V)",
    "Jsc": r"$J_{\mathrm{sc}}$ (mA cm$^{-2}$)",
    "FF": "FF (%)",
    "Bandgap": r"$E_{\mathrm{g}}$ (eV)",
    "T80": r"$T_{80}$ (h)",
}

STAGE_ORDER: tuple[str, ...] = (
    "parse",
    "distill",
    "read",
    "assemble",
    "refine",
    "repair",
    "enrich",
    "validate",
)

# Restrained Tufte / Doumont ink palette (calm editorial hierarchy)
INK = "#1f2428"
SUBINK = "#4b5563"
MUTED = "#8c959f"
HAIRLINE = "#d0d7de"
NI_FILL = "#2e7d32"
ALERT = "#b94a48"
AMBER = "#c97b2b"
STAGE_PALETTE: tuple[str, ...] = (
    "#355c7d",  # parse (slate blue)
    "#6c8ebf",  # distill
    "#2e7d9b",  # read (muted teal)
    "#d49a4a",  # assemble (warm ochre)
    "#c9705b",  # refine (muted terracotta)
    "#7c6d9c",  # repair (muted plum)
    "#8c959f",  # enrich (neutral grey)
    "#b0b8c1",  # validate
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _flt(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _style_palette(plt: Any) -> list[str]:
    colors = plt.rcParams["axes.prop_cycle"].by_key().get("color", [])
    return list(colors) or [
        "#1f5a8a",
        "#c97b2b",
        "#2e7d32",
        "#b94a48",
        "#6b5b95",
        "#7f7f7f",
    ]


def _clean_spines(ax: Any, *, keep_left: bool = True, keep_bottom: bool = True) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(keep_left)
    ax.spines["bottom"].set_visible(keep_bottom)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(SUBINK)
        ax.spines[side].set_linewidth(0.7)
    ax.tick_params(colors=SUBINK, width=0.7, length=3.0)


def _panel_label(ax: Any, letter: str, *, x: float = -0.10, y: float = 1.07) -> None:
    ax.text(
        x,
        y,
        letter,
        transform=ax.transAxes,
        fontsize=10.5,
        fontweight="bold",
        color=INK,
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


def _r2_score(y_true: list[float], y_pred: list[float]) -> float | None:
    if len(y_true) < 2:
        return None
    mean_y = sum(y_true) / len(y_true)
    ss_tot = sum((y - mean_y) ** 2 for y in y_true)
    if ss_tot <= 1e-12:
        return None
    ss_res = sum((yt - yp) ** 2 for yt, yp in zip(y_true, y_pred))
    return 1.0 - ss_res / ss_tot


def _spread_label_ys(
    targets: list[float], min_gap: float, lo: float, hi: float
) -> list[float]:
    """Greedy non-overlapping vertical label placement (Doumont direct labeling)."""

    if not targets:
        return []
    indexed = sorted(enumerate(targets), key=lambda item: item[1])
    placed = [0.0] * len(targets)
    ys = [max(lo, min(hi, y)) for _, y in indexed]
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap
    overflow = ys[-1] - hi
    if overflow > 0:
        ys = [y - overflow for y in ys]
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap
    for (orig_idx, _), y in zip(indexed, ys):
        placed[orig_idx] = y
    return placed


def _format_usd_tick(val: float, _pos: Any = None) -> str:
    if val >= 1.0:
        return f"${val:.0f}" if abs(val - round(val)) < 1e-6 else f"${val:.2f}"
    return f"${val:.2f}"


def _is_human_scratch_label(arm_id: str, arm_label: str) -> bool:
    text = f"{arm_id} {arm_label}".casefold()
    if any(tok in text for tok in ("+ llm", "+llm", "human+llm", "adjudicat", "corrected")):
        return False
    return any(tok in text for tok in ("from scratch", "human_scratch", "scratch", "manual"))


def _is_adjudicated_label(text: str) -> bool:
    low = text.casefold()
    return any(tok in low for tok in ("+ llm", "+llm", "human+llm", "adjudicat", "corrected"))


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


def generate_all_figures(
    data_dir: Path,
    output_dir: Path,
    *,
    arms_dir: Path | None = None,
    model_arms_dir: Path | None = None,
    ofat_arms_dir: Path | None = None,
    alt_ofat_arms_dir: Path | None = None,
    repeatability_dir: Path | None = None,
    teacher_calibration_csv: Path | None = None,
    human_iaa_summary: Path | None = None,
    ab_overview: Path | None = None,
    ab_filtered_overview: Path | None = None,
    focus_arm: str | None = None,
    human_scratch_arm: str | None = None,
    style: Literal["main", "presentation", "dark"] = "main",
    margin_f1: float = 0.01,
) -> list[Path]:
    """Render all available Resource & Extended Data publication figures."""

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
    resolved = arms_dir if arms_dir is not None else data_dir
    model_resolved = model_arms_dir if model_arms_dir is not None else resolved
    ofat_resolved = ofat_arms_dir if ofat_arms_dir is not None else resolved
    written: list[Path] = []

    arm_summary = resolved / "arm_summary.csv"
    model_arm_summary = model_resolved / "arm_summary.csv"
    ofat_arm_summary = ofat_resolved / "arm_summary.csv"
    group_csv = resolved / "group_radar_metrics.csv"
    per_paper_csv = resolved / "per_paper_scores.csv"
    error_csv = resolved / "error_decomposition.csv"
    parity_csv = resolved / "physical_parity.csv"
    complexity_csv = resolved / "paper_complexity.csv"
    stage_csv = resolved / "stage_efficiency.csv"
    distill_csv = resolved / "distillation_summary.csv"
    if not distill_csv.is_file():
        distill_csv = data_dir / "distillation_study.csv"

    human_iaa_band: tuple[float, float, float] | None = None
    negative_data_recovery: dict[str, dict[str, Any]] | None = None
    if human_iaa_summary is not None and human_iaa_summary.is_file():
        iaa_data = json.loads(human_iaa_summary.read_text(encoding="utf-8"))
        med = _flt(iaa_data.get("iaa_median_f1"))
        iqr = iaa_data.get("iaa_iqr_f1")
        if med is not None and isinstance(iqr, list) and len(iqr) == 2:
            q25, q75 = _flt(iqr[0]), _flt(iqr[1])
            if q25 is not None and q75 is not None:
                human_iaa_band = (q25, med, q75)
        if isinstance(iaa_data.get("negative_data_recovery"), dict):
            negative_data_recovery = iaa_data["negative_data_recovery"]

    if group_csv.is_file():
        written.extend(
            plot_fig2_physical_fidelity(
                group_csv,
                parity_csv if parity_csv.is_file() else None,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
                focus_arm=focus_arm,
                human_scratch_arm=human_scratch_arm,
                human_iaa_band=human_iaa_band,
                negative_data_recovery=negative_data_recovery,
            )
        )
    if ab_overview is not None and ab_overview.is_file():
        written.extend(
            plot_fig3_expert_ab(
                ab_overview,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
            )
        )
        written.extend(
            plot_ed_fig6_ab_telemetry_and_bias(
                ab_overview,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
                filtered_overview_json=ab_filtered_overview,
            )
        )
    if model_arm_summary.is_file():
        written.extend(
            plot_fig4_cost_quality_and_ofat(
                model_arm_summary,
                output_dir,
                ofat_arm_summary_csv=ofat_arm_summary if ofat_arm_summary.is_file() else None,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
                margin_f1=margin_f1,
            )
        )
    rep_scores_csv: Path | None = None
    if repeatability_dir is not None:
        cand_rep = repeatability_dir / "per_repeat_scores.csv"
        rep_scores_csv = cand_rep if cand_rep.is_file() else (repeatability_dir / "per_paper_scores.csv")
    if (
        (alt_ofat_arms_dir is not None and (alt_ofat_arms_dir / "arm_summary.csv").is_file())
        or (rep_scores_csv is not None and rep_scores_csv.is_file())
        or (teacher_calibration_csv is not None and teacher_calibration_csv.is_file())
    ):
        written.extend(
            plot_ed_fig2_teacher_and_repeatability(
                output_dir,
                primary_ofat_csv=ofat_arm_summary if ofat_arm_summary.is_file() else None,
                alt_ofat_csv=(alt_ofat_arms_dir / "arm_summary.csv") if alt_ofat_arms_dir is not None else None,
                repeatability_scores_csv=rep_scores_csv,
                teacher_calibration_csv=teacher_calibration_csv,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
            )
        )
    if arm_summary.is_file() and per_paper_csv.is_file():
        written.extend(
            plot_ed_fig1_per_paper_and_complexity(
                arm_summary,
                per_paper_csv,
                complexity_csv if complexity_csv.is_file() else None,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
            )
        )
    if arm_summary.is_file() and error_csv.is_file():
        written.extend(
            plot_ed_fig2_errors_and_grounding(
                arm_summary,
                error_csv,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
            )
        )
    if stage_csv.is_file():
        written.extend(
            plot_ed_fig3_stage_efficiency(
                stage_csv,
                distill_csv if distill_csv.is_file() else None,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
            )
        )

    if not written:
        raise FileNotFoundError(
            f"No benchmark Source Data CSVs found under {resolved} (and no --ab-overview provided)."
        )
    return written


app = cyclopts.App(
    name="perla-plot",
    help="Render Tufte / Doumont Resource publication figures from benchmark & A/B Source Data.",
)


@app.default
def render(
    data_dir: Path = Path("experiments/benchmark/data"),
    output_dir: Path = Path("experiments/benchmark/figures"),
    *,
    arms_dir: Path | None = None,
    model_arms_dir: Path | None = None,
    ofat_arms_dir: Path | None = None,
    alt_ofat_arms_dir: Path | None = None,
    repeatability_dir: Path | None = None,
    teacher_calibration_csv: Path | None = None,
    human_iaa_summary: Path | None = None,
    ab_overview: Path | None = None,
    ab_filtered_overview: Path | None = None,
    focus_arm: str | None = None,
    human_scratch_arm: str | None = None,
    style: Literal["main", "presentation", "dark"] = "main",
    margin_f1: float = 0.01,
) -> None:
    """Generate PDF, PNG, and SVG publication figures from benchmark & A/B exports."""

    written = generate_all_figures(
        data_dir,
        output_dir,
        arms_dir=arms_dir,
        model_arms_dir=model_arms_dir,
        ofat_arms_dir=ofat_arms_dir,
        alt_ofat_arms_dir=alt_ofat_arms_dir,
        repeatability_dir=repeatability_dir,
        teacher_calibration_csv=teacher_calibration_csv,
        human_iaa_summary=human_iaa_summary,
        ab_overview=ab_overview,
        ab_filtered_overview=ab_filtered_overview,
        focus_arm=focus_arm,
        human_scratch_arm=human_scratch_arm,
        style=style,
        margin_f1=margin_f1,
    )
    print(f"Rendered {len(written)} figure files into {output_dir}:")
    for path in written:
        print(f"  - {path.name}")


if __name__ == "__main__":
    app()
