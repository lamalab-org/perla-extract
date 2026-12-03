"""Tests for the unified sectioned-table A/B viewer, multi-model preparation, telemetry, and admin dashboard."""

from __future__ import annotations

import csv
import io
import json
from http.client import HTTPResponse
from pathlib import Path
from typing import Any

import pymupdf as fitz

from perla_extract.study_extraction.models import (
    DeviceFamily,
    EvidenceBlock,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from review_workbench.ab_overview import render_comparison_overview
from review_workbench.demo import create_demo
from review_workbench.prepare import prepare
from review_workbench.prepare_ab_study import prepare_ab_study
from review_workbench.public_ab import PublicSessionManager
from review_workbench.server import make_handler


def _make_study(
    title: str, pce: float, family_label: str = "Control", quote: str = "PCE was 20%."
) -> dict:
    cit = EvidenceCitation(block_id="blk-1", quote=quote)
    study = StudyExtraction(
        paper=PaperMetadata(title=title, doi=None),
        device_families=[
            DeviceFamily(
                family_id="fam-1",
                label=family_label,
                variant=None,
                architecture="p-i-n",
                polarity="p-i-n",
                full_stack_raw="ITO/MeO-2PACz/Cs0.05FA0.80MA0.15PbI3/C60/Ag",
                layers=[],
                absorbers=[],
                processing_steps=[],
                evidence=[cit],
            )
        ],
        individual_devices=[
            IndividualDevice(
                device_id="dev-1",
                family_id="fam-1",
                label="Champion cell",
                variant=None,
                champion_status="yes",
                selection_basis="champion",
                evidence=[cit],
            )
        ],
        performance_observations=[
            PerformanceObservation(
                observation_id="obs-1",
                device_id="dev-1",
                measurement_type="jv_scan",
                scan_direction="reverse",
                metrics=[
                    ReportedValue(
                        name="PCE",
                        raw_value=f"{pce}%",
                        value_number=pce,
                        unit="%",
                        evidence=[cit],
                    )
                ],
                evidence=[cit],
            )
        ],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )
    return study.model_dump(mode="json")


def _make_historical(pce: float = 19.5) -> dict:
    return {
        "cells": [
            {
                "perovskite_composition": {
                    "formula": "Cs0.05FA0.80MA0.15PbI3",
                    "dimensionality": "3D",
                    "bandgap": {"value": 1.56, "unit": "eV"},
                },
                "device_architecture": "pin",
                "performance_aggregation": "champion",
                "pce": {"value": pce, "unit": "%"},
                "voc": {"value": 1.13, "unit": "V"},
                "jsc": {"value": 23.4, "unit": "mA cm^-2"},
                "ff": {"value": 75.6},
                "layers": [
                    {"name": "ITO", "functionality": "Substrate"},
                    {"name": "Cs0.05FA0.80MA0.15PbI3", "functionality": "Absorber"},
                    {"name": "Ag", "functionality": "Contact"},
                ],
            }
        ]
    }


class _FakeSocket:
    def __init__(self, request_bytes: bytes):
        self._rfile = io.BytesIO(request_bytes)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args: Any, **kwargs: Any):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class _ResponseSocket:
    def __init__(self, raw: bytes):
        self._buf = io.BytesIO(raw)

    def makefile(self, mode: str, *args: Any, **kwargs: Any):
        return self._buf


def _call_handler(
    handler_cls,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req_headers = {"Host": "127.0.0.1:8765", **(headers or {})}
    if body:
        req_headers.setdefault("Content-Type", "application/json")
        req_headers["Content-Length"] = str(len(body))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in req_headers.items()
    )
    sock = _FakeSocket(head.encode("utf-8") + b"\r\n" + body)
    handler_cls(sock, ("127.0.0.1", 55555), server=None)
    resp = HTTPResponse(_ResponseSocket(sock._wfile.getvalue()))
    resp.begin()
    return resp.status, resp.read(), dict(resp.getheaders())


