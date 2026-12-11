"""Parse PDFs into a small, parser-independent evidence representation.

The extractor consumes ordered blocks rather than parser-specific document
objects. Docling is the quality-first default; PyMuPDF remains an explicit,
lightweight alternative. Both preserve page locations, section context, tables,
and source wording.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any

import pymupdf
from pydantic import ValidationError

from .artifacts import write_json_atomic
from .logging import logger
from .models import EvidenceBlock
from .progress import heartbeat


def _package_version(name: str) -> str:
    """Read the parser dependency version that forms part of the cache identity.

    Parser upgrades can change ordering, tables, or text without changing our code.
    The explicit missing marker prevents such an environment from sharing a cache key
    with an installed but unknown release; ``parse_pdf`` then reports the missing
    dependency before parsing.
    """

    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def _sha256(path: Path) -> str:
    """Hash a source file without loading a long supplement into memory."""

    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _semantic_value(value: object) -> str:
    """Compare parser labels by meaning rather than by release-specific Python type.

    Docling has exposed labels as enums and strings across releases. Converting either
    representation to the same lowercase underscore form keeps the adapter tolerant of
    those API changes without teaching downstream extraction code about Docling.
    """

    raw = getattr(value, "value", value)
    return re.sub(r"[-\s]+", "_", str(raw or "").strip().casefold())


def _block_id(source: str, page: int, order: int, kind: str, text: str) -> str:
    """Give a parsed block a reproducible citation identifier.

    Source, page, reading order, and kind make the location intelligible; the text hash
    prevents changed parser output from retaining an old citation identity. The ID is
    therefore stable across serialization but intentionally changes when evidence does.
    """

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{source}_p{page}_{order:04d}_{kind}_{digest}"


def _normalize_layout_text(value: object) -> str:
    """Remove PDF-layout spacing noise without flattening meaningful rows and lines.

    Repeated horizontal whitespace is rarely semantic in parser output, while line
    boundaries remain useful for tables, formulas, and evidence review. Empty layout
    fragments are discarded so they do not become standalone evidence.
    """

    lines = [
        re.sub(r"[ \t]+", " ", line).strip() for line in str(value or "").splitlines()
    ]
    return "\n".join(line for line in lines if line)


def _formatted_line(line: dict[str, Any]) -> str:
    """Represent probable subscript and superscript glyphs using PDF geometry.

    Plain PDF text often turns chemical formulas such as raised charges or lowered
    stoichiometric indices into an ambiguous character sequence. Smaller spans above or
    below the dominant baseline are marked as ``^{...}`` or ``_{...}``. This rendering
    supplements the untouched plain text; it never silently replaces the source text.
    """

    spans = [span for span in line.get("spans", []) if span.get("text")]
    if not spans:
        return ""
    largest = max(float(span.get("size", 0)) for span in spans)
    normal = [span for span in spans if float(span.get("size", 0)) >= largest * 0.85]
    baseline = median(float(span.get("origin", (0, 0))[1]) for span in normal)
    tolerance = largest * 0.12
    parts: list[tuple[str | None, str]] = []
    for span in spans:
        text = str(span.get("text", ""))
        style = None
        if float(span.get("size", 0)) < largest * 0.85 and text.strip():
            offset = float(span.get("origin", (0, 0))[1]) - baseline
            if offset > tolerance:
                style = "_"
            elif offset < -tolerance:
                style = "^"
        if parts and style is not None and parts[-1][0] == style:
            parts[-1] = (style, parts[-1][1] + text)
        else:
            parts.append((style, text))
    return "".join(
        text if style is None else f"{style}{{{text}}}" for style, text in parts
    )


def _overlap_fraction(first: list[float], second: list[float]) -> float:
    """Measure the fraction of a text rectangle covered by a detected table.

    The measure is deliberately asymmetric: it answers whether the first rectangle is
    already represented by the second. It is used only to suppress duplicated table
    text, not as a general geometric similarity score.
    """

    x0, y0 = max(first[0], second[0]), max(first[1], second[1])
    x1, y1 = min(first[2], second[2]), min(first[3], second[3])
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    area = max(1.0, first[2] - first[0]) * max(1.0, first[3] - first[1])
    return intersection / area


def _pymupdf_layout_items(path: Path) -> list[dict[str, Any]]:
    """Recover native text and tables without emitting table contents twice.

    PyMuPDF exposes table cells and ordinary text through separate APIs, so accepting
    both naïvely duplicates the same values. Plausible multirow tables are emitted once,
    and text blocks substantially covered by their rectangles are suppressed. Remaining
    items retain native geometry and typography so later reading order, headings, and
    citations remain reproducible. Table-detection failure degrades to ordinary text
    rather than failing the complete paper.
    """

    layout_items: list[dict[str, Any]] = []
    with pymupdf.open(path) as document:
        for page_index, page in enumerate(document, start=1):
            table_boxes: list[list[float]] = []
            try:
                tables = page.find_tables(strategy="lines_strict").tables
            except Exception as exc:  # noqa: BLE001 - optional detector failures vary by PyMuPDF release
                logger.debug("Table detection failed on page {}: {}", page_index, exc)
                tables = []
            for table in tables:
                rows = [
                    [_normalize_layout_text(cell) or None for cell in row]
                    for row in (table.extract() or [])
                ]
                nonempty_by_row = [
                    sum(bool(cell) for cell in row) for row in rows if row
                ]
                if (
                    sum(nonempty_by_row) < 4
                    or sum(count >= 2 for count in nonempty_by_row) < 2
                ):
                    continue
                text = "\n".join(
                    " | ".join(cell or "" for cell in row) for row in rows if row
                )
                if not text:
                    continue
                bbox = [float(value) for value in table.bbox]
                native_text = page.get_text("text", clip=pymupdf.Rect(bbox), sort=True)
                if not _table_preserves_numbers(text, native_text):
                    # Leave the native region in the ordinary-text path below.
                    # Never infer where a detached decimal should have been.
                    logger.debug(
                        "Retaining native text for table with changed numeric tokens on page {}",
                        page_index,
                    )
                    continue
                table_boxes.append(bbox)
                layout_items.append(
                    {
                        "page": page_index,
                        "bbox": bbox,
                        "kind": "table",
                        "text": text,
                        "font_size": 0.0,
                        "bold_fraction": 0.0,
                        "metadata": {"rows": rows},
                    }
                )

            page_dict = page.get_text("dict", sort=True)
            for raw_block in page_dict.get("blocks", []):
                if raw_block.get("type") != 0:
                    continue
                bbox = [float(value) for value in raw_block.get("bbox", (0, 0, 0, 0))]
                if any(
                    _overlap_fraction(bbox, table_box) > 0.55
                    for table_box in table_boxes
                ):
                    continue
                lines = raw_block.get("lines", [])
                plain_lines = [
                    "".join(str(span.get("text", "")) for span in line.get("spans", []))
                    for line in lines
                ]
                plain = _normalize_layout_text("\n".join(plain_lines))
                if not plain:
                    continue
                formatted = _normalize_layout_text(
                    "\n".join(_formatted_line(line) for line in lines)
                )
                text = plain
                if formatted and formatted != plain:
                    text += "\nTypography-preserving rendering: " + formatted
                spans = [span for line in lines for span in line.get("spans", [])]
                weighted_sizes = [
                    float(span.get("size", 0))
                    for span in spans
                    for _ in range(min(40, max(1, len(str(span.get("text", ""))))))
                ]
                bold_characters = sum(
                    len(str(span.get("text", "")))
                    for span in spans
                    if "bold" in str(span.get("font", "")).casefold()
                )
                total_characters = max(
                    1, sum(len(str(span.get("text", ""))) for span in spans)
                )
                layout_items.append(
                    {
                        "page": page_index,
                        "bbox": bbox,
                        "kind": "text",
                        "text": text,
                        "font_size": median(weighted_sizes) if weighted_sizes else 0.0,
                        "max_font_size": max(weighted_sizes) if weighted_sizes else 0.0,
                        "bold_fraction": bold_characters / total_characters,
                        "metadata": {},
                    }
                )
    return layout_items


def _table_preserves_numbers(table_text: str, native_text: str) -> bool:
    """Reject table renderings that alter native numbers or their multiplicity.

    This is a loss detector, not a reconstruction or a guarantee of row alignment.
    Native text remains available whenever the table detector changes numeric
    tokens, including splitting a decimal point onto another line.
    """
    pattern = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"

    def numbers(text: str) -> Counter[str]:
        return Counter(re.findall(pattern, text.replace("−", "-")))

    return numbers(table_text) == numbers(native_text)


def _classify_headings(layout_items: list[dict[str, Any]]) -> None:
    """Infer headings from typography without maintaining publisher-specific names.

    Native PDF text has no reliable section type. Short, non-sentence blocks that are
    larger or substantially bolder than estimated body text are treated as headings;
    relative font sizes provide hierarchy levels. The heuristic supplies section context
    for evidence navigation, not scientific filtering, so a missed heading cannot remove
    source content.
    """

    body_sizes = [
        item["font_size"]
        for item in layout_items
        if item["kind"] == "text" and len(item["text"]) >= 120 and item["font_size"] > 0
    ]
    body_size = median(body_sizes) if body_sizes else 10.0
    heading_sizes: list[float] = [
        round(float(item.get("max_font_size") or item.get("font_size") or 0), 1)
        for item in layout_items
        if item["kind"] == "heading" and "level" not in item
    ]
    for item in layout_items:
        if item["kind"] != "text":
            continue
        compact = item["text"].split("\nTypography-preserving rendering:", 1)[0]
        short = len(compact) <= 220 and compact.count("\n") <= 3
        ends_sentence = bool(re.search(r"[.!?;]$", compact))
        large = item.get("max_font_size", 0) >= body_size * 1.16
        bold = (
            item.get("bold_fraction", 0) >= 0.72
            and item["font_size"] >= body_size * 0.98
        )
        if short and not ends_sentence and (large or bold):
            item["kind"] = "heading"
            heading_sizes.append(
                round(float(item.get("max_font_size") or item["font_size"]), 1)
            )
    size_order = sorted(set(heading_sizes), reverse=True)
    for item in layout_items:
        if item["kind"] == "heading" and "level" not in item:
            size = round(float(item.get("max_font_size") or item["font_size"]), 1)
            item["level"] = min(size_order.index(size) + 1, 6)


def _evidence_blocks_from_layout(
    layout_items: list[dict[str, Any]], source: str, *, sort_geometry: bool = True
) -> list[EvidenceBlock]:
    """Convert backend layout items into the parser-neutral evidence contract.

    The current heading stack is copied onto each block as its section path, while page,
    geometry, wording, and backend metadata remain attached to the block itself. Optional
    geometry sorting is used for native PDFs; structured backends such as Docling can
    preserve the reading order they already computed.
    """

    _classify_headings(layout_items)
    if sort_geometry:
        layout_items.sort(
            key=lambda item: (item["page"], item["bbox"][1], item["bbox"][0])
        )
    headings: list[tuple[int, str]] = []
    blocks: list[EvidenceBlock] = []
    for order, item in enumerate(layout_items, start=1):
        if item["kind"] == "heading":
            level = int(item.get("level", 1))
            while headings and headings[-1][0] >= level:
                headings.pop()
            heading_text = item["text"].split("\nTypography-preserving rendering:", 1)[
                0
            ]
            headings.append((level, heading_text))
        section_path = [heading for _, heading in headings]
        block = EvidenceBlock(
            block_id=_block_id(source, item["page"], order, item["kind"], item["text"]),
            source=source,
            page=item["page"],
            section_path=section_path,
            kind=item["kind"],
            text=item["text"],
            bbox=item["bbox"],
            metadata=item.get("metadata", {}),
        )
        blocks.append(block)
    return blocks


def _parse_pymupdf(path: Path, source: str) -> list[EvidenceBlock]:
    """Parse a born-digital PDF with the lightweight native-text backend.

    This path is useful when Docling is unavailable or its extra layout processing is
    unnecessary. It extracts embedded text and tables but deliberately does not pretend
    to OCR image-only pages; missing source text remains visible as a parser limitation.
    """

    return _evidence_blocks_from_layout(_pymupdf_layout_items(path), source)


def _docling_bbox(item: object, document: object = None) -> list[float] | None:
    """Return PDF points from the top-left corner, or ``None`` when unavailable.

    Docling provenance may use a bottom-left origin. Converting vertical coordinates
    with that page's height preserves the rectangle's actual location instead of
    mirroring it. Missing coordinates stay ``None`` rather than acquiring synthetic
    placeholder rectangles.
    """

    provenance = getattr(item, "prov", None) or []
    if not provenance:
        return None
    prov = provenance[0]
    bbox = getattr(prov, "bbox", None)
    if bbox is None:
        return None
    pages = getattr(document, "pages", None)
    page_no = getattr(prov, "page_no", None)
    page = (
        pages.get(page_no) if isinstance(pages, dict) and page_no is not None else None
    )
    page_size = getattr(page, "size", None)
    page_height = getattr(page_size, "height", None)
    if (
        page_height is not None
        and hasattr(bbox, "to_top_left_origin")
        and callable(bbox.to_top_left_origin)
    ):
        bbox = bbox.to_top_left_origin(page_height=page_height)
    values = [getattr(bbox, name, None) for name in ("l", "t", "r", "b")]
    return (
        [float(value) for value in values if value is not None]
        if all(value is not None for value in values)
        else None
    )


def _native_typography_blocks(
    path: Path,
    source: str,
    start_order: int,
    included_pages: set[int] | None = None,
) -> list[EvidenceBlock]:
    """Add native typography evidence where structural conversion may lose chemistry.

    Docling provides the main document structure, but native PDF glyph positions can
    preserve formula indices and charges that normalized text loses. Only differing
    formatted lines from pages containing scientific evidence are added, keeping this a
    compact supporting source rather than a duplicate parse of the paper.
    """

    blocks: list[EvidenceBlock] = []
    with pymupdf.open(path) as document:
        for page_index, page in enumerate(document, start=1):
            if included_pages is not None and page_index not in included_pages:
                continue
            fragments: list[str] = []
            for raw_block in page.get_text("dict", sort=True).get("blocks", []):
                for line in raw_block.get("lines", []):
                    plain = "".join(
                        str(span.get("text", "")) for span in line.get("spans", [])
                    )
                    formatted = _formatted_line(line)
                    if formatted and formatted != plain:
                        fragments.append(formatted)
            if not fragments:
                continue
            text = "Typography-preserving source fragments:\n" + "\n".join(fragments)
            order = start_order + len(blocks)
            blocks.append(
                EvidenceBlock(
                    block_id=_block_id(source, page_index, order, "typography", text),
                    source=source,
                    page=page_index,
                    section_path=[],
                    kind="typography",
                    text=text,
                    bbox=None,
                    metadata={"source_kind": "native_pdf_typography"},
                )
            )
    return blocks


DEFAULT_VLM_PARSER_MODEL = "openai/gpt-5-mini"

_VLM_PAGE_PROMPT = """\
Transcribe this scientific paper page faithfully into clean Markdown for data extraction.

