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

import json
import sys
from pathlib import Path
from typing import Any, Literal

import cyclopts

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _plot_ed import (  # noqa: E402, F401
    plot_ed_fig1_per_paper_and_complexity,
    plot_ed_fig2_errors_and_grounding,
    plot_ed_fig2_teacher_and_repeatability,
    plot_ed_fig3_stage_efficiency,
    plot_ed_fig6_ab_telemetry_and_bias,
)
from _plot_helpers import (  # noqa: E402, F401
    GROUP_LABELS,
    GROUP_ORDER,
    OBSERVABLE_DISPLAY,
    OBSERVABLE_ORDER,
    STAGE_ORDER,
    _flt,
)
from _plot_main import (  # noqa: E402, F401
    plot_fig2_physical_fidelity,
    plot_fig3_expert_ab,
    plot_fig4_cost_quality_and_ofat,
)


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
