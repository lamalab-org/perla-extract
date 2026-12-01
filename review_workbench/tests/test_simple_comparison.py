from __future__ import annotations

import copy
import json
from typing import Any

import fitz
import pytest

from review_workbench.api.index import BlobSimpleComparisonStorage
from review_workbench.server import ReviewApplication
from review_workbench.simple_comparison import (
    Question,
    SimpleCandidate,
    SimpleComparisonService,
    SimpleComparisonSource,
    SimplePreference,
    _digest,
    _outcomes,
    get_route,
    post_route,
)
from review_workbench.study_diffs import Difference, Statement
from review_workbench.study_prose import SUBHEADS
from review_workbench.study_review import (
    RECORD_IDENTIFIERS,
    InventoryAuditRequest,
    MutationRequest,
    RecordDecisionRequest,
    StageRequest,
)

SPLIT = "calibration"
PAPER_ID = "10.0000--example"
QUOTE = "champion device"
ADMIN = {"id": "admin", "role": "admin"}
ADA = {"id": "ada", "role": "reviewer"}
GRACE = {"id": "grace", "role": "reviewer"}


def pdf_bytes(text: str) -> bytes:
    document = fitz.open()
    document.new_page().insert_text((72, 72), text)
    value = document.tobytes()
    document.close()
    return value


def seed_study(empty_study: dict) -> dict:
    study = copy.deepcopy(empty_study)
    study["device_families"] = [
        {
            "family_id": "family-control",
            "label": "Control",
            "variant": None,
            "architecture": None,
            "polarity": "not_reported",
            "full_stack_raw": None,
            "layers": [],
            "absorbers": [],
            "processing_steps": [],
            "evidence": [{"block_id": "main_p1_text_1", "quote": QUOTE}],
        }
    ]
    return study


def imported_app(tmp_path, empty_study, document_payload) -> ReviewApplication:
    app = ReviewApplication(tmp_path / "pdfs", tmp_path / "review")
    app.import_paper(
        SPLIT,
        PAPER_ID,
        pdf_bytes("The champion device reached a PCE of 24.1%."),
        json.dumps(seed_study(empty_study)).encode(),
        document_bytes=json.dumps(document_payload).encode(),
        reviewer_id="curator",
    )
    return app


def finalize(app: ReviewApplication) -> None:
    """Correct the seed once and adjudicate it through the public transitions."""

    store = app.store
    bundle = store.mutate(
        SPLIT,
        PAPER_ID,
        MutationRequest(
            action="replace",
            path="/device_families/0/full_stack_raw",
            value="ITO/perovskite/Ag",
            base_revision=store.revision(SPLIT, PAPER_ID),
            evidence=[{"block_id": "main_p1_text_1", "quote": QUOTE}],
        ),
        "curator",
    )
    bundle = store.inventory_audit(
        SPLIT,
        PAPER_ID,
        InventoryAuditRequest(
            base_revision=bundle["revision"],
            searched_sources=["main", "supplement"],
            expected_counts={},
        ),
        "curator",
    )
    bundle = store.complete_stage(
        SPLIT,
        PAPER_ID,
        StageRequest(stage="inventory", base_revision=bundle["revision"]),
        "curator",
    )
    for collection, identifier in RECORD_IDENTIFIERS.items():
        for record in bundle["ground_truth"].get(collection, []):
            bundle = store.decide_record(
                SPLIT,
                PAPER_ID,
                RecordDecisionRequest(
                    collection=collection,
                    record_id=record[identifier],
                    decision="verified",
                    base_revision=bundle["revision"],
                ),
                "curator",
            )
    for stage in ("fields", "completeness", "adjudication"):
        bundle = store.complete_stage(
            SPLIT,
            PAPER_ID,
            StageRequest(stage=stage, base_revision=bundle["revision"]),
            "curator",
        )


def request(**overrides: Any) -> dict[str, Any]:
    payload = {
        "comparison_id": "simple-1",
        "paper_id": PAPER_ID,
        "split": SPLIT,
        "reviewer_ids": ["ada", "grace"],
        "randomization_seed": "pre-registered seed",
        "paper": {"title": "Example study", "authors": ["Ada Lovelace", "Alan Turing"]},
        "extractor": {"kind": "seed"},
    }
    payload.update(overrides)
    return payload


