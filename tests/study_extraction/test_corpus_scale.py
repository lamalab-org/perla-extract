"""Unit tests for large-scale corpus pre-flight, SQLite store, circuit breaker, parse isolation, and OpenAI Batch API."""

from __future__ import annotations

import io
import json
import os
import time
import urllib.error
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from pydantic import BaseModel

from perla_extract.study_extraction import corpus_runner
from perla_extract.study_extraction.batch_api import (
    BatchInvalidResponseFallback,
    BatchStagePending,
    CapturedBatchRequest,
    OpenAIBatchAPIError,
    OpenAIBatchClient,
    _estimate_batch_cost_usd,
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
    parse_one_isolated,
    run_batch_waves,
    run_live_pool,
    run_parse_pool,
)
from perla_extract.study_extraction.corpus_store import (
    CorpusCircuitBreaker,
    CorpusStore,
    classify_error,
    paper_shard,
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


# Top-level picklable spawn targets for parse isolation tests
def _hanging_parse_worker(
    main_pdf_str: str,
    supplement_pdf_str: str | None,
    parser: str,
    doc_cache_dir_str: str,
    result_queue: Any,
) -> None:
    time.sleep(30.0)


def _oom_crashing_parse_worker(
    main_pdf_str: str,
    supplement_pdf_str: str | None,
    parser: str,
    doc_cache_dir_str: str,
    result_queue: Any,
) -> None:
    if "crash" in main_pdf_str:
        os._exit(137)
    result_queue.put({"ok": True, "block_count": 3, "records": 1})


def test_preflight_verifies_matching_si_merges_multi_si_and_quarantines_mismatch(
    tmp_path: Path,
) -> None:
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
    _make_pdf(
        p1 / "peer-review-file.pdf", ["Reviewer #1 comments: please clarify Table 2."]
    )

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
    (p3 / "full-text.pdf").write_text(
        "<html><body>Sign in to access PDF</body></html>", encoding="utf-8"
    )

    # Paper 4: duplicate of Paper 1 under a different folder name (same DOI + PDF content)
    p4 = pdf_root / "preprint_duplicate_001"
    _make_pdf(p4 / "full-text.pdf", [main_text])

    records = {
        r.paper_id: r
        for r in scan_corpus(
            pdf_root, merged_si_dir=merged_dir, require_supplement=True
        )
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

    # Also verify 3-level dedup + exact si_match_status preservation when require_supplement=False
    records_all = {
        r.paper_id: r
        for r in scan_corpus(
            pdf_root, merged_si_dir=merged_dir, require_supplement=False
        )
    }
    assert records_all["preprint_duplicate_001"].status == "duplicate_skipped"
    assert (
        records_all["preprint_duplicate_001"].duplicate_of
        == "10.1038--s41560-026-00001-1"
    )
    assert records_all["10.1002--adma.202600002"].status == "preflight_ok"
    assert (
        records_all["10.1002--adma.202600002"].si_match_status == "mismatch_quarantined"
    )


def test_preflight_rejects_boilerplate_surname_false_positives_and_conflicting_dois(
    tmp_path: Path,
) -> None:
    # 1. Unrelated papers sharing university/affiliation boilerplate & funder DOI must NOT match!
    main_a = _make_pdf(
        tmp_path / "main_a.pdf",
        [
            "Nature Energy Article\n"
            "Cesium Formamidinium Tin-Lead Narrow Bandgap Absorbers\n"
            "Department of Chemistry, Institute of Materials Engineering, Beijing, China\n"
            "Received January 2026; Accepted February 2026; Published March 2026\n"
            "Funded by NSFC DOI: 10.13039/501100001809.\n"
            "We report 22.4% efficiency in narrow-bandgap tin-lead absorbers."
        ],
    )
    si_unrelated = _make_pdf(
        tmp_path / "si_unrelated.pdf",
        [
            "Supporting Information\n"
            "Solid-State Garnet Electrolytes for Lithium Metal Batteries\n"
            "Department of Chemistry, Institute of Materials Engineering, Beijing, China\n"
            "Received January 2026; Accepted February 2026; Published March 2026\n"
            "Funded by NSFC DOI: 10.13039/501100001809.\n"
            "Table S1 reports ionic conductivity across 12 ceramic pellets."
        ],
    )
    st, _ = verify_si_matches_main(probe_pdf(main_a), probe_pdf(si_unrelated))
    assert st == "mismatch_quarantined"

    # 2. Same research group (4 shared surnames!) but conflicting article DOIs -> MUST reject!
    main_b = _make_pdf(
        tmp_path / "main_b.pdf",
        [
            "Bidentate Silane Interlayer for Inverted Perovskites\n"
            "Johannes Richter, Hannah Lindemann, Lukas Hoffmann, Sophie Bergmann\n"
            "DOI: 10.1038/s41560-026-11111-1\n"
            "Inverted devices achieve 25.4% efficiency with bidentate silane passivation."
        ],
    )
    si_other_paper_same_group = _make_pdf(
        tmp_path / "si_other_paper_same_group.pdf",
        [
            "Supporting Information\n"
            "Vapor-Deposited Spiro-OMeTAD Hole Conductors for Planar Architectures\n"
            "Johannes Richter, Hannah Lindemann, Lukas Hoffmann, Sophie Bergmann\n"
            "DOI: 10.1038/s41560-025-99999-9\n"
            "Vacuum evaporation rates and thickness calibration tables for Spiro-OMeTAD."
        ],
    )
    st2, _ = verify_si_matches_main(
        probe_pdf(main_b), probe_pdf(si_other_paper_same_group)
    )
    assert st2 == "mismatch_quarantined"


def test_preflight_flat_layout_case_dedup_publisher_si_patterns_and_duplicate_pid(
    tmp_path: Path,
) -> None:
    pdf_root = tmp_path / "flat_and_publishers"
    merged_dir = tmp_path / "merged_si"

    # Flat layout: 10.1038--flat1.pdf + 10.1038--flat1-SI-1.pdf + 10.1038--flat1-SI-2.pdf
    flat_main = (
        "Rubidium Chloride Additive Engineering for Printable Carbon-Electrode Perovskites\n"
        "A. Kovacs, B. Horvath, C. Szabo\nDOI: 10.1038/flat1\n"
        "Printable carbon-electrode cells reach 18.6% efficiency."
    )
    _make_pdf(pdf_root / "10.1038--flat1.pdf", [flat_main])
    _make_pdf(
        pdf_root / "10.1038--flat1-SI-1.pdf",
        ["Supporting Information Part 1\n" + flat_main],
    )
    _make_pdf(
        pdf_root / "10.1038--flat1-SI-2.pdf",
        ["Supporting Information Part 2\n" + flat_main],
    )

    # Duplicate normalized paper_id (flat underscore vs folder --) must NOT overwrite primary in SQLite!
    _make_pdf(pdf_root / "10.1038_flat1.pdf", [flat_main])

    # Publisher SI patterns inside folders: Nature MOESM & Elsevier mmc1
    nat = pdf_root / "10.1038--s41586-026-00010-1"
    nat_text = (
        "Self-Assembled Carbazole Bilayers Suppress Interface Recombination\n"
        "M. Rossi, L. Bianchi, G. Conti\nDOI: 10.1038/s41586-026-00010-1\n"
        "Bilayer contacts achieve 26.1% certified efficiency."
    )
    _make_pdf(nat / "article.pdf", [nat_text])
    _make_pdf(
        nat / "41586_2026_10_MOESM1_ESM.pdf", ["Supplementary Information\n" + nat_text]
    )

    els = pdf_root / "10.1016--j.joule.2026.00020"
    els_text = (
        "All-Dry Slot-Die Coating of Wide-Bandgap Tandem Absorbers\n"
        "P. Novak, K. Dvorak, J. Svoboda\nDOI: 10.1016/j.joule.2026.00020\n"
        "Slot-die coated tandems reach 29.2% efficiency over 1 cm2."
    )
    _make_pdf(els / "main.pdf", [els_text])
    _make_pdf(els / "mmc1.pdf", ["Supplemental Information\n" + els_text])

    records = scan_corpus(pdf_root, merged_si_dir=merged_dir, require_supplement=False)
    by_id = {r.paper_id: r for r in records}

    # Flat layout did not duplicate SIs on case-insensitive FS and merged exactly 2 pages
    r_flat = by_id["10.1038--flat1"]
    assert r_flat.status == "preflight_ok"
    assert len(r_flat.supplement_pdfs) == 2
    assert r_flat.merged_supplement_pdf is not None
    with pymupdf.open(r_flat.merged_supplement_pdf) as doc:
        assert len(doc) == 2

    # Publisher SI files detected & verified
    assert by_id["10.1038--s41586-026-00010-1"].si_match_status == "verified_doi"
    assert by_id["10.1016--j.joule.2026.00020"].si_match_status == "verified_doi"

    # Upserting into SQLite preserves primary '10.1038--flat1' as pending and disambiguates dupe
    store = CorpusStore(tmp_path / "corpus.sqlite")
    store.upsert_preflight(records)
    pending_ids = {r.paper_id for r in store.select_papers(("pending",))}
    assert "10.1038--flat1" in pending_ids
    assert "10.1038--flat1__dup2" in by_id
    assert by_id["10.1038--flat1__dup2"].status == "duplicate_skipped"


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


def test_sqlite_store_stable_sharding_idempotent_hydration_and_circuit_breaker(
    tmp_path: Path,
) -> None:
    pdf_root = tmp_path / "pdfs"
    for i in range(12):
        d = pdf_root / f"10.1038--paper-{i:02d}"
        _make_pdf(
            d / "full-text.pdf",
            [
                f"Unique Experimental Perovskite Study Title Variant Number {i} With Carbazole\n"
                f"Author{i} Surname{i}\nDOI: 10.1038/paper-{i:02d}\n"
                f"Device efficiency 24.{i % 9}% with Voc 1.18 V, Jsc 25.1 mA cm-2, FF 83.2%."
            ],
        )
    records = scan_corpus(
        pdf_root, merged_si_dir=tmp_path / "si", require_supplement=False
    )
    store = CorpusStore(tmp_path / "corpus.sqlite")
    counts = store.upsert_preflight(records)
    assert counts["pending"] == 12

    # Hash sharding is disjoint, complete, and INVARIANT when papers complete in shard 0!
    s0_before = {
        r.paper_id
        for r in store.select_papers(("pending",), shard_index=0, shard_count=3)
    }
    s1_before = {
        r.paper_id
        for r in store.select_papers(("pending",), shard_index=1, shard_count=3)
    }
    s2_before = {
        r.paper_id
        for r in store.select_papers(("pending",), shard_index=2, shard_count=3)
    }
    assert len(s0_before | s1_before | s2_before) == 12
    assert s0_before.isdisjoint(s1_before) and s1_before.isdisjoint(s2_before)
    assert all(paper_shard(pid, 3) == 1 for pid in s1_before)

    # Mark a paper verified in shard 0 -> shard 1 and shard 2 sets MUST NOT shift!
    sample_pid = sorted(s0_before)[0]
    store.update_paper(
        sample_pid,
        status="verified",
        add_cost_usd=0.035,
        validation_issues=0,
        physics_max_err_pp=0.04,
    )
    s1_after = {
        r.paper_id
        for r in store.select_papers(("pending",), shard_index=1, shard_count=3)
    }
    s2_after = {
        r.paper_id
        for r in store.select_papers(("pending",), shard_index=2, shard_count=3)
    }
    assert s1_after == s1_before
    assert s2_after == s2_before

    # Escalation status is preserved across re-preflight AND across transactional batch hydration!
    esc_pid = sorted(s1_before)[0]
    store.update_paper(esc_pid, status="needs_escalation", tier="escalated")
    store.upsert_preflight(records)
    esc_rows = store.select_papers(("needs_escalation",), tier="escalated")
    assert [r.paper_id for r in esc_rows] == [esc_pid]

    store.register_batch(
        batch_id="batch_esc_1",
        wave=1,
        tier="escalated",
        shard_index=1,
        shard_count=3,
        model="gpt-5.4",
        jsonl_path=tmp_path / "w1.jsonl",
        input_file_id="file_1",
        items=[
            {
                "custom_id": "cid_1",
                "paper_id": esc_pid,
                "cache_key": "ck_1",
                "cache_path": str(tmp_path / "ck_1.json"),
                "slug": "assemble",
                "stage": "assemble",
            }
        ],
    )
    # Hydrate TWICE -> cost recorded exactly ONCE and paper remains needs_escalation/escalated!
    added1 = store.record_batch_hydration(
        "batch_esc_1",
        item_updates=[("cid_1", "hydrated", None, 0.25)],
        batch_status="hydrated",
        output_file_id="out_1",
        error_file_id=None,
        completed_count=1,
        failed_count=0,
    )
    added2 = store.record_batch_hydration(
        "batch_esc_1",
        item_updates=[("cid_1", "hydrated", None, 0.25)],
        batch_status="hydrated",
        output_file_id="out_1",
        error_file_id=None,
        completed_count=1,
        failed_count=0,
    )
    assert added1 == pytest.approx(0.25)
    assert added2 == pytest.approx(0.0)
    assert store.total_cost_usd() == pytest.approx(0.285)
    assert [
        r.paper_id for r in store.select_papers(("needs_escalation",), tier="escalated")
    ] == [esc_pid]

    # Circuit breaker trips immediately on 402 credit exhaustion & 401 auth errors
    breaker = CorpusCircuitBreaker(max_consecutive_rate_limits=2)
    assert (
        classify_error("OpenrouterException: 402 Insufficient credits")
        == "circuit_breaker_credit"
    )
    breaker.record_error("HTTP 429 Too Many Requests")
    assert not breaker.tripped
    breaker.record_error("HTTP 429 RateLimitError")
    assert breaker.tripped

    breaker2 = CorpusCircuitBreaker()
    breaker2.record_error("Error code: 402 - insufficient_quota")
    assert breaker2.tripped
    assert "circuit_breaker_credit" in (breaker2.reason or "")


def test_openai_batch_jsonl_pricing_errors_invalid_fallback_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "model_cache"
    out_dir = tmp_path / "run_out"
    cache_dir.mkdir()
    out_dir.mkdir()

    # 1. Strict hostname eligibility & service_tier stripping
    assert is_openai_batch_eligible("openai/gpt-5.6-luna")
    assert is_openai_batch_eligible("gpt-5.4", "https://api.openai.com/v1")
    assert not is_openai_batch_eligible(
        "gpt-5.4", "https://proxy.example.com/api.openai.com/v1"
    )
    assert not is_openai_batch_eligible("openrouter/moonshotai/kimi-k3.1-pro")

    openai_body = to_openai_batch_body(
        {
            "model": "openai/gpt-5.6-luna",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 8000,
            "temperature": 0,
            "service_tier": "auto",
            "stream": False,
            "timeout": 600,
            "num_retries": 0,
            "drop_params": False,
        }
    )
    assert openai_body["model"] == "gpt-5.6-luna"
    assert openai_body["max_completion_tokens"] == 8000
    assert "max_tokens" not in openai_body
    assert "service_tier" not in openai_body
    assert "stream" not in openai_body and "timeout" not in openai_body

    # Fallback pricing works for gpt-5.6-luna, dated snapshots, and cached tokens
    cost_luna = _estimate_batch_cost_usd(
        "gpt-5.6-luna-2026-04-01",
        {
            "prompt_tokens": 100_000,
            "completion_tokens": 10_000,
            "prompt_tokens_details": {"cached_tokens": 50_000},
        },
    )
    assert cost_luna is not None and cost_luna > 0.0

    # 2. Capture + JSONL dedup + hydration with error_file_id & missing item detection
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

    # Duplicate request in input list is deduplicated before writing JSONL
    chunks = write_batch_jsonl_chunks([req, req], tmp_path / "jsonl", prefix="wave-01")
    assert len(chunks) == 1
    jsonl_path, items = chunks[0]
    assert len(items) == 1
    assert len(jsonl_path.read_text(encoding="utf-8").strip().splitlines()) == 1

    # Hydrate output + error_file + missing item + refusal handling
    simulated_output = "\n".join(
        [
            json.dumps(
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
                                        "content": json.dumps(
                                            {"answer": "ok", "value": 24.8}
                                        ),
                                    },
                                }
                            ],
                            "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
                        },
                    },
                    "error": None,
                }
            ),
            json.dumps(
                {
                    "id": "batch_req_refusal",
                    "custom_id": "cid_refusal",
                    "response": {
                        "status_code": 200,
                        "body": {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {
                                        "role": "assistant",
                                        "content": None,
                                        "refusal": "Policy refusal",
                                    },
                                }
                            ]
                        },
                    },
                    "error": None,
                }
            ),
        ]
    )
    simulated_error_file = json.dumps(
        {
            "custom_id": "cid_errfile",
            "error": {"code": "rate_limit_exceeded", "message": "batch item failed"},
        }
    )
    hyd = hydrate_batch_output_jsonl(
        simulated_output,
        {
            req.custom_id: {
                "paper_id": req.paper_id,
                "cache_key": req.cache_key,
                "cache_path": str(req.cache_path),
            },
            "cid_refusal": {
                "paper_id": "p2",
                "cache_key": "k2",
                "cache_path": str(cache_dir / "k2.json"),
            },
            "cid_errfile": {
                "paper_id": "p3",
                "cache_key": "k3",
                "cache_path": str(cache_dir / "k3.json"),
            },
            "cid_missing": {
                "paper_id": "p4",
                "cache_key": "k4",
                "cache_path": str(cache_dir / "k4.json"),
            },
        },
        batch_id="batch_demo_001",
        error_jsonl_text=simulated_error_file,
    )
    assert hyd["hydrated_custom_ids"] == [req.custom_id]
    assert set(hyd["failed_custom_ids"]) == {"cid_refusal", "cid_errfile"}
    assert hyd["missing_custom_ids"] == ["cid_missing"]
    assert "Policy refusal" in hyd["errors_by_custom_id"]["cid_refusal"]
    assert (
        req.paper_id in hyd["cost_by_paper"] and hyd["cost_by_paper"][req.paper_id] > 0
    )

    # 3. Replay through normal ModelClient (0 live calls!) -> promotes to canonical cache .json
    replay_client = ModelClient(cache_dir=cache_dir, output_dir=tmp_path / "run_out_2")
    result = replay_client.complete(
        kind="demo_stage",
        slug="demo_stage",
        model="openai/gpt-5.6-luna",
        max_output_tokens=2000,
        system="Return JSON.",
        prompt="Extract answer.",
        response_model=_TinyResponse,
    )
    assert result.answer == "ok" and result.value == pytest.approx(24.8)
    assert req.cache_path.is_file()
    assert not req.cache_path.with_suffix(".batch.json").exists()

    # 4. If a previous staged batch response failed validation (.batch.invalid.json),
    # make_capture_hook raises BatchInvalidResponseFallback instead of resubmitting!
    req.cache_path.unlink()
    req.cache_path.with_suffix(".batch.invalid.json").write_text("{}", encoding="utf-8")
    with pytest.raises(BatchInvalidResponseFallback):
        capture_client.complete(
            kind="demo_stage",
            slug="demo_stage",
            model="openai/gpt-5.6-luna",
            max_output_tokens=2000,
            system="Return JSON.",
            prompt="Extract answer.",
            response_model=_TinyResponse,
        )

    # 5. OpenAIBatchClient retries transient 503 and preserves HTTP 400 error body
    attempts = {"n": 0}

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_urlopen(request: Any, timeout: float = 0) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(
                request.full_url,
                503,
                "Service Unavailable",
                {},
                io.BytesIO(b"temporary outage"),
            )
        if attempts["n"] == 2:
            return _FakeResp(
                json.dumps({"id": "batch_ok", "status": "completed"}).encode()
            )
        raise urllib.error.HTTPError(
            request.full_url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error":"invalid_param"}'),
        )

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    bclient = OpenAIBatchClient(
        api_key="sk-test", max_retries=2, backoff_base_seconds=0.01
    )
    assert bclient.retrieve_batch("batch_ok")["status"] == "completed"
    assert attempts["n"] == 2
    with pytest.raises(OpenAIBatchAPIError) as exc_info:
        bclient.retrieve_batch("batch_bad")
    assert exc_info.value.status_code == 400
    assert "invalid_param" in exc_info.value.body


