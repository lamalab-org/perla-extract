"""The annotate and review routines differ only in wording, defaults and next steps."""

import json
import re
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "review_app"
pytestmark = pytest.mark.usefixtures("node_runtime")


def run_javascript(script):
    source = "import assert from 'node:assert/strict';\n"
    source += (
        f"import * as W from {json.dumps((APP / 'workflow-mode.js').as_uri())};\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=source + script,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr


def test_empty_drafts_are_annotated_and_a_choice_per_paper_is_kept():
    run_javascript("""
const empty = {manifest:{extraction_configuration:{annotation_seed:{kind:'empty'}}}};
const store = new Map();
const storage = {getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value)};
assert.equal(W.savedMode(storage, 'test', 'p', empty), 'annotate');
assert.equal(W.savedMode(storage, 'test', 'p', {manifest:{}}), 'review');
W.rememberMode(storage, 'test', 'p', 'review');
assert.equal(W.savedMode(storage, 'test', 'p', empty), 'review');
assert.equal(W.savedMode(storage, 'test', 'q', empty), 'annotate');
const blocked = {getItem() { throw new Error(); }, setItem() { throw new Error(); }};
W.rememberMode(blocked, 'test', 'p', 'review');
assert.equal(W.savedMode(blocked, 'test', 'p', empty), 'annotate');
""")


def test_labels_return_to_the_review_wording_and_both_routines_have_the_same_texts():
    run_javascript("""
const node = (text, dataset) => ({textContent:text, dataset, hidden:false, setAttribute(name, value) { this[name] = value; }});
const title = node('Study ground-truth review', {label:'app-title'});
const unknown = node('Same in both', {label:'none'});
const only = node('', {onlyMode:'review'});
const button = node('', {workflowMode:'annotate'});
const document = {querySelectorAll: selector => ({'[data-label]':[title, unknown], '[data-only-mode]':[only], '[data-workflow-mode]':[button]})[selector]};
W.applyStaticLabels(document, 'annotate');
assert.deepEqual([title.textContent, unknown.textContent, only.hidden, button['aria-pressed']], ['Study ground-truth annotation', 'Same in both', true, 'true']);
W.applyStaticLabels(document, 'review');
assert.deepEqual([title.textContent, only.hidden, button['aria-pressed']], ['Study ground-truth review', false, 'false']);
assert.deepEqual(Object.keys(W.textFor('annotate')).sort(), Object.keys(W.textFor('review')).sort());
assert.equal(W.textFor('review').addButton, 'Add missing record');
assert.deepEqual(W.textFor('review').decisions, {verified:'Matches source', uncertain:'Cannot verify', needs_correction:'Correct fields'});
""")


def test_annotation_leads_from_families_to_results_and_reports_open_records():
    run_javascript("""
assert.equal(W.nextRecordKind({device_families:[]}, 'stability_tests'), 'device_families');
assert.equal(W.nextRecordKind({device_families:[{}], performance_observations:[]}), W.JV_TABLE);
assert.equal(W.nextRecordKind({device_families:[{}], performance_observations:[{}]}, 'stability_tests'), 'stability_tests');
assert.deepEqual(W.nextActions('device_families', 'f1')[0], {label:'Add J–V results of this family', kind:W.JV_TABLE, familyId:'f1'});
for (const kind of ['individual_devices', W.JV_TABLE, 'performance_observations', 'population_statistics', 'stability_tests']) assert.ok(W.nextActions(kind).length);
const progress = {total:8, verified:6, uncertain:1, paperChecked:true, reviewCompleted:false, finalized:false};
assert.match(W.annotationProgress(progress), /8 records · 6 checked · 1 not checked · 1 unsure/);
assert.match(W.annotationNextStep(progress, true), /not checked yet/);
""")


def test_jv_table_is_a_record_type_and_every_label_in_the_page_is_known():
    html = (APP / "index.html").read_text(encoding="utf-8")
    modes = (APP / "workflow-mode.js").read_text(encoding="utf-8")
    kinds = html.split('id="new-record-kind"')[1].split("</select>")[0]
    assert re.findall(r'value="(\w+)"', kinds) == [
        "device_families",
        "individual_devices",
        "jv_table",
        "performance_observations",
        "population_statistics",
        "stability_tests",
    ]
    for label in re.findall(r'data-label="([\w-]+)"', html):
        assert f'"{label}":' in modes
