import json
from pathlib import Path

import pytest

from perla_extract.study_extraction.models import EvidenceBlock
from perla_extract.study_extraction.source import (
    _cache_identity,
    _deduplicate_evidence_blocks,
    _scientific_evidence_blocks,
    parse_pdf,
)

FIXTURE = Path(__file__).parents[1] / "test_files" / "nat_comm_7139.pdf"


@pytest.mark.parametrize("damaged", [False, True])
def test_table_adapter_keeps_native_decimals_when_detector_splits_them(
    tmp_path, monkeypatch, damaged
):
    from types import SimpleNamespace

    import pymupdf

    from perla_extract.study_extraction.source import _pymupdf_layout_items

    path = tmp_path / "table.pdf"
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 60), "Control 3.9 0.67")
        page.insert_text((50, 80), "Treated 19.72 29.7")
        document.save(path)
    rows = [["Control", "3.9", "0.67"], ["Treated", "19.72", "29.7"]]
    if damaged:
        rows = [["Control", "39\n.", "067\n."], ["Treated", "1972\n.", "297\n."]]
    table = SimpleNamespace(bbox=(40, 40, 250, 90), extract=lambda: rows)
    monkeypatch.setattr(
        pymupdf.Page,
        "find_tables",
        lambda *args, **kwargs: SimpleNamespace(tables=[table]),
    )
    items = _pymupdf_layout_items(path)
    text = "\n".join(item["text"] for item in items)
    for number in ("3.9", "0.67", "19.72", "29.7"):
        assert number in text
    assert any(item["kind"] == "table" for item in items) is not damaged


def test_pymupdf_parser_preserves_blocks_and_uses_cache(tmp_path):
    blocks, first = parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)
    cached, second = parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)

    assert blocks
    assert all(block.text and block.page >= 1 for block in blocks)
    assert len({block.block_id for block in blocks}) == len(blocks)
    assert [block.block_id for block in cached] == [block.block_id for block in blocks]
    assert first["cache_hit"] is False
    assert second["cache_hit"] is True
    assert first["cache_format_version"] == 1
    assert (
        first["parser_implementation_sha256"] == second["parser_implementation_sha256"]
    )
    assert first["evidence_schema_sha256"] == second["evidence_schema_sha256"]


@pytest.mark.parametrize("invalid_cache", ["{", "[]"])
def test_invalid_document_cache_is_rebuilt(tmp_path, invalid_cache):
    """Recover from an interrupted parser-cache write using the source PDF."""

    blocks, _ = parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)
    next(tmp_path.glob("*.json")).write_text(invalid_cache, encoding="utf-8")

    rebuilt, event = parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)

    assert event["cache_hit"] is False
    assert [block.block_id for block in rebuilt] == [block.block_id for block in blocks]

    cached, final_event = parse_pdf(
        FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path
    )
    assert final_event["cache_hit"] is True
    assert [block.block_id for block in cached] == [block.block_id for block in blocks]


def test_mismatched_cache_identity_is_rebuilt(tmp_path):
    """Reject structurally valid cache data produced under a different contract."""

    parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)
    cache_path = next(tmp_path.glob("*.json"))
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    payload["cache_identity"]["cache_format_version"] = 0
    cache_path.write_text(json.dumps(payload), encoding="utf-8")

    _, event = parse_pdf(FIXTURE, "main", parser="pymupdf", cache_dir=tmp_path)

    assert event["cache_hit"] is False


def test_docling_cache_identity_includes_native_typography_dependency():
    """Invalidate Docling evidence when its PyMuPDF supplement changes."""

    shared = {
        "source_hash": "source",
        "source": "main",
        "parser": "docling",
    }
    first = _cache_identity(
        **shared, dependency_versions={"docling": "2.0", "PyMuPDF": "1.24"}
    )
    upgraded = _cache_identity(
        **shared, dependency_versions={"docling": "2.0", "PyMuPDF": "1.25"}
    )

    assert first != upgraded


def test_evidence_view_uses_parser_semantics_without_section_name_rules():
    """Exclude confidently typed furniture while retaining every unknown block."""

    def block(block_id: str, **metadata: object) -> EvidenceBlock:
        return EvidenceBlock(
            block_id=block_id,
            source="main",
            page=1,
            section_path=[],
            kind="text",
            text=f"content for {block_id}",
            bbox=None,
            metadata=metadata,
        )

    blocks = [
        block("body"),
        block("unknown", docling_label="new_scientific_label"),
        block("reference", include_in_evidence=False),
        block("header", include_in_evidence=False),
    ]

    evidence, excluded = _scientific_evidence_blocks(blocks)

    assert [item.block_id for item in evidence] == ["body", "unknown"]
    assert excluded == 2


