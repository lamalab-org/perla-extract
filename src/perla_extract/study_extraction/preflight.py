"""Pre-flight PDF integrity, Main-to-SI content matching, and corpus deduplication.

Runs in milliseconds per paper with PyMuPDF before any Docling or LLM spend:
  1. Discovers folder-per-paper and flat paired PDF layouts.
  2. Filters out non-SI publisher clutter (peer reviews, cover art, reporting summaries).
  3. Validates PDF readability and flags scanned/empty/paywall-stub files.
  4. Content-verifies that each Supporting Information PDF actually matches its Main PDF
     via shared DOI, title token containment, or author surname overlap.
  5. Merges verified multi-part SI PDFs into one deterministic cached file so zero SI pages drop.
  6. Deduplicates the entire corpus by canonical DOI, Main PDF SHA-256, and normalized title.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pymupdf

DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.IGNORECASE)
NON_SI_FILENAME_RE = re.compile(
    r"(?:peer[_ -]?review|reporting[_ -]?summary|editorial|cover[_ -]?art|checklist|transparent[_ -]?review|review[_ -]?file|reviewer)",
    re.IGNORECASE,
)
SI_FILENAME_RE = re.compile(
    r"(?:supp|supplement|supporting|[-_.]si(?:\b|\d|_|-)|^si\d*$)",
    re.IGNORECASE,
)
STOPWORDS = {
    "with", "from", "that", "this", "their", "these", "those", "have", "were",
    "been", "into", "over", "under", "using", "based", "high", "performance",
    "solar", "cell", "cells", "perovskite", "perovskites", "photovoltaic",
    "photovoltaics", "supporting", "information", "supplementary", "material",
    "materials", "table", "figure", "section", "experimental", "methods",
    "efficient", "efficiency", "stable", "stability", "device", "devices",
    "layer", "layers", "film", "films", "study", "studies", "analysis",
}

SiMatchStatus = Literal[
    "no_si",
    "verified_doi",
    "verified_title",
    "verified_author",
    "mismatch_quarantined",
    "corrupt_si_quarantined",
]


@dataclass(frozen=True)
class PdfProbe:
    path: Path
    sha256: str
    page_count: int
    chars_first_two_pages: int
    total_sample_chars: int
    dois: tuple[str, ...]
    title_tokens: tuple[str, ...]
    surname_tokens: tuple[str, ...]
    title_fingerprint: str
    is_readable: bool
    issue: str | None = None


@dataclass(frozen=True)
class PreflightRecord:
    paper_id: str
    doi: str | None
    main_pdf: Path
    main_sha256: str
    main_pages: int
    supplement_pdfs: tuple[Path, ...]
    merged_supplement_pdf: Path | None
    supplement_sha256: str | None
    si_match_status: SiMatchStatus
    si_match_score: float
    title_fingerprint: str
    publisher: str
    status: Literal["preflight_ok", "quarantined", "duplicate_skipped"]
    quarantine_reason: str | None = None
    duplicate_of: str | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_doi(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("--", "/", 1) if cleaned.startswith("10.") and "/" not in cleaned and "--" in cleaned else cleaned
    match = DOI_RE.search(cleaned)
    if not match:
        return None
    return match.group(0).rstrip(".,;:)").lower()


def normalize_paper_id(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[:-4]
    if "_" in cleaned and "--" not in cleaned and cleaned.startswith("10."):
        cleaned = cleaned.replace("_", "--", 1)
    return cleaned


def infer_publisher(paper_id: str, doi: str | None = None) -> str:
    key = (doi or paper_id).lower()
    prefixes = {
        "10.1038": "Nature Portfolio",
        "10.1126": "AAAS Science",
        "10.1002": "Wiley",
        "10.1039": "RSC",
        "10.1016": "Elsevier",
        "10.1021": "ACS",
        "10.1007": "Springer Nature",
        "10.1063": "AIP",
        "10.1088": "IOP",
    }
    for pref, name in prefixes.items():
        if key.startswith(pref):
            return name
    return "Other"


def _extract_tokens(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", text)
    return [w.lower() for w in words if w.lower() not in STOPWORDS]


def _extract_title_and_surnames(page1_text: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    lines = [ln.strip() for ln in page1_text.splitlines() if len(ln.strip()) >= 8]
    # Heuristic: title lines sit in the top ~12 non-empty lines and are not journal headers/URLs.
    title_candidates: list[str] = []
    for ln in lines[:14]:
        low = ln.lower()
        if any(skip in low for skip in ("http://", "https://", "doi:", "received", "accepted", "published", "copyright", "all rights reserved", "www.")):
            continue
        if len(ln) >= 20:
            title_candidates.append(ln)
        if len(title_candidates) >= 4:
            break
    title_block = " ".join(title_candidates[:3])
    title_tokens = tuple(dict.fromkeys(_extract_tokens(title_block)))[:24]
    fp_tokens = sorted(set(title_tokens))[:14]
    fingerprint = hashlib.sha256(" ".join(fp_tokens).encode("utf-8")).hexdigest()[:16] if fp_tokens else ""

    # Capitalized surname-like tokens on page 1 (for author-list cross-check)
    surnames = re.findall(r"\b[A-Z][a-z]{3,18}\b", "\n".join(lines[:24]))
    surname_tokens = tuple(
        dict.fromkeys(w.lower() for w in surnames if w.lower() not in STOPWORDS)
    )[:30]
    return title_tokens, surname_tokens, fingerprint


def probe_pdf(path: Path, *, min_chars_per_page: int = 80) -> PdfProbe:
    """Inspect a PDF quickly with PyMuPDF for integrity, text density, DOIs, and title tokens."""
    if not path.is_file():
        return PdfProbe(
            path=path,
            sha256="",
            page_count=0,
            chars_first_two_pages=0,
            total_sample_chars=0,
            dois=(),
            title_tokens=(),
            surname_tokens=(),
            title_fingerprint="",
            is_readable=False,
            issue=f"file does not exist: {path}",
        )
    sha = _sha256_file(path)
    try:
        with path.open("rb") as fh:
            header = fh.read(5)
        if header != b"%PDF-":
            return PdfProbe(
                path=path,
                sha256=sha,
                page_count=0,
                chars_first_two_pages=0,
                total_sample_chars=0,
                dois=(),
                title_tokens=(),
                surname_tokens=(),
                title_fingerprint="",
                is_readable=False,
                issue="invalid PDF magic bytes (possible HTML paywall stub)",
            )
        doc = pymupdf.open(path)
        try:
            page_count = len(doc)
            if page_count == 0:
                return PdfProbe(
                    path=path,
                    sha256=sha,
                    page_count=0,
                    chars_first_two_pages=0,
                    total_sample_chars=0,
                    dois=(),
                    title_tokens=(),
                    surname_tokens=(),
                    title_fingerprint="",
                    is_readable=False,
                    issue="PDF has zero pages",
                )
            sample_pages = min(page_count, 5)
            texts = [doc[i].get_text("text") or "" for i in range(sample_pages)]
        finally:
            doc.close()
    except Exception as exc:
        return PdfProbe(
            path=path,
            sha256=sha,
            page_count=0,
            chars_first_two_pages=0,
            total_sample_chars=0,
            dois=(),
            title_tokens=(),
            surname_tokens=(),
            title_fingerprint="",
            is_readable=False,
            issue=f"PyMuPDF failed to open PDF: {type(exc).__name__}: {exc}",
        )

    first_two = "\n".join(texts[:2])
    total_sample_chars = sum(len(t.strip()) for t in texts)
    avg_chars = total_sample_chars / max(1, sample_pages)
    dois = tuple(dict.fromkeys(m.group(0).rstrip(".,;:)").lower() for m in DOI_RE.finditer(first_two)))
    title_tokens, surname_tokens, fingerprint = _extract_title_and_surnames(texts[0])

    issue: str | None = None
    is_readable = True
    if avg_chars < min_chars_per_page:
        is_readable = False
        issue = f"low extractable text density ({avg_chars:.0f} chars/page; scanned or paywall stub)"
    elif any(stub in first_two.lower() for stub in ("sign in to access", "purchase pdf", "institutional login required")):
        is_readable = False
        issue = "detected publisher paywall/login stub text"

    return PdfProbe(
        path=path,
        sha256=sha,
        page_count=page_count,
        chars_first_two_pages=len(first_two.strip()),
        total_sample_chars=total_sample_chars,
        dois=dois,
        title_tokens=title_tokens,
        surname_tokens=surname_tokens,
        title_fingerprint=fingerprint,
        is_readable=is_readable,
        issue=issue,
    )


def verify_si_matches_main(
    main_probe: PdfProbe,
    si_probe: PdfProbe,
    *,
    expected_doi: str | None = None,
    min_title_overlap: float = 0.30,
    min_surname_overlap: int = 2,
) -> tuple[SiMatchStatus, float]:
    """Verify by PDF content (DOI, title tokens, author surnames) that SI belongs to Main."""
    if not si_probe.is_readable:
        return "corrupt_si_quarantined", 0.0

    main_dois = set(main_probe.dois)
    if expected_doi:
        main_dois.add(expected_doi.lower())
    si_dois = set(si_probe.dois)
    if main_dois and si_dois and (main_dois & si_dois):
        return "verified_doi", 1.0

    # Check title token containment of Main title inside SI first-page/two-page tokens
    main_title = set(main_probe.title_tokens)
    si_tokens = set(si_probe.title_tokens) | set(si_probe.surname_tokens)
    if main_title:
        # Also scan full first-two-page text of SI for title tokens
        try:
            doc = pymupdf.open(si_probe.path)
            try:
                si_p12 = "\n".join(doc[i].get_text("text") or "" for i in range(min(len(doc), 2)))
            finally:
                doc.close()
            si_tokens |= set(_extract_tokens(si_p12))
        except Exception:
            pass
        overlap = len(main_title & si_tokens) / len(main_title)
        if overlap >= min_title_overlap and len(main_title & si_tokens) >= 3:
            return "verified_title", round(overlap, 4)

    # Fallback: shared author surnames (at least min_surname_overlap)
    shared_surnames = set(main_probe.surname_tokens) & set(si_probe.surname_tokens)
    if len(shared_surnames) >= min_surname_overlap:
        score = min(0.95, len(shared_surnames) / max(3, len(main_probe.surname_tokens)))
        return "verified_author", round(score, 4)

    overlap_score = (
        round(len(main_title & si_tokens) / len(main_title), 4) if main_title else 0.0
    )
    return "mismatch_quarantined", overlap_score


def merge_supplement_pdfs(supplements: list[Path], cache_dir: Path, paper_id: str) -> Path:
    """Deterministically concatenate multiple verified SI PDFs into one file."""
    if len(supplements) == 1:
        return supplements[0]
    cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(
        "|".join(_sha256_file(p) for p in supplements).encode("utf-8")
    ).hexdigest()[:16]
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", paper_id)
    out_path = cache_dir / f"{safe_id}.merged-si.{digest}.pdf"
    if out_path.is_file():
        return out_path
    merged = pymupdf.open()
    try:
        for src_path in supplements:
            src = pymupdf.open(src_path)
            try:
                merged.insert_pdf(src)
            finally:
                src.close()
        tmp_path = out_path.with_suffix(".tmp.pdf")
        merged.save(tmp_path)
        tmp_path.replace(out_path)
    finally:
        merged.close()
    return out_path


def _discover_raw_pairs(pdf_root: Path) -> list[tuple[str, Path, list[Path]]]:
    """Discover (paper_id, main_pdf, candidate_si_pdfs) across folder and flat layouts."""
    discovered: list[tuple[str, Path, list[Path]]] = []
    if not pdf_root.is_dir():
        raise FileNotFoundError(f"PDF root directory does not exist: {pdf_root}")

    for child in sorted(pdf_root.iterdir()):
        if child.is_dir():
            all_pdfs = sorted(child.glob("*.pdf"))
            if not all_pdfs:
                continue
            main_pdf = child / "full-text.pdf"
            if not main_pdf.is_file():
                non_si = [
                    p
                    for p in all_pdfs
                    if not SI_FILENAME_RE.search(p.stem)
                    and not NON_SI_FILENAME_RE.search(p.stem)
                ]
                main_pdf = non_si[0] if non_si else all_pdfs[0]
            supps = [
                p
                for p in all_pdfs
                if p != main_pdf
                and not NON_SI_FILENAME_RE.search(p.stem)
                and (SI_FILENAME_RE.search(p.stem) or len(all_pdfs) == 2)
            ]
            discovered.append((normalize_paper_id(child.name), main_pdf.resolve(), [s.resolve() for s in supps]))
        elif child.is_file() and child.suffix.lower() == ".pdf":
            stem = child.stem
            if SI_FILENAME_RE.search(stem) or NON_SI_FILENAME_RE.search(stem):
                continue
            pid = normalize_paper_id(stem)
            supps = []
            for suffix in ("-SI.pdf", "-si.pdf", "-supp.pdf", ".supplement.pdf", "_SI.pdf", "_supp.pdf"):
                cand = child.with_name(f"{stem}{suffix}")
                if cand.is_file():
                    supps.append(cand.resolve())
            discovered.append((pid, child.resolve(), supps))
    return discovered


def scan_corpus(
    pdf_root: Path,
    *,
    merged_si_dir: Path,
    require_supplement: bool = False,
    verify_si_content: bool = True,
) -> list[PreflightRecord]:
    """Run full pre-flight scan: integrity, Main-SI content verification, and 3-level dedup."""
    raw_pairs = _discover_raw_pairs(pdf_root)
    probed: list[PreflightRecord] = []

    for pid, main_pdf, si_candidates in raw_pairs:
        main_probe = probe_pdf(main_pdf)
        expected_doi = normalize_doi(pid) or (main_probe.dois[0] if main_probe.dois else None)
        pub = infer_publisher(pid, expected_doi)
        warnings: list[str] = []

        if not main_probe.is_readable:
            probed.append(
                PreflightRecord(
                    paper_id=pid,
                    doi=expected_doi,
                    main_pdf=main_pdf,
                    main_sha256=main_probe.sha256,
                    main_pages=main_probe.page_count,
                    supplement_pdfs=tuple(si_candidates),
                    merged_supplement_pdf=None,
                    supplement_sha256=None,
                    si_match_status="no_si",
                    si_match_score=0.0,
                    title_fingerprint=main_probe.title_fingerprint,
                    publisher=pub,
                    status="quarantined",
                    quarantine_reason=f"main PDF unreadable: {main_probe.issue}",
                )
            )
            continue

        verified_sis: list[Path] = []
        best_status: SiMatchStatus = "no_si"
        best_score = 0.0
        quarantined_si = False

        for si_path in si_candidates:
            si_probe = probe_pdf(si_path)
            if verify_si_content:
                st, sc = verify_si_matches_main(main_probe, si_probe, expected_doi=expected_doi)
            else:
                st, sc = ("verified_doi", 1.0) if si_probe.is_readable else ("corrupt_si_quarantined", 0.0)
            if st in ("verified_doi", "verified_title", "verified_author"):
                verified_sis.append(si_path)
                if sc >= best_score:
                    best_status, best_score = st, sc
            else:
                quarantined_si = True
                warnings.append(f"rejected SI {si_path.name}: {st} (score={sc:.2f})")

        if require_supplement and not verified_sis:
            reason = (
                "; ".join(warnings)
                if quarantined_si
                else "no verified supporting information PDF found"
            )
            probed.append(
                PreflightRecord(
                    paper_id=pid,
                    doi=expected_doi,
                    main_pdf=main_pdf,
                    main_sha256=main_probe.sha256,
                    main_pages=main_probe.page_count,
                    supplement_pdfs=tuple(si_candidates),
                    merged_supplement_pdf=None,
                    supplement_sha256=None,
                    si_match_status="mismatch_quarantined" if quarantined_si else "no_si",
                    si_match_score=best_score,
                    title_fingerprint=main_probe.title_fingerprint,
                    publisher=pub,
                    status="quarantined",
                    quarantine_reason=reason,
                    warnings=tuple(warnings),
                )
            )
            continue

        merged_si: Path | None = None
        si_sha: str | None = None
        if verified_sis:
            merged_si = merge_supplement_pdfs(verified_sis, merged_si_dir, pid)
            si_sha = _sha256_file(merged_si)

        probed.append(
            PreflightRecord(
                paper_id=pid,
                doi=expected_doi,
                main_pdf=main_pdf,
                main_sha256=main_probe.sha256,
                main_pages=main_probe.page_count,
                supplement_pdfs=tuple(verified_sis),
                merged_supplement_pdf=merged_si,
                supplement_sha256=si_sha,
                si_match_status=best_status,
                si_match_score=best_score,
                title_fingerprint=main_probe.title_fingerprint,
                publisher=pub,
                status="preflight_ok",
                warnings=tuple(warnings),
            )
        )

    # 3-level deduplication: prefer records with verified SI + canonical DOI over bare/preprint dupes
    def _rank(rec: PreflightRecord) -> tuple[int, int, int, str]:
        return (
            0 if rec.status == "preflight_ok" else 1,
            0 if rec.merged_supplement_pdf is not None else 1,
            0 if rec.doi is not None else 1,
            rec.paper_id,
        )

    seen_doi: dict[str, str] = {}
    seen_sha: dict[str, str] = {}
    seen_fp: dict[str, tuple[str, str | None]] = {}
    final_records: list[PreflightRecord] = []

    for rec in sorted(probed, key=_rank):
        if rec.status == "quarantined":
            final_records.append(rec)
            continue
        dup_of: str | None = None
        dup_reason: str | None = None
        if rec.doi and rec.doi in seen_doi:
            dup_of = seen_doi[rec.doi]
            dup_reason = f"duplicate DOI ({rec.doi})"
        elif rec.main_sha256 and rec.main_sha256 in seen_sha:
            dup_of = seen_sha[rec.main_sha256]
            dup_reason = "identical main PDF SHA-256"
        elif rec.title_fingerprint and rec.title_fingerprint in seen_fp:
            prev_pid, prev_doi = seen_fp[rec.title_fingerprint]
            # Only collapse by title fingerprint when at least one copy lacks a distinct DOI
            # (catches preprint <-> published duplicates without merging distinct Part I/II DOIs).
            if rec.doi is None or prev_doi is None or rec.doi == prev_doi:
                dup_of = prev_pid
                dup_reason = "duplicate normalized title fingerprint"

        if dup_of is not None:
            final_records.append(
                PreflightRecord(
                    paper_id=rec.paper_id,
                    doi=rec.doi,
                    main_pdf=rec.main_pdf,
                    main_sha256=rec.main_sha256,
                    main_pages=rec.main_pages,
                    supplement_pdfs=rec.supplement_pdfs,
                    merged_supplement_pdf=rec.merged_supplement_pdf,
                    supplement_sha256=rec.supplement_sha256,
                    si_match_status=rec.si_match_status,
                    si_match_score=rec.si_match_score,
                    title_fingerprint=rec.title_fingerprint,
                    publisher=rec.publisher,
                    status="duplicate_skipped",
                    quarantine_reason=dup_reason,
                    duplicate_of=dup_of,
                    warnings=rec.warnings,
                )
            )
            continue

        if rec.doi:
            seen_doi[rec.doi] = rec.paper_id
        if rec.main_sha256:
            seen_sha[rec.main_sha256] = rec.paper_id
        if rec.title_fingerprint:
            seen_fp[rec.title_fingerprint] = (rec.paper_id, rec.doi)
        final_records.append(rec)

    final_records.sort(key=lambda r: r.paper_id)
    return final_records
