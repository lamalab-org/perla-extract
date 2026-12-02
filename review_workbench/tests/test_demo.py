"""The onboarding example follows the same persisted correction path as the UI."""

import copy
import json

import pytest

from review_workbench.demo import PAPER_ID, SOURCE_TEXT, create_demo
from review_workbench.review_storage import StaleRevisionError


def test_demo_owner_correction_persists_and_stale_retry_is_rejected(tmp_path):
    application = create_demo(tmp_path)
    before = application.store.load_bundle("dev", PAPER_ID)
    value = copy.deepcopy(before["ground_truth"]["individual_devices"][0])
    value["family_id"] = "alternative"
    payload = {
        "action": "replace",
        "path": "/individual_devices/0",
        "value": value,
        "base_revision": before["revision"],
        "evidence": [{"block_id": "demo-main-1", "quote": SOURCE_TEXT}],
        "note": "Corrected the owner from the invented source.",
    }
    saved = application.mutate("dev", PAPER_ID, payload, "local-reviewer")
    loaded = application.store.load_bundle("dev", PAPER_ID)
    assert loaded["ground_truth"]["individual_devices"][0]["family_id"] == "alternative"
    assert loaded["revision"] == saved["revision"] == before["revision"] + 1
    assert loaded["events"][-1]["kind"] == "mutation"
    assert loaded["seed_extraction"]["individual_devices"][0]["family_id"] == "control"
    assert application.pdf_path(PAPER_ID, "main", "dev").is_file()
    with pytest.raises(StaleRevisionError):
        application.mutate("dev", PAPER_ID, payload, "local-reviewer")


def test_simple_ab_demo_compares_an_invented_truth_with_a_flawed_run(tmp_path):
    from review_workbench.demo import SIMPLE_AB_ID, create_simple_ab_demo

    application = create_simple_ab_demo(tmp_path, seed=3)
    view = application.simple_comparisons.open(SIMPLE_AB_ID, "local-reviewer")
    texts = [
        json.dumps(candidate["prose"], ensure_ascii=False)
        for candidate in view["candidates"].values()
    ]
    assert len(texts) == 2 and texts[0] != texts[1]
    assert all("1D/3D (2 mg/mL)" in text for text in texts)
    assert all(
        candidate["prose"]["intro"].startswith("Example et al.")
        for candidate in view["candidates"].values()
    )


def test_invented_study_is_reproducible_and_quotes_its_own_text():
    from review_workbench.demo_study import invent_study

    first, blocks = invent_study(7)
    assert first == invent_study(7)[0] != invent_study(8)[0]
    text = {block.block_id: block.text for block in blocks}

    def citations(node):
        if isinstance(node, dict):
            if set(node) == {"block_id", "quote"}:
                yield node
            for value in node.values():
                yield from citations(value)
        elif isinstance(node, list):
            for value in node:
                yield from citations(value)

    found = list(citations(first.model_dump(mode="json")))
    assert found and all(c["quote"] in text[c["block_id"]] for c in found)


@pytest.mark.parametrize("seed", range(3))
def test_every_mistake_keeps_a_valid_and_different_extraction(seed):
    import random

    from perla_extract.study_extraction.models import StudyExtraction
    from review_workbench.demo_study import MISTAKES, invent_study

    truth = invent_study(seed)[0].model_dump(mode="json")
    for mistake in MISTAKES:
        data = copy.deepcopy(truth)
        assert mistake(data, random.Random(seed))
        assert StudyExtraction.model_validate(data).model_dump(mode="json") != truth