def segments_of(prose: dict) -> str:
    return " ".join(
        segment["text"]
        for section in prose["sections"]
        for outer in section["blocks"]
        for block in (outer["blocks"] if outer["kind"] == "details" else [outer])
        for segment in (
            [item for row in block["rows"] for cell in row for item in cell]
            if block["kind"] == "table"
            else block["segments"]
        )
    )


def text_of(view: dict, label: str) -> str:
    prose = view["candidates"][label]["prose"]
    return f"{prose['intro']} {segments_of(prose)}"


def answer(choice: str, justification: str, **votes: str) -> dict[str, Any]:
    """A complete submission; every subhead is "equal" unless given."""

    return {
        "choice": choice,
        "justification": justification,
        "subheads": {
            key: {"choice": votes.get(key, "equal"), "comment": "", "active_seconds": 3}
            for key, _ in SUBHEADS
        },
    }


def submit(
    service: SimpleComparisonService, reviewer: str, verdict: str, **votes
) -> dict[str, Any]:
    """Pass both pages: the votes with the verdict, and an answer to every question."""

    view = service.evaluate(
        "simple-1", reviewer, answer(verdict, "Looks best.", **votes)
    )
    answers = {item["id"]: {"answer": item["answers"][0]} for item in view["questions"]}
    return service.save("simple-1", reviewer, {"answers": answers})["preference"]


@pytest.fixture
def app(tmp_path, empty_study, document_payload) -> ReviewApplication:
    application = imported_app(tmp_path, empty_study, document_payload)
    finalize(application)
    application.create_simple_comparison(request())
    return application


def test_only_finalized_ground_truth_can_be_compared(
    tmp_path, empty_study, document_payload
):
    application = imported_app(tmp_path, empty_study, document_payload)

    with pytest.raises(ValueError, match="only finalized ground truth"):
        application.create_simple_comparison(request())


def test_reviewers_see_both_candidates_as_prose_without_their_origins(app):
    view = app.simple_comparisons.open("simple-1", "ada")

    texts = {label: text_of(view, label) for label in ("A", "B")}
    assert all(
        text.startswith("Lovelace and Turing, “Example study”")
        for text in texts.values()
    )
    assert sum("ITO/perovskite/Ag" in text for text in texts.values()) == 1
    rendered = json.dumps(view)
    for hidden in ("origin", "ground_truth", "extractor", "native", "family-control"):
        assert hidden not in rendered
    assert view["sources"] == ["main"]


def test_unassigned_reviewers_cannot_open_or_answer(app):
    with pytest.raises(PermissionError):
        app.simple_comparisons.open("simple-1", "mallory")
    with pytest.raises(PermissionError):
        app.simple_comparisons.save(
            "simple-1", "mallory", answer("A", "Looks complete.")
        )


def test_the_evaluation_needs_a_justification_and_cannot_be_changed(app):
    service = app.simple_comparisons
    with pytest.raises(ValueError, match="explain your choice"):
        service.evaluate("simple-1", "ada", answer("A", "  ok  "))
    with pytest.raises(ValueError):
        service.evaluate("simple-1", "ada", answer("equal", "Both look fine."))

    view = service.evaluate(
        "simple-1",
        "ada",
        {**answer("A", "A reports the full stack."), "active_seconds": 42},
    )

    assert view["evaluation"]["choice"] == "A"
    assert view["evaluation"]["active_seconds"] == 42
    with pytest.raises(ValueError, match="already submitted"):
        service.evaluate("simple-1", "ada", answer("B", "Changed my mind."))


def test_questions_follow_the_evaluation_and_hide_their_origin(app):
    service = app.simple_comparisons
    before = service.open("simple-1", "ada")
    assert before["two_steps"] is True
    assert before["evaluation"] is None and before["questions"] == []

    view = service.evaluate("simple-1", "ada", answer("A", "First look."))

    (question,) = view["questions"]
    assert question["kind"] == "missing"
    assert question["statements"][0]["text"] == "stack as written: ITO/perovskite/Ag"
    assert set(question) == {
        "id",
        "kind",
        "subhead",
        "subject",
        "records",
        "statements",
        "answers",
    }
    assert all(set(s) == {"text", "references"} for s in question["statements"])
    assert service.open("simple-1", "grace")["questions"] == []


