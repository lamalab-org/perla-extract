import json

from review_workbench.run_sources import RunFolders, describe_run, payload_digest


def write_run(folder, extraction, **report):
    folder.mkdir(parents=True)
    (folder / "extraction.json").write_text(json.dumps(extraction))
    (folder / "report.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "run_id": "abc",
                "elapsed_seconds": 90.0,
                "conservative_removal_count": 2,
                "usage": {"total_cost_usd": 1.25, "live_calls": 5},
                **report,
            }
        )
    )
    (folder / "run_configuration.json").write_text(
        json.dumps(
            {
                "use_enrichment": False,
                "resolved_stage_policies": {
                    "read": {"model": "small-model"},
                    "assemble": {"model": "large-model"},
                    "enrich": {"model": "unused-model"},
                },
            }
        )
    )
    (folder / "events.jsonl").write_text('{"timestamp": "2026-01-02T03:04:05"}\n{}\n')


def test_a_run_is_described_by_its_folder(tmp_path):
    write_run(tmp_path / "run-one", {"a": 1})

    source = describe_run(tmp_path / "run-one")

    assert source.kind == "run" and source.name == "run-one"
    assert source.found == "recorded"
    # A stage that was switched off did not use its model.
    assert source.models == {"read": "small-model", "assemble": "large-model"}
    assert (source.cost_usd, source.calls, source.elapsed_seconds) == (1.25, 5, 90.0)
    assert (source.status, source.run_id) == ("complete", "abc")
    assert source.started_at == "2026-01-02T03:04:05"
    assert source.values_removed == 2


def test_missing_and_broken_files_leave_details_unknown(tmp_path):
    folder = tmp_path / "bare"
    folder.mkdir()
    (folder / "report.json").write_text("not json")
    (folder / "events.jsonl").write_text("")

    source = describe_run(folder)

    assert source.name == "bare"
    assert source.models == {} and source.cost_usd is None and source.started_at is None


def test_runs_are_found_by_the_hash_of_their_extraction(tmp_path):
    write_run(tmp_path / "runs" / "deep" / "run-one", {"a": 1})
    write_run(tmp_path / "runs" / "run-two", {"a": 2})
    runs = RunFolders([tmp_path / "missing", tmp_path / "runs"])

    found = runs.find(payload_digest({"a": 2}))

    assert found is not None
    assert (found.name, found.found) == ("run-two", "matched")
    assert runs.find(payload_digest({"a": 3})) is None
    assert RunFolders().find(payload_digest({"a": 1})) is None
