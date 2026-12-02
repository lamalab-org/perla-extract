"""Frozen ground-truth references validate directly via Pydantic and content hashes."""

from pathlib import Path

from perla_extract.study_extraction.reference_io import load_reference


def test_all_frozen_references_remain_readable_without_rewriting():
    root = Path(__file__).resolve().parents[2] / "data/study_extraction/ground_truth"
    manifests = sorted(root.glob("v*/dev/*/manifest.json"))
    assert len(manifests) == 60
    for path in manifests:
        before = path.read_bytes()
        truth, provenance = load_reference(path.parent)
        assert truth and provenance is not None
        assert path.read_bytes() == before
