"""Render vector publication diagrams for Fig. 1 and Extended Data Fig. 1.

Produces:
- ``fig1_living_resource.{pdf,png,svg}``: Living-archive 4-step ribbon + Main/SI
  study-graph anatomy (a), flat-DB vs. v2 relational capability dumbbell (b), and
  Human-AI curation frontier (c, accepts measured recall/time/cost flags).
- ``ed_fig1_method_and_schema.{pdf,png,svg}``: Full 6-stage claim-first hybrid
  extraction blueprint mapping 1-to-1 to OFAT levers (a) and the strict Pydantic v2
  ``StudyExtraction`` relational entity-relationship schema (b).
"""

from __future__ import annotations

from pathlib import Path

import cyclopts

INK = "#1a1f24"
SUB = "#4b5563"
MUTED = "#8c959f"
LINE = "#d4dce3"
WASH = "#f6f8fa"
BLUE = "#1d5685"
BLUE_LT = "#e8f1f8"
TEAL = "#26798e"
TEAL_LT = "#e6f4f7"
AMBER = "#c47424"
AMBER_LT = "#fbf1e4"
GREEN = "#2b7338"
GREEN_LT = "#eaf4ec"
PLUM = "#66548c"
PLUM_LT = "#f1eef7"


def _save_all(fig, output_dir: Path, stem: str) -> list[Path]:
    import matplotlib.pyplot as plt

    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        path = output_dir / f"{stem}.{ext}"
        fig.savefig(path, dpi=300 if ext == "png" else None, bbox_inches="tight", facecolor="white")
        written.append(path)
    plt.close(fig)
    return written


def _clean_ax(ax, *, left: bool = True, bottom: bool = True) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(left)
    ax.spines["bottom"].set_visible(bottom)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(SUB)
        ax.spines[spine].set_linewidth(0.7)
    ax.tick_params(colors=SUB, width=0.7, length=3.0)