def test_the_answers_need_the_verdict_and_do_not_change_it(app):
    service = app.simple_comparisons
    with pytest.raises(ValueError, match="verdict before the answers"):
        service.save("simple-1", "ada", {"answers": {}})

    (question,) = service.evaluate("simple-1", "ada", answer("A", "First look."))[
        "questions"
    ]
    with pytest.raises(ValueError, match="answer every question first: 1 open"):
        service.save("simple-1", "ada", {})
    for answers, message in (
        ({question["id"]: {"answer": "maybe"}}, "unknown answer"),
        (
            {question["id"]: {"answer": "cannot_judge"}, "x": {"answer": "1"}},
            "unexpected answers",
        ),
    ):
        with pytest.raises(ValueError, match=message):
            service.save("simple-1", "ada", {"answers": answers})

    saved = service.save(
        "simple-1",
        "ada",
        {
            "answers": {question["id"]: {"answer": "correct", "comment": "p. 1"}},
            "choice": "B",
            "active_seconds": 30,
        },
    )["preference"]

    assert (saved["choice"], saved["justification"]) == ("A", "First look.")
    assert saved["answers"][question["id"]] == {"answer": "correct", "comment": "p. 1"}
    assert saved["subheads"]["metrics"]["choice"] == "equal"
    assert saved["active_seconds"] == 30
    with pytest.raises(ValueError, match="already submitted"):
        service.save("simple-1", "ada", {"answers": {}})


def test_every_subhead_needs_a_vote_of_its_own(app):
    incomplete = answer("A", "A reports the full stack.")
    del incomplete["subheads"]["stability"]
    with pytest.raises(ValueError, match="every subhead first: Stability"):
        app.simple_comparisons.evaluate("simple-1", "ada", incomplete)

    unknown = answer("A", "A reports the full stack.")
    unknown["subheads"]["layout"] = {"choice": "A"}
    with pytest.raises(ValueError, match="unexpected subhead votes: layout"):
        app.simple_comparisons.evaluate("simple-1", "ada", unknown)

    invalid = answer("A", "A reports the full stack.", metrics="both")
    with pytest.raises(ValueError):
        app.simple_comparisons.evaluate("simple-1", "ada", invalid)

    complete = answer("A", "Better overall.", metrics="B")
    complete["subheads"]["devices"]["opened_details"] = ["family-1:details"]
    view = app.simple_comparisons.evaluate("simple-1", "ada", complete)
    saved = view["evaluation"]
    assert saved["choice"] == "A"
    assert saved["subheads"]["metrics"]["choice"] == "B"
    assert saved["subheads"]["metrics"]["active_seconds"] == 3
    assert saved["subheads"]["devices"]["opened_details"] == ["family-1:details"]
    assert saved["subheads"]["metrics"]["opened_details"] == []


def test_comparisons_frozen_before_subheads_keep_their_single_vote(app):
    storage = app.simple_comparisons.storage
    current = storage.load_source("simple-1").model_dump(mode="json")
    prose = {
        "sections": [
            {
                "key": "study",
                "title": "Study",
                "paragraphs": [
                    {"segments": [{"text": "Two families.", "citations": []}]}
                ],
            }
        ],
        "references": [],
    }
    for candidate in current["candidates"].values():
        candidate.update(prose=prose, prose_sha256=_digest(prose))
        SimpleCandidate.model_validate(candidate)
    with pytest.raises(ValueError, match="format version"):
        SimpleComparisonSource.model_validate(current)
    current.update(format_version=1, comparison_id="simple-old", differences=None)
    storage.create(SimpleComparisonSource.model_validate(current))

    view = app.simple_comparisons.open("simple-old", "ada")
    assert view["two_steps"] is False
    with pytest.raises(ValueError, match="no questions"):
        app.simple_comparisons.evaluate("simple-old", "ada", {"choice": "A"})
    assert view["voted_subheads"] == []
    assert view["candidates"]["A"]["prose"] == prose
    with pytest.raises(ValueError, match="unexpected subhead votes"):
        app.simple_comparisons.save("simple-old", "ada", answer("A", "Reads better."))
    saved = app.simple_comparisons.save(
        "simple-old", "ada", {"choice": "A", "justification": "Reads better."}
    )["preference"]
    assert saved["subheads"] == {}