@pytest.mark.parametrize("first, second", [("Co", "CO"), ("cm²", "cm2"), ("mM", "mm")])
def test_duplicate_supplement_detection_preserves_scientific_case_and_notation(
    first, second
):
    template = (
        "The precursor contains {} and was added before the final annealing step."
    )
    blocks = [
        EvidenceBlock(
            block_id="main",
            source="main",
            page=1,
            kind="text",
            text=template.format(first),
        ),
        EvidenceBlock(
            block_id="si",
            source="supplement",
            page=1,
            kind="text",
            text=template.format(second),
        ),
    ]
    retained, skipped = _deduplicate_evidence_blocks(blocks)
    assert retained == blocks
    assert skipped == 0


def test_duplicate_supplement_retains_original_source_location():
    text = "The precursor contains Co and was added before the final annealing step."
    blocks = [
        EvidenceBlock(block_id="main", source="main", page=1, kind="text", text=text),
        EvidenceBlock(
            block_id="si", source="supplement", page=4, kind="text", text=text
        ),
    ]
    retained, skipped = _deduplicate_evidence_blocks(blocks)
    assert len(retained) == skipped == 1
    assert retained[0].metadata["duplicate_locations"] == [
        {"source": "supplement", "page": 4, "block_id": "si"}
    ]


def test_interleave_typography_places_hints_on_same_page_and_deduplicates() -> None:
    from perla_extract.study_extraction.source import _interleave_typography_blocks

    blocks = [
        EvidenceBlock(
            block_id="p1",
            source="main",
            page=1,
            section_path=["Results"],
            kind="text",
            text="Cs_{0.05}FA_{0.95}PbI_{3} film",
        ),
        EvidenceBlock(
            block_id="p2",
            source="main",
            page=2,
            section_path=["Methods"],
            kind="text",
            text="Annealed at 100 C",
        ),
    ]
    typo = [
        EvidenceBlock(
            block_id="t1",
            source="main",
            page=1,
            section_path=[],
            kind="typography",
            text="Typography-preserving source fragments:\nCs_{0.05}FA_{0.95}PbI_{3} film\n10^{16} cm^{-3}",
        )
    ]
    merged = _interleave_typography_blocks(blocks, typo)
    assert [b.page for b in merged] == [1, 1, 2]
    assert merged[1].kind == "typography"
    assert merged[1].section_path == ["Results"]
    assert "10^{16}" in merged[1].text
    assert "Cs_{0.05}" not in merged[1].text


def test_vlm_parser_transcribes_markdown_tables_figures_and_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from perla_extract.study_extraction import source as src_mod

    calls: list[tuple[str, int]] = []

    def fake_transcribe(
        png_bytes: bytes, *, model: str, page: int, total_pages: int
    ) -> str:
        assert png_bytes.startswith(b"\x89PNG")
        calls.append((model, page))
        if page == 1:
            return (
                "# Results\n\n"
                "Champion cell achieved 24.5% PCE.\n\n"
                "| Device | Voc (V) | PCE (%) |\n| --- | --- | --- |\n| Target | 1.18 | 24.5 |\n\n"
                "[Figure 1] Stability curve shows T80 = 1200 h at 65 °C."
            )
        return ""

    monkeypatch.setattr(src_mod, "_vlm_transcribe_page", fake_transcribe)
    blocks, first = parse_pdf(
        FIXTURE,
        "main",
        parser="vlm",
        vlm_model="openai/gpt-5-mini",
        cache_dir=tmp_path,
    )
    assert first["cache_hit"] is False
    assert first["vlm_model"] == "openai/gpt-5-mini"
    assert [b.kind for b in blocks] == ["heading", "text", "table", "figure"]
    assert blocks[1].section_path == ["Results"]
    assert "T80 = 1200 h" in blocks[3].text

    cached, second = parse_pdf(
        FIXTURE,
        "main",
        parser="vlm",
        vlm_model="openai/gpt-5-mini",
        cache_dir=tmp_path,
    )
    assert second["cache_hit"] is True
    assert [b.block_id for b in cached] == [b.block_id for b in blocks]
    prior_calls = len(calls)
    # Changing the VLM parser model must invalidate the cache cleanly.
    _, third = parse_pdf(
        FIXTURE,
        "main",
        parser="vlm",
        vlm_model="google/gemini-2.5-pro",
        cache_dir=tmp_path,
    )
    assert third["cache_hit"] is False
    assert len(calls) > prior_calls

