"""Batch-prepare a blinded A/B study comparing Perovskite DB records and/or LLM models.

Reads one TOML manifest listing DOIs, source PDFs, and either:
- legacy pairs (``historical_json`` + ``extracted_json``), OR
- arbitrary multi-model candidate maps (``candidates = { model_label = "path.json", ... }``)
  paired automatically via ``pair_mode`` (``"all_pairs"`` or ``"vs_first"``).

Imports each PDF (and optional SI / ``document.json``) into ``review_workbench`` storage
and freezes randomized blinded ``direct_ab`` comparisons ready for ``/compare``.
"""

from __future__ import annotations

import itertools
import json
import re
import sys
from pathlib import Path
from typing import Any, Literal

import cyclopts
from pydantic import BaseModel, ConfigDict, Field, model_validator

from perla_extract.study_extraction.configuration import tomllib
from review_workbench.server import ReviewApplication


class ABPaperItem(BaseModel):
    """One paper entry with either legacy pair paths or a multi-model candidate map."""

    model_config = ConfigDict(extra="forbid")

    doi: str = Field(min_length=3)
    paper_id: str | None = None
    comparison_id: str | None = None
    title: str | None = None
    license: str | None = None
    pdf: str
    supplement: str | None = None
    historical_json: str | None = None
    extracted_json: str | None = None
    historical_label: str | None = None
    extracted_label: str | None = None
    candidates: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_candidates(self) -> ABPaperItem:
        has_legacy = bool(self.historical_json and self.extracted_json)
        has_multi = len(self.candidates) >= 2
        if not has_legacy and not has_multi:
            raise ValueError(
                "each paper must provide either historical_json + extracted_json "
                "or at least 2 entries in candidates"
            )
        if (self.historical_json is None) != (self.extracted_json is None):
            raise ValueError(
                "historical_json and extracted_json must be provided together"
            )
        return self


class ABStudyConfig(BaseModel):
    """Declarative TOML manifest for building a blinded A/B study batch."""

    model_config = ConfigDict(extra="forbid")

    pdf_dir: str = "review_pdfs"
    data_dir: str = "review_data"
    split: Literal["calibration", "dev", "test"] = "dev"
    public: bool = False
    pair_mode: Literal["all_pairs", "vs_first"] = "all_pairs"
    reviewer_ids: list[str] = Field(default_factory=list)
    randomization_seed: str = Field(min_length=4)
    papers: list[ABPaperItem] = Field(min_length=1)


def _slug_from_doi(doi: str) -> str:
    return (
        doi.strip()
        .removeprefix("https://doi.org/")
        .removeprefix("http://dx.doi.org/")
        .replace("/", "--")
    )


def _slug_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")[:24] or "cand"


def _resolve(base: Path, raw: str) -> Path:
    path = Path(raw)
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def _detect_origin(payload: dict[str, Any]) -> Literal["historical_database", "new_extractor"]:
    if "device_families" in payload:
        return "new_extractor"
    return "historical_database"


def _pairs_for_item(
    item: ABPaperItem, pair_mode: Literal["all_pairs", "vs_first"]
) -> list[tuple[str, str]]:
    labels = list(item.candidates.keys())
    if pair_mode == "vs_first":
        first = labels[0]
        return [(first, other) for other in labels[1:]]
    return list(itertools.combinations(labels, 2))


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
        pdf_path = _resolve(base, item.pdf)
        supp_path = _resolve(base, item.supplement) if item.supplement else None

        if item.candidates:
            resolved_paths = {
                label: _resolve(base, raw_path)
                for label, raw_path in item.candidates.items()
            }
            payloads = {
                label: json.loads(path.read_text(encoding="utf-8"))
                for label, path in resolved_paths.items()
            }
            seed_ext_path = next(
                (
                    resolved_paths[label]
                    for label, payload in payloads.items()
                    if _detect_origin(payload) == "new_extractor"
                ),
                next(iter(resolved_paths.values())),
            )
            doc_path = next(
                (
                    path.parent / "document.json"
                    for path in resolved_paths.values()
                    if (path.parent / "document.json").is_file()
                ),
                None,
            )
            inferred_title = next(
                (
                    str((payload.get("paper") or {}).get("title"))
                    for payload in payloads.values()
                    if isinstance(payload.get("paper"), dict)
                    and (payload.get("paper") or {}).get("title")
                ),
                item.doi,
            )
            title = item.title or inferred_title

            if not (pdf_dir / f"{paper_id}.pdf").is_file():
                app.import_paper(
                    cfg.split,
                    paper_id,
                    pdf_path.read_bytes(),
                    seed_ext_path.read_bytes(),
                    supplement_bytes=supp_path.read_bytes() if supp_path else None,
                    document_bytes=doc_path.read_bytes() if doc_path else b"",
                    reviewer_id="ab-batch-import",
                )

            pairs = _pairs_for_item(item, cfg.pair_mode)
            for pair_idx, (left_lbl, right_lbl) in enumerate(pairs, 1):
                if item.comparison_id and len(pairs) == 1:
                    comparison_id = item.comparison_id
                else:
                    comparison_id = (
                        f"ab-{index:03d}-{pair_idx:02d}-"
                        f"{_slug_label(left_lbl)}-vs-{_slug_label(right_lbl)}-"
                        f"{paper_id[:28]}"
                    )
                left_payload = payloads[left_lbl]
                right_payload = payloads[right_lbl]
                res = app.create_comparison(
                    {
                        "comparison_id": comparison_id,
                        "paper_id": paper_id,
                        "doi": item.doi,
                        "license": item.license,
                        "title": title,
                        "split": cfg.split,
                        "left_payload": left_payload,
                        "left_origin": _detect_origin(left_payload),
                        "left_label": left_lbl,
                        "right_payload": right_payload,
                        "right_origin": _detect_origin(right_payload),
                        "right_label": right_lbl,
                        "reviewer_ids": cfg.reviewer_ids,
                        "randomization_seed": cfg.randomization_seed,
                        "mode": "direct_ab",
                        "public": cfg.public,
                    }
                )
                created.append(res)
            continue

        assert item.historical_json is not None and item.extracted_json is not None
        comparison_id = item.comparison_id or f"ab-{index:03d}-{paper_id[:48]}"
        hist_path = _resolve(base, item.historical_json)
        ext_path = _resolve(base, item.extracted_json)

        historical = json.loads(hist_path.read_text(encoding="utf-8"))
        extracted = json.loads(ext_path.read_text(encoding="utf-8"))
        title = item.title or str(
            (extracted.get("paper") or {}).get("title") or item.doi
        )

        if not (pdf_dir / f"{paper_id}.pdf").is_file():
            doc_path = ext_path.parent / "document.json"
            app.import_paper(
                cfg.split,
                paper_id,
                pdf_path.read_bytes(),
                ext_path.read_bytes(),
                supplement_bytes=supp_path.read_bytes() if supp_path else None,
                document_bytes=doc_path.read_bytes() if doc_path.is_file() else b"",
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
                "historical_label": item.historical_label,
                "extracted_label": item.extracted_label,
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
    help="Build a blinded A/B study comparing Perovskite DB JSONs and/or LLM pipeline runs.",
)


@cli.default
def main(manifest: Path) -> None:
    """Import PDFs and freeze blinded A/B pairs from one TOML manifest."""
    summary = prepare_ab_study(manifest)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    cli()
