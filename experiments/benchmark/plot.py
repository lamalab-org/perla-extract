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
- **ED Fig. 1** (``ed_fig1_per_paper_and_complexity``): Horizontal per-paper strip +
  paper-complexity stratified slope chart (Simple -> Moderate -> Complex).
- **ED Fig. 2** (``ed_fig2_errors_and_grounding``): Reference-fact error decomposition +
  extra-fact / citation-verification rates.
- **ED Fig. 3** (``ed_fig3_stage_efficiency``): Per-stage cost and wall-clock latency
  breakdown across pipeline stages.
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

    if present_obs:
        n_obs = min(len(present_obs), 5)
        shown_obs = present_obs[:n_obs]
        fig = plt.figure(figsize=(width * 1.05, width * 0.68))
        gs = fig.add_gridspec(
            2, n_obs, height_ratios=[1.15, 1.0], hspace=0.56, wspace=0.38
        )
        for idx, obs in enumerate(shown_obs):
            ax = fig.add_subplot(gs[0, idx])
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
        ax_dom = fig.add_subplot(gs[1, :])
        dom_letter = "b"
    else:
        fig, ax_dom = plt.subplots(figsize=(width, width * 0.38))
        dom_letter = "a"

    # Horizontal dot-and-whisker Precision & Recall across 4 scientific domains
    y_pos = np.arange(len(GROUP_ORDER), dtype=float)
    offset = 0.11 if scratch_arm is not None else 0.15
    scratch_offset = 0.26
    all_vals: list[float] = []

    other_arms = [aid for aid in arm_ids_seen if aid not in {focal, scratch_arm}]
    for o_aid in other_arms:
        for idx, g in enumerate(GROUP_ORDER):
            row = by_arm_group[o_aid].get(g, {})
            p_val = _flt(row.get("macro_precision")) or _flt(row.get("micro_precision"))
            r_val = _flt(row.get("macro_recall")) or _flt(row.get("micro_recall"))
            if p_val is not None:
                all_vals.append(p_val)
                ax_dom.scatter(p_val, idx - offset, s=14, color=HAIRLINE, zorder=2)
            if r_val is not None:
                all_vals.append(r_val)
                ax_dom.scatter(
                    r_val,
                    idx + offset,
                    s=14,
                    facecolors="none",
                    edgecolors=MUTED,
                    linewidths=0.7,
                    zorder=2,
                )

    # Optional Human-from-scratch benchmark arm highlighted in warm amber diamonds (dedicated sub-lanes)
    if scratch_arm is not None:
        for idx, g in enumerate(GROUP_ORDER):
            row = by_arm_group[scratch_arm].get(g, {})
            sp = _flt(row.get("macro_precision")) or _flt(row.get("micro_precision"))
            sr = _flt(row.get("macro_recall")) or _flt(row.get("micro_recall"))
            sp_lo = _flt(row.get("macro_precision_ci95_lower"))
            sp_hi = _flt(row.get("macro_precision_ci95_upper"))
            sr_lo = _flt(row.get("macro_recall_ci95_lower"))
            sr_hi = _flt(row.get("macro_recall_ci95_upper"))
            if sp is not None:
                all_vals.append(sp)
                if sp_lo is not None:
                    all_vals.append(sp_lo)
                if sp_lo is not None and sp_hi is not None:
                    ax_dom.hlines(idx - scratch_offset, sp_lo, sp_hi, color=AMBER, lw=1.2, alpha=0.85, zorder=3)
                ax_dom.scatter(sp, idx - scratch_offset, s=26, marker="D", color=AMBER, zorder=4)
                ax_dom.text(
                    (sp_hi if sp_hi is not None else sp) + 0.012,
                    idx - scratch_offset,
                    f"{sp:.2f}" + (f"  {arm_labels[scratch_arm]} P" if idx == 0 else ""),
                    va="center",
                    ha="left",
                    fontsize=6.9,
                    color=AMBER,
                    fontweight="bold" if idx == 0 else "normal",
                )
            if sr is not None:
                all_vals.append(sr)
                if sr_lo is not None:
                    all_vals.append(sr_lo)
                if sr_lo is not None and sr_hi is not None:
                    ax_dom.hlines(idx + scratch_offset, sr_lo, sr_hi, color=AMBER, lw=1.2, alpha=0.85, zorder=3)
                ax_dom.scatter(
                    sr,
                    idx + scratch_offset,
                    s=26,
                    marker="D",
                    facecolors="white",
                    edgecolors=AMBER,
                    linewidths=1.2,
                    zorder=4,
                )
                ax_dom.text(
                    (sr_lo if sr_lo is not None else sr) - 0.012,
                    idx + scratch_offset,
                    f"{arm_labels[scratch_arm]} R ({sr:.2f})" if idx == 0 else f"{sr:.2f}",
                    va="center",
                    ha="right",
                    fontsize=6.9,
                    color=AMBER,
                    fontweight="bold" if idx == 0 else "normal",
                )

    for idx, g in enumerate(GROUP_ORDER):
        row = by_arm_group[focal].get(g, {})
        p_val = _flt(row.get("macro_precision"))
        p_lo = _flt(row.get("macro_precision_ci95_lower"))
        p_hi = _flt(row.get("macro_precision_ci95_upper"))
        if p_val is None:
            p_val = _flt(row.get("micro_precision"))
        r_val = _flt(row.get("macro_recall"))
        r_lo = _flt(row.get("macro_recall_ci95_lower"))
        r_hi = _flt(row.get("macro_recall_ci95_upper"))
        if r_val is None:
            r_val = _flt(row.get("micro_recall"))

        if p_val is not None:
            all_vals.append(p_val)
            if p_lo is not None:
                all_vals.append(p_lo)
            if p_lo is not None and p_hi is not None:
                ax_dom.hlines(idx - offset, p_lo, p_hi, color=accent, lw=1.6, zorder=4)
            ax_dom.scatter(p_val, idx - offset, s=38, color=accent, zorder=5)
            ax_dom.text(
                (p_hi if p_hi is not None else p_val) + 0.012,
                idx - offset,
                f"{p_val:.2f}" + ("  Precision" if idx == 0 else ""),
                va="center",
                ha="left",
                fontsize=7.5,
                color=accent if idx == 0 else INK,
                fontweight="bold" if idx == 0 else "normal",
            )
        if r_val is not None:
            all_vals.append(r_val)
            if r_lo is not None:
                all_vals.append(r_lo)
            if r_lo is not None and r_hi is not None:
                ax_dom.hlines(idx + offset, r_lo, r_hi, color=INK, lw=1.6, zorder=4)
            ax_dom.scatter(
                r_val,
                idx + offset,
                s=38,
                facecolors="white",
                edgecolors=INK,
                linewidths=1.3,
                zorder=5,
            )
            ax_dom.text(
                (r_hi if r_hi is not None else r_val) + 0.012,
                idx + offset,
                f"{r_val:.2f}" + ("  Recall" if idx == 0 else ""),
                va="center",
                ha="left",
                fontsize=7.5,
                color=INK,
                fontweight="bold" if idx == 0 else "normal",
            )
        if p_val is not None and r_val is not None:
            ax_dom.plot(
                [p_val, r_val],
                [idx - offset, idx + offset],
                color=HAIRLINE,
                lw=0.8,
                zorder=3,
            )

    min_v = min(all_vals) if all_vals else 0.0
    x_lo = 0.40 if min_v >= 0.48 else (0.20 if min_v >= 0.25 else 0.0)
    ticks = [t for t in (0.0, 0.2, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0) if t >= x_lo]
    ax_dom.set_yticks(y_pos)
    ax_dom.set_yticklabels([GROUP_LABELS[g] for g in GROUP_ORDER], fontsize=8.4, color=INK)
    ax_dom.set_ylim(len(GROUP_ORDER) - 0.42, -0.58)
    ax_dom.set_xlim(x_lo, 1.18 if scratch_arm is not None else 1.13)
    ax_dom.set_xticks(ticks)
    legend_note = (
        f"Score vs. expert-adjudicated reference ({arm_labels.get(focal, focal)} vs. {arm_labels[scratch_arm]}; 95% CI)"
        if scratch_arm is not None
        else f"Score across scientific layers ({arm_labels.get(focal, focal)}; grey dots: comparison arms)"
    )
    ax_dom.set_xlabel(legend_note, fontsize=7.9, color=SUBINK)
    ax_dom.grid(axis="x", color=HAIRLINE, linewidth=0.5, alpha=0.6)
    _clean_spines(ax_dom, keep_left=False, keep_bottom=True)
    ax_dom.tick_params(axis="y", length=0)
    _panel_label(ax_dom, dom_letter, x=-0.14, y=1.06)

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
    plt: Any,
    np: Any,
    lama: Any,
    margin_f1: float = 0.01,
) -> list[Path]:
    """Fig. 4: Tufte Cost-Quality Pareto frontier + horizontal paired ΔF1 / Δcost forest."""

    from matplotlib.ticker import FixedLocator, FuncFormatter, NullFormatter

    arm_rows = _read_csv(arm_summary_csv)
    palette = _style_palette(plt)
    accent = palette[0]

    width = float(getattr(lama, "TWO_COL_WIDTH", 7.2))
    non_base = [r for r in arm_rows if r.get("is_baseline") != "True"]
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
            and _flt(r.get("mean_cost_usd")) is not None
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
        key=lambda r: -(_flt(r.get("core_macro_f1")) or -1.0),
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

    written = _save_all(fig, out_dir, "ed_fig1_per_paper_and_complexity")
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
            f"{extra_pct:.0f}%" + (" extra" if idx == 0 else ""),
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
    ax_b.set_xlim(0.0, 134.0)
    ax_b.set_xticks([0, 25, 50, 75, 100])
    ax_b.set_xlabel("Rate (%)", fontsize=7.9, color=SUBINK)
    ax_b.set_title("Extra facts vs. verified runs", loc="left", fontsize=8.0, color=SUBINK, pad=10)
    _clean_spines(ax_b, keep_left=False, keep_bottom=True)
    ax_b.tick_params(axis="y", length=0)
    _panel_label(ax_b, "b", x=-0.10, y=1.08)

    written = _save_all(fig, out_dir, "ed_fig2_errors_and_grounding")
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

    handles, stage_labels = ax_b.get_legend_handles_labels()
    if not handles:
        handles, stage_labels = ax_a.get_legend_handles_labels()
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

    written = _save_all(fig, out_dir, "ed_fig3_stage_efficiency")
    plt.close(fig)
    return written


def generate_all_figures(
    data_dir: Path,
    output_dir: Path,
    *,
    arms_dir: Path | None = None,
    ab_overview: Path | None = None,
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
    written: list[Path] = []

    arm_summary = resolved / "arm_summary.csv"
    group_csv = resolved / "group_radar_metrics.csv"
    per_paper_csv = resolved / "per_paper_scores.csv"
    error_csv = resolved / "error_decomposition.csv"
    parity_csv = resolved / "physical_parity.csv"
    complexity_csv = resolved / "paper_complexity.csv"
    stage_csv = resolved / "stage_efficiency.csv"
    distill_csv = resolved / "distillation_summary.csv"
    if not distill_csv.is_file():
        distill_csv = data_dir / "distillation_study.csv"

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
    if arm_summary.is_file():
        written.extend(
            plot_fig4_cost_quality_and_ofat(
                arm_summary,
                output_dir,
                plt=plt,
                np=np,
                lama=lama_aesthetics,
                margin_f1=margin_f1,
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
    ab_overview: Path | None = None,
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
        ab_overview=ab_overview,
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
