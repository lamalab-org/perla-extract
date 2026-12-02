"""Run an isolated reviewer UI with invented evidence.

The record demo asks a reviewer to correct two errors in a one-page paper. The
simplified A/B demo compares the finalized truth of a three-page invented study with
a flawed extraction of it (see ``demo_study``). No source papers, API keys, or
extraction calls are needed. The generated PDFs and review state live in a temporary
directory removed when the server stops.
"""

from __future__ import annotations

import json
import random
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
from review_workbench.demo_study import (  # noqa: E402
    AUTHORS,
    JOURNAL,
    TITLE,
    flawed_extraction,
    invent_study,
)
from review_workbench.server import ReviewApplication, make_handler  # noqa: E402
from review_workbench.study_review import (  # noqa: E402
    RECORD_IDENTIFIERS,
    InventoryAuditRequest,
    RecordDecisionRequest,
    StageRequest,
)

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
    return application


SIMPLE_AB_ID = "synthetic-simple-ab"
SIMPLE_AB_PAPER_ID = "10.0000--synthetic-ab-demo"
DEMO_REVIEWER = "local-reviewer"


def _pdf(blocks: list[EvidenceBlock], title: str) -> bytes:
    """Lay the invented paragraphs out page by page, headed by their section."""

    with fitz.open() as pdf:
        for number in sorted({block.page for block in blocks}):
            page = pdf.new_page()
            top = 50.0
            if number == 1:
                page.insert_textbox(
                    fitz.Rect(50, top, 545, top + 60), title, fontsize=15
                )
                top += 70
            for block in (b for b in blocks if b.page == number):
                page.insert_text((50, top + 12), block.section_path[0], fontsize=12)
                height = 16 * (len(block.text) // 85 + 2)
                page.insert_textbox(
                    fitz.Rect(50, top + 20, 545, top + 20 + height),
                    block.text,
                    fontsize=10.5,
                )
                top += height + 34
        return pdf.tobytes()


def _finalize(application: ReviewApplication, paper_id: str) -> None:
    """Verify every record and complete every stage, as a reviewer would."""

    store = application.store
    bundle = store.inventory_audit(
        "dev",
        paper_id,
        InventoryAuditRequest(
            base_revision=store.revision("dev", paper_id),
            searched_sources=["main"],
            expected_counts={},
        ),
        DEMO_REVIEWER,
    )
    bundle = store.complete_stage(
        "dev",
        paper_id,
        StageRequest(stage="inventory", base_revision=bundle["revision"]),
        DEMO_REVIEWER,
    )
    for collection, identifier in RECORD_IDENTIFIERS.items():
        for record in bundle["ground_truth"].get(collection, []):
            bundle = store.decide_record(
                "dev",
                paper_id,
                RecordDecisionRequest(
                    collection=collection,
                    record_id=record[identifier],
                    decision="verified",
                    base_revision=bundle["revision"],
                ),
                DEMO_REVIEWER,
            )
    for stage in ("fields", "completeness", "adjudication"):
        bundle = store.complete_stage(
            "dev",
            paper_id,
            StageRequest(stage=stage, base_revision=bundle["revision"]),
            DEMO_REVIEWER,
        )


def create_simple_ab_demo(root: Path, seed: int = 0) -> ReviewApplication:
    """Compare the finalized truth of an invented paper with a flawed extraction.

    The seed picks the paper's numbers and which typical mistakes the extraction
    makes, so every seed gives another reproducible demo. Every step goes through the
    same public transitions the UI uses.
    """

    truth, blocks = invent_study(seed)
    flawed, _ = flawed_extraction(truth, seed)
    document = {"blocks": [block.model_dump(mode="json") for block in blocks]}
    application = ReviewApplication(root / "pdfs", root / "review-data")
    application.import_paper(
        "dev",
        SIMPLE_AB_PAPER_ID,
        _pdf(blocks, TITLE),
        truth.model_dump_json().encode(),
        document_bytes=json.dumps(document).encode(),
        reviewer_id="synthetic-demo",
    )
    _finalize(application, SIMPLE_AB_PAPER_ID)
    application.create_simple_comparison(
        {
            "comparison_id": SIMPLE_AB_ID,
            "paper_id": SIMPLE_AB_PAPER_ID,
            "split": "dev",
            "extractor": {
                "kind": "run",
                "source": {"name": f"Synthetic flawed run, seed {seed}"},
                "extraction": flawed.model_dump(mode="json"),
                "document": document,
            },
            "paper": {
                "title": TITLE,
                "authors": AUTHORS,
                "journal": JOURNAL,
                "year": 2026,
            },
            "reviewer_ids": [DEMO_REVIEWER],
            "randomization_seed": f"synthetic demo seed {seed}",
        }
    )
    return application


@click.command()
@click.option("--port", default=8765, type=click.IntRange(0, 65535), show_default=True)
@click.option(
    "--simple-ab",
    is_flag=True,
    help="Open a simplified A/B comparison: an invented paper's truth vs a flawed run.",
)
@click.option(
    "--seed",
    type=int,
    default=None,
    help="Seed for the invented numbers and mistakes; random if not given.",
)
def main(port: int, simple_ab: bool, seed: int | None) -> None:
    """Launch a disposable local review workspace with synthetic source evidence."""

    with TemporaryDirectory(prefix="perla-review-demo-") as directory:
        if seed is None:
            seed = random.randrange(10_000)
        application = (
            create_simple_ab_demo(Path(directory), seed)
            if simple_ab
            else create_demo(Path(directory))
        )
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(application))
        address = f"http://127.0.0.1:{server.server_port}"
        if simple_ab:
            click.echo(
                f"Simplified A/B: {address}/simple-compare?comparison={SIMPLE_AB_ID}"
            )
            click.echo(f"Seed {seed}; --seed {seed} shows this demo again.")
            click.echo(
                "Read A and B, click citations to see them in the paper, choose the "
                "better one and justify it. Ctrl-C stops and removes this demo."
            )
        else:
            click.echo(f"Synthetic review workspace: {address}")
            click.echo(
                "Open Records. Correct Champion cell's linked family to Alternative;"
            )
            click.echo(
                "then correct reverse-scan PCE from 21% to 20%. "
                "Ctrl-C stops and removes this demo."
            )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