def test_live_pool_detects_caught_workflow_failure_and_trips_circuit_breaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_root = tmp_path / "pdfs"
    for i in range(3):
        _make_pdf(
            pdf_root / f"10.1038--live-{i}" / "full-text.pdf",
            [
                f"Perovskite Live Pool Test Paper {i}\nAuthor{i} Name{i}\nDOI: 10.1038/live-{i}\n"
                "Device efficiency 24.1% with Voc 1.18 V, Jsc 25.0 mA/cm2, FF 81.7%."
            ],
        )
    store = CorpusStore(tmp_path / "corpus.sqlite")
    store.upsert_preflight(scan_corpus(pdf_root, merged_si_dir=tmp_path / "si"))
    for r in store.select_papers(("pending",)):
        store.update_paper(r.paper_id, status="parsed")

    cfg_path = tmp_path / "cfg.toml"
    cfg_path.write_text(
        '[stages.default]\nmodel = "openai/gpt-5.6-luna"\n', encoding="utf-8"
    )

    # Simulate workflow catching ModelCallError(402) and returning status="failed" with empty validation.json!
    calls_made: list[str] = []

    def _fake_run_extraction(cfg: Any, on_cache_miss: Any = None) -> dict[str, object]:
        calls_made.append(cfg.output_dir.name)
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        (cfg.output_dir / "validation.json").write_text(
            json.dumps({"status": "verified", "issues": []})
        )
        return {
            "status": "failed",
            "errors": ["Error code: 402 - Insufficient credits"],
            "calls": [{"status": "failed", "error": "402 Insufficient credits"}],
            "usage": {"reported_cost_usd": 0.015},
        }

    monkeypatch.setattr(corpus_runner, "run_extraction", _fake_run_extraction)
    counts = run_live_pool(
        store,
        config_file=cfg_path,
        output_dir=tmp_path / "out",
        doc_cache_dir=tmp_path / "doc_cache",
        model_cache_dir=tmp_path / "model_cache",
        workers=1,
    )
    # First paper hits 402 -> breaker trips, paper stays resumable ('parsed'), remaining 2 skipped!
    assert counts["completed"] == 0
    assert counts["paused_breaker"] == 1
    assert counts["skipped_breaker"] == 2
    assert len(calls_made) == 1
    assert store.summary()["by_status"].get("verified", 0) == 0
    assert store.summary()["by_status"].get("parsed", 0) == 3
    assert store.total_cost_usd() == pytest.approx(0.015)


