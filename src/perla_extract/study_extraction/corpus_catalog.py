"""Master field catalog builder (Old Perovskite DB + OpenAlex) and harvest queue exporter.

Unifies:
  1. The official Perovskite Database archive (Jacobsson et al., Nature Energy 2022; Zenodo 5837035)
  2. Post-2020 OpenAlex perovskite solar cell literature via cursor pagination
  3. Existing relevance labels (recovering prior ``Error`` and false-negative single-junction drops)
  4. Existing disk inventory (marking papers already acquired vs. missing)

Exports ``master_catalog.csv``, ``catalog_summary.json``, and publisher-split acquisition
queues ready for Open Access download, Elsevier/Wiley TDM APIs, or ``paper-pdf-finder``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from ..papersbot.openalex import reconstruct_abstract
from .logging import logger
from .preflight import infer_publisher, normalize_doi

PEROVSKITE_DB_ZENODO_URL = (
    "https://zenodo.org/api/records/5837035/files/"
    "Jesperkemist/perovskitedatabase_data-v1.0.1.zip/content"
)
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_DEFAULT_SEARCH = (
    'title_and_abstract.search:("perovskite solar cell" OR "perovskite solar cells" '
    'OR "perovskite photovoltaic" OR "perovskite photovoltaics")'
)
OPENALEX_CATALOG_FIELDS = (
    "id,doi,display_name,publication_date,publication_year,"
    "abstract_inverted_index,open_access,best_oa_location,primary_location,cited_by_count"
)

_RECLASSIFY_REASON_SUBSTRINGS = (
    "error",
    "does not specify single-junction",
    "single-junction",
)


def download_perovskite_database_archive(
    dest_zip: Path,
    *,
    url: str = PEROVSKITE_DB_ZENODO_URL,
    timeout_seconds: float = 120.0,
) -> Path:
    """Download the official Zenodo 5837035 Perovskite Database archive if not cached."""
    if dest_zip.is_file() and dest_zip.stat().st_size > 100_000:
        return dest_zip
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "perla-extract/0.1"})
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        data = resp.read()
    tmp = dest_zip.with_suffix(".tmp.zip")
    tmp.write_bytes(data)
    tmp.replace(dest_zip)
    return dest_zip


def load_perovskite_database_dois(source_path: Path) -> dict[str, dict[str, Any]]:
    """Load unique DOIs and device counts from the Perovskite Database CSV or Zenodo ZIP."""
    if source_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(source_path, "r") as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_names:
                raise ValueError(f"No CSV file found inside {source_path}")
            text = zf.read(csv_names[0]).decode("utf-8", errors="replace")
    else:
        text = source_path.read_text(encoding="utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(text))
    fields = list(reader.fieldnames or [])
    doi_col = next((c for c in fields if "doi" in c.lower()), None)
    if doi_col is None:
        raise ValueError(f"No DOI column found in {source_path}")
    date_col = next((c for c in fields if "publication_date" in c.lower()), None)

    by_doi: dict[str, dict[str, Any]] = {}
    for row in reader:
        doi = normalize_doi(row.get(doi_col))
        if not doi:
            continue
        entry = by_doi.get(doi)
        if entry is None:
            yr = ""
            if date_col:
                m = re.search(r"(20\d{2}|19\d{2})", str(row.get(date_col) or ""))
                if m:
                    yr = m.group(1)
            by_doi[doi] = {
                "doi": doi,
                "in_old_perovskite_db": True,
                "pdb_device_count": 1,
                "publication_year": yr,
                "publisher": infer_publisher(doi, doi),
            }
        else:
            entry["pdb_device_count"] = int(entry["pdb_device_count"]) + 1
    return by_doi


def _parse_openalex_work(work: dict[str, Any]) -> dict[str, Any] | None:
    doi = normalize_doi(str(work.get("doi") or ""))
    if not doi:
        return None
    primary = work.get("primary_location") or {}
    source = (primary.get("source") or {}) if isinstance(primary, dict) else {}
    best_oa = work.get("best_oa_location") or {}
    oa_info = work.get("open_access") or {}

    journal = str(source.get("display_name") or "").strip()
    pub_raw = str(source.get("host_organization_name") or "").strip()
    pub = infer_publisher(doi, doi)
    if pub == "Other" and pub_raw:
        pub = pub_raw

    return {
        "doi": doi,
        "openalex_id": str(work.get("id") or ""),
        "title": str(work.get("display_name") or "").strip(),
        "abstract": reconstruct_abstract(work.get("abstract_inverted_index")),
        "publication_date": str(work.get("publication_date") or ""),
        "publication_year": str(work.get("publication_year") or ""),
        "journal": journal,
        "publisher": pub,
        "publisher_raw": pub_raw,
        "is_oa": bool(oa_info.get("is_oa")) if isinstance(oa_info, dict) else False,
        "oa_pdf_url": (
            str(best_oa.get("pdf_url") or "") if isinstance(best_oa, dict) else ""
        ),
        "landing_page_url": (
            str(primary.get("landing_page_url") or "")
            if isinstance(primary, dict)
            else ""
        ),
        "cited_by_count": int(work.get("cited_by_count") or 0),
    }


def fetch_openalex_perovskite_catalog(
    *,
    from_date: str = "2020-01-01",
    to_date: str | None = None,
    email: str | None = None,
    api_key: str | None = None,
    per_page: int = 200,
    max_pages: int | None = None,
    cache_jsonl: Path | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, dict[str, Any]]:
    """Fetch perovskite solar cell works from OpenAlex.

    Uses cursor pagination when ``api_key`` (or ``OPENALEX_API_KEY``) is supplied, and
    automatically uses year-windowed ``page=1..50`` pagination when running without an
    OpenAlex API key (OpenAlex's documented unauthenticated pagination mode).
    """
    import os
    from datetime import date

    if (
        cache_jsonl is not None
        and cache_jsonl.is_file()
        and cache_jsonl.stat().st_size > 0
    ):
        cached: dict[str, dict[str, Any]] = {}
        with cache_jsonl.open("r", encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                row = json.loads(ln)
                d = row.get("doi")
                if d:
                    cached[str(d)] = row
        if cached:
            logger.info(
                "Loaded {} OpenAlex works from cache {}", len(cached), cache_jsonl
            )
            return cached

    resolved_key = api_key or os.environ.get("OPENALEX_API_KEY", "").strip() or None
    headers = {
        "User-Agent": (
            f"perla-extract/0.1 (mailto:{email})" if email else "perla-extract/0.1"
        )
    }
    if resolved_key:
        headers["Authorization"] = f"Bearer {resolved_key}"

    def _get_json(params: dict[str, str], label: str) -> dict[str, Any]:
        if email:
            params["mailto"] = email
        if resolved_key:
            params["api_key"] = resolved_key
        url = f"{OPENALEX_WORKS_URL}?{urllib.parse.urlencode(params)}"
        for attempt in range(5):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                    return dict(json.loads(resp.read().decode("utf-8")))
            except urllib.error.HTTPError as exc:
                if exc.code in (400, 401, 403, 404):
                    raise
                if attempt == 4:
                    raise
                delay = 2.0 * (2**attempt)
                logger.warning(
                    "OpenAlex {} HTTP {}; retrying in {:.0f}s", label, exc.code, delay
                )
                time.sleep(delay)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt == 4:
                    raise
                delay = 2.0 * (2**attempt)
                logger.warning(
                    "OpenAlex {} error ({}); retrying in {:.0f}s", label, exc, delay
                )
                time.sleep(delay)
        raise RuntimeError(f"OpenAlex request failed for {label}")

    by_doi: dict[str, dict[str, Any]] = {}
    tmp_cache = cache_jsonl.with_suffix(".tmp.jsonl") if cache_jsonl else None
    if tmp_cache is not None:
        tmp_cache.parent.mkdir(parents=True, exist_ok=True)
    out_fh = tmp_cache.open("w", encoding="utf-8") if tmp_cache else None

    def _ingest_results(results: list[Any]) -> None:
        for work in results:
            if not isinstance(work, dict):
                continue
            parsed = _parse_openalex_work(work)
            if parsed is None:
                continue
            doi = parsed["doi"]
            if doi not in by_doi:
                by_doi[doi] = parsed
                if out_fh is not None:
                    out_fh.write(json.dumps(parsed, ensure_ascii=False) + "\n")

    try:
        if resolved_key:
            filter_parts = [
                OPENALEX_DEFAULT_SEARCH,
                "type:article",
                "has_doi:true",
                f"from_publication_date:{from_date}",
            ]
            if to_date:
                filter_parts.append(f"to_publication_date:{to_date}")
            filter_expr = ",".join(filter_parts)
            cursor: str | None = "*"
            seen_cursors: set[str] = set()
            page = 0
            while cursor and cursor not in seen_cursors:
                seen_cursors.add(cursor)
                page += 1
                if max_pages is not None and page > max_pages:
                    break
                payload = _get_json(
                    {
                        "filter": filter_expr,
                        "select": OPENALEX_CATALOG_FIELDS,
                        "per-page": str(per_page),
                        "cursor": cursor,
                    },
                    f"cursor page {page}",
                )
                results = payload.get("results") or []
                meta = payload.get("meta") or {}
                if not results:
                    break
                _ingest_results(results)
                if page == 1 or page % 25 == 0:
                    logger.info(
                        "OpenAlex page {}: collected {} / {} unique works",
                        page,
                        len(by_doi),
                        meta.get("count", "?"),
                    )
                next_cursor = meta.get("next_cursor")
                cursor = str(next_cursor) if next_cursor else None
        else:
            start_year = int(from_date[:4])
            end_year = int(to_date[:4]) if to_date else date.today().year + 1
            total_pages_fetched = 0
            for yr in range(start_year, end_year + 1):
                yr_from = from_date if yr == start_year else f"{yr}-01-01"
                yr_to = to_date if (to_date and yr == end_year) else f"{yr}-12-31"
                filter_expr = ",".join(
                    [
                        OPENALEX_DEFAULT_SEARCH,
                        "type:article",
                        "has_doi:true",
                        f"from_publication_date:{yr_from}",
                        f"to_publication_date:{yr_to}",
                    ]
                )
                page = 1
                while page <= 50:
                    if max_pages is not None and total_pages_fetched >= max_pages:
                        break
                    payload = _get_json(
                        {
                            "filter": filter_expr,
                            "select": OPENALEX_CATALOG_FIELDS,
                            "per-page": str(per_page),
                            "page": str(page),
                        },
                        f"year {yr} page {page}",
                    )
                    total_pages_fetched += 1
                    results = payload.get("results") or []
                    meta = payload.get("meta") or {}
                    if not results:
                        break
                    _ingest_results(results)
                    yr_count = int(meta.get("count") or 0)
                    if page == 1:
                        logger.info(
                            "OpenAlex year {}: {} works (cumulative unique={})",
                            yr,
                            yr_count,
                            len(by_doi),
                        )
                    if page * per_page >= yr_count:
                        break
                    page += 1
                if max_pages is not None and total_pages_fetched >= max_pages:
                    break
    finally:
        if out_fh is not None:
            out_fh.close()

    if tmp_cache is not None and cache_jsonl is not None:
        tmp_cache.replace(cache_jsonl)
    return by_doi


def load_existing_labels_csv(path: Path) -> dict[str, dict[str, Any]]:
    """Load prior LLM relevance labels from CSV, flagging prior Error/single-junction drops for retry."""
    labels: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            doi = normalize_doi(row.get("doi") or row.get("fdoi"))
            if not doi:
                continue
            raw_lbl = (
                row.get("include_experimental_psc")
                or row.get("llm_label")
                or row.get("label")
                or ""
            ).strip()
            reason = (row.get("llm_reason") or row.get("reason") or "").strip()
            arch = (row.get("architecture_scope") or "").strip()
            if not raw_lbl:
                continue
            lbl_bool = raw_lbl.lower() == "true"
            # Recover prior False rows caused by API errors or the old "single-junction" bug
            if not lbl_bool and any(
                sub in reason.lower() for sub in _RECLASSIFY_REASON_SUBSTRINGS
            ):
                continue
            labels[doi] = {
                "include_experimental_psc": lbl_bool,
                "architecture_scope": arch
                or ("single_junction" if lbl_bool else "other_irrelevant"),
                "classification_reason": reason,
                "classification_source": path.name,
            }
    return labels


def _choose_acquisition_route(publisher: str, is_oa: bool, oa_pdf_url: str) -> str:
    if is_oa and oa_pdf_url:
        return "oa_direct"
    if publisher == "Elsevier":
        return "elsevier_tdm"
    if publisher == "Wiley":
        return "wiley_tdm"
    if publisher in {"Nature Portfolio", "Springer Nature"}:
        return "springer_nature_or_ext"
    return "paper_pdf_finder"


def build_master_catalog(
    *,
    perovskite_db: dict[str, dict[str, Any]],
    openalex_works: dict[str, dict[str, Any]],
    disk_dois: set[str] | None = None,
    existing_labels: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Merge Old Perovskite DB + OpenAlex + existing labels + disk inventory into one master catalog."""
    have = {d for raw in (disk_dois or set()) if (d := normalize_doi(raw)) is not None}
    labels = existing_labels or {}
    all_dois = sorted(set(perovskite_db) | set(openalex_works))

    rows: list[dict[str, Any]] = []
    for doi in all_dois:
        pdb = perovskite_db.get(doi)
        oa = openalex_works.get(doi)
        lbl = labels.get(doi)

        in_pdb = pdb is not None
        in_oa = oa is not None
        on_disk = doi in have

        publisher = (
            (oa.get("publisher") if oa else None)
            or (pdb.get("publisher") if pdb else None)
            or infer_publisher(doi, doi)
        )
        year = (oa.get("publication_year") if oa else "") or (
            pdb.get("publication_year") if pdb else ""
        )
        is_oa = bool(oa.get("is_oa")) if oa else False
        oa_pdf_url = str(oa.get("oa_pdf_url") or "") if oa else ""
        landing_url = (
            str(oa.get("landing_page_url") or "") if oa else f"https://doi.org/{doi}"
        )

        # Old Perovskite DB papers are already human-verified experimental PSCs!
        if in_pdb:
            include: bool | None = True
            arch_scope = "single_junction"
            cls_reason = "Verified in Perovskite Database (Jacobsson et al. 2022)"
            cls_source = "old_perovskite_db"
        elif lbl is not None:
            include = bool(lbl["include_experimental_psc"])
            arch_scope = str(lbl.get("architecture_scope") or "")
            cls_reason = str(lbl.get("classification_reason") or "")
            cls_source = str(lbl.get("classification_source") or "existing_labels")
        else:
            include = None
            arch_scope = ""
            cls_reason = ""
            cls_source = "unclassified"

        if include is False:
            acq_status = "excluded_irrelevant"
        elif on_disk:
            acq_status = "already_on_disk"
        elif include is True:
            acq_status = "need_to_acquire_confirmed"
        else:
            acq_status = "need_screening_then_acquire"

        priority_rank = 1 if in_pdb else (2 if include is True else 3)
        rows.append(
            {
                "doi": doi,
                "doi_url": f"https://doi.org/{doi}",
                "in_old_perovskite_db": in_pdb,
                "pdb_device_count": int(pdb["pdb_device_count"]) if pdb else 0,
                "in_openalex": in_oa,
                "on_disk": on_disk,
                "include_experimental_psc": "" if include is None else str(include),
                "architecture_scope": arch_scope,
                "classification_reason": cls_reason,
                "classification_source": cls_source,
                "acquisition_status": acq_status,
                "acquisition_route": _choose_acquisition_route(
                    publisher, is_oa, oa_pdf_url
                ),
                "priority_rank": priority_rank,
                "publisher": publisher,
                "journal": str(oa.get("journal") or "") if oa else "",
                "publication_year": str(year),
                "publication_date": str(oa.get("publication_date") or "") if oa else "",
                "cited_by_count": int(oa.get("cited_by_count") or 0) if oa else 0,
                "is_oa": is_oa,
                "oa_pdf_url": oa_pdf_url,
                "landing_page_url": landing_url,
                "title": str(oa.get("title") or "") if oa else "",
                "abstract": str(oa.get("abstract") or "") if oa else "",
            }
        )

    rows.sort(
        key=lambda r: (
            int(r["priority_rank"]),
            -(
                int(r["publication_year"])
                if str(r["publication_year"]).isdigit()
                else 0
            ),
            -int(r["cited_by_count"]),
            str(r["doi"]),
        )
    )
    return rows


def export_master_catalog(
    rows: list[dict[str, Any]],
    out_dir: Path,
    *,
    chunk_size: int = 500,
) -> dict[str, Any]:
    """Write ``master_catalog.csv``, ``catalog_summary.json``, and publisher-split harvest queues."""
    out_dir.mkdir(parents=True, exist_ok=True)
    queues_dir = out_dir / "harvest_queues"
    ext_dir = queues_dir / "paper_pdf_finder"
    ext_dir.mkdir(parents=True, exist_ok=True)

    # 1. Master catalog CSV (excluding giant abstract text? No, keep abstract so `perla-corpus classify` reads it directly!)
    fieldnames = [
        "doi",
        "doi_url",
        "in_old_perovskite_db",
        "pdb_device_count",
        "in_openalex",
        "on_disk",
        "include_experimental_psc",
        "architecture_scope",
        "classification_reason",
        "classification_source",
        "acquisition_status",
        "acquisition_route",
        "priority_rank",
        "publisher",
        "journal",
        "publication_year",
        "publication_date",
        "cited_by_count",
        "is_oa",
        "oa_pdf_url",
        "landing_page_url",
        "title",
        "abstract",
    ]
    catalog_csv = out_dir / "master_catalog.csv"
    with catalog_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})

    # Also write a compact metadata-only CSV (no abstracts) for fast spreadsheet inspection
    compact_fields = [f for f in fieldnames if f != "abstract"]
    with (out_dir / "master_catalog_compact.csv").open(
        "w", encoding="utf-8", newline=""
    ) as fh:
        writer = csv.DictWriter(fh, fieldnames=compact_fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in compact_fields})

    # 2. Export actionable harvest queues for all missing non-excluded papers
    missing_rows = [
        r
        for r in rows
        if r["acquisition_status"]
        in {"need_to_acquire_confirmed", "need_screening_then_acquire"}
    ]
    confirmed_missing = [
        r for r in rows if r["acquisition_status"] == "need_to_acquire_confirmed"
    ]

    (queues_dir / "confirmed_missing_dois.txt").write_text(
        "\n".join(r["doi"] for r in confirmed_missing)
        + ("\n" if confirmed_missing else ""),
        encoding="utf-8",
    )
    (queues_dir / "all_candidate_missing_dois.txt").write_text(
        "\n".join(r["doi"] for r in missing_rows) + ("\n" if missing_rows else ""),
        encoding="utf-8",
    )

    oa_direct = [r for r in missing_rows if r["acquisition_route"] == "oa_direct"]
    with (queues_dir / "oa_direct_download.csv").open(
        "w", encoding="utf-8", newline=""
    ) as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=[
                "doi",
                "acquisition_status",
                "publisher",
                "publication_year",
                "oa_pdf_url",
                "landing_page_url",
            ],
        )
        w.writeheader()
        for r in oa_direct:
            w.writerow(
                {
                    "doi": r["doi"],
                    "acquisition_status": r["acquisition_status"],
                    "publisher": r["publisher"],
                    "publication_year": r["publication_year"],
                    "oa_pdf_url": r["oa_pdf_url"],
                    "landing_page_url": r["landing_page_url"],
                }
            )

    by_pub_missing: dict[str, list[str]] = defaultdict(list)
    for r in missing_rows:
        by_pub_missing[str(r["publisher"])].append(str(r["doi"]))

    for pub_key, out_name in (
        ("Elsevier", "elsevier_tdm_dois.txt"),
        ("Wiley", "wiley_tdm_dois.txt"),
    ):
        dois = by_pub_missing.get(pub_key, [])
        if dois:
            (queues_dir / out_name).write_text("\n".join(dois) + "\n", encoding="utf-8")

    # Chunked lists for paper-pdf-finder Chrome extension
    chunk_files_written = 0
    for pub, dois in sorted(by_pub_missing.items()):
        slug = re.sub(r"[^a-z0-9]+", "_", pub.lower()).strip("_") or "other"
        for i in range(0, len(dois), max(1, chunk_size)):
            chunk = dois[i : i + chunk_size]
            part = (i // max(1, chunk_size)) + 1
            (ext_dir / f"{slug}_part_{part:03d}.txt").write_text(
                "\n".join(chunk) + "\n", encoding="utf-8"
            )
            chunk_files_written += 1

    # 3. Summary stats
    def _as_bool(v: Any) -> bool:
        return v if isinstance(v, bool) else str(v).strip().lower() == "true"

    by_status = Counter(r["acquisition_status"] for r in rows)
    by_route_missing = Counter(r["acquisition_route"] for r in missing_rows)
    by_pub_all = Counter(r["publisher"] for r in rows)
    by_pub_miss = Counter(r["publisher"] for r in missing_rows)
    by_year_all = Counter(r["publication_year"] or "unknown" for r in rows)
    by_year_miss = Counter(r["publication_year"] or "unknown" for r in missing_rows)

    summary = {
        "total_unique_dois": len(rows),
        "in_old_perovskite_db": sum(
            1 for r in rows if _as_bool(r.get("in_old_perovskite_db"))
        ),
        "in_openalex": sum(1 for r in rows if _as_bool(r.get("in_openalex"))),
        "overlap_pdb_and_openalex": sum(
            1
            for r in rows
            if _as_bool(r.get("in_old_perovskite_db"))
            and _as_bool(r.get("in_openalex"))
        ),
        "already_on_disk": sum(1 for r in rows if _as_bool(r.get("on_disk"))),
        "by_acquisition_status": dict(by_status),
        "missing_by_route": dict(by_route_missing),
        "missing_by_publisher": dict(by_pub_miss.most_common(20)),
        "all_by_publisher": dict(by_pub_all.most_common(20)),
        "all_by_year": dict(sorted(by_year_all.items())),
        "missing_by_year": dict(sorted(by_year_miss.items())),
        "paper_pdf_finder_chunk_files": chunk_files_written,
        "catalog_csv": str(catalog_csv),
    }
    (out_dir / "catalog_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary
