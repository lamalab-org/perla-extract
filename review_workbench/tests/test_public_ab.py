"""Tests for public loginless A/B participation, Turnstile CAPTCHA, and Perovskite DB shortlist."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from perla_extract.pydantic_model_reduced import PerovskiteSolarCells
from review_workbench.auth import (
    AuthenticationError,
    InternalAuthenticator,
    hash_password,
)
from review_workbench.demo import PAPER_ID, create_demo
from review_workbench.expert_comparison import candidate_from_payload
from review_workbench.perovskite_db import nomad_archive_to_cell
from review_workbench.public_ab import PublicSessionManager
from review_workbench.server import make_handler


def _call_handler(
    handler_cls,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    h = object.__new__(handler_cls)
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    req_headers = {"Host": "127.0.0.1:8770", **(headers or {})}
    if payload is not None:
        req_headers["Content-Type"] = "application/json"
        req_headers["Content-Length"] = str(len(body))
    h.path = path
    h.headers = req_headers
    h.client_address = ("127.0.0.1", 12345)
    h.rfile = io.BytesIO(body)
    out = io.BytesIO()
    h.wfile = out
    captured: dict[str, object] = {"status": 200, "headers": {}}

    def send_response(code, message=None):
        captured["status"] = int(code)

    def send_header(key, value):
        captured["headers"][key] = value

    def end_headers():
        pass

    def send_error(code, message=None):
        captured["status"] = int(code)

    h.send_response = send_response
    h.send_header = send_header
    h.end_headers = end_headers
    h.send_error = send_error
    if method == "GET":
        h.do_GET()
    else:
        h.do_POST()
    return int(captured["status"]), out.getvalue(), dict(captured["headers"])


def _call_json(
    handler_cls,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    status, raw, _ = _call_handler(
        handler_cls, method, path, payload=payload, headers=headers
    )
    return status, json.loads(raw.decode("utf-8")) if raw else {}


def test_shortlist_historical_jsons_validate_cleanly() -> None:
    shortlist_dir = (
        Path(__file__).resolve().parents[1] / "ab_shortlist" / "historical"
    )
    json_files = sorted(
        p for p in shortlist_dir.glob("*.json") if p.name != "fetch_summary.json"
    )
    assert len(json_files) == 18
    total_cells = 0
    for path in json_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        validated = PerovskiteSolarCells.model_validate(payload)
        assert validated.cells and len(validated.cells) >= 3
        total_cells += len(validated.cells)
        candidate = candidate_from_payload("historical_database", payload)
        assert candidate.origin == "historical_database"
        assert candidate.common_payload["cells"]
    assert total_cells >= 80


def test_nomad_archive_to_cell_maps_core_fields() -> None:
    archive_data = {
        "cell": {
            "architecture": "nip",
            "area_measured": 0.16,
        },
        "jv": {
            "default_PCE": 20.5,
            "default_Jsc": 24.1,
            "default_Voc": 1.11,
            "default_FF": 0.766,
            "light_spectra": "AM 1.5",
            "light_intensity": 100.0,
        },
        "perovskite": {
            "composition_long_form": "Cs0.05FA0.85MA0.10PbI2.7Br0.3",
            "dimension_3D": True,
            "thickness": "400.0",
            "band_gap": "1.58",
            "ions": [
                {"name": "Cs", "ion_type": "A", "coefficients": 0.05},
                {"name": "Pb", "ion_type": "B", "coefficients": 1.0},
                {"name": "I", "ion_type": "C", "coefficients": 2.7},
            ],
        },
        "perovskite_deposition": {
            "procedure": "Spin-coating",
            "solvents": "DMF; DMSO",
            "solvents_mixing_ratios": "4; 1",
            "quenching_media": "Chlorobenzene",
            "thermal_annealing_temperature": "100.0",
            "thermal_annealing_time": "30.0",
        },
        "encapsulation": {"Encapsulation": False},
        "stability": {
            "measured": True,
            "time_total_exposure": 500.0,
            "PCE_initial_value": 20.0,
            "PCE_end_of_experiment": 85.0,
            "PCE_T80": 600.0,
            "potential_bias_load_condition": "MPPT",
        },
        "substrate": {"stack_sequence": "SLG | FTO"},
        "etl": {"stack_sequence": "SnO2-np", "thickness": "30.0"},
        "htl": {"stack_sequence": "Spiro-MeOTAD", "thickness_list": "200.0"},
        "backcontact": {"stack_sequence": "Au", "thickness_list": "80.0"},
    }
    cell = nomad_archive_to_cell(archive_data)
    validated = PerovskiteSolarCells.model_validate({"cells": [cell]})
    parsed = validated.cells[0]
    assert parsed.device_architecture == "nip"
    assert parsed.pce.value == 20.5
    assert parsed.ff.value == pytest.approx(76.6)
    assert parsed.perovskite_composition.formula == "Cs0.05FA0.85MA0.10PbI2.7Br0.3"
    assert parsed.stability.PCE_at_the_end_of_experiment.value == pytest.approx(17.0)
    assert [layer.functionality for layer in parsed.layers] == [
        "Substrate",
        "Substrate",
        "Electron-transport",
        "Absorber",
        "Hole-transport",
        "Contact",
    ]


def test_public_ab_end_to_end_captcha_blinding_and_isolation(tmp_path: Path) -> None:
    app = create_demo(tmp_path)
    # Create a second PRIVATE (non-public) comparison to test strict isolation
    private_pdf = tmp_path / "pdfs" / "10.0000--private.pdf"
    private_pdf.parent.mkdir(parents=True, exist_ok=True)
    private_pdf.write_bytes(app.review_pdf(PAPER_ID, "main", "dev"))
    demo_src = app.comparisons.storage.load_source("demo-ab-001")
    app.create_comparison(
        {
            "comparison_id": "private-ab-001",
            "paper_id": "10.0000--private",
            "title": "Private study paper",
            "split": "dev",
            "historical": demo_src.candidates["A"].native_payload
            if demo_src.candidates["A"].origin == "historical_database"
            else demo_src.candidates["B"].native_payload,
            "extracted": demo_src.candidates["A"].native_payload
            if demo_src.candidates["A"].origin == "new_extractor"
            else demo_src.candidates["B"].native_payload,
            "reviewer_ids": ["admin"],
            "randomization_seed": "private-seed",
            "public": False,
        }
    )

    accounts = json.dumps(
        {
            "admin@example.org": {
                "id": "admin",
                "name": "Admin",
                "role": "admin",
                "password_hash": hash_password("secret-pass"),
            }
        }
    )
    authenticator = InternalAuthenticator(
        accounts_json=accounts, session_secret="admin-secret-0123456789abcdef0123"
    )

    def fake_turnstile(secret: str, token: str, remote_ip: str | None) -> None:
        if token != "valid-captcha":
            raise AuthenticationError("Human verification failed.", 403)

    public_sessions = PublicSessionManager(
        enabled=True,
        session_secret="public-secret-0123456789abcdef0123",
        turnstile_site_key="site-key-test",
        turnstile_secret_key="secret-key-test",
        max_votes_per_hour=2,
        turnstile_verifier=fake_turnstile,
    )
    handler_cls = make_handler(
        app, authenticator=authenticator, public_sessions=public_sessions
    )

    # 1. Public config works without auth and advertises Turnstile
    status, cfg = _call_json(handler_cls, "GET", "/api/public/config")
    assert status == 200
    assert cfg["enabled"] is True
    assert cfg["captcha_required"] is True
    assert cfg["turnstile_site_key"] == "site-key-test"
    assert cfg["total_papers"] == 1

    # 2. Bad CAPTCHA is rejected
    status, _ = _call_json(
        handler_cls,
        "POST",
        "/api/public/session",
        payload={"turnstile_token": "bad"},
    )
    assert status == 403

    # 3. Valid CAPTCHA issues anonymous session token
    status, sess = _call_json(
        handler_cls,
        "POST",
        "/api/public/session",
        payload={"turnstile_token": "valid-captcha", "background": "pv_researcher"},
    )
    assert status == 201
    token = sess["token"]
    pid = sess["participant"]["participant_id"]
    assert pid.startswith("pub-")
    auth_h = {"Authorization": f"Bearer {token}"}

    # 4. Private workbench routes stay 401 for anonymous participants
    status, _ = _call_json(handler_cls, "GET", "/api/papers", headers=auth_h)
    assert status == 401
    status, _ = _call_json(
        handler_cls, "GET", "/api/comparison-export-all", headers=auth_h
    )
    assert status == 401

    # 5. Listing shows ONLY public comparisons, never private ones
    status, listing = _call_json(
        handler_cls, "GET", "/api/public/comparisons", headers=auth_h
    )
    assert status == 200
    assert {item["comparison_id"] for item in listing["comparisons"]} == {
        "demo-ab-001",
        "demo-ab-002",
    }

    # 6. Opening private comparison or private PDF via public API is forbidden
    status, _ = _call_json(
        handler_cls,
        "GET",
        "/api/public/comparisons/private-ab-001",
        headers=auth_h,
    )
    assert status == 403
    status, _, _ = _call_handler(
        handler_cls,
        "GET",
        "/api/public/pdf-page/10.0000--private?split=dev&page=1",
        headers=auth_h,
    )
    assert status == 403

    # 7. Opening public PDF succeeds
    status, pdf_png, resp_headers = _call_handler(
        handler_cls,
        "GET",
        f"/api/public/pdf-page/{PAPER_ID}?split=dev&page=1",
        headers=auth_h,
    )
    assert status == 200
    assert resp_headers.get("Content-Type") == "image/png"
    assert pdf_png.startswith(b"\x89PNG")

    # 8. Open public comparison, verify blinding, and vote for whichever side is new_extractor
    status, view = _call_json(
        handler_cls,
        "GET",
        "/api/public/comparisons/demo-ab-001",
        headers=auth_h,
    )
    assert status == 200
    assert "origin" not in json.dumps(view["candidates"])
    assert view["license"] == "CC-BY-4.0"

    new_hash = next(
        c.common_sha256
        for c in demo_src.candidates.values()
        if c.origin == "new_extractor"
    )
    chosen_label = (
        "A" if view["candidates"]["A"]["candidate_sha256"] == new_hash else "B"
    )

    status, saved = _call_json(
        handler_cls,
        "POST",
        "/api/public/comparisons/demo-ab-001/vote",
        headers=auth_h,
        payload={
            "active_seconds": 42,
            "preferences": {"overall_preference": chosen_label},
            "rationale": "Cleaner stack",
        },
    )
    assert status == 201
    assert saved["participant_background"] == "pv_researcher"

    # 9. Duplicate vote by same participant is rejected
    status, _ = _call_json(
        handler_cls,
        "POST",
        "/api/public/comparisons/demo-ab-001/vote",
        headers=auth_h,
        payload={"preferences": {"overall_preference": "tie"}},
    )
    assert status == 400

    # 10. Rate limit triggers on 3rd attempt (max_votes_per_hour=2)
    status, _ = _call_json(
        handler_cls,
        "POST",
        "/api/public/comparisons/demo-ab-001/vote",
        headers=auth_h,
        payload={"preferences": {"overall_preference": "tie"}},
    )
    assert status == 429

    # 11. Admin export unblinds accurately by candidate_hashes even under per-participant flip
    exported = app.comparisons.export("demo-ab-001")
    assert (
        exported["pairwise_preference_counts"]["overall_preference"]["new_extractor"]
        == 1
    )
    assert (
        exported["pairwise_preference_counts"]["overall_preference"][
            "historical_database"
        ]
        == 0
    )