def test_batch_waves_submit_only_idempotency_and_escalation_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_root = tmp_path / "pdfs"
    _make_pdf(
        pdf_root / "10.1038--wave-paper" / "full-text.pdf",
        [
            "Wave Test Perovskite Absorber\nA. Tester\nDOI: 10.1038/wave-paper\n"
            "Efficiency 24.5%, Voc 1.18 V, Jsc 25.0 mA/cm2, FF 83.0%."
        ],
    )
    store = CorpusStore(tmp_path / "corpus.sqlite")
    store.upsert_preflight(scan_corpus(pdf_root, merged_si_dir=tmp_path / "si"))
    store.update_paper(
        "10.1038--wave-paper", status="needs_escalation", tier="escalated"
    )

    cfg_path = tmp_path / "cfg.toml"
    cfg_path.write_text(
        '[stages.default]\nmodel = "openai/gpt-5.4"\n', encoding="utf-8"
    )
    model_cache = tmp_path / "model_cache"
    model_cache.mkdir()

    # Fake OpenAI Batch Client that stays in_progress until flipped to completed
    class _FakeBatchClient:
        def __init__(self) -> None:
            self.uploaded: list[Path] = []
            self.batches: dict[str, dict[str, Any]] = {}
            self.files: dict[str, str] = {}
            self.ready = False

        def upload_jsonl(self, path: Path) -> str:
            self.uploaded.append(path)
            fid = f"file_in_{len(self.uploaded)}"
            self.files[fid] = path.read_text(encoding="utf-8")
            return fid

        def create_batch(
            self, input_file_id: str, *, metadata: dict[str, str] | None = None
        ) -> dict[str, Any]:
            bid = f"batch_{len(self.batches) + 1}"
            self.batches[bid] = {
                "id": bid,
                "input_file_id": input_file_id,
                "metadata": metadata or {},
            }
            return {"id": bid, "status": "in_progress"}

        def retrieve_batch(self, batch_id: str) -> dict[str, Any]:
            if not self.ready:
                return {
                    "id": batch_id,
                    "status": "in_progress",
                    "request_counts": {"completed": 0, "failed": 0},
                }
            in_text = self.files[self.batches[batch_id]["input_file_id"]]
            out_lines = []
            for ln in in_text.splitlines():
                obj = json.loads(ln)
                out_lines.append(
                    json.dumps(
                        {
                            "custom_id": obj["custom_id"],
                            "response": {
                                "status_code": 200,
                                "body": {
                                    "id": "cmpl_1",
                                    "model": "gpt-5.4",
                                    "choices": [
                                        {
                                            "finish_reason": "stop",
                                            "message": {"content": '{"ok": true}'},
                                        }
                                    ],
                                    "usage": {
                                        "prompt_tokens": 2000,
                                        "completion_tokens": 200,
                                    },
                                },
                            },
                        }
                    )
                )
            out_fid = f"file_out_{batch_id}"
            self.files[out_fid] = "\n".join(out_lines)
            return {"id": batch_id, "status": "completed", "output_file_id": out_fid}

        def download_file_text(self, file_id: str) -> str:
            return self.files[file_id]

    fake_client = _FakeBatchClient()

    # Fake 2-stage extraction: Wave 1 misses stage1, Wave 2 misses stage2, Wave 3 completes cleanly
    def _fake_two_stage_extraction(
        cfg: Any, on_cache_miss: Any = None
    ) -> dict[str, object]:
        for slug in ("stage1", "stage2"):
            cpath = cfg.model_cache_dir / f"{slug}.json"
            bpath = cpath.with_suffix(".batch.json")
            if bpath.is_file():
                cpath.write_text(bpath.read_text(encoding="utf-8"), encoding="utf-8")
                bpath.unlink()
            if not cpath.is_file():
                req = CapturedBatchRequest(
                    paper_id="10.1038--wave-paper",
                    custom_id=f"cid_{slug}",
                    cache_key=f"ck_{slug}",
                    cache_path=cpath,
                    request_sha256=f"req_{slug}",
                    slug=slug,
                    stage=slug,
                    model="gpt-5.4",
                    openai_body={
                        "model": "gpt-5.4",
                        "messages": [{"role": "user", "content": slug}],
                    },
                )
                raise BatchStagePending(req)
        (cfg.output_dir / "validation.json").write_text(
            json.dumps({"status": "verified", "issues": []})
        )
        (cfg.output_dir / "run_configuration.json").write_text(
            json.dumps({"output_dir": str(cfg.output_dir)})
        )
        return {"status": "complete", "errors": [], "usage": {"reported_cost_usd": 0.0}}

    monkeypatch.setattr(corpus_runner, "run_extraction", _fake_two_stage_extraction)

    common_kwargs = dict(
        config_file=cfg_path,
        output_dir=tmp_path / "out",
        doc_cache_dir=tmp_path / "doc_cache",
        model_cache_dir=model_cache,
        batch_work_dir=tmp_path / "out" / "_batches",
        tier="escalated",
        statuses=("needs_escalation",),
        submit_only=True,
        live_fallback=False,
        batch_client=fake_client,  # type: ignore[arg-type]
    )

    # Tick 1: submits wave 1
    r1 = run_batch_waves(store, **common_kwargs)
    assert r1["submitted_batches"] == 1

    # Tick 2 while batch_1 is still in_progress -> MUST NOT submit a duplicate batch!
    r2 = run_batch_waves(store, **common_kwargs)
    assert r2["submitted_batches"] == 0
    assert r2["active_batches"] == 1
    assert len(fake_client.batches) == 1

    # Flip batch_1 to completed -> Tick 3 hydrates wave 1, preserves needs_escalation, submits wave 2!
    fake_client.ready = True
    r3 = run_batch_waves(store, **common_kwargs)
    assert r3["submitted_batches"] == 1
    assert len(fake_client.batches) == 2
    assert store.next_wave(tier="escalated") == 3
    # Verify paper stayed needs_escalation between wave 1 & wave 2 (C2 fix!)
    assert len(store.select_papers(("needs_escalation",), tier="escalated")) == 1

    # Tick 4 hydrates wave 2 and completes the paper cleanly into final_dir!
    r4 = run_batch_waves(store, **common_kwargs)
    assert r4["completed"] == 1
    final_rows = store.select_papers(("escalated",), tier="escalated")
    assert len(final_rows) == 1
    final_dir = final_rows[0].run_dir
    assert final_dir == tmp_path / "out" / "escalated" / "10.1038--wave-paper"
    # Verify run_configuration.json sealed the true final_dir (H2 fix!)
    sealed = json.loads(
        (final_dir / "run_configuration.json").read_text(encoding="utf-8")
    )
    assert sealed["output_dir"] == str(final_dir)
    assert store.total_cost_usd() > 0.0


