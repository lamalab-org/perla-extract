"""Behaviour of the simplified A/B page's pure browser module."""

import json
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "review_app"
pytestmark = pytest.mark.usefixtures("node_runtime")

FAKE_DOCUMENT = """
class FakeNode {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.attributes = {};
    this.listeners = {}; this.className = ''; this._text = ''; }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  click() { this.listeners.click?.(); }
  set textContent(value) { this._text = String(value); }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
}
const fakeDocument = {
  createElement: tag => new FakeNode(tag),
  createTextNode: text => ({ textContent: text, children: [] }),
};
const all = node => [node, ...(node.children || []).flatMap(all)];
"""


def run_javascript(script: str) -> None:
    module = (APP / "simple-view.js").as_uri()
    imports = (
        "import assert from 'node:assert/strict';\n"
        "import { alignBlocks, citationLineIndexes, doiFromPaperId, missingVotes, "
        "paperFromCrossref, renderBlock, renderReferences, sectionsOf } from "
        f"{json.dumps(module)};\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", imports + FAKE_DOCUMENT + script],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_blocks_render_text_tables_citations_and_references():
    run_javascript("""
const prose = {references: [
  {number: 1, source: 'main', page: 2, quote: 'planar devices'},
  {number: 2, source: null, page: null, quote: 'lost quote'},
]};
const cited = [];
const options = {label: 'B', references: new Map(prose.references.map(item => [item.number, item])),
  onCite: (reference, label) => cited.push([reference.number, label])};
const text = renderBlock(fakeDocument, {kind: 'text', key: 't', label: 'Stack',
  segments: [{text: 'FTO | SnO2', citations: [1, 2]}, {text: ', planar', citations: []}]}, options);
assert.equal(text.textContent, 'Stack FTO | SnO2[1,2], planar');
const buttons = all(text).filter(n => n.className === 'cite');
assert.deepEqual(buttons.map(n => n.dataset.reference), ['1', '2']);
assert.equal(buttons[0].title, 'Main paper, p. 2: “planar devices”');
buttons[0].click();
const table = renderBlock(fakeDocument, {kind: 'table', key: 'j', label: null, columns: ['', 'PCE (%)'],
  rows: [[[{text: 'Cell 1', citations: []}], [{text: '20', citations: [1]}]]]}, options);
assert.deepEqual(all(table).filter(n => n.tag === 'th' || n.tag === 'td').map(n => n.textContent), ['', 'PCE (%)', 'Cell 1', '20[1]']);
assert.equal(renderBlock(fakeDocument, {kind: 'heading', key: 'f', segments: [{text: 'F1', citations: []}]}, options).tag, 'h4');
const listed = all(renderReferences(fakeDocument, prose, options)).filter(n => n.className === 'reference');
assert.equal(listed[1].textContent, '[2] Source block not foundlost quote');
listed[1].click();
assert.deepEqual(cited, [[1, 'B'], [2, 'B']]);
""")


def test_blocks_with_the_same_key_share_a_row_and_gaps_stay_visible():
    run_javascript("""
const blocks = (...keys) => keys.map(key => ({key}));
const rows = alignBlocks(blocks('f1', 'etl', 'htl'), blocks('f1', 'cleaning', 'etl', 'between', 'htl', 'general'));
assert.deepEqual(rows.map(row => row.key), ['f1', 'cleaning', 'etl', 'between', 'htl', 'general']);
assert.deepEqual(rows.map(row => Boolean(row.A)), [true, false, true, false, true, false]);
assert.deepEqual(alignBlocks([], blocks('a', 'b')).map(row => row.key), ['a', 'b']);
assert.deepEqual(alignBlocks([], []), []);
""")


def test_older_prose_is_shown_as_sections_without_votes():
    run_javascript("""
const old = {sections: [{key: 'study', title: 'Study', paragraphs: [{segments: [{text: 'Two families.', citations: []}]}]}]};
const sections = sectionsOf(old);
assert.deepEqual(sections[0].blocks, [{kind: 'text', key: 'study-0', label: null, segments: [{text: 'Two families.', citations: []}]}]);
assert.deepEqual(missingVotes(sections, [], {}), []);
const view = [{key: 'devices', title: 'Investigated devices'}, {key: 'stability', title: 'Stability'}];
assert.deepEqual(sectionsOf({format: 'subheads-1', sections: view}), view);
assert.deepEqual(missingVotes(view, ['devices', 'stability'], {devices: {choice: 'equal'}, stability: {choice: null}}), ['Stability']);
""")


def test_quotes_are_matched_across_lines_and_punctuation():
    run_javascript("""
const lines = [{text: 'The champion device reached'}, {text: 'a PCE of 24.1 %, which'}, {text: 'is high.'}];
assert.deepEqual(citationLineIndexes(lines, 'champion device reached a PCE of 24.1%'), [0, 1]);
assert.deepEqual(citationLineIndexes(lines, 'not on this page'), []);
assert.deepEqual(citationLineIndexes(lines, ''), []);
""")


def test_publication_metadata_comes_from_a_doi():
    run_javascript("""
assert.equal(doiFromPaperId('10.1021--acsaem.1c00413'), '10.1021/acsaem.1c00413');
assert.equal(doiFromPaperId('local-paper'), null);
const paper = paperFromCrossref({
  title: ['A synthetic study'], 'container-title': ['Synthetic Letters'], DOI: '10.0000/x',
  author: [{given: 'Ada', family: 'Lovelace'}, {name: 'PERLA Consortium'}],
  issued: {'date-parts': [[2026, 3]]},
});
assert.deepEqual(paper, {title: 'A synthetic study', authors: ['Ada Lovelace', 'PERLA Consortium'],
  journal: 'Synthetic Letters', year: 2026, doi: '10.0000/x'});
assert.deepEqual(paperFromCrossref({}), {title: null, authors: [], journal: null, year: null, doi: null});
""")