def test_ab_overview_blinding_and_citations():
    hist = _make_historical(20.0)
    study_a = _make_study("Test paper", 21.0, "Control", "Champion PCE reached 21%.")
    study_b = _make_study("Test paper", 20.0, "Alternative", "Champion PCE reached 20%.")
    block = EvidenceBlock(
        block_id="blk-1",
        source="main",
        page=2,
        section_path=["Results"],
        kind="text",
        text="Champion PCE reached 20%.",
    )

    # Historical vs LLM: both sides project through reduced common representation -> zero citations
    v_hist, v_llm = render_comparison_overview(
        left_origin="historical_database",
        left_common=hist,
        left_native=hist,
        right_origin="new_extractor",
        right_common=hist,
        right_native=study_a,
        blocks=[block],
        title="Test paper",
    )
    assert [s["key"] for s in v_hist["sections"]] == [
        "devices",
        "fabrication",
        "metrics",
        "characterization",
        "stability",
    ]
    assert [s["key"] for s in v_llm["sections"]] == [
        "devices",
        "fabrication",
        "metrics",
        "characterization",
        "stability",
    ]
    assert v_hist["references"] == []
    assert v_llm["references"] == []

    # Model vs Model: both sides render full StudyExtraction with resolved PDF citations
    v_m1, v_m2 = render_comparison_overview(
        left_origin="new_extractor",
        left_common=hist,
        left_native=study_a,
        right_origin="new_extractor",
        right_common=hist,
        right_native=study_b,
        blocks=[block],
        title="Test paper",
    )
    assert len(v_m1["references"]) == 1
    assert v_m1["references"][0]["page"] == 2
    assert v_m1["references"][0]["source"] == "main"
    assert len(v_m2["references"]) == 1
    assert v_m2["references"][0]["page"] == 2


