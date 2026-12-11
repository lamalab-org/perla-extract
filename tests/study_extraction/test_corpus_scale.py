"""Unit tests for large-scale corpus pre-flight, SQLite store, circuit breaker, and OpenAI Batch API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from pydantic import BaseModel

from perla_extract.study_extraction.batch_api import (
    BatchStagePending,
    CapturedBatchRequest,
    hydrate_batch_output_jsonl,
    is_openai_batch_eligible,
    make_capture_hook,
    to_openai_batch_body,
    write_batch_jsonl_chunks,
)
from perla_extract.study_extraction.client import ModelClient
from perla_extract.study_extraction.corpus_runner import (
    check_escalation_needed,
    evaluate_pv_physics_max_error,
)
from perla_extract.study_extraction.corpus_store import (
    CorpusCircuitBreaker,
    CorpusStore,
    classify_error,
)
from perla_extract.study_extraction.preflight import (
    probe_pdf,
    scan_corpus,
    verify_si_matches_main,
)


def _make_pdf(path: Path, pages: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for text in pages:
            page = doc.new_page()
            page.insert_text((50, 60), text, fontsize=10)
        doc.save(path)
    finally:
        doc.close()
    return path


class _TinyResponse(BaseModel):
    answer: str
    value: float


def test_preflight_verifies_matching_si_merges_multi_si_and_quarantines_mismatch(tmp_path: Path) -> None:
    pdf_root = tmp_path / "pdfs"
    merged_dir = tmp_path / "merged_si"

    # Paper 1: folder layout with 2 valid SI files + 1 peer-review PDF that must be ignored
    p1 = pdf_root / "10.1038--s41560-026-00001-1"
    main_text = (
        "Buried Phosphonic Acid Monolayer Passivation Enables Record Inverted Perovskite Photovoltaics\n"
        "Alice Mueller, Bob Schmidt, Clara Fischer\n"
        "DOI: 10.1038/s41560-026-00001-1\n"
        "We fabricate inverted p-i-n perovskite solar cells with certified 25.8% efficiency and 1.18 V Voc."
    )
    si_part1 = (
        "Supporting Information\n"
        "Buried Phosphonic Acid Monolayer Passivation Enables Record Inverted Perovskite Photovoltaics\n"
        "Alice Mueller, Bob Schmidt, Clara Fischer\n"
        "DOI: 10.1038/s41560-026-00001-1\n"
        "Table S1 reports batch statistics across 24 cells with mean PCE 25.1% and active area 0.09 cm2."
    )
    si_part2 = (
        "Supporting Information Part 2\n"
        "Buried Phosphonic Acid Monolayer Passivation Enables Record Inverted Perovskite Photovoltaics\n"
        "Alice Mueller, Bob Schmidt\n"
        "Table S2 reports ISOS-L-1 operational stability over 1200 hours at 1-sun MPP under nitrogen."
    )
    _make_pdf(p1 / "full-text.pdf", [main_text])
    _make_pdf(p1 / "supporting-information-01.pdf", [si_part1])
    _make_pdf(p1 / "supporting-information-02.pdf", [si_part2])
    _make_pdf(p1 / "peer-review-file.pdf", ["Reviewer #1 comments: please clarify Table 2."])

    # Paper 2: mismatched SI (wrong paper's SI!) -> quarantined when require_supplement=True
    p2 = pdf_root / "10.1002--adma.202600002"
    _make_pdf(
        p2 / "full-text.pdf",
        [
            "Fluorinated Carbazole Hole Transport Contacts for Wide-Bandgap Tandem Absorbers\n"
            "David Weber, Elena Krause\nDOI: 10.1002/adma.202600002\n"
            "Wide-bandgap 1.78 eV absorber cells reach 19.4% efficiency and 1.32 V open-circuit voltage."
        ],
    )
    _make_pdf(
        p2 / "supporting-information.pdf",
        [
            "Supporting Information for Unrelated Lithium-Ion Cathode Degradation Kinetics\n"
            "Zoe Zhang, Li Wang\nDOI: 10.1021/jacs.9999999\n"
            "Electrochemical cycling of NMC811 coin cells over 500 cycles at 4.3 V cutoff voltage."
        ],
    )

    # Paper 3: HTML paywall stub saved as .pdf -> quarantined
    p3 = pdf_root / "10.1016--j.joule.2026.00003"
    p3.mkdir(parents=True)
    (p3 / "full-text.pdf").write_text("<html><body>Sign in to access PDF</body></html>", encoding="utf-8")

    # Paper 4: duplicate of Paper 1 under a different folder name (same DOI + PDF content)
    p4 = pdf_root / "preprint_duplicate_001"
    _make_pdf(p4 / "full-text.pdf", [main_text])

    records = {
        r.paper_id: r
        for r in scan_corpus(pdf_root, merged_si_dir=merged_dir, require_supplement=True)
    }

    r1 = records["10.1038--s41560-026-00001-1"]
    assert r1.status == "preflight_ok"
    assert r1.si_match_status == "verified_doi"
    assert len(r1.supplement_pdfs) == 2
    assert r1.merged_supplement_pdf is not None
    assert r1.merged_supplement_pdf.is_file()
    with pymupdf.open(r1.merged_supplement_pdf) as merged_doc:
        assert len(merged_doc) == 2

    r2 = records["10.1002--adma.202600002"]
    assert r2.status == "quarantined"
    assert r2.si_match_status == "mismatch_quarantined"

    r3 = records["10.1016--j.joule.2026.00003"]
    assert r3.status == "quarantined"
    assert "invalid PDF magic bytes" in (r3.quarantine_reason or "")

    r4 = records["preprint_duplicate_001"]
    assert r4.status == "quarantined"  # require_supplement=True & no SI

    # Also verify 3-level dedup when require_supplement=False
    records_all = {
        r.paper_id: r
        for r in scan_corpus(pdf_root, merged_si_dir=merged_dir, require_supplement=False)
    }
    assert records_all["preprint_duplicate_001"].status == "duplicate_skipped"
    assert records_all["preprint_duplicate_001"].duplicate_of == "10.1038--s41560-026-00001-1"


def test_verify_si_matches_by_title_when_doi_absent(tmp_path: Path) -> None:
    main = _make_pdf(
        tmp_path / "main.pdf",
        [
            "Chiral Ammonium Interlayer Suppresses Halide Segregation in Wide Bandgap Perovskites\n"
            "M. Alvarez, K. Lindner\n"
            "We investigate chiral ammonium interfacial engineering for 1.77 eV bromide-rich absorbers."
        ],
    )
    si = _make_pdf(
        tmp_path / "si.pdf",
        [
            "Supplementary Information: Chiral Ammonium Interlayer Suppresses Halide Segregation\n"
            "M. Alvarez, K. Lindner\n"
            "Table S1 summarizes photoluminescence quantum yield and Voc across 16 devices."
        ],
    )
    st, score = verify_si_matches_main(probe_pdf(main), probe_pdf(si))
    assert st == "verified_title"
    assert score >= 0.3


def test_sqlite_store_and_circuit_breaker(tmp_path: Path) -> None:
    pdf_root = tmp_path / "pdfs"
    for i in range(4):
        d = pdf_root / f"10.1038--paper-{i}"
        _make_pdf(
            d / "full-text.pdf",
            [f"Unique Experimental Perovskite Study Title Variant Number {i} With Carbazole\n"
             f"Author{i} Surname{i}\nDOI: 10.1038/paper-{i}\n"
             f"Device efficiency 24.{i}% with Voc 1.18 V, Jsc 25.1 mA cm-2, FF 83.2%."],
        )
    records = scan_corpus(pdf_root, merged_si_dir=tmp_path / "si", require_supplement=False)
    store = CorpusStore(tmp_path / "corpus.sqlite")
    counts = store.upsert_preflight(records)
    assert counts["pending"] == 4

    # Deterministic sharding covers all 4 papers cleanly without overlap
    s0 = store.select_papers(("pending",), shard_index=0, shard_count=2)
    s1 = store.select_papers(("pending",), shard_index=1, shard_count=2)
    assert len(s0) == 2 and len(s1) == 2
    assert {r.paper_id for r in s0}.isdisjoint({r.paper_id for r in s1})

    store.update_paper(s0[0].paper_id, status="verified", add_cost_usd=0.035, validation_issues=0, physics_max_err_pp=0.04)
    assert store.total_cost_usd() == pytest.approx(0.035)
    summary = store.summary()
    assert summary["zero_issue_papers"] == 1
    assert summary["physics_consistent_papers"] == 1

    # Circuit breaker trips immediately on 402 credit exhaustion & 401 auth errors
    breaker = CorpusCircuitBreaker(max_consecutive_rate_limits=2)
    assert classify_error("OpenrouterException: 402 Insufficient credits") == "circuit_breaker_credit"
    breaker.record_error("HTTP 429 Too Many Requests")
    assert not breaker.tripped
    breaker.record_error("HTTP 429 RateLimitError")
    assert breaker.tripped

    breaker2 = CorpusCircuitBreaker()
    breaker2.record_error("Error code: 402 - insufficient_quota")
    assert breaker2.tripped
    assert "circuit_breaker_credit" in (breaker2.reason or "")


def test_openai_batch_jsonl_and_model_client_hydration_roundtrip(tmp_path: Path) -> None:
    cache_dir = tmp_path / "model_cache"
    out_dir = tmp_path / "run_out"
    cache_dir.mkdir()
    out_dir.mkdir()

    # 1. Verify eligibility & body transformation
    assert is_openai_batch_eligible("openai/gpt-5.6-luna")
    assert is_openai_batch_eligible("gpt-5.4")
    assert not is_openai_batch_eligible("openrouter/moonshotai/kimi-k3.1-pro")
    assert not is_openai_batch_eligible("anthropic/claude-sonnet-5-5")

    openai_body = to_openai_batch_body(
        {
            "model": "openai/gpt-5.6-luna",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 8000,
            "temperature": 0,
            "stream": False,
            "timeout": 600,
            "num_retries": 0,
            "drop_params": False,
        }
    )
    assert openai_body["model"] == "gpt-5.6-luna"
    assert openai_body["max_completion_tokens"] == 8000
    assert "max_tokens" not in openai_body
    assert "stream" not in openai_body and "timeout" not in openai_body

    # 2. Capture a cache miss via ModelClient on_cache_miss hook
    captured: list[CapturedBatchRequest] = []
    capture_client = ModelClient(
        cache_dir=cache_dir,
        output_dir=out_dir,
        on_cache_miss=make_capture_hook("10.1038--demo", captured),
    )
    with pytest.raises(BatchStagePending):
        capture_client.complete(
            kind="demo_stage",
            slug="demo_stage",
            model="openai/gpt-5.6-luna",
            max_output_tokens=2000,
            system="Return JSON.",
            prompt="Extract answer.",
            response_model=_TinyResponse,
        )
    assert len(captured) == 1
    req = captured[0]

    # 3. Write chunked OpenAI Batch JSONL
    chunks = write_batch_jsonl_chunks(captured, tmp_path / "jsonl", prefix="wave-01")
    assert len(chunks) == 1
    jsonl_path, items = chunks[0]
    line_obj = json.loads(jsonl_path.read_text(encoding="utf-8").strip())
    assert line_obj["url"] == "/v1/chat/completions"
    assert line_obj["body"]["model"] == "gpt-5.6-luna"
    assert line_obj["custom_id"] == req.custom_id

    # 4. Hydrate simulated OpenAI Batch API output JSONL into .batch.json
    simulated_output = json.dumps(
        {
            "id": "batch_req_001",
            "custom_id": req.custom_id,
            "response": {
                "status_code": 200,
                "body": {
                    "id": "chatcmpl-batch-1",
                    "model": "gpt-5.6-luna",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps({"answer": "ok", "value": 24.8}),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050},
                },
            },
            "error": None,
        }
    )
    hyd = hydrate_batch_output_jsonl(
        simulated_output,
        {
            req.custom_id: {
                "paper_id": req.paper_id,
                "cache_key": req.cache_key,
                "cache_path": str(req.cache_path),
            }
        },
        batch_id="batch_demo_001",
    )
    assert hyd["hydrated"] == 1 and hyd["failed"] == 0
    assert req.cache_path.with_suffix(".batch.json").is_file()

    # 5. Replay through a normal ModelClient (0 live calls!) -> promotes to canonical cache .json
    decode_called: list[bool] = []

    def _custom_decode(raw: Any) -> Any:
        decode_called.append(True)
        return raw

    replay_client = ModelClient(cache_dir=cache_dir, output_dir=tmp_path / "run_out_2")
    result = replay_client.complete(
        kind="demo_stage",
        slug="demo_stage",
        model="openai/gpt-5.6-luna",
        max_output_tokens=2000,
        system="Return JSON.",
        prompt="Extract answer.",
        response_model=_TinyResponse,
        decode=_custom_decode,
    )
    assert result.answer == "ok" and result.value == pytest.approx(24.8)
    assert decode_called == [True]
    assert req.cache_path.is_file()
    assert not req.cache_path.with_suffix(".batch.json").exists()
    assert replay_client.calls[0]["cache_hit"] is True


def test_pv_physics_escalation_gate(tmp_path: Path) -> None:
    # Clean zero-issue, physics-consistent run -> no escalation
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "validation.json").write_text(json.dumps({"status": "verified", "issues": []}))
    (clean_dir / "extraction.json").write_text(
        json.dumps(
            {
                "performance_observations": [
                    {
                        "metrics": [
                            {"name": "PCE", "value_number": 24.5, "unit": "%"},
                            {"name": "Voc", "value_number": 1.18, "unit": "V"},
                            {"name": "Jsc", "value_number": 25.0, "unit": "mA cm-2"},
                            {"name": "FF", "value_number": 83.0, "unit": "%"},
                        ]
                    }
                ]
            }
        )
    )
    assert evaluate_pv_physics_max_error(clean_dir / "extraction.json") == pytest.approx(0.015, abs=0.01)
    needs_esc, issues, err, reason = check_escalation_needed(clean_dir)
    assert not needs_esc and issues == 0 and reason is None

    # Bad physics (PCE 25.0% vs Voc*Jsc*FF/100 = 15.0%) -> triggers automatic escalation!
    bad_dir = tmp_path / "bad_phys"
    bad_dir.mkdir()
    (bad_dir / "validation.json").write_text(json.dumps({"status": "verified", "issues": []}))
    (bad_dir / "extraction.json").write_text(
        json.dumps(
            {
                "performance_observations": [
                    {
                        "metrics": [
                            {"name": "PCE", "value_number": 25.0, "unit": "%"},
                            {"name": "Voc", "value_number": 1.00, "unit": "V"},
                            {"name": "Jsc", "value_number": 20.0, "unit": "mA cm-2"},
                            {"name": "FF", "value_number": 75.0, "unit": "%"},
                        ]
                    }
                ]
            }
        )
    )
    needs_esc2, _, err2, reason2 = check_escalation_needed(bad_dir)
    assert needs_esc2 and err2 == pytest.approx(10.0) and "physics_max_err_pp" in (reason2 or "")