def test_comparisons_without_questions_keep_one_submission(app):
    storage = app.simple_comparisons.storage
    current = storage.load_source("simple-1").model_dump(mode="json")
    current.update(format_version=2, comparison_id="simple-votes", differences=None)
    del current["differences"]
    storage.create(SimpleComparisonSource.model_validate(current))

    saved = app.simple_comparisons.save(
        "simple-votes", "ada", answer("A", "Reads better.")
    )["preference"]

    assert saved["subheads"]["devices"]["choice"] == "equal"
    assert saved["answers"] == {}


def test_comparisons_with_a_second_verdict_keep_it(app):
    service = app.simple_comparisons
    submit(service, "grace", "A")
    service.evaluate("simple-1", "ada", answer("A", "First look."))
    (question,) = service.open("simple-1", "ada")["questions"]
    first = service.storage.load_evaluation("simple-1", "ada")
    service.storage.save_preference(
        SimplePreference.model_validate(
            {
                **first.model_dump(),
                "choice": "B",
                "answers": {question["id"]: {"answer": "correct"}},
            }
        )
    )

    item = next(
        entry
        for entry in service.export("simple-1")["preferences"]
        if entry["reviewer_id"] == "ada"
    )
    assert item["choice"] == "B"
    assert item["first_evaluation"]["choice"] == "A"


def test_results_of_older_comparisons_are_compiled_when_opened(app):
    storage = app.simple_comparisons.storage
    current = storage.load_source("simple-1").model_dump(mode="json")
    current["comparison_id"] = "simple-unpaired"
    del current["differences"]["pairs"]
    storage.create(SimpleComparisonSource.model_validate(current))
    service = app.simple_comparisons
    service.evaluate("simple-unpaired", "ada", answer("A", "First look."))
    (question,) = service.open("simple-unpaired", "ada")["questions"]

    view = service.save(
        "simple-unpaired", "ada", {"answers": {question["id"]: {"answer": "wrong"}}}
    )

    assert view["results"]["similarity"][0]["pairs"]


def test_the_number_of_questions_can_be_chosen(tmp_path, empty_study, document_payload):
    application = imported_app(tmp_path, empty_study, document_payload)
    finalize(application)
    application.create_simple_comparison(request(question_count=0))
    source = application.simple_comparisons.storage.load_source("simple-1")

    assert source.differences.questions == []
    assert sum(source.differences.available.values()) == 1
    assert submit(application.simple_comparisons, "ada", "A")["answers"] == {}
    for count, message in ((101, "0 to 100"), (-1, "0 to 100"), ("12", "whole")):
        with pytest.raises(ValueError, match=message):
            application.create_simple_comparison(
                request(comparison_id="other", question_count=count)
            )


def test_results_follow_the_answers_and_hide_the_origin(app):
    service = app.simple_comparisons
    assert (
        service.evaluate("simple-1", "ada", answer("A", "First look."))["results"]
        is None
    )
    (question,) = service.open("simple-1", "ada")["questions"]
    view = service.save(
        "simple-1",
        "ada",
        {"answers": {question["id"]: {"answer": "correct"}}},
    )

    results = view["results"]
    devices = results["similarity"][0]
    scores = {devices[f"{label}_true"]["recall"]["value"] for label in ("A", "B")}
    # One side states everything the other does, and the stack in addition.
    assert 1.0 in scores and len(scores) == 2
    stating = {
        label
        for label in ("A", "B")
        if results["reviewer"]["counts"][0][label]["correct"] == 1
    }
    assert len(stating) == 1
    assert {item["result"] for item in devices["pairs"]} & {"only_A", "only_B"}
    assert results["estimated"]["A"]["recall"]["value"] is not None
    rendered = json.dumps(view)
    for hidden in ("ground_truth", "extractor", "native"):
        assert hidden not in rendered
    assert service.open("simple-1", "grace")["results"] is None