Rules:
- Preserve exact headings using `#`, `##`, `###`.
- Transcribe every table completely as a Markdown table, keeping its caption right above and any table footnotes right below. Never drop or round numbers.
- Preserve exact chemical formulas, subscripts/superscripts (e.g. Cs0.05FA0.80MA0.15PbI3, mA cm^-2, °C), and units verbatim.
- For each figure/chart/schematic on the page, include a block starting with `[Figure]` containing its caption plus any legible numeric values, curve labels, J-V parameters, stability retention times/temperatures, or device layer stacks shown in the graphic.
- Omit running page headers/footers and line numbers. Output only the transcribed Markdown.
"""


def _interleave_typography_blocks(
    blocks: list[EvidenceBlock],
    typography_blocks: list[EvidenceBlock],
) -> list[EvidenceBlock]:
    """Attach each page's typography hints beside that page's text, deduplicating repeats."""

    by_page: dict[int, list[EvidenceBlock]] = {}
    for tblock in typography_blocks:
        by_page.setdefault(tblock.page, []).append(tblock)
    if not by_page:
        return blocks

    page_text: dict[int, str] = {}
    last_index_on_page: dict[int, int] = {}
    for idx, block in enumerate(blocks):
        page_text[block.page] = page_text.get(block.page, "") + "\n" + block.text
        last_index_on_page[block.page] = idx

    merged: list[EvidenceBlock] = []
    emitted_pages: set[int] = set()
    for idx, block in enumerate(blocks):
        merged.append(block)
        if last_index_on_page.get(block.page) == idx and block.page in by_page:
            emitted_pages.add(block.page)
            existing = page_text.get(block.page, "")
            for tblock in by_page[block.page]:
                lines = [
                    line
                    for line in tblock.text.splitlines()[1:]
                    if line.strip() and line.strip() not in existing
                ]
                if not lines:
                    continue
                text = "Typography-preserving source fragments:\n" + "\n".join(lines)
                merged.append(
                    tblock.model_copy(
                        update={
                            "block_id": _block_id(
                                tblock.source, tblock.page, idx + 1, "typography", text
                            ),
                            "section_path": list(block.section_path),
                            "text": text,
                        }
                    )
                )
    for page in sorted(by_page.keys() - emitted_pages):
        merged.extend(by_page[page])
    return merged


@lru_cache(maxsize=1)
def _docling_runtime() -> tuple[Any, Any, Any]:
    """Load Docling's converter with accurate table-structure modeling once per process.

    A converter owns large ML models. Recreating it for every paper and supplement is
    expensive and can trigger needless remote registry checks. Configuring
    ``TableFormerMode.ACCURATE`` with cell matching improves multi-column PV tables
    without changing downstream block contracts.
    """

    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TableFormerMode,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling_core.types.doc import ContentLayer, DocItemLabel
    except ImportError as exc:
        raise RuntimeError("Docling is not installed; reinstall perla-extract") from exc

    artifacts_env = os.environ.get("DOCLING_ARTIFACTS_PATH", "").strip()
    pipeline_options = (
        PdfPipelineOptions(artifacts_path=Path(artifacts_env))
        if artifacts_env
        else PdfPipelineOptions()
    )
    pipeline_options.do_table_structure = True
    pipeline_options.table_structure_options.mode = TableFormerMode.ACCURATE
    pipeline_options.table_structure_options.do_cell_matching = True
    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )
    return converter, ContentLayer, DocItemLabel


def _parse_docling(path: Path, source: str) -> list[EvidenceBlock]:
    """Adapt Docling structure without leaking its object model downstream.

    Docling supplies reading order, headings, accurate tables, captions, provenance,
    and semantic content labels. Tables prefer Markdown export with attached captions
    to preserve multi-level headers. Compact native typography blocks are interleaved
    by page rather than appended at the end of the paper.
    """

    converter, ContentLayer, DocItemLabel = _docling_runtime()
    document = converter.convert(str(path)).document
    layout_items: list[dict[str, Any]] = []
    items = document.iterate_items(
        included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}
    )
    for item, hierarchy_level in items:
        label = _semantic_value(getattr(item, "label", ""))
        content_layer = _semantic_value(getattr(item, "content_layer", ""))
        class_name = type(item).__name__.casefold()
        provenance = getattr(item, "prov", None) or []
        page = int(getattr(provenance[0], "page_no", 1) or 1) if provenance else 1
        text = _normalize_layout_text(getattr(item, "text", ""))
        metadata: dict[str, object] = {
            "docling_label": label,
            "content_layer": content_layer,
            "include_in_evidence": not (
                getattr(item, "label", None)
                in {
                    DocItemLabel.REFERENCE,
                    DocItemLabel.PAGE_HEADER,
                    DocItemLabel.PAGE_FOOTER,
                }
                or getattr(item, "content_layer", None) == ContentLayer.FURNITURE
            ),
        }
        kind = "text"
        if (
            "sectionheader" in class_name
            or "section_header" in label
            or label.endswith("title")
        ):
            kind = "heading"
        elif "table" in class_name or label.endswith("table"):
            kind = "table"
            caption = ""
            try:
                caption = _normalize_layout_text(item.caption_text(doc=document))
            except Exception:  # noqa: BLE001 - optional caption helper varies by release
                caption = ""
            markdown_table = ""
            try:
                markdown_table = _normalize_layout_text(
                    item.export_to_markdown(doc=document)
                )
            except Exception:  # noqa: BLE001
                markdown_table = ""
            try:
                dataframe = item.export_to_dataframe(doc=document)
                rows = [
                    [
                        _normalize_layout_text(value) or None
                        for value in dataframe.columns.tolist()
                    ],
                    *[
                        [_normalize_layout_text(value) or None for value in row]
                        for row in dataframe.astype(object)
                        .where(dataframe.notna(), None)
                        .values.tolist()
                    ],
                ]
                metadata["rows"] = rows
                if not markdown_table:
                    markdown_table = "\n".join(
                        " | ".join(cell or "" for cell in row) for row in rows
                    )
            except Exception as exc:  # noqa: BLE001 - Docling APIs vary by release
                logger.debug("Docling table export failed: {}", exc)
            if markdown_table:
                text = f"{caption}\n{markdown_table}" if caption else markdown_table
        if not text:
            continue
        bbox = _docling_bbox(item, document)
        layout_items.append(
            {
                "page": max(1, page),
                "bbox": bbox,
                "kind": kind,
                "text": text,
                "font_size": 0.0,
                "max_font_size": 0.0,
                "bold_fraction": 0.0,
                "level": max(1, int(hierarchy_level or 1)),
                "metadata": metadata,
            }
        )
    # Docling already classifies headings. Avoid replacing its labels by giving
    # non-heading layout_items no typography signal in _evidence_blocks_from_layout.
    blocks = _evidence_blocks_from_layout(layout_items, source, sort_geometry=False)
    if path.suffix.lower() != ".pdf":
        return blocks
    scientific_pages = {
        block.page
        for block in blocks
        if block.kind != "heading"
        and block.metadata.get("include_in_evidence", True) is not False
    }
    typography = _native_typography_blocks(
        path, source, len(blocks) + 1, included_pages=scientific_pages
    )
    return _interleave_typography_blocks(blocks, typography)


def _parse_docx(path: Path, source: str) -> list[EvidenceBlock]:
    """Zero-dependency OOXML (.docx) parser for Word Supporting Information files.

    Extracts paragraphs, heading styles, and tables in document order so non-Docling
    backends (e.g. ``pymupdf``) can still ingest ``.docx`` supplements cleanly.
    """

    import xml.etree.ElementTree as ET
    import zipfile

    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    body = root.find(f"{w_ns}body")
    if body is None:
        return []

    layout_items: list[dict[str, Any]] = []
    for child in list(body):
        tag = child.tag
        if tag == f"{w_ns}p":
            texts = [t.text for t in child.iter(f"{w_ns}t") if t.text]
            para = _normalize_layout_text("".join(texts))
            if not para:
                continue
            style_el = child.find(f"{w_ns}pPr/{w_ns}pStyle")
            style_val = (
                style_el.attrib.get(f"{w_ns}val", "").lower()
                if style_el is not None
                else ""
            )
            is_heading = style_val.startswith("heading") or style_val == "title"
            level = 1
            if is_heading:
                digits = "".join(ch for ch in style_val if ch.isdigit())
                level = max(1, int(digits)) if digits else 1
            layout_items.append(
                {
                    "page": 1,
                    "bbox": None,
                    "kind": "heading" if is_heading else "text",
                    "text": para,
                    "font_size": 0.0,
                    "max_font_size": 0.0,
                    "bold_fraction": 0.0,
                    "level": level,
                    "metadata": {"docx_style": style_val or "normal"},
                }
            )
        elif tag == f"{w_ns}tbl":
            rows: list[list[str]] = []
            for tr in child.findall(f"{w_ns}tr"):
                row_cells: list[str] = []
                for tc in tr.findall(f"{w_ns}tc"):
                    cell_text = _normalize_layout_text(
                        " ".join(t.text for t in tc.iter(f"{w_ns}t") if t.text)
                    )
                    row_cells.append(cell_text)
                if any(row_cells):
                    rows.append(row_cells)
            if not rows:
                continue
            max_cols = max(len(r) for r in rows)
            padded = [r + [""] * (max_cols - len(r)) for r in rows]
            md_lines = [
                "| " + " | ".join(padded[0]) + " |",
                "| " + " | ".join("---" for _ in range(max_cols)) + " |",
                *["| " + " | ".join(r) + " |" for r in padded[1:]],
            ]
            layout_items.append(
                {
                    "page": 1,
                    "bbox": None,
                    "kind": "table",
                    "text": "\n".join(md_lines),
                    "font_size": 0.0,
                    "max_font_size": 0.0,
                    "bold_fraction": 0.0,
                    "level": 1,
                    "metadata": {"rows": padded, "docx_table": True},
                }
            )
    return _evidence_blocks_from_layout(layout_items, source, sort_geometry=False)


def _vlm_transcribe_page(
    png_bytes: bytes,
    *,
    model: str,
    page: int,
    total_pages: int,
) -> str:
    """Transcribe one rendered PDF page image via any LiteLLM-supported vision model."""

    import litellm

    from .provider_compat import extract_message_text, supports_zero_temperature

    encoded = base64.b64encode(png_bytes).decode("ascii")
    kwargs: dict[str, object] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"{_VLM_PAGE_PROMPT}\nPage {page} of {total_pages}.",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{encoded}"},
                    },
                ],
            }
        ],
    }
    if supports_zero_temperature(model):
        kwargs["temperature"] = 0
    response = litellm.completion(**kwargs)
    return extract_message_text(response.choices[0].message.content).strip()


def _markdown_to_page_blocks(
    markdown: str,
    *,
    source: str,
    page: int,
    start_order: int,
    section_stack: list[tuple[int, str]],
    model: str,
) -> list[EvidenceBlock]:
    """Split one VLM-transcribed Markdown page into typed ``EvidenceBlock`` entries."""

    blocks: list[EvidenceBlock] = []
    chunks = [
        chunk.strip() for chunk in re.split(r"\n\s*\n+", markdown) if chunk.strip()
    ]
    for chunk in chunks:
        heading_match = re.match(r"^(#{1,6})\s+(.+)$", chunk.splitlines()[0].strip())
        if heading_match and len(chunk.splitlines()) == 1:
            level = len(heading_match[1])
            title = heading_match[2].strip()
            while section_stack and section_stack[-1][0] >= level:
                section_stack.pop()
            section_stack.append((level, title))
            kind = "heading"
            text = title
        elif any(
            line.strip().startswith("|") and line.strip().endswith("|")
            for line in chunk.splitlines()
        ):
            kind = "table"
            text = chunk
        elif chunk.startswith("[Figure"):
            kind = "figure"
            text = chunk
        else:
            kind = "text"
            text = chunk
        order = start_order + len(blocks)
        blocks.append(
            EvidenceBlock(
                block_id=_block_id(source, page, order, kind, text),
                source=source,
                page=page,
                section_path=[title for _, title in section_stack],
                kind=kind,
                text=text,
                bbox=None,
                metadata={"parser": "vlm", "vlm_model": model},
            )
        )
    return blocks


def _parse_vlm(
    path: Path,
    source: str,
    *,
    vlm_model: str = DEFAULT_VLM_PARSER_MODEL,
    dpi: int = 150,
) -> list[EvidenceBlock]:
    """Render PDF pages to images and transcribe text, tables, and figures via VLM."""

    blocks: list[EvidenceBlock] = []
    section_stack: list[tuple[int, str]] = []
    with pymupdf.open(path) as document:
        total_pages = len(document)
        for page_index, page in enumerate(document, start=1):
            pixmap = page.get_pixmap(dpi=dpi)
            png_bytes = pixmap.tobytes("png")
            markdown = _vlm_transcribe_page(
                png_bytes,
                model=vlm_model,
                page=page_index,
                total_pages=total_pages,
            )
            if not markdown:
                continue
            blocks.extend(
                _markdown_to_page_blocks(
                    markdown,
                    source=source,
                    page=page_index,
                    start_order=len(blocks) + 1,
                    section_stack=section_stack,
                    model=vlm_model,
                )
            )
    return blocks


def available_parsers() -> list[str]:
    """List stable user-facing parser choices."""

    return ["docling", "pymupdf", "vlm"]


def _scientific_evidence_blocks(
    blocks: list[EvidenceBlock],
) -> tuple[list[EvidenceBlock], int]:
    """Build the model-facing view from parser semantics, never heading names.

    Parsed blocks remain complete in the document cache. Only content that Docling
    explicitly classifies as references or document furniture is withheld. PyMuPDF
    and unknown Docling classifications pass through unchanged.
    """

    evidence: list[EvidenceBlock] = []
    for block in blocks:
        if block.metadata.get("include_in_evidence", True) is False:
            continue
        evidence.append(block)
    return evidence, len(blocks) - len(evidence)


def _cache_identity(
    *,
    source_hash: str,
    source: str,
    parser: str,
    dependency_versions: dict[str, str],
    vlm_model: str | None = None,
) -> dict[str, object]:
    """Describe all reproducibility-relevant inputs to a parsed document.

    Content bytes, main-versus-supplement provenance, backend and dependency version,
    adapter implementation, evidence schema, and cache envelope can all change the
    resulting blocks. File paths and modification times are excluded because they do not
    change scientific evidence.
    """

    identity: dict[str, object] = {
        "source_sha256": source_hash,
        "source": source,
        "parser": parser,
        "dependency_versions": dependency_versions,
    }
    if parser == "vlm":
        identity["vlm_model"] = vlm_model or DEFAULT_VLM_PARSER_MODEL
    return identity


def _parser_dependency_versions(parser: str) -> dict[str, str]:
    """Fingerprint every installed package that contributes parser output.

    The Docling adapter supplements structural conversion with PyMuPDF typography,
    and the VLM adapter renders pages with PyMuPDF before calling LiteLLM.
    """

    if parser == "docling":
        names: tuple[str, ...] = ("docling", "PyMuPDF")
    elif parser == "vlm":
        names = ("litellm", "PyMuPDF")
    else:
        names = ("PyMuPDF",)
    return {name: _package_version(name) for name in names}


def parse_pdf(
    path: Path,
    source: str,
    *,
    parser: str = "docling",
    vlm_model: str | None = None,
    cache_dir: Path | None = None,
    refresh_cache: bool = False,
    heartbeat_seconds: float = 20,
) -> tuple[list[EvidenceBlock], dict[str, object]]:
    """Parse one PDF with the explicitly selected, reproducible backend.

    The cache retains the complete parse. The returned model-facing view omits only
    content that the backend confidently labels as references or document furniture.
    Cache identity covers the source, backend, dependency, block schema, and parser
    implementation.
    """

    if parser not in available_parsers():
        raise ValueError(
            f"Unknown parser {parser!r}; choose from {available_parsers()}"
        )
    source_hash = _sha256(path)
    dependency_versions = _parser_dependency_versions(parser)
    if "not-installed" in dependency_versions.values():
        missing = ", ".join(
            name
            for name, version in dependency_versions.items()
            if version == "not-installed"
        )
        raise RuntimeError(
            f"The selected {parser} parser requires {missing}; reinstall perla-extract"
        )
    resolved_vlm_model = vlm_model or DEFAULT_VLM_PARSER_MODEL
    identity = _cache_identity(
        source_hash=source_hash,
        source=source,
        parser=parser,
        dependency_versions=dependency_versions,
        vlm_model=resolved_vlm_model if parser == "vlm" else None,
    )
    key = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    cache_path = cache_dir / f"{key}.json" if cache_dir else None
    cache_hit = False
    parsed_blocks: list[EvidenceBlock] | None = None
    if cache_path and cache_path.exists() and not refresh_cache:
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if payload["cache_identity"] != identity:
                raise ValueError("cache identity does not match the current parser")
            parsed_blocks = [
                EvidenceBlock.model_validate(item) for item in payload["blocks"]
            ]
        except (
            OSError,
            TypeError,
            json.JSONDecodeError,
            KeyError,
            ValueError,
            ValidationError,
        ):
            logger.warning("Ignoring invalid document cache entry {}", cache_path.name)
        else:
            cache_hit = True

    if parsed_blocks is None:
        logger.info("Parsing {} with {}", path.name, parser)
        with heartbeat(f"{parser} parsing for {path.name}", heartbeat_seconds):
            if parser == "docling":
                parsed_blocks = _parse_docling(path, source)
            elif path.suffix.lower() == ".docx":
                parsed_blocks = _parse_docx(path, source)
            elif parser == "vlm":
                parsed_blocks = _parse_vlm(path, source, vlm_model=resolved_vlm_model)
            else:
                parsed_blocks = _parse_pymupdf(path, source)
        if cache_path:
            write_json_atomic(
                cache_path,
                {
                    "cache_identity": identity,
                    "blocks": [
                        block.model_dump(mode="json") for block in parsed_blocks
                    ],
                },
            )

    evidence_blocks, excluded = _scientific_evidence_blocks(parsed_blocks)
    logger.info(
        "{} {} with {} ({} evidence blocks, {} excluded blocks)",
        "Loaded" if cache_hit else "Parsed",
        path.name,
        parser,
        len(evidence_blocks),
        excluded,
    )
    parser_version_key = (
        "docling"
        if parser == "docling"
        else ("litellm" if parser == "vlm" else "PyMuPDF")
    )
    event: dict[str, object] = {
        "source": source,
        "source_path": str(path),
        "source_sha256": source_hash,
        "parser": parser,
        "parser_version": dependency_versions[parser_version_key],
        "dependency_versions": dependency_versions,
        "cache_hit": cache_hit,
        "parsed_block_count": len(parsed_blocks),
        "excluded_block_count": excluded,
        "block_count": len(evidence_blocks),
    }
    if parser == "vlm":
        event["vlm_model"] = resolved_vlm_model
    return evidence_blocks, event


def _normalized_block_text_key(block: EvidenceBlock) -> str:
    """Create a conservative equality key for complete-block deduplication.

    Ignore repeated horizontal whitespace and line-ending conventions only. Case,
    Unicode scientific notation, and table-row boundaries remain significant: Co is
    not CO, and a superscript is not an ordinary digit.
    """

    text = block.text.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[ \t]+", " ", text).strip()


def _deduplicate_evidence_blocks(
    blocks: list[EvidenceBlock],
) -> tuple[list[EvidenceBlock], int]:
    """Remove only full SI blocks that repeat a main-paper block verbatim.

    Some downloaded supplements contain the article PDF concatenated before the actual
    SI. Long normalized blocks that exactly match the main paper keep the main-paper
    instance as canonical and record the skipped SI location in its metadata. Short
    boilerplate, near matches, unique SI evidence, and duplicates within one source are
    retained to avoid recall loss.
    """

    main: dict[str, EvidenceBlock] = {}
    for block in blocks:
        if block.source != "main":
            continue
        key = _normalized_block_text_key(block)
        if len(key) > 40:
            main[key] = block
    output: list[EvidenceBlock] = []
    skipped = 0
    for block in blocks:
        key = _normalized_block_text_key(block)
        canonical = main.get(key) if block.source != "main" else None
        if canonical is None:
            output.append(block)
            continue
        locations = canonical.metadata.setdefault("duplicate_locations", [])
        if isinstance(locations, list):
            locations.append(
                {"source": block.source, "page": block.page, "block_id": block.block_id}
            )
        skipped += 1
    return output, skipped


def parse_documents(
    pdf: Path,
    supplement: Path | None = None,
    *,
    parser: str = "docling",
    vlm_model: str | None = None,
    cache_dir: Path | None = None,
    refresh_cache: bool = False,
    heartbeat_seconds: float = 20,
) -> tuple[list[EvidenceBlock], list[dict[str, object]]]:
    """Build one evidence stream from a main article and optional supplement.

    Both documents use the same selected backend but retain distinct ``main`` and
    ``supplement`` provenance in every block and parse event. After parsing, only exact
    cross-document repetitions are collapsed. The returned events expose cache use,
    parser versions, source hashes, exclusions, and deduplication for the run manifest.
    """

    blocks, main_event = parse_pdf(
        pdf,
        "main",
        parser=parser,
        vlm_model=vlm_model,
        cache_dir=cache_dir,
        refresh_cache=refresh_cache,
        heartbeat_seconds=heartbeat_seconds,
    )
    events = [main_event]
    if supplement:
        supplement_blocks, supplement_event = parse_pdf(
            supplement,
            "supplement",
            parser=parser,
            vlm_model=vlm_model,
            cache_dir=cache_dir,
            refresh_cache=refresh_cache,
            heartbeat_seconds=heartbeat_seconds,
        )
        blocks.extend(supplement_blocks)
        events.append(supplement_event)
    blocks, skipped = _deduplicate_evidence_blocks(blocks)
    events.append({"operation": "cross_document_deduplication", "skipped": skipped})
    return blocks, events
