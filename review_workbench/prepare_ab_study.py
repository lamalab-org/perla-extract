"""Batch-prepare a blinded A/B study comparing old Perovskite DB records vs. LLM extractions.

Reads one TOML manifest listing DOIs, source PDFs, historical Perovskite DB JSONs
(``PerovskiteSolarCells`` format), and new LLM pipeline ``extraction.json`` outputs,
imports the PDFs into ``review_workbench`` storage, and freezes randomized blinded
A/B comparison items ready for ``/compare``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Literal

import cyclopts
from pydantic import BaseModel, ConfigDict, Field

from perla_extract.study_extraction.configuration import tomllib
from review_workbench.server import ReviewApplication


class ABPaperItem(BaseModel):
    """One paper pair for the blinded A/B preference study."""

    model_config = ConfigDict(extra="forbid")

    doi: str = Field(min_length=3)
    paper_id: str | None = None
    comparison_id: str | None = None
    title: str | None = None
    license: str | None = None
    pdf: str
    supplement: str | None = None
    historical_json: str
    extracted_json: str


class ABStudyConfig(BaseModel):
    """Declarative TOML manifest for building a blinded A/B study batch."""

    model_config = ConfigDict(extra="forbid")

    pdf_dir: str = "review_pdfs"
    data_dir: str = "review_data"
    split: Literal["calibration", "dev", "test"] = "dev"
    public: bool = False
    reviewer_ids: list[str] = Field(default_factory=list)
    randomization_seed: str = Field(min_length=4)
    papers: list[ABPaperItem] = Field(min_length=1)


def _slug_from_doi(doi: str) -> str:
    return doi.strip().removeprefix("https://doi.org/").removeprefix("http://dx.doi.org/").replace("/", "--")


def _resolve(base: Path, raw: str) -> Path:
    path = Path(raw)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def prepare_ab_study(manifest_path: Path) -> dict[str, object]:
    """Import PDFs and create blinded ``direct_ab`` comparisons for every paper in TOML."""

    manifest_path = manifest_path.resolve()
    base = manifest_path.parent
    cfg = ABStudyConfig.model_validate(
        tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    )
    pdf_dir = _resolve(base, cfg.pdf_dir)
    data_dir = _resolve(base, cfg.data_dir)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    app = ReviewApplication(pdf_dir, data_dir)

    created: list[dict[str, object]] = []
    for index, item in enumerate(cfg.papers, 1):
        paper_id = item.paper_id or _slug_from_doi(item.doi)
        comparison_id = item.comparison_id or f"ab-{index:03d}-{paper_id[:48]}"
        pdf_path = _resolve(base, item.pdf)
        supp_path = _resolve(base, item.supplement) if item.supplement else None
        hist_path = _resolve(base, item.historical_json)
        ext_path = _resolve(base, item.extracted_json)

        historical = json.loads(hist_path.read_text(encoding="utf-8"))
        extracted = json.loads(ext_path.read_text(encoding="utf-8"))
        title = item.title or str(
            (extracted.get("paper") or {}).get("title") or item.doi
        )

        # Ensure the paper PDF (and optional SI) is registered in review_workbench
        if not (pdf_dir / f"{paper_id}.pdf").is_file():
            doc_path = ext_path.parent / "document.json"
            app.import_paper(
                cfg.split,
                paper_id,
                pdf_path.read_bytes(),
                ext_path.read_bytes(),
                supplement_bytes=supp_path.read_bytes() if supp_path else None,
                document_bytes=doc_path.read_bytes() if doc_path.is_file() else None,
                reviewer_id="ab-batch-import",
            )

        res = app.create_comparison(
            {
                "comparison_id": comparison_id,
                "paper_id": paper_id,
                "doi": item.doi,
                "license": item.license,
                "title": title,
                "split": cfg.split,
                "historical": historical,
                "extracted": extracted,
                "reviewer_ids": cfg.reviewer_ids,
                "randomization_seed": cfg.randomization_seed,
                "mode": "direct_ab",
                "public": cfg.public,
            }
        )
        created.append(res)

    return {
        "pdf_dir": str(pdf_dir),
        "data_dir": str(data_dir),
        "created_count": len(created),
        "comparisons": created,
    }


cli = cyclopts.App(
    name="prepare-ab-study",
    help="Build a blinded A/B study comparing old Perovskite DB JSONs vs. LLM pipeline runs.",
)


@cli.default
def main(manifest: Path) -> None:
    """Import PDFs and freeze blinded A/B pairs from one TOML manifest."""
    summary = prepare_ab_study(manifest)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    cli()