def test_prepare_ab_study_multi_model_all_pairs_and_vs_first(tmp_path: Path):
    pdf_path = tmp_path / "paper1.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 72), "Synthetic open-access paper text")
        pdf.save(pdf_path)

    hist_path = tmp_path / "hist.json"
    m1_dir = tmp_path / "m1"
    m2_dir = tmp_path / "m2"
    m1_dir.mkdir()
    m2_dir.mkdir()
    hist_path.write_text(json.dumps(_make_historical(19.0)), encoding="utf-8")
    (m1_dir / "extraction.json").write_text(
        json.dumps(_make_study("Paper 1", 20.5)), encoding="utf-8"
    )
    (m1_dir / "document.json").write_text(
        json.dumps(
            {
                "blocks": [
                    {
                        "block_id": "blk-1",
                        "source": "main",
                        "page": 1,
                        "section_path": ["Results"],
                        "kind": "text",
                        "text": "PCE was 20%.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (m2_dir / "extraction.json").write_text(
        json.dumps(_make_study("Paper 1", 21.2)), encoding="utf-8"
    )

    manifest = tmp_path / "study.toml"
    manifest.write_text(
        f"""
pdf_dir = "pdfs"
data_dir = "data"
split = "dev"
public = true
pair_mode = "all_pairs"
randomization_seed = "seed-multi-model"

[[papers]]
doi = "10.1234/multi.001"
title = "Multi-model paper"
license = "CC-BY-4.0"
pdf = "{pdf_path.name}"

[papers.candidates]
perovskite_db = "hist.json"
claude-opus = "m1/extraction.json"
gemini-flash = "m2/extraction.json"
""",
        encoding="utf-8",
    )

    res = prepare_ab_study(manifest)
    assert res["created_count"] == 3  # C(3, 2) = 3 pairs

    # vs_first mode produces only 2 pairs against the first candidate
    manifest2 = tmp_path / "study_vs_first.toml"
    manifest2.write_text(
        manifest.read_text(encoding="utf-8")
        .replace('data_dir = "data"', 'data_dir = "data2"')
        .replace('pair_mode = "all_pairs"', 'pair_mode = "vs_first"'),
        encoding="utf-8",
    )
    res2 = prepare_ab_study(manifest2)
    assert res2["created_count"] == 2


def test_public_telemetry_and_admin_dashboard_end_to_end(tmp_path: Path):
    app = create_demo(tmp_path)
    public_sessions = PublicSessionManager(
        enabled=True,
        session_secret="public-secret-0123456789abcdef0123",
    )
    handler_cls = make_handler(
        app,
        authenticator=None,
        public_sessions=public_sessions,
        admin_token="super-secret-admin-token",
    )

    # Static pages and JS/CSS assets serve cleanly
    for asset in (
        "/compare",
        "/compare-admin",
        "/simple-view.js",
        "/compare-admin.js",
        "/compare-admin.css",
    ):
        status, body, _ = _call_handler(handler_cls, "GET", asset)
        assert status == 200, f"expected 200 for {asset}, got {status}"
        assert len(body) > 50

    # Admin endpoints fail closed (403) without token
    status, _, _ = _call_handler(handler_cls, "GET", "/api/comparisons/admin/summary")
    assert status == 403

    # Start an anonymous public session (no login required)
    status, body, _ = _call_handler(
        handler_cls,
        "POST",
        "/api/public/session",
        payload={"background": "pv_researcher"},
    )
    assert status == 201
    pub_token = json.loads(body)["token"]
    pub_headers = {"Authorization": f"Bearer {pub_token}"}

    # Public token cannot access admin endpoints
    status, _, _ = _call_handler(
        handler_cls, "GET", "/api/comparisons/admin/summary", headers=pub_headers
    )
    assert status == 403

    # Open model-vs-model comparison -> verify citations & blinding
    status, body, _ = _call_handler(
        handler_cls, "GET", "/api/public/comparisons/demo-ab-002", headers=pub_headers
    )
    assert status == 200
    view = json.loads(body)
    assert "overview" in view
    assert "A" in view["overview"] and "B" in view["overview"]
    assert len(view["overview"]["A"]["references"]) >= 1
    assert view["overview"]["A"]["references"][0]["page"] == 1
    assert "model-alpha" not in json.dumps(view)
    assert "model-beta" not in json.dumps(view)

    # Vote with full timing & interaction telemetry
    status, body, _ = _call_handler(
        handler_cls,
        "POST",
        "/api/public/comparisons/demo-ab-002/vote",
        headers=pub_headers,
        payload={
            "opened_at": "2026-12-02T10:00:00Z",
            "elapsed_seconds": 42,
            "active_seconds": 38,
            "pdf_page_views": 3,
            "citation_clicks": 2,
            "section_toggles": 1,
            "preferences": {
                "overall_preference": "A",
                "factual_correctness": "A",
                "coverage_completeness": "tie",
                "chemical_detail": "A",
            },
            "rationale": "Extraction A got the champion PCE right.",
        },
    )
    assert status == 201
    saved = json.loads(body)
    assert saved["elapsed_seconds"] == 42
    assert saved["active_seconds"] == 38
    assert saved["pdf_page_views"] == 3
    assert saved["citation_clicks"] == 2
    assert saved["section_toggles"] == 1

    # Vote fast (<15s) on demo-ab-001 to verify fast-click detection
    status, _, _ = _call_handler(
        handler_cls,
        "POST",
        "/api/public/comparisons/demo-ab-001/vote",
        headers=pub_headers,
        payload={
            "opened_at": "2026-12-02T10:01:00Z",
            "elapsed_seconds": 8,
            "active_seconds": 8,
            "pdf_page_views": 1,
            "citation_clicks": 0,
            "section_toggles": 0,
            "preferences": {"overall_preference": "B"},
            "rationale": "Quick pick.",
        },
    )
    assert status == 201

    # Admin summary succeeds with X-Admin-Token
    admin_headers = {"X-Admin-Token": "super-secret-admin-token"}
    status, body, _ = _call_handler(
        handler_cls, "GET", "/api/comparisons/admin/summary", headers=admin_headers
    )
    assert status == 200
    summary = json.loads(body)
    assert summary["totals"]["total_votes"] == 2
    assert summary["totals"]["raw_total_votes"] == 2
    assert summary["totals"]["excluded_fast_votes"] == 0
    assert summary["totals"]["unique_participants"] == 1
    assert summary["totals"]["fast_votes_under_15s"] == 1
    assert summary["totals"]["median_elapsed_seconds"] == 25.0
    assert summary["background_counts"] == {"pv_researcher": 2}
    assert summary["position_bias"]["decided"] == 2
    assert summary["position_bias"]["a_picks"] == 1
    assert summary["position_bias"]["b_picks"] == 1
    assert summary["position_bias"]["a_rate"] == 0.5
    assert summary["position_bias"]["binomial_p"] == 1.0
    models = {row["model"] for row in summary["leaderboard"]}
    assert models == {"historical_database", "new_extractor", "model-alpha", "model-beta"}
    assert all(
        row["bradley_terry_ci"] is not None and len(row["bradley_terry_ci"]) == 2
        for row in summary["leaderboard"]
    )
    assert all(
        row["win_rate_ci"] is not None and len(row["win_rate_ci"]) == 2
        for row in summary["leaderboard"]
    )
    assert len(summary["pairwise_matrix"]) == 2

    # Filtering out fast clicks (<15s) excludes the 8s vote cleanly
    status, body, _ = _call_handler(
        handler_cls,
        "GET",
        "/api/comparisons/admin/summary?min_seconds=15",
        headers=admin_headers,
    )
    assert status == 200
    filtered = json.loads(body)
    assert filtered["totals"]["raw_total_votes"] == 2
    assert filtered["totals"]["total_votes"] == 1
    assert filtered["totals"]["excluded_fast_votes"] == 1

    # Admin detail returns unblinded overview + full telemetry
    status, body, _ = _call_handler(
        handler_cls,
        "GET",
        "/api/comparisons/admin/detail/demo-ab-002",
        headers=admin_headers,
    )
    assert status == 200
    detail = json.loads(body)
    assert {
        detail["candidates"]["A"]["model_label"],
        detail["candidates"]["B"]["model_label"],
    } == {"model-alpha", "model-beta"}
    assert len(detail["votes"]) == 1
    assert detail["votes"][0]["elapsed_seconds"] == 42
    assert detail["votes"][0]["pdf_page_views"] == 3
    assert detail["votes"][0]["citation_clicks"] == 2
    assert detail["votes"][0]["section_toggles"] == 1

    # Admin CSV export includes every timing & telemetry column
    status, csv_bytes, headers_out = _call_handler(
        handler_cls, "GET", "/api/comparisons/admin/export.csv", headers=admin_headers
    )
    assert status == 200
    assert "text/csv" in headers_out.get("Content-Type", "")
    rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8"))))
    assert len(rows) == 2
    by_id = {r["comparison_id"]: r for r in rows}
    assert float(by_id["demo-ab-002"]["elapsed_seconds"]) == 42.0
    assert by_id["demo-ab-002"]["citation_clicks"] == "2"
    assert by_id["demo-ab-002"]["pdf_page_views"] == "3"


def test_public_ab_admin_fails_closed_when_unconfigured(tmp_path: Path):
    app = create_demo(tmp_path)
    public_sessions = PublicSessionManager(
        enabled=True,
        session_secret="public-secret-0123456789abcdef0123",
    )
    handler_cls = make_handler(
        app, authenticator=None, public_sessions=public_sessions, admin_token=""
    )
    status, _, _ = _call_handler(handler_cls, "GET", "/api/comparisons/admin/summary")
    assert status == 403


def test_prepare_bundle_includes_overview_and_admin_assets(tmp_path: Path):
    out = prepare(tmp_path / "bundle")
    for rel in (
        "review_workbench/ab_overview.py",
        "review_workbench/study_overview.py",
        "review_workbench/study_text.py",
        "review_workbench/review_app/simple-view.js",
        "review_workbench/review_app/compare-admin.html",
        "review_workbench/review_app/compare-admin.js",
        "review_workbench/review_app/compare-admin.css",
    ):
        assert (out / rel).is_file(), f"missing bundled file: {rel}"