def test_results_can_be_switched_off(tmp_path, empty_study, document_payload):
    application = imported_app(tmp_path, empty_study, document_payload)
    finalize(application)
    application.create_simple_comparison(request(show_results=False, question_count=0))
    service = application.simple_comparisons
    submit(service, "ada", "A")

    view = service.open("simple-1", "ada")
    assert view["show_results"] is False and view["results"] is None
    submit(service, "grace", "A")
    # The administrator's export always contains the scores.
    export = service.export("simple-1")
    assert export["preferences"][0]["results"]["similarity"]


def test_a_choice_is_rejected_when_the_texts_shown_have_changed(app):
    with pytest.raises(ValueError, match="changed since you opened it"):
        app.simple_comparisons.evaluate(
            "simple-1",
            "ada",
            {
                **answer("A", "A reports the full stack."),
                "candidate_hashes": {"A": "0" * 64, "B": "1" * 64},
            },
        )


def test_origins_are_revealed_only_after_every_reviewer_submitted(app):
    service = app.simple_comparisons
    view = service.open("simple-1", "ada")
    corrected = next(
        label for label in ("A", "B") if "ITO/perovskite/Ag" in text_of(view, label)
    )
    other = "B" if corrected == "A" else "A"
    submit(service, "ada", corrected, devices=corrected)

    with pytest.raises(ValueError, match="1 assigned reviewer"):
        service.export("simple-1")

    submit(service, "grace", other, devices=corrected, metrics="cannot_judge")
    export = service.export("simple-1")

    # The first answer to a missing statement is "correct".
    checked = export["checked_differences_by_origin"]
    assert checked["ground_truth"]["missing"]["correct"] == 2
    assert checked["extractor_seed"]["missing"]["missed"] == 2
    assert export["differences_available"] == {"value": 0, "missing": 1, "wording": 0}
    assert list(export["questions"][0]["statements"]) == ["ground_truth"]
    assert "first_evaluation" not in export["preferences"][0]
    assert export["origins"] == {corrected: "ground_truth", other: "extractor_seed"}
    assert export["preferred_by_origin"] == {"ground_truth": 1, "extractor_seed": 1}
    votes = export["subhead_votes_by_origin"]
    assert list(votes) == [key for key, _ in SUBHEADS]
    assert votes["devices"] == {
        "ground_truth": 2,
        "extractor_seed": 0,
        "equal": 0,
        "cannot_judge": 0,
    }
    assert votes["metrics"]["equal"] == votes["metrics"]["cannot_judge"] == 1
    assert export["preferences"][0]["subhead_origins"]["devices"] == "ground_truth"
    assert {item["chosen_origin"] for item in export["preferences"]} == {
        "ground_truth",
        "extractor_seed",
    }


def test_an_uploaded_run_can_be_the_extractor(tmp_path, empty_study, document_payload):
    application = imported_app(tmp_path, empty_study, document_payload)
    finalize(application)
    run = seed_study(empty_study)
    run["device_families"][0]["label"] = "Run family"

    application.create_simple_comparison(
        request(
            comparison_id="simple-run",
            extractor={"kind": "run", "extraction": run, "document": document_payload},
        )
    )

    view = application.simple_comparisons.open("simple-run", "ada")
    assert sum("Run family" in text_of(view, label) for label in ("A", "B")) == 1
    with pytest.raises(ValueError, match='kind must be "seed" or "run"'):
        application.create_simple_comparison(
            request(comparison_id="simple-bad", extractor={"kind": "magic"})
        )
    with pytest.raises(ValueError, match="already exists"):
        application.create_simple_comparison(request(comparison_id="simple-run"))


