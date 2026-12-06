#!/usr/bin/env python3
"""Build a leakage-guarded, stratified TOML cohort from a local PDF corpus.

Supports both folder-per-paper layouts (``<dir>/<doi>/full-text.pdf`` +
``supporting-information-01.pdf``) and flat paired layouts
(``<dir>/<doi>.pdf`` + ``<doi>-supp.pdf``). Automatically excludes any paper
overlapping with the frozen held-out human test set or ``v2/dev`` references
by paper_id or PDF SHA-256.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import cyclopts

from perla_extract.study_extraction.benchmark import (
    DEFAULT_HUMAN_TEST_MANIFEST,
    load_heldout_test_identities,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_GT_DIR = REPO_ROOT / "data" / "study_extraction" / "ground_truth" / "v2" / "dev"

_DOI_PUBLISHER_PREFIXES: dict[str, str] = {
    "10.1002": "Wiley",
    "10.1007": "Springer Nature",
    "10.1016": "Elsevier BV",
    "10.1021": "American Chemical Society",
    "10.1038": "Nature Portfolio",
    "10.1039": "Royal Society of Chemistry",
    "10.1063": "AIP Publishing",
    "10.1088": "IOP Publishing",
    "10.1126": "American Association for the Advancement of Science",
}

_NON_EXPERIMENTAL_RE = re.compile(
    r"\b(?:review|perspective|commentary|editorial|erratum|corrigendum|retraction|viewpoint)\b",
    re.IGNORECASE,
)


def _infer_publisher(paper_id: str, meta: dict[str, str]) -> str:
    """Resolve publisher from OpenAlex metadata, falling back to DOI prefix."""

    pub = (meta.get("publisher") or meta.get("publisher_line") or "").strip()
    if pub:
        return pub
    prefix = paper_id.split("--", 1)[0].strip().lower()
    return _DOI_PUBLISHER_PREFIXES.get(prefix, "unknown")


def _is_non_experimental_review(meta: dict[str, str]) -> bool:
    """Reject review/perspective/erratum papers even if noisy llm_label=True."""

    reason = (meta.get("llm_reason") or "").strip()
    title = (meta.get("title") or "").strip()
    if _NON_EXPERIMENTAL_RE.search(reason) and "experimental" not in reason.casefold():
        return True
    if _NON_EXPERIMENTAL_RE.search(title) and "experimental" not in reason.casefold():
        return True
    return False


@dataclass(frozen=True)
class CandidatePaper:
    paper_id: str
    pdf: Path
    supplement: Path | None
    stratum: str
    year: int | None
    publisher: str


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_paper_id(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[:-4]
    if "_" in cleaned and "--" not in cleaned and cleaned.startswith("10."):
        cleaned = cleaned.replace("_", "--", 1)
    return cleaned


def _load_metadata_index(csv_path: Path | None) -> dict[str, dict[str, str]]:
    if csv_path is None or not csv_path.is_file():
        return {}
    index: dict[str, dict[str, str]] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            for col in ("fdoi", "doi"):
                val = (row.get(col) or "").strip()
                if not val:
                    continue
                val = val.removeprefix("https://doi.org/").removeprefix(
                    "http://doi.org/"
                )
                key = _normalize_paper_id(val.replace("/", "--")).casefold()
                index[key] = row
    return index


def _discover_candidates(
    pdf_root: Path,
    *,
    require_supplement: bool,
    metadata: dict[str, dict[str, str]],
    min_year: int | None,
    only_positive_llm_label: bool,
) -> list[CandidatePaper]:
    candidates: list[CandidatePaper] = []
    seen_ids: set[str] = set()

    # 1. Directory-per-paper layout (e.g. PaperPdfDls/Paper PDFs/<doi>/full-text.pdf)
    for child in sorted(pdf_root.iterdir()):
        if child.is_dir():
            main_pdf = child / "full-text.pdf"
            if not main_pdf.is_file():
                pdfs = sorted(
                    p
                    for p in child.glob("*.pdf")
                    if "supp" not in p.name.casefold() and "si" != p.stem.casefold()
                )
                main_pdf = pdfs[0] if pdfs else None  # type: ignore[assignment]
            if main_pdf is None or not main_pdf.is_file():
                continue
            supps = sorted(
                p
                for p in child.glob("*.pdf")
                if p != main_pdf and "supp" in p.name.casefold()
            )
            supp_pdf = supps[0] if supps else None
            pid = _normalize_paper_id(child.name)
        elif child.is_file() and child.suffix.lower() == ".pdf":
            if child.stem.lower().endswith("-supp"):
                continue
            main_pdf = child
            supp_candidate = child.with_name(f"{child.stem}-supp.pdf")
            supp_pdf = supp_candidate if supp_candidate.is_file() else None
            pid = _normalize_paper_id(child.stem)
        else:
            continue

        if require_supplement and supp_pdf is None:
            continue
        if pid in seen_ids:
            continue
        meta = metadata.get(pid.casefold(), {})
        if metadata:
            # When metadata_csv is supplied, enforce filters strictly (never silently bypass unindexed PDFs)
            if only_positive_llm_label:
                if (meta.get("llm_label") or "").strip().casefold() != "true":
                    continue
            if _is_non_experimental_review(meta):
                continue
        year_val: int | None = None
        if meta.get("publication_year"):
            try:
                year_val = int(float(meta["publication_year"]))
            except ValueError:
                year_val = None
        if min_year is not None and metadata:
            if year_val is None or year_val < min_year:
                continue
        publisher = _infer_publisher(pid, meta)
        stratum = f"{publisher}|{'si' if supp_pdf else 'main_only'}"
        seen_ids.add(pid)
        candidates.append(
            CandidatePaper(
                paper_id=pid,
                pdf=main_pdf.resolve(),
                supplement=supp_pdf.resolve() if supp_pdf else None,
                stratum=stratum,
                year=year_val,
                publisher=publisher,
            )
        )
    return candidates


def _stratified_sample(
    candidates: list[CandidatePaper], count: int, seed: int
) -> list[CandidatePaper]:
    if len(candidates) <= count:
        return list(candidates)
    rng = random.Random(seed)
    buckets: dict[str, list[CandidatePaper]] = defaultdict(list)
    for c in candidates:
        buckets[c.stratum].append(c)
    for bucket in buckets.values():
        rng.shuffle(bucket)
    keys = sorted(buckets.keys())
    rng.shuffle(keys)

    selected: list[CandidatePaper] = []
    while len(selected) < count and keys:
        next_keys: list[str] = []
        for k in keys:
            if len(selected) >= count:
                break
            if buckets[k]:
                selected.append(buckets[k].pop())
            if buckets[k]:
                next_keys.append(k)
        keys = next_keys
    return selected


app = cyclopts.App(
    name="build-cohort",
    help="Select a leakage-guarded, publisher-stratified PDF cohort and emit a teacher TOML.",
)


@app.default
def build(
    pdf_root: Path,
    output_toml: Path,
    *,
    count: int = 30,
    require_supplement: bool = True,
    metadata_csv: Path | None = None,
    min_year: int | None = 2021,
    only_positive_llm_label: bool = True,
    exclude_dev: bool = True,
    teacher_model: str = "openrouter/google/gemini-3.1-pro-preview",
    teacher_reasoning_effort: str | None = "medium",
    run_output_dir: str = "teacher_cohort",
    seed: int = 42,
) -> None:
    """Create a ready-to-run teacher benchmark TOML guaranteed disjoint from held-out splits."""

    heldout_ids, heldout_hashes, _ = load_heldout_test_identities(
        DEFAULT_HUMAN_TEST_MANIFEST
    )
    excluded_ids = {pid.casefold() for pid in heldout_ids}
    excluded_hashes = set(heldout_hashes)
    if exclude_dev and DEV_GT_DIR.is_dir():
        for d in DEV_GT_DIR.iterdir():
            if d.is_dir():
                excluded_ids.add(d.name.casefold())
                manifest_path = d / "manifest.json"
                if manifest_path.is_file():
                    try:
                        m = json.loads(manifest_path.read_text(encoding="utf-8"))
                        for sha in m.get("source_manifest", {}).get("source_sha256", []):
                            if isinstance(sha, str) and sha:
                                excluded_hashes.add(sha)
                    except (OSError, json.JSONDecodeError):
                        pass

    meta_index = _load_metadata_index(metadata_csv)
    raw_candidates = _discover_candidates(
        pdf_root.resolve(),
        require_supplement=require_supplement,
        metadata=meta_index,
        min_year=min_year,
        only_positive_llm_label=only_positive_llm_label,
    )
    id_filtered = [
        c for c in raw_candidates if c.paper_id.casefold() not in excluded_ids
    ]
    # Oversample in round-robin stratum order before SHA-256 verification so stratum balance is preserved.
    pool = _stratified_sample(id_filtered, min(len(id_filtered), count * 2), seed)

    chosen: list[CandidatePaper] = []
    seen_hashes: set[str] = set()
    for cand in pool:
        if len(chosen) >= count:
            break
        pdf_sha = _sha256(cand.pdf)
        if pdf_sha in excluded_hashes or pdf_sha in seen_hashes:
            continue
        if cand.supplement is not None:
            supp_sha = _sha256(cand.supplement)
            if supp_sha in excluded_hashes or supp_sha in seen_hashes:
                continue
            seen_hashes.add(supp_sha)
        seen_hashes.add(pdf_sha)
        chosen.append(cand)

    chosen.sort(key=lambda c: c.paper_id)
    lines = [
        f"# Stratified cohort ({len(chosen)} papers, seed={seed}, disjoint from held-out test & dev)",
        f"output = {json.dumps(run_output_dir)}",
        'baseline = "teacher_frontier"',
        "repeats = 1",
        f"order_seed = {seed}",
        "",
        "[extraction]",
        'parser = "docling"',
        "include_supplement = true",
        "use_claim_ledger = true",
        'claim_mode = "auto"',
        "claim_recall_passes = 1",
        "distill_backmatter = true",
        "use_refinement = true",
        "adaptive_refinement = true",
        "use_targeted_repair = true",
        "use_enrichment = true",
        "max_model_calls = 16",
        "max_cost_usd = 5.0",
        "",
        "[stages.default]",
        f"model = {json.dumps(teacher_model)}",
        *(
            [f"reasoning_effort = {json.dumps(teacher_reasoning_effort)}"]
            if teacher_reasoning_effort
            else []
        ),
        "",
        "[arms.teacher_frontier]",
        f'label = {json.dumps(f"Frontier teacher ({teacher_model})")}',
        "",
    ]
    for c in chosen:
        lines.append("[[papers]]")
        lines.append(f"paper_id = {json.dumps(c.paper_id)}")
        lines.append(f"pdf = {json.dumps(str(c.pdf))}")
        if c.supplement is not None:
            lines.append(f"supplement = {json.dumps(str(c.supplement))}")
        lines.append("")

    output_toml.parent.mkdir(parents=True, exist_ok=True)
    output_toml.write_text("\n".join(lines), encoding="utf-8")
    pub_counts: dict[str, int] = defaultdict(int)
    for c in chosen:
        pub_counts[c.publisher] += 1
    print(
        json.dumps(
            {
                "output_toml": str(output_toml.resolve()),
                "discovered_candidates": len(raw_candidates),
                "selected_count": len(chosen),
                "publishers": dict(sorted(pub_counts.items())),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    app()
