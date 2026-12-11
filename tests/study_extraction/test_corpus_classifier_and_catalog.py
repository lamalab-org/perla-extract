"""Unit tests for the modernized LLM paper classifier and Master Field Catalog builder."""

from __future__ import annotations

import csv
import json
import zipfile
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from perla_extract.study_extraction.corpus_catalog import (
    build_master_catalog,
    export_master_catalog,
    load_existing_labels_csv,
    load_perovskite_database_dois,
)
from perla_extract.study_extraction.corpus_runner import main as corpus_cli
from perla_extract.study_extraction.paper_classifier import (
    PaperClassification,
    build_classifier_batch_jsonl,
    is_obvious_editorial_or_corrigendum,
    parse_classifier_batch_output,
    run_classifier_batch,
)


def _make_pdb_zip(path: Path) -> Path:
    csv_body = (
        "Ref_DOI_number,Ref_publication_date,JV_default_PCE\n"
        "10.1038/s41560-019-0001-1,2019-05-01,23.2\n"
        "10.1038/s41560-019-0001-1,2019-05-01,22.8\n"
        "10.1016/j.joule.2018.01.001,2018-02-10,21.5\n"
        "10.1021/jacs.201900001,2019-09-12,20.1\n"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("data/Perovskite_database_content_all_data.csv", csv_body)
    return path


def test_classifier_batch_roundtrip_strict_schema_and_editorial_prescreen(
    tmp_path: Path,
) -> None:
    assert is_obvious_editorial_or_corrigendum(
        "Corrigendum to High-Efficiency Perovskite Cells"
    )
    assert not is_obvious_editorial_or_corrigendum(
        "High-Efficiency Perovskite Solar Cells"
    )

    records = [
        {
            "doi": "10.1016/j.mtphys.2021.100565",
            "title": "Antisolvent Processing Window for Flexible Perovskite Solar Cells",
            "journal": "Materials Today Physics",
            "abstract": "Obtained PSCs show 22.08% efficiency on rigid and 19.14% on flexible substrates.",
        },
        {
            "doi": "10.1038/s41560-021-00966-8",
            "title": "Monolithic perovskite/organic tandem solar cells with 23.6% efficiency",
            "journal": "Nature Energy",
            "abstract": "Monolithic 2-terminal perovskite/organic tandems reach 23.6% PCE.",
        },
        {
            "doi": "10.1002/adma.202499999",
            "title": "Corrigendum: Passivation of Perovskite Films",
            "journal": "Advanced Materials",
            "abstract": "Correction to Figure 2.",
        },
    ]

    # Build JSONL chunks and verify strict JSON schema
    chunks, cid_map = build_classifier_batch_jsonl(
        records[:2], tmp_path / "chunks", model="openai/gpt-5.4-nano"
    )
    assert len(chunks) == 1
    lines = [
        json.loads(ln) for ln in chunks[0].read_text(encoding="utf-8").splitlines()
    ]
    assert len(lines) == 2
    assert lines[0]["body"]["model"] == "gpt-5.4-nano"
    assert lines[0]["body"]["response_format"]["json_schema"]["strict"] is True

    # Simulate Batch output (including 1 valid single_junction, 1 tandem, and 1 missing item)
    cids = list(cid_map.keys())
    out_jsonl = "\n".join(
        [
            json.dumps(
                {
                    "custom_id": cids[0],
                    "response": {
                        "status_code": 200,
                        "body": {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {
                                        "content": PaperClassification(
                                            include_experimental_psc=True,
                                            architecture_scope="single_junction",
                                            confidence="high",
                                            reason="Experimental rigid and flexible PSC fabrication",
                                        ).model_dump_json()
                                    },
                                }
                            ]
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "custom_id": cids[1],
                    "response": {
                        "status_code": 200,
                        "body": {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {
                                        "content": PaperClassification(
                                            include_experimental_psc=True,
                                            architecture_scope="tandem_or_multijunction",
                                            confidence="high",
                                            reason="Experimental monolithic perovskite/organic tandem",
                                        ).model_dump_json()
                                    },
                                }
                            ]
                        },
                    },
                }
            ),
        ]
    )
    parsed, errors = parse_classifier_batch_output(out_jsonl, cid_map)
    assert not errors
    assert (
        parsed["10.1016/j.mtphys.2021.100565"].architecture_scope == "single_junction"
    )
    assert (
        parsed["10.1038/s41560-021-00966-8"].architecture_scope
        == "tandem_or_multijunction"
    )

    # Full run_classifier_batch auto-screens the Corrigendum at $0 and batches the other 2
    class _FakeBatchClient:
        def __init__(self) -> None:
            self.uploaded_lines: list[dict[str, Any]] = []

        def upload_jsonl(self, path: Path) -> str:
            self.uploaded_lines = [
                json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()
            ]
            return "file_in_1"

        def create_batch(
            self, input_file_id: str, *, metadata: dict[str, str] | None = None
        ) -> dict[str, Any]:
            return {"id": "batch_cls_1", "status": "in_progress"}

        def wait_for_batches(
            self, batch_ids: list[str], *, poll_seconds: float = 30.0
        ) -> dict[str, dict[str, Any]]:
            return {
                "batch_cls_1": {"status": "completed", "output_file_id": "file_out_1"}
            }

        def download_file_text(self, file_id: str) -> str:
            return out_jsonl

    fake = _FakeBatchClient()
    res = run_classifier_batch(records, tmp_path / "work", batch_client=fake)  # type: ignore[arg-type]
    assert len(fake.uploaded_lines) == 2  # Corrigendum was pre-screened locally!
    assert res["results"]["10.1002/adma.202499999"].include_experimental_psc is False
    assert (
        res["results"]["10.1016/j.mtphys.2021.100565"].include_experimental_psc is True
    )


