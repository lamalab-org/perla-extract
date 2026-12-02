#!/usr/bin/env python3
"""Create a minimal Vercel deployment directory for the review workbench."""

from __future__ import annotations

import shutil
from pathlib import Path

import click

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = REPO_ROOT / "review_workbench"
DEFAULT_OUTPUT = WORKBENCH_ROOT / ".vercel-build"


def copy_file(relative: str, output: Path, target_relative: str | None = None) -> None:
    source = REPO_ROOT / relative
    target = output / (target_relative or relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def prepare(output: Path) -> Path:
    """Build an isolated deploy bundle without copying papers or review data.

    Existing Vercel link metadata is preserved across rebuilds, while unsafe targets
    such as the repository or its Git metadata are rejected before replacement.
    """

    output = output.resolve()
    git_dir = (REPO_ROOT / ".git").resolve()
    if output == REPO_ROOT or output == git_dir or git_dir in output.parents:
        raise ValueError("Refusing unsafe deployment output directory")
    vercel_dir = output / ".vercel"
    saved_vercel_files = (
        {
            path.relative_to(vercel_dir): path.read_bytes()
            for path in vercel_dir.rglob("*")
            if path.is_file()
        }
        if vercel_dir.exists()
        else {}
    )
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    for saved_relative, contents in saved_vercel_files.items():
        target = vercel_dir / saved_relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)

    for relative_file in (
        "review_workbench/__init__.py",
        "review_workbench/auth.py",
        "review_workbench/adjudication.py",
        "review_workbench/completed_review.py",
        "review_workbench/ground_truth_export.py",
        "review_workbench/comparison_scores.py",
        "review_workbench/expert_comparison.py",
        "review_workbench/feedback_export.py",
        "review_workbench/grounding_check.py",
        "review_workbench/review_storage.py",
        "review_workbench/run_sources.py",
        "review_workbench/scorers.py",
        "review_workbench/server.py",
        "review_workbench/simple_comparison.py",
        "review_workbench/spreadsheet_review.py",
        "review_workbench/study_review.py",
        "review_workbench/study_diffs.py",
        "review_workbench/study_overview.py",
        "review_workbench/study_text.py",
        "src/perla_extract/__init__.py",
        "src/perla_extract/pydantic_model_reduced.py",
        "src/perla_extract/study_extraction/__init__.py",
        "src/perla_extract/study_extraction/artifacts.py",
        "src/perla_extract/study_extraction/compatibility.py",
        "src/perla_extract/study_extraction/evaluation.py",
        "src/perla_extract/study_extraction/evidence.py",
        "src/perla_extract/study_extraction/enrichment.py",
        "src/perla_extract/study_extraction/identifiers.py",
        "src/perla_extract/study_extraction/models.py",
        "src/perla_extract/study_extraction/reference_io.py",
        "src/perla_extract/study_extraction/reference_release.py",
        "src/perla_extract/study_extraction/scoring_claims.py",
        "src/perla_extract/study_extraction/scoring_context.py",
        "src/perla_extract/study_extraction/scoring_coverage.py",
        "src/perla_extract/study_extraction/scoring_diagnostics.py",
        "src/perla_extract/study_extraction/scoring_explanation.py",
        "src/perla_extract/study_extraction/scoring_facts.py",
        "src/perla_extract/study_extraction/scoring_fields.py",
        "src/perla_extract/study_extraction/scoring_identity.py",
        "src/perla_extract/study_extraction/scoring_layers.py",
        "src/perla_extract/study_extraction/scoring_process.py",
        "src/perla_extract/study_extraction/scoring_protocol.py",
        "src/perla_extract/study_extraction/scoring_requirements.py",
        "src/perla_extract/study_extraction/scoring_vocabulary.py",
        "src/perla_extract/study_extraction/units.py",
        "src/perla_extract/study_extraction/validation.py",
        "src/perla_extract/study_extraction/vocabulary.py",
    ):
        copy_file(relative_file, output)

    copy_file("review_workbench/api/index.py", output, "api/index.py")
    shutil.copytree(
        WORKBENCH_ROOT / "review_app",
        output / "review_workbench" / "review_app",
    )
    shutil.copy2(WORKBENCH_ROOT / "pyproject.toml", output / "pyproject.toml")
    shutil.copy2(WORKBENCH_ROOT / "vercel.json", output / "vercel.json")
    return output


@click.command()
@click.option(
    "--output",
    type=click.Path(path_type=Path),
    default=DEFAULT_OUTPUT,
    show_default=True,
)
def main(output: Path) -> None:
    """Prepare the minimal, data-free Vercel deployment bundle."""

    click.echo(prepare(output))


if __name__ == "__main__":
    main()
