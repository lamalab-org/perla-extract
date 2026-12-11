"""Unit tests for DOCX SI support, multi-root preflight merging, IOP DOI normalization, and DOI filtering."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pymupdf
from click.testing import CliRunner

from perla_extract.study_extraction.corpus_runner import main as corpus_cli
from perla_extract.study_extraction.preflight import (
    load_doi_set,
    normalize_doi,
    probe_docx,
    scan_corpus,
)
from perla_extract.study_extraction.source import parse_documents


def _make_pdf(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        page = doc.new_page()
        page.insert_text((50, 60), text, fontsize=10)
        doc.save(path)
    finally:
        doc.close()
    return path


def _make_docx(
    path: Path, paragraphs: list[str], table_rows: list[list[str]] | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body_parts = []
    for idx, para in enumerate(paragraphs):
        style = '<w:pPr><w:pStyle w:val="Heading1"/></w:pPr>' if idx == 0 else ""
        escaped = para.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        body_parts.append(f"<w:p>{style}<w:r><w:t>{escaped}</w:t></w:r></w:p>")
    if table_rows:
        tr_xml = []
        for row in table_rows:
            tc_xml = "".join(
                f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row
            )
            tr_xml.append(f"<w:tr>{tc_xml}</w:tr>")
        body_parts.append(f"<w:tbl>{''.join(tr_xml)}</w:tbl>")
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body_parts)}</w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    return path


def test_normalize_doi_handles_multislash_iop_and_folder_underscore() -> None:
    assert normalize_doi("10.1088--1361-6528--aafc85") == "10.1088/1361-6528/aafc85"
    assert (
        normalize_doi("10.1016_j.mtcomm.2024.108608") == "10.1016/j.mtcomm.2024.108608"
    )
    assert (
        normalize_doi("doi: 10.1038/s41560-026-00001-1") == "10.1038/s41560-026-00001-1"
    )
    assert (
        normalize_doi("https://doi.org/10.1002/adma.202600001")
        == "10.1002/adma.202600001"
    )


def test_docx_si_probing_verification_and_pymupdf_source_parsing(
    tmp_path: Path,
) -> None:
    paper_dir = tmp_path / "root" / "10.1016_j.joule.2026.10001"
    main_pdf = _make_pdf(
        paper_dir / "full-text.pdf",
        "Fluorinated Phosphonic Monolayer Contacts for Inverted Perovskite Solar Cells\n"
        "A. Mueller, B. Weber\nDOI: 10.1016/j.joule.2026.10001\n"
        "Inverted cells reach 25.4% PCE, 1.19 V Voc, 25.3 mA/cm2 Jsc, and 84.3% FF.",
    )
    si_docx = _make_docx(
        paper_dir / "supporting-information-01.docx",
        [
            "Supporting Information",
            "Fluorinated Phosphonic Monolayer Contacts for Inverted Perovskite Solar Cells",
            "DOI: 10.1016/j.joule.2026.10001",
            "Table S1 summarizes batch photovoltaic metrics across 20 fabricated cells.",
        ],
        table_rows=[
            ["Device", "Voc (V)", "Jsc (mA/cm2)", "FF (%)", "PCE (%)"],
            ["Control", "1.14", "24.8", "81.0", "22.9"],
            ["Target", "1.19", "25.3", "84.3", "25.4"],
        ],
    )

    probe = probe_docx(si_docx)
    assert probe.is_readable
    assert "10.1016/j.joule.2026.10001" in probe.dois

    records = scan_corpus(
        tmp_path / "root",
        merged_si_dir=tmp_path / "merged_si",
        require_supplement=True,
    )
    assert len(records) == 1
    rec = records[0]
    assert rec.status == "preflight_ok"
    assert rec.si_match_status == "verified_doi"
    assert rec.merged_supplement_pdf == si_docx.resolve()
    assert rec.publisher == "Elsevier"

    # End-to-end parse_documents with parser="pymupdf" parses main PDF + DOCX SI (including table!)
    blocks, _events = parse_documents(
        main_pdf,
        rec.merged_supplement_pdf,
        parser="pymupdf",
        cache_dir=tmp_path / "doc_cache",
    )
    supp_blocks = [b for b in blocks if b.source == "supplement"]
    assert any(
        b.kind == "heading" and "Supporting Information" in b.text for b in supp_blocks
    )
    assert any(
        b.kind == "table" and "25.4" in b.text and "Control" in b.text
        for b in supp_blocks
    )


def test_multiroot_preflight_pools_sis_and_applies_exclude_include_dois(
    tmp_path: Path,
) -> None:
    root_flat = tmp_path / "seed_flat"
    root_folders = tmp_path / "pdl_folders"

    # Paper 1 appears as flat main-only in root_flat AND with DOCX SI in root_folders
    p1_text = (
        "Bidentate Silane Passivation for Stable Inverted Perovskite Photovoltaics\n"
        "C. Fischer, D. Richter\nDOI: 10.1016/j.nanoen.2026.00001\n"
        "Champion device achieves 24.9% efficiency with 1.18 V Voc."
    )
    _make_pdf(root_flat / "10.1016--j.nanoen.2026.00001.pdf", p1_text)
    _make_pdf(root_folders / "10.1016_j.nanoen.2026.00001" / "full-text.pdf", p1_text)
    _make_docx(
        root_folders / "10.1016_j.nanoen.2026.00001" / "supporting-information-01.docx",
        [
            "Supplementary Information",
            "Bidentate Silane Passivation for Stable Inverted Perovskite Photovoltaics",
            "DOI: 10.1016/j.nanoen.2026.00001",
            "Stability tests at 85 C under nitrogen over 1000 h retain 92% initial efficiency.",
        ],
    )

    # Paper 2 is an organic solar cell to be excluded via --exclude-dois-file
    _make_pdf(
        root_flat / "10.1002--adma.202699999.pdf",
        "Non-Fullerene Organic Solar Cells Reach 19% Efficiency\n"
        "E. Sun, F. Li\nDOI: 10.1002/adma.202699999\nPM6:Y6 organic bulk heterojunction blends.",
    )

    excl_csv = tmp_path / "exclude.csv"
    excl_csv.write_text(
        "doi,reason\nhttps://doi.org/10.1002/adma.202699999,organic\n", encoding="utf-8"
    )
    assert load_doi_set(excl_csv) == {"10.1002/adma.202699999"}

    runner = CliRunner()
    db_path = tmp_path / "corpus.sqlite"
    res = runner.invoke(
        corpus_cli,
        [
            "preflight",
            "--pdf-root",
            str(root_flat),
            "--pdf-root",
            str(root_folders),
            "--exclude-dois-file",
            str(excl_csv),
            "--db",
            str(db_path),
            "--require-si",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["summary"]["by_status"].get("pending") == 1
    assert payload["summary"]["by_status"].get("duplicate_skipped") == 1
    assert payload["summary"]["by_si_match"].get("verified_doi") == 2
