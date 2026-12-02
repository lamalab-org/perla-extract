"""Run an isolated reviewer UI with invented evidence and two correctable errors.

No source papers, API keys, or extraction calls are needed. The generated one-page
PDF and review state live in a temporary directory removed when the server stops.
"""

from __future__ import annotations

import json
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

import click
import pymupdf as fitz

# Match the repository-local server entry point even before an editable install.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from perla_extract.study_extraction.models import (  # noqa: E402
    DeviceFamily,
    EvidenceBlock,
    EvidenceCitation,
    IndividualDevice,
    PaperMetadata,
    PerformanceObservation,
    ReportedValue,
    StudyExtraction,
)
from review_workbench.server import ReviewApplication, make_handler  # noqa: E402

PAPER_ID = "10.0000--synthetic-ui-demo"
SOURCE_TEXT = (
    "Synthetic reviewer training example; not a published experiment. "
    "Control and Alternative are two device families. Both use ITO/perovskite/Ag. "
    "The champion cell belongs to the Alternative family, not Control. "
    "Its reverse-scan PCE is 20%. The preliminary estimate of 21% was discarded."
)


def create_demo(root: Path) -> ReviewApplication:
    """Seed the real application through its import boundary, without model calls."""

    citation = EvidenceCitation(block_id="demo-main-1", quote=SOURCE_TEXT)
    families = [
        DeviceFamily(
            family_id=identifier,
            label=label,
            variant=None,
            architecture=None,
            polarity="not_reported",
            full_stack_raw="ITO/perovskite/Ag",
            layers=[],
            absorbers=[],
            processing_steps=[],
            evidence=[citation],
        )
        for identifier, label in (
            ("control", "Control"),
            ("alternative", "Alternative"),
        )
    ]
    study = StudyExtraction(
        paper=PaperMetadata(
            title="Synthetic UI demo: correct the owner and PCE", doi=None
        ),
        device_families=families,
        individual_devices=[
            IndividualDevice(
                device_id="champion",
                family_id="control",
                label="Champion cell",
                variant=None,
                champion_status="yes",
                selection_basis="champion",
                evidence=[citation],
            )
        ],
        performance_observations=[
            PerformanceObservation(
                observation_id="reverse-scan",
                device_id="champion",
                measurement_type="jv_scan",
                scan_direction="reverse",
                metrics=[
                    ReportedValue(
                        name="PCE",
                        raw_value="21%",
                        value_number=21,
                        unit="%",
                        evidence=[citation],
                    )
                ],
                evidence=[citation],
            )
        ],
        population_statistics=[],
        stability_tests=[],
        unresolved_notes=[],
    )
    block = EvidenceBlock(
        block_id=citation.block_id,
        source="main",
        page=1,
        section_path=["Invented example"],
        kind="text",
        text=SOURCE_TEXT,
    )
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 545, 450), SOURCE_TEXT, fontsize=14)
        pdf_bytes = pdf.tobytes()
    application = ReviewApplication(root / "pdfs", root / "review-data")
    application.import_paper(
        "dev",
        PAPER_ID,
        pdf_bytes,
        study.model_dump_json().encode(),
        document_bytes=json.dumps({"blocks": [block.model_dump(mode="json")]}).encode(),
        reviewer_id="synthetic-demo",
    )
    historical_demo = {
        "cells": [
            {
                "perovskite_composition": {
                    "formula": "Cs0.05FA0.80MA0.15PbI3",
                    "dimensionality": "3D",
                    "bandgap": {"value": 1.56, "unit": "eV"},
                },
                "device_architecture": "pin",
                "performance_aggregation": "champion",
                "pce": {"value": 20.0, "unit": "%"},
                "voc": {"value": 1.13, "unit": "V"},
                "jsc": {"value": 23.4, "unit": "mA cm^-2"},
                "ff": {"value": 75.6},
                "active_area": {"value": 0.09, "unit": "cm^2"},
                "layers": [
                    {"name": "ITO", "functionality": "Substrate"},
                    {"name": "MeO-2PACz", "functionality": "Hole-transport"},
                    {"name": "Cs0.05FA0.80MA0.15PbI3", "functionality": "Absorber"},
                    {"name": "C60", "functionality": "Electron-transport"},
                    {"name": "Ag", "functionality": "Contact"},
                ],
            }
        ]
    }
    application.create_comparison(
        {
            "comparison_id": "demo-ab-001",
            "paper_id": PAPER_ID,
            "doi": "10.0000/synthetic-ui-demo",
            "license": "CC-BY-4.0",
            "title": "Synthetic A/B demo: Perovskite DB vs. LLM extraction",
            "split": "dev",
            "historical": historical_demo,
            "extracted": study.model_dump(mode="json"),
            "reviewer_ids": ["local-reviewer"],
            "randomization_seed": "demo-seed",
            "mode": "direct_ab",
            "public": True,
        }
    )
    study_beta = study.model_copy(
        update={
            "individual_devices": [
                IndividualDevice(
                    device_id="champion",
                    family_id="alternative",
                    label="Champion cell",
                    variant=None,
                    champion_status="yes",
                    selection_basis="champion",
                    evidence=[citation],
                )
            ],
            "performance_observations": [
                PerformanceObservation(
                    observation_id="reverse-scan",
                    device_id="champion",
                    measurement_type="jv_scan",
                    scan_direction="reverse",
                    metrics=[
                        ReportedValue(
                            name="PCE",
                            raw_value="20%",
                            value_number=20,
                            unit="%",
                            evidence=[citation],
                        )
                    ],
                    evidence=[citation],
                )
            ],
        }
    )
    application.create_comparison(
        {
            "comparison_id": "demo-ab-002",
            "paper_id": PAPER_ID,
            "doi": "10.0000/synthetic-ui-demo",
            "license": "CC-BY-4.0",
            "title": "Synthetic A/B demo: model-vs-model with citations",
            "split": "dev",
            "left_payload": study.model_dump(mode="json"),
            "left_origin": "new_extractor",
            "left_label": "model-alpha",
            "right_payload": study_beta.model_dump(mode="json"),
            "right_origin": "new_extractor",
            "right_label": "model-beta",
            "reviewer_ids": ["local-reviewer"],
            "randomization_seed": "demo-seed-models",
            "mode": "direct_ab",
            "public": True,
        }
    )
    return application