def test_routes_list_open_answer_and_restrict_admin_actions(app):
    service = app.simple_comparisons

    listed = get_route(service, ["api", "simple-comparisons"], ADA)
    assert [item["comparison_id"] for item in listed["comparisons"]] == ["simple-1"]
    assert get_route(
        service, ["api", "simple-comparisons"], {"id": "x", "role": "reviewer"}
    ) == {"comparisons": []}
    admin_list = get_route(service, ["api", "simple-comparisons"], ADMIN)["comparisons"]
    assert admin_list[0]["progress"] == {"submitted": 0, "assigned": 2}
    assert (
        get_route(service, ["api", "simple-comparisons", "simple-1"], ADA)["paper_id"]
        == PAPER_ID
    )
    assert get_route(service, ["api", "papers"], ADA) is None

    saved = post_route(
        app,
        ["api", "simple-comparisons", "simple-1", "evaluation"],
        GRACE,
        lambda: answer("B", "B is easier to verify."),
    )
    assert saved["evaluation"]["reviewer_id"] == "grace"
    (question,) = saved["questions"]
    saved = post_route(
        app,
        ["api", "simple-comparisons", "simple-1", "preference"],
        GRACE,
        lambda: {"answers": {question["id"]: {"answer": "wrong"}}},
    )
    assert saved["preference"]["reviewer_id"] == "grace"

    with pytest.raises(PermissionError):
        post_route(
            app, ["api", "simple-comparisons"], ADA, lambda: request(comparison_id="x")
        )
    with pytest.raises(PermissionError):
        get_route(service, ["api", "simple-comparison-export", "simple-1"], ADA)
    assert post_route(app, ["api", "mutations", "a", "b"], ADA, dict) is None


class MemoryBlobStore:
    """Write-once semantics of Vercel Blob without network access."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def find(self, pathname: str) -> dict[str, str] | None:
        return {"pathname": pathname} if pathname in self.objects else None

    def list(self, prefix: str) -> list[dict[str, str]]:
        return [{"pathname": path} for path in self.objects if path.startswith(prefix)]

    def download(self, blob: dict[str, str]) -> bytes:
        return self.objects[blob["pathname"]]

    def put(
        self, pathname: str, body: bytes, content_type: str, *, overwrite: bool = True
    ):
        del content_type
        if not overwrite and pathname in self.objects:
            raise RuntimeError("blob already exists")
        self.objects[pathname] = body
        return {"pathname": pathname}


def test_blob_storage_keeps_sources_and_choices_write_once(app):
    source = app.simple_comparisons.storage.load_source("simple-1")
    storage = BlobSimpleComparisonStorage(MemoryBlobStore())  # type: ignore[arg-type]
    service = SimpleComparisonService(storage)

    storage.create(source)
    with pytest.raises(ValueError, match="already exists"):
        storage.create(source)
    submit(service, "ada", "B")

    assert storage.list_ids() == ["simple-1"]
    assert storage.load_source("simple-1") == source
    assert storage.load_evaluation("simple-1", "ada").choice == "B"
    assert storage.load_preference("simple-1", "ada").choice == "B"
    assert storage.load_evaluation("simple-1", "grace") is None
    with pytest.raises(ValueError, match="already submitted"):
        storage.save_evaluation(storage.load_evaluation("simple-1", "ada"))
    with pytest.raises(ValueError, match="already submitted"):
        storage.save_preference(storage.load_preference("simple-1", "ada"))


@pytest.mark.parametrize(
    "kind, given, stating, other",
    [
        ("value", "1", "correct", "wrong"),
        ("value", "2", "wrong", "correct"),
        ("value", "both", "correct", "correct"),
        ("value", "neither", "wrong", "wrong"),
        ("value", "cannot_judge", "undecided", "undecided"),
        ("wording", "1", "correct", "less_accurate"),
        ("missing", "correct", "correct", "missed"),
        ("missing", "not_relevant", "correct", "rightly_absent"),
        ("missing", "wrong", "wrong", "rightly_absent"),
        ("missing", "not_in_paper", "wrong", "rightly_absent"),
    ],
)
def test_answers_say_what_each_extraction_got_right(kind, given, stating, other):
    both = {"B": Statement(text="b"), "A": Statement(text="a")}
    shown = ["B"] if kind == "missing" else ["B", "A"]
    question = Question(
        difference=Difference(
            id="x",
            kind=kind,
            subhead="metrics",
            subject="Something",
            statements={"first": Statement(text="b")},
        ),
        shown=shown,
        statements={label: both[label] for label in shown},
    )

    assert _outcomes(question, given) == {"B": stating, "A": other}