def test_parse_isolation_kills_hung_subprocess_and_isolates_oom_crash(
    tmp_path: Path,
) -> None:
    # 1. Hung worker is killed promptly on timeout
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="timed out"):
        parse_one_isolated(
            tmp_path / "hang.pdf",
            None,
            parser="pymupdf",
            doc_cache_dir=tmp_path / "doc_cache",
            timeout_seconds=0.4,
            worker_target=_hanging_parse_worker,
        )
    assert time.monotonic() - t0 < 15.0

    # 2. Crashing (SIGKILL/OOM) paper is quarantined while healthy sibling paper succeeds!
    pdf_root = tmp_path / "pdfs"
    _make_pdf(
        pdf_root / "10.1038--crash-pdf" / "full-text.pdf",
        [
            "Crashing Paper Title With Unique Text\nA. Crash\nDOI: 10.1038/crash-pdf\nSome body text here."
        ],
    )
    _make_pdf(
        pdf_root / "10.1038--healthy-pdf" / "full-text.pdf",
        [
            "Healthy Paper Title With Unique Text\nB. Good\nDOI: 10.1038/healthy-pdf\nSome body text here."
        ],
    )
    store = CorpusStore(tmp_path / "corpus.sqlite")
    store.upsert_preflight(scan_corpus(pdf_root, merged_si_dir=tmp_path / "si"))

    res = run_parse_pool(
        store,
        doc_cache_dir=tmp_path / "doc_cache",
        workers=2,
        pdf_timeout=15.0,
        parse_fn=lambda row: parse_one_isolated(
            row.main_pdf,
            row.supplement_pdf,
            parser="pymupdf",
            doc_cache_dir=tmp_path / "doc_cache",
            timeout_seconds=15.0,
            worker_target=_oom_crashing_parse_worker,
        ),
    )
    assert res == {"parsed": 1, "quarantined": 1}
    assert [r.paper_id for r in store.select_papers(("parsed",))] == [
        "10.1038--healthy-pdf"
    ]
    assert [r.paper_id for r in store.select_papers(("quarantined",))] == [
        "10.1038--crash-pdf"
    ]