def test_master_catalog_builder_recovers_error_labels_and_exports_queues(
    tmp_path: Path,
) -> None:
    pdb_zip = _make_pdb_zip(tmp_path / "pdb.zip")
    pdb_map = load_perovskite_database_dois(pdb_zip)
    assert len(pdb_map) == 3
    assert pdb_map["10.1038/s41560-019-0001-1"]["pdb_device_count"] == 2

    # Prior labels CSV with 1 genuine False (organic), 1 Error (must recover!), 1 single-junction bug (must recover!)
    old_labels = tmp_path / "old_labels.csv"
    old_labels.write_text(
        "doi,llm_label,llm_reason\n"
        "https://doi.org/10.1002/adma.202400001,False,Organic solar cells not perovskite\n"
        "https://doi.org/10.1002/adma.202400002,False,Error\n"
        "https://doi.org/10.1016/j.mtphys.2021.100565,False,does not specify single-junction PSCs\n"
        "https://doi.org/10.1038/s41467-025-00001-1,True,Experimental PSC\n",
        encoding="utf-8",
    )
    loaded_labels = load_existing_labels_csv(old_labels)
    assert "10.1002/adma.202400001" in loaded_labels
    assert loaded_labels["10.1002/adma.202400001"]["include_experimental_psc"] is False
    assert "10.1002/adma.202400002" not in loaded_labels  # Error recovered!
    assert (
        "10.1016/j.mtphys.2021.100565" not in loaded_labels
    )  # Single-junction false-neg recovered!

    oa_works = {
        "10.1002/adma.202400001": {
            "doi": "10.1002/adma.202400001",
            "title": "Organic Solar Cell",
            "abstract": "PM6:Y6 organic cell",
            "publication_year": "2024",
            "publisher": "Wiley",
            "journal": "Adv. Mater.",
            "is_oa": False,
            "oa_pdf_url": "",
            "landing_page_url": "https://doi.org/10.1002/adma.202400001",
            "cited_by_count": 5,
        },
        "10.1002/adma.202400002": {
            "doi": "10.1002/adma.202400002",
            "title": "Perovskite Device Recovered",
            "abstract": "Experimental PSC 25% PCE",
            "publication_year": "2024",
            "publisher": "Wiley",
            "journal": "Adv. Mater.",
            "is_oa": False,
            "oa_pdf_url": "",
            "landing_page_url": "https://doi.org/10.1002/adma.202400002",
            "cited_by_count": 12,
        },
        "10.1038/s41467-025-00001-1": {
            "doi": "10.1038/s41467-025-00001-1",
            "title": "OA Perovskite Paper",
            "abstract": "25.5% inverted PSC",
            "publication_year": "2025",
            "publisher": "Nature Portfolio",
            "journal": "Nature Communications",
            "is_oa": True,
            "oa_pdf_url": "https://www.nature.com/articles/s41467-025-00001-1.pdf",
            "landing_page_url": "https://doi.org/10.1038/s41467-025-00001-1",
            "cited_by_count": 30,
        },
    }

    rows = build_master_catalog(
        perovskite_db=pdb_map,
        openalex_works=oa_works,
        disk_dois={"10.1038/s41560-019-0001-1"},
        existing_labels=loaded_labels,
    )
    by_doi = {r["doi"]: r for r in rows}
    assert (
        by_doi["10.1038/s41560-019-0001-1"]["acquisition_status"] == "already_on_disk"
    )
    assert (
        by_doi["10.1016/j.joule.2018.01.001"]["acquisition_status"]
        == "need_to_acquire_confirmed"
    )
    assert by_doi["10.1016/j.joule.2018.01.001"]["acquisition_route"] == "elsevier_tdm"
    assert (
        by_doi["10.1002/adma.202400001"]["acquisition_status"] == "excluded_irrelevant"
    )
    assert (
        by_doi["10.1002/adma.202400002"]["acquisition_status"]
        == "need_screening_then_acquire"
    )
    assert by_doi["10.1038/s41467-025-00001-1"]["acquisition_route"] == "oa_direct"

    out_dir = tmp_path / "catalog_out"
    summary = export_master_catalog(rows, out_dir, chunk_size=2)
    assert summary["total_unique_dois"] == 6
    assert (out_dir / "master_catalog.csv").is_file()
    assert (out_dir / "harvest_queues" / "elsevier_tdm_dois.txt").is_file()
    assert (out_dir / "harvest_queues" / "oa_direct_download.csv").is_file()
    with (out_dir / "harvest_queues" / "oa_direct_download.csv").open(
        encoding="utf-8"
    ) as fh:
        oa_rows = list(csv.DictReader(fh))
    assert [r["doi"] for r in oa_rows] == ["10.1038/s41467-025-00001-1"]

    # Also test CLI `perla-corpus discover --skip-openalex`
    runner = CliRunner()
    res = runner.invoke(
        corpus_cli,
        [
            "discover",
            "--output-dir",
            str(tmp_path / "cli_out"),
            "--perovskite-db",
            str(pdb_zip),
            "--skip-openalex",
        ],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["in_old_perovskite_db"] == 3