@click.command()
@click.option("--port", default=8765, type=click.IntRange(0, 65535), show_default=True)
@click.option(
    "--public-ab",
    is_flag=True,
    default=False,
    help="Enable public loginless A/B participation mode on /compare.",
)
def main(port: int, public_ab: bool) -> None:
    """Launch a disposable local review workspace with synthetic source evidence."""

    from review_workbench.public_ab import PublicSessionManager

    with TemporaryDirectory(prefix="perla-review-demo-") as directory:
        application = create_demo(Path(directory))
        public_sessions = PublicSessionManager(enabled=public_ab) if public_ab else None
        demo_admin_token = (
            os.environ.get("AB_ADMIN_TOKEN", "").strip() or "demo-admin"
            if public_ab
            else None
        )
        server = ThreadingHTTPServer(
            ("127.0.0.1", port),
            make_handler(
                application,
                public_sessions=public_sessions,
                admin_token=demo_admin_token,
            ),
        )
        click.echo(f"Synthetic review workspace: http://127.0.0.1:{server.server_port}")
        if public_ab:
            click.echo(
                f"Public loginless A/B study: http://127.0.0.1:{server.server_port}/compare"
            )
            click.echo(
                f"Admin live dashboard:       http://127.0.0.1:{server.server_port}/compare-admin"
                f" (token: {demo_admin_token})"
            )
        click.echo(
            "Open Records. Correct Champion cell's linked family to Alternative;"
        )
        click.echo(
            "then correct reverse-scan PCE from 21% to 20%. Ctrl-C stops and removes this demo."
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