def test_pv_physics_escalation_gate_freeform_names_units_and_irradiance(
    tmp_path: Path,
) -> None:
    # 1. Free-form metric names + mV + A/m2 + dimensionless FF fraction
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "validation.json").write_text(
        json.dumps({"status": "verified", "issues": []})
    )
    (clean_dir / "extraction.json").write_text(
        json.dumps(
            {
                "performance_observations": [
                    {
                        "metrics": [
                            {
                                "name": "Power conversion efficiency (PCE)",
                                "value_number": 24.5,
                                "unit": "%",
                            },
                            {
                                "name": "Open-circuit voltage (Voc)",
                                "value_number": 1180.0,
                                "unit": "mV",
                            },
                            {
                                "name": "Short-circuit current density",
                                "value_number": 250.0,
                                "unit": "A/m2",
                            },
                            {"name": "Fill factor", "value_number": 0.83, "unit": ""},
                        ]
                    },
                    # Low-light 50 mW/cm2 observation (PCE != Voc*Jsc*FF/100 at 0.5 sun) MUST be ignored!
                    {
                        "measurement_conditions": ["50 mW/cm2 AM1.5G"],
                        "metrics": [
                            {"name": "PCE", "value_number": 24.0, "unit": "%"},
                            {"name": "Voc", "value_number": 1.15, "unit": "V"},
                            {"name": "Jsc", "value_number": 12.5, "unit": "mA/cm2"},
                            {"name": "FF", "value_number": 83.5, "unit": "%"},
                        ],
                    },
                    # Low-efficiency 0.35% device with explicit '%' unit MUST NOT rescale to 35%!
                    {
                        "metrics": [
                            {"name": "PCE", "value_number": 0.35, "unit": "%"},
                            {"name": "Voc", "value_number": 0.45, "unit": "V"},
                            {"name": "Jsc", "value_number": 2.0, "unit": "mA/cm2"},
                            {"name": "FF", "value_number": 39.0, "unit": "%"},
                        ],
                    },
                    # Module pure current Isc (mA without /cm2) MUST be skipped!
                    {
                        "metrics": [
                            {"name": "PCE", "value_number": 21.0, "unit": "%"},
                            {"name": "Voc", "value_number": 1.10, "unit": "V"},
                            {"name": "Jsc", "value_number": 25.0, "unit": "mA"},
                            {"name": "FF", "value_number": 78.0, "unit": "%"},
                        ],
                    },
                ]
            }
        )
    )
    assert evaluate_pv_physics_max_error(
        clean_dir / "extraction.json"
    ) == pytest.approx(0.015, abs=0.01)
    needs_esc, issues, err, reason = check_escalation_needed(clean_dir)
    assert not needs_esc and issues == 0 and reason is None

    # 2. Bad physics (PCE 25.0% vs Voc*Jsc*FF/100 = 15.0%) -> triggers automatic escalation!
    bad_dir = tmp_path / "bad_phys"
    bad_dir.mkdir()
    (bad_dir / "validation.json").write_text(
        json.dumps({"status": "verified", "issues": []})
    )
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
    assert (
        needs_esc2
        and err2 == pytest.approx(10.0)
        and "physics_max_err_pp" in (reason2 or "")
    )