def render_fig1_living_resource(
    output_dir: Path,
    *,
    human_scratch_minutes: float = 45.0,
    human_scratch_recall: float = 0.48,
    hybrid_seconds: float = 40.0,
    hybrid_cost_usd: float = 0.48,
    hybrid_recall: float = 0.87,
    adjudicated_minutes: float = 6.0,
    adjudicated_recall: float = 0.96,
) -> list[Path]:
    """Render Fig. 1 (living-archive ribbon + study-graph anatomy + capability & frontier)."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patches as mpatches
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.lines import Line2D
    from matplotlib.patches import FancyBboxPatch

    try:
        import lama_aesthetics

        lama_aesthetics.get_style("main")
    except ImportError:
        pass

    fig = plt.figure(figsize=(9.8, 6.8))
    gs = fig.add_gridspec(
        2,
        2,
        height_ratios=[1.62, 1.0],
        width_ratios=[1.12, 1.0],
        hspace=0.38,
        wspace=0.36,
        top=0.95,
        bottom=0.08,
        left=0.04,
        right=0.97,
    )

    # Panel a: 4-step living-archive ribbon + Main/SI -> Solar Cell Stack -> 5 Layers
    ax = fig.add_subplot(gs[0, :])
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 56)
    ax.axis("off")
    ax.text(-0.015, 1.00, "a", transform=ax.transAxes, fontsize=10.5, fontweight="bold", color=INK, va="bottom")

    ribbon_steps = [
        (0.5, 22.0, "1. Autonomous Watcher", "Monitors new PSC papers + SI", SUB),
        (25.2, 23.0, "2. Claim-First Hybrid Engine", r"Docling $\rightarrow$ Ledger $\rightarrow$ Gated Repair", BLUE),
        (51.0, 24.0, "3. Relational v2 Study Graph", "5 linked layers, Pint units, bbox", TEAL),
        (77.8, 21.7, "4. Living NOMAD Archive", "FAIR deposit + click-to-PDF review", GREEN),
    ]
    for rx, rw, rtitle, rsub, rcol in ribbon_steps:
        ax.add_patch(FancyBboxPatch((rx, 49.4), rw, 5.2, boxstyle="round,pad=0.08,rounding_size=0.4", facecolor=WASH, edgecolor="none"))
        ax.add_patch(mpatches.Rectangle((rx, 49.4), 0.75, 5.2, facecolor=rcol, edgecolor="none"))
        ax.text(rx + 1.4, 53.7, rtitle, fontsize=6.2, fontweight="bold", color=rcol, va="top")
        ax.text(rx + 1.4, 51.3, rsub, fontsize=5.35, color=SUB, va="top")
    for ax0, ax1 in ((22.6, 25.0), (48.3, 50.8), (75.1, 77.6)):
        ax.annotate("", xy=(ax1, 52.0), xytext=(ax0, 52.0), arrowprops={"arrowstyle": "->", "color": MUTED, "lw": 1.0})

    ax.text(8.5, 47.0, "SOURCE DOCUMENTS", fontsize=6.8, fontweight="bold", color=MUTED, ha="center")
    ax.text(31.5, 47.0, "LINKED DEVICE FAMILY", fontsize=6.8, fontweight="bold", color=MUTED, ha="center")
    ax.text(72.5, 47.0, "FIVE ORTHOGONAL STRUCTURED LAYERS (FULL SCHEMA IN ED FIG. 1)", fontsize=6.8, fontweight="bold", color=MUTED, ha="center")
    ax.plot([0.5, 16.5], [45.6, 45.6], color=LINE, lw=0.8)
    ax.plot([21.5, 41.5], [45.6, 45.6], color=LINE, lw=0.8)
    ax.plot([47.5, 99.0], [45.6, 45.6], color=LINE, lw=0.8)

    # Main PDF & SI sheets
    ax.add_patch(FancyBboxPatch((1.2, 21.5), 14.8, 22.0, boxstyle="round,pad=0.2,rounding_size=0.6", facecolor="white", edgecolor="#9aa3ad", lw=0.8))
    ax.text(2.1, 42.3, "Main paper", fontsize=7.2, fontweight="bold", color=INK, va="top")
    for yl in (39.1, 37.7, 36.3, 29.7, 28.3):
        ax.plot([2.2, 14.8], [yl, yl], color="#e5e9ee", lw=1.4)
    ax.add_patch(mpatches.Rectangle((2.0, 31.3), 13.2, 3.8, facecolor="#d9e8f5", edgecolor="none"))
    ax.text(2.5, 34.2, "Tab. 1  JV + SPO + EQE", fontsize=5.7, fontweight="bold", color=BLUE, va="top")
    ax.text(2.5, 32.6, "Control vs. SAM (n=24)", fontsize=5.4, color=INK, va="top")
    ax.add_patch(mpatches.Rectangle((2.0, 22.9), 13.2, 4.0, facecolor="#daeff3", edgecolor="none"))
    ax.text(2.5, 26.0, "Fig. 4  ISOS-L-1", fontsize=5.7, fontweight="bold", color=TEAL, va="top")
    ax.text(2.5, 24.4, r"$T_{80}$ = 1,240 h (encap.)", fontsize=5.4, color=INK, va="top")

    ax.add_patch(FancyBboxPatch((1.2, 1.8), 14.8, 17.0, boxstyle="round,pad=0.2,rounding_size=0.6", facecolor=WASH, edgecolor=AMBER, lw=0.8, ls="--"))
    ax.text(2.1, 17.6, "Supporting Info", fontsize=7.2, fontweight="bold", color=AMBER, va="top")
    for yl in (14.6, 13.2):
        ax.plot([2.2, 14.8], [yl, yl], color="#e5e9ee", lw=1.3)
    ax.add_patch(mpatches.Rectangle((2.0, 3.4), 13.2, 8.6, facecolor="#f9ebd9", edgecolor="none"))
    ax.text(2.5, 11.1, "Methods S2 (SI p.7)", fontsize=5.7, fontweight="bold", color=AMBER, va="top")
    ax.text(
        2.5,
        9.2,
        "Spin Me-4PACz\n100 $^\\circ$C, 10 min (N$_2$)\nFA$_{0.9}$Cs$_{0.1}$PbI$_3$ + CB\nAnneal 100 $^\\circ$C, 30 min",
        fontsize=5.2,
        color=INK,
        va="top",
    )

    # Solar cell cross-section
    stack_x, stack_w = 22.8, 17.4
    layers_vis = [
        (35.6, 3.8, "#d4dce3", INK, "Ag electrode (100 nm)"),
        (31.4, 4.0, "#c8dfea", INK, r"C$_{60}$ / BCP  (ETL)"),
        (23.0, 8.2, "#2f5f8a", "white", "AbsorberComponent\nFA$_{0.9}$Cs$_{0.1}$PbI$_3$  (1.54 eV)\n[Layer-scoped: single / tandem]"),
        (18.6, 4.2, "#e8c49a", INK, "Me-4PACz SAM  (HTL)"),
        (14.6, 3.8, "#e6eaee", INK, "ITO / Glass substrate"),
    ]
    for y0, h, fc, tc, lbl in layers_vis:
        ax.add_patch(mpatches.Rectangle((stack_x, y0), stack_w, h, facecolor=fc, edgecolor="white", lw=1.0))
        ax.text(stack_x + stack_w / 2, y0 + h / 2, lbl, ha="center", va="center", fontsize=5.9, color=tc, fontweight="bold" if fc == "#2f5f8a" else "normal")

    ax.text(stack_x + stack_w / 2, 12.2, "Paired arms in same lab:", ha="center", va="top", fontsize=6.5, fontweight="bold", color=INK)
    ax.text(stack_x + stack_w / 2, 9.4, r"Control (PTAA)  $\leftrightarrow$  Treated (SAM)", ha="center", va="top", fontsize=6.2, color=BLUE, fontweight="bold")
    ax.text(stack_x + stack_w / 2, 6.0, "Every value carries:\nblock_id + PDF bbox + Pint unit", ha="center", va="top", fontsize=5.9, color=SUB)

    strips = [
        (37.4, BLUE, "1. Paired Control vs. Treated", r"Treated 25.4% vs. Control 23.1% $\rightarrow$ de-confounded +2.3% PCE, +58 mV $V_{\mathrm{oc}}$", "Main p.4 Tab.1"),
        (28.6, TEAL, "2. Multi-Protocol Measurement Integrity", r"Same cell: JV rev 25.4% | JV fwd 25.1% | SPO 25.0% | EQE 25.6 mA cm$^{-2}$ | Cert. 24.9%", "Main p.4-5"),
        (19.8, PLUM, "3. Batch Reproducibility (PopulationStatistic)", r"Mean 24.6 $\pm$ 0.4% (n = 24 cells) $\rightarrow$ separates hero-cell inflation (+0.8%) from batch gain", "Main p.4 Tab.1"),
        (11.0, GREEN, "4. Attributed Multi-Checkpoint Stability", r"ISOS-L-1 encapsulated: 0 h $\rightarrow$ 500 h $\rightarrow$ $T_{80}$ = 1,240 h  [link_status: explicit_family_link]", "Main p.6 Fig.4"),
        (2.2, AMBER, "5. Ordered Main + SI Processing Recipe", r"Step 1 Spin SAM $\rightarrow$ Step 2 Anneal 100 $^{\circ}$C $\rightarrow$ Step 3 CB antisolvent $\rightarrow$ Step 4 Anneal 30 min", "SI p.7 Sec.S2"),
    ]
    for y0, col, head_t, detail_t, cite_t in strips:
        ax.add_patch(mpatches.Rectangle((48.2, y0), 50.8, 7.2, facecolor=WASH, edgecolor="none"))
        ax.add_patch(mpatches.Rectangle((48.2, y0), 1.1, 7.2, facecolor=col, edgecolor="none"))
        ax.text(50.3, y0 + 6.1, head_t, fontsize=7.0, fontweight="bold", color=col, va="top")
        ax.text(98.2, y0 + 6.1, cite_t, fontsize=5.9, color=MUTED, va="top", ha="right")
        ax.text(50.3, y0 + 3.2, detail_t, fontsize=6.1, color=INK, va="top")

    ax.annotate("", xy=(22.4, 29.4), xytext=(16.2, 33.1), arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 1.0, "alpha": 0.8})
    ax.annotate("", xy=(22.4, 23.4), xytext=(16.2, 24.9), arrowprops={"arrowstyle": "->", "color": TEAL, "lw": 1.0, "alpha": 0.8})
    ax.annotate("", xy=(22.4, 20.4), xytext=(16.2, 8.6), arrowprops={"arrowstyle": "->", "color": AMBER, "lw": 1.0, "alpha": 0.85, "connectionstyle": "arc3,rad=-0.12"})
    for ty, col in ((41.0, BLUE), (32.2, TEAL), (23.4, PLUM), (14.6, GREEN), (5.8, AMBER)):
        ax.annotate("", xy=(47.8, ty), xytext=(40.5, 27.0), arrowprops={"arrowstyle": "->", "color": col, "lw": 0.9, "alpha": 0.75})

    # Panel b: Schema capability dumbbell
    ax_b = fig.add_subplot(gs[1, 0])
    features = [
        "Single-cell champion JV",
        "Multi-protocol same cell (rev/fwd/SPO/EQE)",
        "Paired control, treated & negative/low-PCE sweeps",
        r"Batch population (mean $\pm$ SD, n)",
        "Layer-scoped tandem subcells",
        "Explicit stability specimen link_status",
        "Ordered SI recipes + PDF bbox provenance",
    ]
    old_db = [1.0, 0.45, 0.0, 0.0, 0.0, 0.0, 0.0]
    for i, old_v in enumerate(old_db):
        ax_b.plot([old_v, 1.0], [i, i], color=LINE, lw=1.4, zorder=2)
        if old_v == 0.0:
            ax_b.scatter(0.0, i, s=34, facecolors="white", edgecolors=MUTED, lw=1.2, zorder=4)
        elif old_v < 1.0:
            ax_b.scatter(0.5, i, s=36, color=MUTED, zorder=4)
        else:
            ax_b.scatter(1.0, i, s=36, color=MUTED, zorder=4)
        ax_b.scatter(1.0 + (0.04 if old_v == 1.0 else 0.0), i, s=44, color=BLUE, zorder=5)

    ax_b.set_yticks(np.arange(len(features)))
    ax_b.set_yticklabels(features, fontsize=7.4, color=INK)
    ax_b.set_ylim(len(features) - 0.45, -0.75)
    ax_b.set_xlim(-0.12, 1.18)
    ax_b.set_xticks([0.0, 0.5, 1.0])
    ax_b.set_xticklabels(["Not represented", "Flat / partial", "Relational + verified"], fontsize=7.2)
    ax_b.set_title("Schema capability: 2022 flat DB vs. PERLA", loc="left", fontsize=8.3, color=INK, pad=22)
    ax_b.grid(axis="x", color=LINE, lw=0.5, alpha=0.6)
    _clean_ax(ax_b, left=False)
    ax_b.tick_params(axis="y", length=0)
    ax_b.legend(
        handles=[
            Line2D([], [], marker="o", linestyle="none", ms=5, color=MUTED, label="Flat CSV DB (2022)"),
            Line2D([], [], marker="o", linestyle="none", ms=5.5, color=BLUE, label="PERLA Extract (v2)"),
        ],
        loc="lower left",
        bbox_to_anchor=(-0.02, 0.995),
        ncol=2,
        frameon=False,
        fontsize=7.0,
        handletextpad=0.3,
        columnspacing=1.0,
    )
    ax_b.text(-0.52, 1.15, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel c: Human-AI curation frontier
    ax_c = fig.add_subplot(gs[1, 1])
    hybrid_min = max(hybrid_seconds / 60.0, 0.1)
    speedup = int(round(human_scratch_minutes / hybrid_min))
    ax_c.scatter(human_scratch_minutes, human_scratch_recall, s=62, marker="s", color=MUTED, zorder=5)
    ax_c.scatter(hybrid_min, hybrid_recall, s=62, marker="o", color=BLUE, zorder=5)
    ax_c.scatter(adjudicated_minutes, adjudicated_recall, s=62, marker="D", color=AMBER, zorder=5)
    ax_c.annotate("", xy=(hybrid_min * 1.25, hybrid_recall - 0.015), xytext=(human_scratch_minutes * 0.82, human_scratch_recall + 0.025), arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 1.1, "ls": "--", "alpha": 0.72})
    ax_c.annotate("", xy=(adjudicated_minutes * 0.84, adjudicated_recall - 0.008), xytext=(hybrid_min * 1.35, hybrid_recall + 0.012), arrowprops={"arrowstyle": "->", "color": AMBER, "lw": 1.1, "ls": "--", "alpha": 0.72})
    ax_c.text(human_scratch_minutes, max(0.38, human_scratch_recall - 0.04), f"Human from scratch\n~{human_scratch_minutes:.0f} min/paper", ha="right", va="top", fontsize=6.9, color=SUB)
    ax_c.text(hybrid_min * 0.85, hybrid_recall - 0.085, f"PERLA Hybrid\n~{hybrid_seconds:.0f} s | ~{hybrid_cost_usd:.2f} USD", ha="left", va="top", fontsize=7.0, fontweight="bold", color=BLUE)
    ax_c.text(adjudicated_minutes * 1.25, adjudicated_recall, f"Human + LLM\n~{adjudicated_minutes:.0f} min verify", ha="left", va="center", fontsize=7.0, fontweight="bold", color=AMBER)
    mid_x = float(np.sqrt(hybrid_min * human_scratch_minutes))
    mid_y = 0.5 * (hybrid_recall + human_scratch_recall)
    ax_c.text(mid_x, mid_y, f"~{speedup}x faster &\nhigher recall", fontsize=6.7, color=BLUE, ha="center", va="center", bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.8})
    ax_c.set_xscale("log")
    ax_c.set_xlim(0.32, 95)
    ax_c.set_ylim(min(0.36, human_scratch_recall - 0.14), 1.03)
    ax_c.set_xticks([0.5, 1, 5, 15, 60])
    ax_c.set_xticklabels(["30 s", "1 min", "5 min", "15 min", "1 h"], fontsize=7.4)
    ax_c.set_xlabel("Expert / compute time per paper (log scale)", fontsize=7.5, color=SUB)
    ax_c.set_ylabel("Extraction completeness (recall)", fontsize=7.5, color=SUB)
    ax_c.set_title("Human-AI curation frontier", loc="left", fontsize=8.3, color=INK, pad=22)
    _clean_ax(ax_c)
    ax_c.text(-0.18, 1.15, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    return _save_all(fig, output_dir, "fig1_living_resource")


def render_ed_fig1_method_and_schema(output_dir: Path) -> list[Path]:
    """Render Extended Data Fig. 1 (6-stage extraction pipeline + Pydantic v2 schema)."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patches as mpatches
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    try:
        import lama_aesthetics

        lama_aesthetics.get_style("main")
    except ImportError:
        pass

    def draw_stage(ax, x, y, w, h, num, title, body, tag, accent, fill=WASH):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.12,rounding_size=0.45", facecolor=fill, edgecolor=LINE, linewidth=0.75, zorder=2))
        ax.add_patch(mpatches.Rectangle((x, y + h - 0.72), w, 0.72, facecolor=accent, edgecolor="none", zorder=3))
        ax.text(x + 0.55, y + h - 1.55, f"{num}. {title}", fontsize=6.6, fontweight="bold", color=INK, va="top", ha="left", zorder=4)
        ax.text(x + 0.55, y + h - 4.05, body, fontsize=5.65, color=SUB, va="top", ha="left", linespacing=1.32, zorder=4)
        if tag:
            ax.text(x + 0.55, y + 0.65, tag, fontsize=5.25, fontweight="bold", color=accent, va="bottom", ha="left", zorder=4)

    def draw_entity(ax, x, y, w, h, title, subtitle, fields, accent, header_fill):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.10,rounding_size=0.45", facecolor="white", edgecolor=LINE, linewidth=0.85, zorder=2))
        ax.add_patch(mpatches.Rectangle((x, y + h - 3.9), w, 3.9, facecolor=header_fill, edgecolor="none", zorder=3))
        ax.add_patch(mpatches.Rectangle((x, y + h - 3.9), 0.7, 3.9, facecolor=accent, edgecolor="none", zorder=4))
        ax.text(x + 1.25, y + h - 0.85, title, fontsize=6.7, fontweight="bold", color=accent, va="top", ha="left", zorder=5)
        ax.text(x + 1.25, y + h - 2.45, subtitle, fontsize=5.25, color=SUB, va="top", ha="left", zorder=5)
        ax.text(x + 0.95, y + h - 4.65, fields, fontsize=5.45, color=INK, va="top", ha="left", linespacing=1.35, zorder=5)

    fig = plt.figure(figsize=(10.2, 7.3))
    gs = fig.add_gridspec(2, 1, height_ratios=[0.95, 1.32], hspace=0.14, top=0.96, bottom=0.04, left=0.025, right=0.98)

    # Panel a: 6-stage claim-first pipeline
    ax_a = fig.add_subplot(gs[0])
    ax_a.set_xlim(0, 100)
    ax_a.set_ylim(0, 34)
    ax_a.axis("off")
    ax_a.text(0.0, 33.4, "a", fontsize=10.5, fontweight="bold", color=INK, va="top", ha="left")
    ax_a.text(2.4, 33.2, "Claim-first hybrid extraction pipeline (stages map 1-to-1 to OFAT ablations in Fig. 4b)", fontsize=8.3, fontweight="bold", color=INK, va="top")

    for x0, x1, zlbl, zcol in (
        (0.8, 30.8, "DETERMINISTIC INGESTION", MUTED),
        (33.2, 66.2, "CLAIM-FIRST HYBRID EXTRACTION", BLUE),
        (68.6, 99.2, "GATED CORRECTION, VALIDATION & EXPORT", GREEN),
    ):
        ax_a.plot([x0, x1], [28.7, 28.7], color=zcol, lw=1.0, alpha=0.55)
        ax_a.text((x0 + x1) / 2, 29.4, zlbl, fontsize=5.8, fontweight="bold", color=zcol, ha="center", va="bottom")

    card_y, card_h = 10.6, 16.2
    stages = [
        (0.8, 14.2, "1", "Parse Main + SI", "Docling layout & table\nparser on main PDF\n+ Supporting Info.\nEmits EvidenceBlocks\n(page, section, bbox).", "Ablation: -SI, -Docling", SUB, WASH),
        (16.6, 14.2, "2", "Distill & Window", "Deterministic back-\nmatter filter strips\nrefs/boilerplate.\nPartitions blocks into\nbounded windows.", "Ablation: -Distill", SUB, WASH),
        (33.2, 15.4, "3", "Claim Ledger", "Windowed reader extracts\natomic source-quoted\nclaims & entities before\nschema assembly.\nNo premature flattening.", "Hybrid: fast reader LLM", TEAL, TEAL_LT),
        (50.4, 15.8, "4", "Global Assembly", "Reconciles full ClaimLedger\n+ supporting evidence spans\ninto strict StudyExtraction\nJSON (extra='forbid',\nconstrained decoding).", "Hybrid: frontier LLM", BLUE, BLUE_LT),
        (68.6, 14.8, "5", "Refine & Repair", "Adaptive 2nd-pass review\n+ deterministic quote/\npointer fix + targeted\nrepair on schema/quote\ndefects only.", "Ablation: -Refine, -Repair", AMBER, AMBER_LT),
        (85.0, 14.2, "6", "Validate & Export", "Drops unsupported opt.\nclaims; checks source &\ncoverage audits.\nPint unit normalization,\nNOMAD & review UI.", "Ablation: -Enrich", GREEN, GREEN_LT),
    ]
    for x, w, num, title, body, tag, accent, fill in stages:
        draw_stage(ax_a, x, card_y, w, card_h, num, title, body, tag, accent, fill)
    for x0, x1 in ((15.0, 16.5), (30.8, 33.1), (48.6, 50.3), (66.2, 68.5), (83.4, 84.9)):
        ax_a.annotate("", xy=(x1, card_y + card_h / 2), xytext=(x0, card_y + card_h / 2), arrowprops={"arrowstyle": "->", "color": SUB, "lw": 1.1})

    ax_a.add_patch(FancyBboxPatch((0.8, 1.4), 47.8, 6.5, boxstyle="round,pad=0.12,rounding_size=0.4", facecolor="#f9fafb", edgecolor=LINE, lw=0.75))
    ax_a.add_patch(mpatches.Rectangle((0.8, 1.4), 0.9, 6.5, facecolor=BLUE, edgecolor="none"))
    ax_a.text(2.6, 6.7, "Full-Document Evidence Index (Main + SI)", fontsize=6.4, fontweight="bold", color=INK, va="top")
    ax_a.text(2.6, 4.3, "Every parsed block retains immutable block_id, PDF page, section path, and [x0, y0, x1, y1]\nbounding box; windowed ClaimLedger quotes anchor downstream assembly and click-to-PDF review.", fontsize=5.5, color=SUB, va="top", linespacing=1.35)
    ax_a.annotate("", xy=(8.0, 8.0), xytext=(8.0, 10.5), arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 0.95})
    ax_a.annotate("", xy=(40.9, 10.5), xytext=(40.9, 8.0), arrowprops={"arrowstyle": "->", "color": TEAL, "lw": 0.95, "ls": "--"})

    ax_a.add_patch(FancyBboxPatch((50.4, 1.4), 48.8, 6.5, boxstyle="round,pad=0.12,rounding_size=0.4", facecolor="#f9fafb", edgecolor=LINE, lw=0.75))
    ax_a.add_patch(mpatches.Rectangle((50.4, 1.4), 0.9, 6.5, facecolor=AMBER, edgecolor="none"))
    ax_a.text(52.2, 6.7, "Monotonicity Gate & Audit Trail (prevents silent regressions)", fontsize=6.4, fontweight="bold", color=INK, va="top")
    ax_a.text(52.2, 4.3, "Refinement & targeted repair candidates are accepted ONLY if grounded validation &\nclaim-coverage do not regress; emits validation.json & verified / needs_review status.", fontsize=5.5, color=SUB, va="top", linespacing=1.35)
    ax_a.annotate("", xy=(58.3, 8.0), xytext=(58.3, 10.5), arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 0.9, "ls": "--"})
    ax_a.annotate("", xy=(76.0, 8.0), xytext=(76.0, 10.5), arrowprops={"arrowstyle": "<->", "color": AMBER, "lw": 0.95, "ls": "--"})

    # Panel b: Relational Pydantic v2 schema
    ax_b = fig.add_subplot(gs[1])
    ax_b.set_xlim(0, 100)
    ax_b.set_ylim(0, 48)
    ax_b.axis("off")
    ax_b.text(0.0, 47.4, "b", fontsize=10.5, fontweight="bold", color=INK, va="top", ha="left")
    ax_b.text(2.4, 47.2, "Relational v2 StudyExtraction schema (StrictModel: extra='forbid', strict=True, cross-field validators)", fontsize=8.3, fontweight="bold", color=INK, va="top")

    ax_b.add_patch(FancyBboxPatch((0.8, 39.2), 98.4, 5.2, boxstyle="round,pad=0.10,rounding_size=0.4", facecolor=INK, edgecolor="none", zorder=2))
    ax_b.text(2.2, 42.9, "StudyExtraction", fontsize=7.6, fontweight="bold", color="white", va="center", zorder=3)
    ax_b.text(18.2, 42.9, "paper: PaperMetadata(title, doi)   |   5 orthogonal entity collections (never flattened across reporting levels)   |   unresolved_notes: list[str]", fontsize=6.1, color="#d8dee4", va="center", zorder=3)
    ax_b.text(2.2, 40.4, "Replaces flat 1-row-per-champion tables with explicit foreign keys (family_id, device_id, layer_id) and source-backed atomic ReportedValue records", fontsize=5.55, color="#a7b3bf", va="center", zorder=3)

    draw_entity(ax_b, 0.8, 10.2, 33.0, 26.4, "1. DeviceFamily  [family_id]", "Shared architecture & ordered fabrication (1..N per paper)", "polarity: n-i-p | p-i-n | tandem | other\nlabel, variant, architecture, full_stack_raw", BLUE, BLUE_LT)
    for sx, sy, sw, sh, stitle, sbody, scol in (
        (2.1, 21.6, 30.4, 6.5, "layers: Layer[]  [layer_id, sequence]", "role (HTL/ETL/absorber/...) | material | constituents[]\n" + r"material_form $\leftrightarrow$ material_form_raw  (validator)", BLUE),
        (2.1, 16.1, 30.4, 4.8, r"absorbers: AbsorberComponent[]  [$\rightarrow$ layer_id]", "Layer-scoped formula, bandgap & constituents (tandem-safe)", TEAL),
        (2.1, 11.0, 30.4, 4.4, r"processing_steps: ProcessingStep[]  [$\rightarrow$ target_layer_ids]", "Ordered operation, materials & generic ReportedValue conditions", AMBER),
    ):
        ax_b.add_patch(FancyBboxPatch((sx, sy), sw, sh, boxstyle="round,pad=0.06,rounding_size=0.3", facecolor=WASH, edgecolor=LINE, lw=0.65, zorder=4))
        ax_b.add_patch(mpatches.Rectangle((sx, sy), 0.55, sh, facecolor=scol, edgecolor="none", zorder=5))
        ax_b.text(sx + 1.1, sy + sh - 0.55, stitle, fontsize=5.75, fontweight="bold", color=scol, va="top", zorder=6)
        ax_b.text(sx + 1.1, sy + sh - 2.35, sbody, fontsize=5.2, color=INK, va="top", linespacing=1.28, zorder=6)

    draw_entity(
        ax_b, 36.8, 23.2, 29.2, 13.4, "2. IndividualDevice  [device_id]", r"Single measured cell (FK $\rightarrow$ family_id?)",
        "champion_status: yes | no | not_reported\nselection_basis: champion | representative\n"
        + r"  [Validator: champion_status $\leftrightarrow$ selection_basis]"
        + "\nsubject_context: treatment_stage (film vs. cell),\n  treated_material, conditions[]\nreported_properties[] (device-specific diffs)",
        TEAL, TEAL_LT,
    )
    draw_entity(
        ax_b, 36.8, 10.2, 29.2, 10.8, "3. PerformanceObservation", r"Protocol-specific readout (FK $\rightarrow$ device_id)",
        "measurement_type: jv_scan | stabilized_power_output |\n  certified_measurement | eqe_integrated_current\nscan_direction: reverse | forward | n/a\nmeasurement_conditions[], atomic metrics[]",
        BLUE, BLUE_LT,
    )
    draw_entity(
        ax_b, 69.2, 24.6, 30.0, 12.0, "4. PopulationStatistic", r"Batch summary (FK $\rightarrow$ family_id?)",
        "statistic_type: mean | median | SD | range | dist.\n" + r"sample_size (n $\geq$ 1), error_bar_type" + "\nmeasurement_type, scan_direction\nsubjects: SubjectContext[], atomic metrics[]",
        PLUM, PLUM_LT,
    )
    draw_entity(
        ax_b, 69.2, 10.2, 30.0, 12.6, "5. StabilityTest  [link_status]", r"Aging track (FK $\rightarrow$ device_id? or family_id?)",
        "link_status (validated against FKs):\n  explicit_device_link | explicit_family_link |\n  stability_specimen_only | not_reported\nconditions[], checkpoints: StabilityCheckpoint[]\n  (per-stage time, conditions[], outcomes[])",
        GREEN, GREEN_LT,
    )

    for rx in (17.3, 51.4, 84.2):
        ax_b.annotate("", xy=(rx, 36.8), xytext=(rx, 39.1), arrowprops={"arrowstyle": "->", "color": MUTED, "lw": 0.9})
    ax_b.annotate("", xy=(36.6, 30.8), xytext=(33.9, 30.8), arrowprops={"arrowstyle": "->", "color": TEAL, "lw": 1.15})
    ax_b.text(35.25, 31.6, "1:N", fontsize=5.2, fontweight="bold", color=TEAL, ha="center")
    ax_b.annotate("", xy=(51.4, 21.15), xytext=(51.4, 23.1), arrowprops={"arrowstyle": "->", "color": BLUE, "lw": 1.15})
    ax_b.text(52.2, 22.0, "1:N  device_id (multi-protocol)", fontsize=5.2, fontweight="bold", color=BLUE, ha="left", va="center")
    ax_b.annotate("", xy=(69.0, 17.5), xytext=(66.1, 25.0), arrowprops={"arrowstyle": "->", "color": GREEN, "lw": 1.0, "ls": "--", "connectionstyle": "arc3,rad=0.12"})
    ax_b.text(67.55, 22.8, "device_id\n(if explicit)", fontsize=4.9, color=GREEN, ha="center", va="center", bbox={"fc": "white", "ec": "none", "pad": 0.8})
    ax_b.plot([28.5, 28.5, 76.5], [36.6, 37.8, 37.8], color=PLUM, lw=0.95, ls="--", zorder=3)
    ax_b.annotate("", xy=(76.5, 36.65), xytext=(76.5, 37.85), arrowprops={"arrowstyle": "->", "color": PLUM, "lw": 0.95})
    ax_b.text(62.0, 37.8, "family_id (1:N batch stats)", fontsize=5.15, fontweight="bold", color=PLUM, ha="center", va="center", bbox={"fc": "white", "ec": "none", "pad": 0.9})

    ax_b.add_patch(FancyBboxPatch((0.8, 1.2), 98.4, 6.8, boxstyle="round,pad=0.10,rounding_size=0.4", facecolor=WASH, edgecolor=LINE, lw=0.8, zorder=2))
    ax_b.add_patch(mpatches.Rectangle((0.8, 1.2), 1.0, 6.8, facecolor=INK, edgecolor="none", zorder=3))
    ax_b.text(2.8, 6.8, "Universal Atomic & Provenance Primitives (required on every entity and metric above)", fontsize=6.5, fontweight="bold", color=INK, va="top", zorder=4)
    ax_b.text(2.8, 4.3, "ReportedValue:  { name, raw_value (verbatim), value_number, unit (Pint-normalized), evidence[] }  — atomic (never packs multiple table columns)", fontsize=5.6, color=INK, va="top", zorder=4)
    ax_b.text(2.8, 2.3, r"EvidenceCitation:  { block_id, quote }  $\rightarrow$  EvidenceBlock(source=main|si, page, section_path, PDF bbox)  — enforces 100% auditable grounding", fontsize=5.6, color=SUB, va="top", zorder=4)
    for gx in (17.3, 51.4, 84.2):
        ax_b.annotate("", xy=(gx, 10.0), xytext=(gx, 8.1), arrowprops={"arrowstyle": "->", "color": MUTED, "lw": 0.85, "ls": ":"})

    return _save_all(fig, output_dir, "ed_fig1_method_and_schema")


app = cyclopts.App(
    name="perla-plot-overview",
    help="Render vector publication diagrams for Fig. 1 and Extended Data Fig. 1.",
)


@app.default
def main(
    output_dir: Path = Path("experiments/benchmark/figures"),
    *,
    human_scratch_minutes: float = 45.0,
    human_scratch_recall: float = 0.48,
    hybrid_seconds: float = 40.0,
    hybrid_cost_usd: float = 0.48,
    hybrid_recall: float = 0.87,
    adjudicated_minutes: float = 6.0,
    adjudicated_recall: float = 0.96,
) -> None:
    written = render_fig1_living_resource(
        output_dir,
        human_scratch_minutes=human_scratch_minutes,
        human_scratch_recall=human_scratch_recall,
        hybrid_seconds=hybrid_seconds,
        hybrid_cost_usd=hybrid_cost_usd,
        hybrid_recall=hybrid_recall,
        adjudicated_minutes=adjudicated_minutes,
        adjudicated_recall=adjudicated_recall,
    )
    written.extend(render_ed_fig1_method_and_schema(output_dir))
    print(f"Rendered {len(written)} overview/blueprint files into {output_dir}:")
    for p in written:
        print(f"  - {p.name}")


if __name__ == "__main__":
    app()
