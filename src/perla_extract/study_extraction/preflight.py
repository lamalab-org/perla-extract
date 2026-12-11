"""Pre-flight PDF integrity, Main-to-SI content matching, and corpus deduplication.

Runs in milliseconds per paper with PyMuPDF before any Docling or LLM spend:
  1. Discovers folder-per-paper and flat paired PDF layouts (case-insensitive, deduplicated).
  2. Filters out non-SI publisher clutter (peer reviews, cover art, reporting summaries).
  3. Validates PDF readability and flags scanned/empty/paywall-stub files.
  4. Content-verifies that each Supporting Information PDF actually matches its Main PDF
     via shared article DOI, title token containment, or filtered author surname overlap,
     rejecting explicit conflicting article DOIs.
  5. Merges verified multi-part SI PDFs into one deterministic cached file so zero SI pages drop.
  6. Deduplicates the entire corpus by canonical DOI, Main PDF SHA-256, and normalized title.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import pymupdf

DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.IGNORECASE)

# Funder, dataset repository, and infrastructure DOI prefixes that are NOT article DOIs
_NON_ARTICLE_DOI_PREFIXES = (
    "10.13039/",  # Crossref Funder Registry
    "10.5281/",  # Zenodo
    "10.6084/",  # Figshare
    "10.17632/",  # Mendeley Data
    "10.24433/",  # Code Ocean
    "10.5061/",  # Dryad
    "10.7910/",  # Harvard Dataverse
    "10.1000/",  # DOI handbook / examples
)

NON_SI_FILENAME_RE = re.compile(
    r"(?:peer[_ -]?review|reporting[_ -]?summary|editorial|cover[_ -]?art|checklist"
    r"|transparent[_ -]?review|review[_ -]?file|reviewer|author[_ -]?response|rebuttal)",
    re.IGNORECASE,
)

# Publisher SI conventions across Nature/Springer (MOESM/ESM), Elsevier (mmc1),
# RSC (esi), Science/AAAS (_sm), Wiley (-sup-0001), ACS/generic (supp/si).
SI_FILENAME_RE = re.compile(
    r"(?:supp|supplement|supporting|moesm\d*|esm\d*"
    r"|(?:^|[-_.\s])si(?:\b|\d|_|-)"
    r"|(?:^|[-_.\s])esi\d*(?:\b|_|-)"
    r"|(?:^|[-_.\s])mmc\d+(?:\b|_|-)"
    r"|(?:^|[-_.\s])sm(?:\d+|\b|_|-)"
    r"|(?:^|[-_.\s])sup[-_.\s]?\d*"
    r"|^si\d*$)",
    re.IGNORECASE,
)

STOPWORDS = {
    "with",
    "from",
    "that",
    "this",
    "their",
    "these",
    "those",
    "have",
    "were",
    "been",
    "into",
    "over",
    "under",
    "using",
    "based",
    "high",
    "performance",
    "solar",
    "cell",
    "cells",
    "perovskite",
    "perovskites",
    "photovoltaic",
    "photovoltaics",
    "supporting",
    "information",
    "supplementary",
    "material",
    "materials",
    "table",
    "figure",
    "section",
    "experimental",
    "methods",
    "efficient",
    "efficiency",
    "stable",
    "stability",
    "device",
    "devices",
    "layer",
    "layers",
    "film",
    "films",
    "study",
    "studies",
    "analysis",
    # Affiliation, journal, calendar, and geographic boilerplate that must never match titles
    "university",
    "department",
    "institute",
    "school",
    "college",
    "faculty",
    "laboratory",
    "laboratories",
    "center",
    "centre",
    "academy",
    "sciences",
    "national",
    "state",
    "ministry",
    "research",
    "group",
    "division",
    "campus",
    "chemistry",
    "chemical",
    "physics",
    "physical",
    "engineering",
    "science",
    "energy",
    "nature",
    "communications",
    "joule",
    "matter",
    "wiley",
    "elsevier",
    "springer",
    "journal",
    "article",
    "letter",
    "letters",
    "review",
    "report",
    "abstract",
    "introduction",
    "results",
    "discussion",
    "references",
    "funded",
    "received",
    "accepted",
    "published",
    "copyright",
    "rights",
    "reserved",
    "january",
    "february",
    "march",
    "april",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "china",
    "beijing",
    "shanghai",
    "nanjing",
    "wuhan",
    "hangzhou",
    "hefei",
    "suzhou",
    "shenzhen",
    "guangzhou",
    "chengdu",
    "tianjin",
    "united",
    "states",
    "kingdom",
    "germany",
    "switzerland",
    "france",
    "japan",
    "korea",
    "singapore",
    "australia",
    "canada",
    "italy",
    "spain",
    "netherlands",
    "sweden",
    "india",
}

# Academic, affiliation, publisher, discipline, geographic, and calendar words that
# routinely appear capitalized on page 1 and must NEVER count as shared author surnames.
SURNAME_STOPWORDS = STOPWORDS | {
    # Institutional / affiliation words
    "university",
    "department",
    "institute",
    "school",
    "college",
    "faculty",
    "laboratory",
    "laboratories",
    "center",
    "centre",
    "academy",
    "sciences",
    "national",
    "state",
    "ministry",
    "research",
    "group",
    "division",
    "campus",
    "avenue",
    "street",
    "road",
    "building",
    "room",
    "postal",
    "mail",
    "email",
    "correspondence",
    "corresponding",
    "author",
    "authors",
    "present",
    "address",
    "equal",
    "contribution",
    "contributed",
    "equally",
    "affiliated",
    "affiliation",
    "foundation",
    "council",
    "center",
    "center",
    "consortium",
    "program",
    "project",
    # Scientific discipline / generic title words
    "chemistry",
    "chemical",
    "physics",
    "physical",
    "engineering",
    "science",
    "energy",
    "nanotechnology",
    "nanoscience",
    "optics",
    "optical",
    "electronics",
    "electronic",
    "electrical",
    "mechanical",
    "applied",
    "advanced",
    "functional",
    "molecular",
    "organic",
    "inorganic",
    "polymer",
    "interface",
    "interfacial",
    "technology",
    "technologies",
    "systems",
    "hybrid",
    "halide",
    "metal",
    "oxide",
    "tandem",
    "inverted",
    "planar",
    "mesoporous",
    "charge",
    "transport",
    "carrier",
    "defect",
    "passivation",
    "recombination",
    "crystallization",
    "degradation",
    "efficiency",
    "voltage",
    "current",
    "density",
    "factor",
    "power",
    "conversion",
    "light",
    "absorption",
    "emission",
    "quantum",
    "yield",
    "bandgap",
    "module",
    "modules",
    "ambient",
    "thermal",
    "operational",
    "long",
    "term",
    "record",
    "enhanced",
    "improved",
    "novel",
    "facile",
    "scalable",
    "flexible",
    "transparent",
    # Publisher / manuscript boilerplate
    "abstract",
    "introduction",
    "results",
    "discussion",
    "conclusion",
    "conclusions",
    "references",
    "acknowledgements",
    "acknowledgments",
    "contents",
    "summary",
    "overview",
    "article",
    "communication",
    "letter",
    "letters",
    "review",
    "report",
    "journal",
    "nature",
    "communications",
    "joule",
    "matter",
    "chem",
    "wiley",
    "elsevier",
    "springer",
    "royal",
    "society",
    "published",
    "received",
    "accepted",
    "revised",
    "available",
    "online",
    "copyright",
    "license",
    "open",
    "access",
    "creative",
    "commons",
    "rights",
    "reserved",
    "figures",
    "tables",
    "pages",
    "page",
    "part",
    "file",
    "document",
    "version",
    "manuscript",
    "preprint",
    "additional",
    "data",
    "extended",
    "note",
    "notes",
    "scheme",
    "schemes",
    "check",
    "updates",
    "crossmark",
    "citation",
    "citations",
    "downloaded",
    # Months
    "january",
    "february",
    "march",
    "april",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    # Common countries, regions, and research hub cities
    "china",
    "beijing",
    "shanghai",
    "nanjing",
    "wuhan",
    "hangzhou",
    "hefei",
    "suzhou",
    "shenzhen",
    "guangzhou",
    "chengdu",
    "tianjin",
    "chongqing",
    "united",
    "states",
    "kingdom",
    "america",
    "germany",
    "berlin",
    "munich",
    "jena",
    "stuttgart",
    "erlangen",
    "potsdam",
    "switzerland",
    "lausanne",
    "zurich",
    "france",
    "paris",
    "japan",
    "tokyo",
    "kyoto",
    "osaka",
    "korea",
    "seoul",
    "singapore",
    "australia",
    "sydney",
    "melbourne",
    "canada",
    "toronto",
    "italy",
    "milan",
    "rome",
    "spain",
    "madrid",
    "netherlands",
    "delft",
    "sweden",
    "india",
    "britain",
    "england",
    "london",
    "oxford",
    "cambridge",
    "stanford",
    "berkeley",
    "harvard",
    "california",
    "texas",
    "north",
    "south",
    "east",
    "west",
    "central",
    "chinese",
    "american",
    "european",
    "german",
    "swiss",
    "british",
    "korean",
    "japanese",
    "australian",
    "french",
    "italian",
    "spanish",
}

_HEADER_SKIP_SUBSTRINGS = (
    "http://",
    "https://",
    "doi:",
    "received",
    "accepted",
    "published",
    "copyright",
    "all rights reserved",
    "www.",
    "creativecommons",
    "open access",
    "downloaded from",
    "issn ",
    "supporting information",
    "supplementary information",
    "supplementary material",
    "research article",
    "check for updates",
    "department of",
    "institute of",
    "school of",
    "college of",
    "faculty of",
    "university of",
    "key laboratory",
    "academy of sciences",
    "funded by",
    "@",
)

SiMatchStatus = Literal[
    "no_si",
    "verified_doi",
    "verified_title",
    "verified_author",
    "mismatch_quarantined",
    "corrupt_si_quarantined",
]

_SI_MATCH_RANK: dict[SiMatchStatus, int] = {
    "no_si": 0,
    "corrupt_si_quarantined": 0,
    "mismatch_quarantined": 0,
    "verified_author": 1,
    "verified_title": 2,
    "verified_doi": 3,
}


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
    first_two_tokens: tuple[str, ...]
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


def _is_article_doi(doi: str) -> bool:
    low = doi.lower()
    return not low.startswith(_NON_ARTICLE_DOI_PREFIXES)


def normalize_doi(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    cleaned = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", cleaned, flags=re.IGNORECASE
    )
    if cleaned.startswith("10.") and "/" not in cleaned:
        if "--" in cleaned:
            cleaned = cleaned.replace("--", "/")
        elif re.match(r"^10\.\d{4,9}_", cleaned):
            cleaned = cleaned.replace("_", "/", 1)
    match = DOI_RE.search(cleaned)
    if not match:
        return None
    doi = match.group(0).rstrip(".,;:)").lower()
    return doi if _is_article_doi(doi) else None


def normalize_paper_id(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.lower().endswith(".pdf"):
        cleaned = cleaned[:-4]
    if re.match(r"^10\.\d{4,9}_", cleaned) and "--" not in cleaned:
        cleaned = cleaned.replace("_", "--", 1)
    return cleaned


def load_doi_set(path: Path) -> set[str]:
    """Load a normalized set of article DOIs from a plain-text list or CSV file."""
    dois: set[str] = set()
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            fields = list(reader.fieldnames or [])
            doi_cols = [c for c in fields if "doi" in c.lower()] or fields
            for row in reader:
                for col in doi_cols:
                    d = normalize_doi(row.get(col))
                    if d:
                        dois.add(d)
                        break
        return dois

    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        d = normalize_doi(ln)
        if d:
            dois.add(d)
    return dois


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
        "10.3390": "MDPI",
        "10.3389": "Frontiers",
        "10.1103": "APS",
        "10.1109": "IEEE",
    }
    for pref, name in prefixes.items():
        if key.startswith(pref):
            return name
    return "Other"


def _extract_tokens(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", text)
    return [w.lower() for w in words if w.lower() not in STOPWORDS]


def _extract_title_and_surnames(
    page1_text: str,
    page2_text: str = "",
) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    def _parse_block(raw_text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        lines = [ln.strip() for ln in raw_text.splitlines() if len(ln.strip()) >= 8]
        title_candidates: list[str] = []
        for ln in lines[:16]:
            low = ln.lower()
            if any(skip in low for skip in _HEADER_SKIP_SUBSTRINGS):
                continue
            if len(ln) >= 20:
                title_candidates.append(ln)
            if len(title_candidates) >= 4:
                break
        title_block = " ".join(title_candidates[:3])
        t_tokens = tuple(dict.fromkeys(_extract_tokens(title_block)))[:24]

        surnames = re.findall(r"\b[A-Z][a-z]{3,18}\b", "\n".join(lines[:28]))
        s_tokens = tuple(
            dict.fromkeys(
                w.lower() for w in surnames if w.lower() not in SURNAME_STOPWORDS
            )
        )[:30]
        return t_tokens, s_tokens

    title_tokens, surname_tokens = _parse_block(page1_text)
    # Handle publisher cover sheets where the actual title/authors appear on Page 2
    if len(title_tokens) < 3 and page2_text.strip():
        p2_title, p2_surnames = _parse_block(page2_text)
        if len(p2_title) > len(title_tokens):
            title_tokens = p2_title
        surname_tokens = tuple(dict.fromkeys(surname_tokens + p2_surnames))[:30]

    fp_tokens = sorted(set(title_tokens))[:14]
    fingerprint = (
        hashlib.sha256(" ".join(fp_tokens).encode("utf-8")).hexdigest()[:16]
        if fp_tokens
        else ""
    )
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
            first_two_tokens=(),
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
                first_two_tokens=(),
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
                    first_two_tokens=(),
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
            first_two_tokens=(),
            title_fingerprint="",
            is_readable=False,
            issue=f"PyMuPDF failed to open PDF: {type(exc).__name__}: {exc}",
        )

    first_two = "\n".join(texts[:2])
    total_sample_chars = sum(len(t.strip()) for t in texts)
    avg_chars = total_sample_chars / max(1, sample_pages)
    raw_dois = (m.group(0).rstrip(".,;:)").lower() for m in DOI_RE.finditer(first_two))
    dois = tuple(dict.fromkeys(d for d in raw_dois if _is_article_doi(d)))
    page2 = texts[1] if len(texts) > 1 else ""
    title_tokens, surname_tokens, fingerprint = _extract_title_and_surnames(
        texts[0], page2
    )
    first_two_tokens = tuple(dict.fromkeys(_extract_tokens(first_two)))

    issue: str | None = None
    is_readable = True
    if avg_chars < min_chars_per_page:
        is_readable = False
        issue = f"low extractable text density ({avg_chars:.0f} chars/page; scanned or paywall stub)"
    elif any(
        stub in first_two.lower()
        for stub in (
            "sign in to access",
            "purchase pdf",
            "institutional login required",
        )
    ):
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
        first_two_tokens=first_two_tokens,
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
    min_surname_overlap: int = 3,
) -> tuple[SiMatchStatus, float]:
    """Verify by PDF content (article DOI, title tokens, filtered surnames) that SI matches Main."""
    if not si_probe.is_readable:
        return "corrupt_si_quarantined", 0.0

    main_dois = {d for d in main_probe.dois if _is_article_doi(d)}
    if expected_doi and _is_article_doi(expected_doi):
        main_dois.add(expected_doi.lower())
    si_dois = {d for d in si_probe.dois if _is_article_doi(d)}
    if main_dois and si_dois and (main_dois & si_dois):
        return "verified_doi", 1.0

    main_title = set(main_probe.title_tokens)
    si_tokens = (
        set(si_probe.first_two_tokens)
        | set(si_probe.title_tokens)
        | set(si_probe.surname_tokens)
    )
    shared_title = main_title & si_tokens
    title_overlap = (len(shared_title) / len(main_title)) if main_title else 0.0

    # If both Main and SI declare explicit article DOIs that disagree, reject unless
    # title overlap is overwhelmingly strong (guards against wrong-paper SI with shared authors).
    if main_dois and si_dois and not (main_dois & si_dois):
        if title_overlap >= 0.65 and len(shared_title) >= 4:
            return "verified_title", round(title_overlap, 4)
        return "mismatch_quarantined", round(title_overlap, 4)

    if main_title and title_overlap >= min_title_overlap and len(shared_title) >= 3:
        return "verified_title", round(title_overlap, 4)

    # Filtered author-surname fallback: require >= min_surname_overlap non-boilerplate surnames,
    # or >= 2 surnames corroborated by >= 2 shared title tokens.
    shared_surnames = (
        set(main_probe.surname_tokens) & set(si_probe.surname_tokens)
    ) - SURNAME_STOPWORDS
    if len(shared_surnames) >= min_surname_overlap or (
        len(shared_surnames) >= 2 and len(shared_title) >= 2 and title_overlap >= 0.15
    ):
        score = min(0.95, len(shared_surnames) / max(3, len(main_probe.surname_tokens)))
        return "verified_author", round(score, 4)

    return "mismatch_quarantined", round(title_overlap, 4)


def merge_supplement_pdfs(
    supplements: list[Path], cache_dir: Path, paper_id: str
) -> Path:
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
    tmp_path = (
        cache_dir / f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.pdf"
    )
    try:
        for src_path in supplements:
            src = pymupdf.open(src_path)
            try:
                merged.insert_pdf(src)
            finally:
                src.close()
        merged.save(tmp_path)
        tmp_path.replace(out_path)
    finally:
        merged.close()
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return out_path


def _file_identity(path: Path) -> tuple[int, int] | str:
    try:
        st = path.stat()
        return (st.st_dev, st.st_ino)
    except OSError:
        return str(path.resolve())


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[tuple[int, int] | str] = set()
    unique: list[Path] = []
    for p in paths:
        resolved = p.resolve()
        ident = _file_identity(resolved)
        if ident not in seen:
            seen.add(ident)
            unique.append(resolved)
    return unique


def probe_docx(path: Path, *, min_chars: int = 80) -> PdfProbe:
    """Inspect an OOXML (.docx) Supporting Information file for integrity, DOIs, and title tokens."""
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
            first_two_tokens=(),
            title_fingerprint="",
            is_readable=False,
            issue=f"file does not exist: {path}",
        )
    sha = _sha256_file(path)
    try:
        w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return PdfProbe(
                    path=path,
                    sha256=sha,
                    page_count=0,
                    chars_first_two_pages=0,
                    total_sample_chars=0,
                    dois=(),
                    title_tokens=(),
                    surname_tokens=(),
                    first_two_tokens=(),
                    title_fingerprint="",
                    is_readable=False,
                    issue="DOCX archive missing word/document.xml",
                )
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        paragraphs: list[str] = []
        for p_el in root.iter(f"{w_ns}p"):
            txt = "".join(t.text for t in p_el.iter(f"{w_ns}t") if t.text).strip()
            if txt:
                paragraphs.append(txt)
        full_text = "\n".join(paragraphs)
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
            first_two_tokens=(),
            title_fingerprint="",
            is_readable=False,
            issue=f"DOCX failed to open: {type(exc).__name__}: {exc}",
        )

    lead = full_text[:8000]
    raw_dois = (m.group(0).rstrip(".,;:)").lower() for m in DOI_RE.finditer(lead))
    dois = tuple(dict.fromkeys(d for d in raw_dois if _is_article_doi(d)))
    title_tokens, surname_tokens, fingerprint = _extract_title_and_surnames(
        lead[:4000], lead[4000:8000]
    )
    first_two_tokens = tuple(dict.fromkeys(_extract_tokens(lead)))
    total_chars = len(full_text.strip())
    is_readable = total_chars >= min_chars
    issue = (
        None
        if is_readable
        else f"low extractable text density in DOCX ({total_chars} chars)"
    )
    est_pages = max(1, (total_chars + 2499) // 2500) if total_chars > 0 else 0
    return PdfProbe(
        path=path,
        sha256=sha,
        page_count=est_pages,
        chars_first_two_pages=len(lead.strip()),
        total_sample_chars=total_chars,
        dois=dois,
        title_tokens=title_tokens,
        surname_tokens=surname_tokens,
        first_two_tokens=first_two_tokens,
        title_fingerprint=fingerprint,
        is_readable=is_readable,
        issue=issue,
    )


def probe_supplement(path: Path, *, min_chars_per_page: int = 80) -> PdfProbe:
    """Probe either a PDF or OOXML (.docx) Supporting Information file."""
    if path.suffix.lower() == ".docx":
        return probe_docx(path, min_chars=min_chars_per_page)
    return probe_pdf(path, min_chars_per_page=min_chars_per_page)


def _list_pdfs_in_dir(directory: Path) -> list[Path]:
    return sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"),
        key=lambda p: p.name.lower(),
    )


def _list_docx_in_dir(directory: Path) -> list[Path]:
    return sorted(
        (p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".docx"),
        key=lambda p: p.name.lower(),
    )


def _discover_raw_pairs(pdf_root: Path) -> list[tuple[str, Path, list[Path]]]:
    """Discover (paper_id, main_pdf, candidate_si_files) across folder and flat layouts.

    Candidate SIs include both ``.pdf`` and ``.docx`` supporting-information files.
    """
    discovered: list[tuple[str, Path, list[Path]]] = []
    if not pdf_root.is_dir():
        raise FileNotFoundError(f"PDF root directory does not exist: {pdf_root}")

    children = sorted(pdf_root.iterdir(), key=lambda p: p.name.lower())
    flat_pdfs = [c for c in children if c.is_file() and c.suffix.lower() == ".pdf"]
    flat_si_files = [
        c for c in children if c.is_file() and c.suffix.lower() in (".pdf", ".docx")
    ]

    for child in children:
        if child.is_dir():
            all_pdfs = _list_pdfs_in_dir(child)
            if not all_pdfs:
                continue
            main_candidates = [p for p in all_pdfs if p.name.lower() == "full-text.pdf"]
            if main_candidates:
                main_pdf = main_candidates[0]
            else:
                non_si = [
                    p
                    for p in all_pdfs
                    if not SI_FILENAME_RE.search(p.stem)
                    and not NON_SI_FILENAME_RE.search(p.stem)
                ]
                main_pdf = non_si[0] if non_si else all_pdfs[0]
            main_ident = _file_identity(main_pdf)
            pdf_supps = [
                p
                for p in all_pdfs
                if _file_identity(p) != main_ident
                and not NON_SI_FILENAME_RE.search(p.stem)
                and (SI_FILENAME_RE.search(p.stem) or len(all_pdfs) == 2)
            ]
            docx_supps = [
                p
                for p in _list_docx_in_dir(child)
                if not NON_SI_FILENAME_RE.search(p.stem)
            ]
            supps = _dedupe_paths(pdf_supps + docx_supps)
            discovered.append(
                (normalize_paper_id(child.name), main_pdf.resolve(), supps)
            )

    # Flat layout: match <stem><sep><SI-pattern>.{pdf,docx} case-insensitively with inode dedup
    for pdf in flat_pdfs:
        stem = pdf.stem
        if SI_FILENAME_RE.search(stem) or NON_SI_FILENAME_RE.search(stem):
            continue
        pid = normalize_paper_id(stem)
        stem_low = stem.lower()
        main_ident = _file_identity(pdf)
        supps_raw: list[Path] = []
        for other in flat_si_files:
            if _file_identity(other) == main_ident:
                continue
            ostem = other.stem
            ostem_low = ostem.lower()
            if not ostem_low.startswith(stem_low):
                continue
            remainder = ostem[len(stem) :]
            if not remainder or remainder[0] not in ("-", "_", ".", " "):
                continue
            if NON_SI_FILENAME_RE.search(remainder):
                continue
            if SI_FILENAME_RE.search(remainder):
                supps_raw.append(other)
        discovered.append((pid, pdf.resolve(), _dedupe_paths(supps_raw)))

    return discovered


def _discover_raw_pairs_multi(
    pdf_roots: Sequence[Path],
) -> list[tuple[str, Path, list[Path]]]:
    """Discover pairs across multiple corpus roots and pool sibling SI candidates by paper_id."""
    all_pairs: list[tuple[str, Path, list[Path]]] = []
    for root in pdf_roots:
        all_pairs.extend(_discover_raw_pairs(root))
    if len(pdf_roots) <= 1:
        return all_pairs

    # Pool SI candidates across roots sharing the same normalized paper_id (e.g. flat main + folder DOCX SI)
    pooled_sis: dict[str, list[Path]] = {}
    for pid, _main_pdf, supps in all_pairs:
        if supps:
            pooled_sis.setdefault(pid, []).extend(supps)
    deduped_pool = {pid: _dedupe_paths(paths) for pid, paths in pooled_sis.items()}

    merged: list[tuple[str, Path, list[Path]]] = []
    for pid, main_pdf, supps in all_pairs:
        combined = _dedupe_paths(supps + deduped_pool.get(pid, []))
        merged.append((pid, main_pdf, combined))
    return merged


def scan_corpus(
    pdf_root: Path | Sequence[Path],
    *,
    merged_si_dir: Path,
    require_supplement: bool = False,
    verify_si_content: bool = True,
    include_dois: set[str] | None = None,
    exclude_dois: set[str] | None = None,
) -> list[PreflightRecord]:
    """Run full pre-flight scan across one or more roots: PDF/DOCX SI verification & 3-level dedup."""
    roots: list[Path] = [pdf_root] if isinstance(pdf_root, Path) else list(pdf_root)
    if not roots:
        raise ValueError("At least one pdf_root directory is required")
    norm_include = (
        {d for raw in include_dois if (d := normalize_doi(raw)) is not None}
        if include_dois is not None
        else None
    )
    norm_exclude = (
        {d for raw in exclude_dois if (d := normalize_doi(raw)) is not None}
        if exclude_dois is not None
        else set()
    )

    raw_pairs = _discover_raw_pairs_multi(roots)
    probed: list[PreflightRecord] = []

    for pid, main_pdf, si_candidates in raw_pairs:
        pid_doi = normalize_doi(pid)
        if pid_doi and pid_doi in norm_exclude:
            continue
        if norm_include is not None and pid_doi and pid_doi not in norm_include:
            continue

        main_probe = probe_pdf(main_pdf)
        expected_doi = pid_doi or (main_probe.dois[0] if main_probe.dois else None)
        if expected_doi and expected_doi in norm_exclude:
            continue
        if norm_include is not None and (
            expected_doi is None or expected_doi not in norm_include
        ):
            continue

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

        verified_pdf_sis: list[Path] = []
        verified_docx_sis: list[Path] = []
        best_status: SiMatchStatus = "no_si"
        best_score = 0.0
        rejected_statuses: list[SiMatchStatus] = []

        for si_path in si_candidates:
            si_probe = probe_supplement(si_path)
            st: SiMatchStatus
            sc: float
            if verify_si_content:
                st, sc = verify_si_matches_main(
                    main_probe, si_probe, expected_doi=expected_doi
                )
            elif si_probe.is_readable:
                st, sc = "verified_doi", 1.0
            else:
                st, sc = "corrupt_si_quarantined", 0.0
            if st in ("verified_doi", "verified_title", "verified_author"):
                if si_path.suffix.lower() == ".docx":
                    verified_docx_sis.append(si_path)
                else:
                    verified_pdf_sis.append(si_path)
                if (_SI_MATCH_RANK[st], sc) > (_SI_MATCH_RANK[best_status], best_score):
                    best_status, best_score = st, sc
            else:
                rejected_statuses.append(st)
                warnings.append(f"rejected SI {si_path.name}: {st} (score={sc:.2f})")

        verified_all = verified_pdf_sis + verified_docx_sis

        # Preserve exact rejection status when all candidate SIs failed verification
        effective_si_status: SiMatchStatus = best_status
        if not verified_all and rejected_statuses:
            effective_si_status = (
                "mismatch_quarantined"
                if "mismatch_quarantined" in rejected_statuses
                else "corrupt_si_quarantined"
            )
        elif verified_all and rejected_statuses:
            warnings.append(
                f"partial_si_set: kept {len(verified_all)}/{len(si_candidates)} SI file(s)"
            )

        if require_supplement and not verified_all:
            reason = (
                "; ".join(warnings)
                if rejected_statuses
                else "no verified supporting information file found"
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
                    si_match_status=effective_si_status,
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
        if verified_pdf_sis:
            merged_si = merge_supplement_pdfs(verified_pdf_sis, merged_si_dir, pid)
            si_sha = _sha256_file(merged_si)
        elif verified_docx_sis:
            # Prefer the largest verified DOCX SI when no PDF SI is available
            verified_docx_sis.sort(
                key=lambda p: (-p.stat().st_size if p.is_file() else 0, p.name.lower())
            )
            merged_si = verified_docx_sis[0]
            si_sha = _sha256_file(merged_si)
            if len(verified_docx_sis) > 1:
                warnings.append(
                    f"multiple_docx_si: attached primary {merged_si.name} "
                    f"({len(verified_docx_sis)} verified .docx files found)"
                )

        probed.append(
            PreflightRecord(
                paper_id=pid,
                doi=expected_doi,
                main_pdf=main_pdf,
                main_sha256=main_probe.sha256,
                main_pages=main_probe.page_count,
                supplement_pdfs=tuple(verified_all),
                merged_supplement_pdf=merged_si,
                supplement_sha256=si_sha,
                si_match_status=effective_si_status,
                si_match_score=best_score,
                title_fingerprint=main_probe.title_fingerprint,
                publisher=pub,
                status="preflight_ok",
                warnings=tuple(warnings),
            )
        )

    # 3-level deduplication: prefer records with verified SI + canonical DOI over bare/preprint dupes
    def _rank(rec: PreflightRecord) -> tuple[int, int, int, str, str]:
        return (
            0 if rec.status == "preflight_ok" else 1,
            0 if rec.merged_supplement_pdf is not None else 1,
            0 if rec.doi is not None else 1,
            rec.paper_id,
            str(rec.main_pdf),
        )

    seen_doi: dict[str, str] = {}
    seen_sha: dict[str, str] = {}
    seen_fp: dict[str, tuple[str, str | None]] = {}
    used_paper_ids: set[str] = set()
    final_records: list[PreflightRecord] = []

    def _unique_pid(candidate: str) -> str:
        if candidate not in used_paper_ids:
            used_paper_ids.add(candidate)
            return candidate
        idx = 2
        while f"{candidate}__dup{idx}" in used_paper_ids:
            idx += 1
        disambiguated = f"{candidate}__dup{idx}"
        used_paper_ids.add(disambiguated)
        return disambiguated

    for rec in sorted(probed, key=_rank):
        if rec.status == "quarantined":
            unique_pid = _unique_pid(rec.paper_id)
            if unique_pid != rec.paper_id:
                rec = PreflightRecord(
                    paper_id=unique_pid,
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
                    status=rec.status,
                    quarantine_reason=rec.quarantine_reason,
                    duplicate_of=rec.duplicate_of,
                    warnings=rec.warnings,
                )
            final_records.append(rec)
            continue
        dup_of: str | None = None
        dup_reason: str | None = None
        if rec.paper_id in used_paper_ids:
            dup_of = rec.paper_id
            dup_reason = f"duplicate paper_id ({rec.paper_id})"
        elif rec.doi and rec.doi in seen_doi:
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

        unique_pid = _unique_pid(rec.paper_id)
        if dup_of is not None:
            final_records.append(
                PreflightRecord(
                    paper_id=unique_pid,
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
            seen_doi[rec.doi] = unique_pid
        if rec.main_sha256:
            seen_sha[rec.main_sha256] = unique_pid
        if rec.title_fingerprint:
            seen_fp[rec.title_fingerprint] = (unique_pid, rec.doi)
        final_records.append(rec)

    final_records.sort(key=lambda r: r.paper_id)
    return final_records
