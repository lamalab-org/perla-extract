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
  style = { setProperty: (name, value) => { this.styles = { ...this.styles, [name]: value }; } };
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
        "import { alignBlocks, blockCitations, citationLineIndexes, doiFromPaperId, mergeScorers, missingVotes, "
        "openQuestions, pairEffects, paperFromCrossref, questionTexts, renderBlock, renderReferences, "
        "renderCountTable, renderPairs, renderScoreTable, sectionsOf, sideMarks, sourceDetails, sourceModels, sourceTitle, statementBlocks, voteText } from "
        f"{json.dumps(module)};\n"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", imports + FAKE_DOCUMENT + script],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


OPTIONS = """
const prose = {references: [
  {number: 1, source: 'main', page: 2, quote: 'planar devices'},
  {number: 2, source: null, page: null, quote: 'lost quote'},
]};
const cited = [], toggled = [];
const options = {label: 'B', references: new Map(prose.references.map(item => [item.number, item])),
  onCite: (reference, label) => cited.push([reference.number, label]),
  onToggle: (key, open) => toggled.push([key, open])};
const of = (node, name) => all(node).filter(n => (n.className || '').split(' ').includes(name));
"""


def test_cited_text_opens_its_quotes_one_after_the_other():
    run_javascript(
        OPTIONS
        + """
const text = renderBlock(fakeDocument, {kind: 'text', key: 't', label: 'Stack',
  segments: [{text: 'FTO | SnO2', citations: [1, 2]}, {text: ', planar', citations: []}]}, options);
assert.equal(text.textContent, 'Stack FTO | SnO2, planar ❝2');
const [span] = of(text, 'cited');
assert.equal(span.textContent, 'FTO | SnO2');
assert.equal(span.title, 'Main paper, p. 2: “planar devices”\\nUnknown source: “lost quote”');
span.click(); span.click(); span.click();
assert.deepEqual(cited, [[1, 'B'], [2, 'B'], [1, 'B']]);
"""
    )


def test_one_marker_per_row_lists_all_its_quotes():
    run_javascript(
        OPTIONS
        + """
const text = renderBlock(fakeDocument, {kind: 'text', key: 't', label: null,
  segments: [{text: 'a', citations: [1]}, {text: 'b', citations: [2]}, {text: 'c', citations: [1]}]}, options);
const markers = of(text, 'quotes');
assert.deepEqual(markers.map(n => n.textContent), ['❝2']);
const [list] = of(text, 'quote-list');
assert.equal(list.hidden, true);
markers[0].click();
assert.equal(list.hidden, false);
const quotes = of(list, 'reference');
assert.equal(quotes.length, 2);
quotes[1].click();
assert.deepEqual(cited, [[2, 'B']]);
markers[0].click();
assert.equal(list.hidden, true);
assert.equal(of(renderBlock(fakeDocument, {kind: 'text', key: 'u', segments: [{text: 'x', citations: []}]}, options), 'quotes').length, 0);
"""
    )


def test_table_cells_without_quotes_use_those_of_their_row():
    run_javascript(
        OPTIONS
        + """
const block = {kind: 'table', key: 'j', label: 'J–V', columns: ['', 'PCE (%)', 'FF (%)', 'Voc'],
  rows: [[[{text: 'D1', citations: [1]}], [{text: '20', citations: [2]}], [{text: '75', citations: []}], [{text: '–', citations: []}]]]};
const table = renderBlock(fakeDocument, block, options);
assert.deepEqual(all(table).filter(n => n.tag === 'th' || n.tag === 'td').map(n => n.textContent),
  ['', 'PCE (%)', 'FF (%)', 'Voc', 'D1', '20', '75', '–']);
assert.deepEqual(of(table, 'cited').map(n => [n.textContent, n.dataset.references]), [['D1', '1'], ['20', '2'], ['75', '1']]);
assert.deepEqual(blockCitations(block), [1, 2]);
"""
    )


def test_details_are_collapsed_with_their_number_of_values():
    run_javascript(
        OPTIONS
        + """
const block = {kind: 'details', key: 'family-1:details', label: 'Composition', count: 1,
  blocks: [{kind: 'text', key: 'c', label: null, segments: [{text: 'PbI2', citations: [1]}]}]};
const node = renderBlock(fakeDocument, block, options);
assert.equal(node.tag, 'details');
assert.ok(!node.open);
assert.equal(node.children[0].textContent, 'Composition (1 value)');
assert.deepEqual(blockCitations(block), [1]);
node.open = true;
node.listeners.toggle();
assert.deepEqual(toggled, [['family-1:details', true]]);
"""
    )


def test_references_of_one_candidate_are_listed():
    run_javascript(
        OPTIONS
        + """
const listed = of(renderReferences(fakeDocument, prose, options), 'reference');
assert.equal(listed[1].textContent, '[2] Source block not foundlost quote');
listed[1].click();
assert.deepEqual(cited, [[2, 'B']]);
"""
    )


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
const page = [{text: 'The cross-'}, {text: 'sectional images of the stack are more'}, {text: 'visual and show 5 mA cm−2 in the film'}, {text: 'which is an unrelated sentence here.'}];
assert.deepEqual(citationLineIndexes(page, 'The crosssectional images of the stack are more visual and show 5 mAcm\ufffd 2 in the film'), [1]);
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


def test_questions_show_statements_without_their_origin():
    run_javascript("""
const question = {id: 'q', kind: 'value', answers: ['1', '2', 'both', 'neither', 'cannot_judge'],
  statements: [
    {text: '85 °C', references: [{number: 31, source: 'main', page: 3, quote: 'at 85'}, {number: 7, source: 'main', page: 4, quote: 'again'}]},
    {text: '65 °C', references: []},
  ]};
const texts = questionTexts(question);
assert.equal(texts.title, 'The extractions state different things. Which is correct?');
assert.deepEqual(texts.answers[0], ['1', 'Statement 1 is correct']);
const [first, second] = statementBlocks(question);
assert.equal(first.block.label, 'Statement 1');
assert.deepEqual(first.block.segments, [{text: '85 °C', citations: [1, 2]}]);
assert.equal(first.references.get(2).quote, 'again');
assert.deepEqual(second.block.segments[0].citations, []);
assert.equal(statementBlocks({...question, kind: 'missing', statements: [question.statements[0]]})[0].block.label, 'Statement');
for (const kind of ['value', 'missing', 'wording']) assert.ok(questionTexts({kind, answers: ['cannot_judge']}).title);
assert.equal(openQuestions([question, {id: 'r'}], {q: {answer: '1'}, r: {answer: null, comment: 'x'}}), 1);
""")


def test_votes_and_answers_mark_both_sides():
    run_javascript("""
assert.deepEqual(sideMarks('A'), {A: 'better', B: 'worse'});
assert.deepEqual(sideMarks('equal'), {A: 'equal', B: 'equal'});
assert.deepEqual(sideMarks('cannot_judge'), {A: 'unclear', B: 'unclear'});
assert.deepEqual(sideMarks(null), {A: null, B: null});
assert.deepEqual(sideMarks('2', ['1', '2']), {1: 'worse', 2: 'better'});
assert.deepEqual(sideMarks('both', ['1', '2']), {1: 'better', 2: 'better'});
assert.deepEqual(sideMarks('neither', ['1', '2']), {1: 'worse', 2: 'worse'});
assert.deepEqual(sideMarks('correct', ['1']), {1: 'better'});
assert.deepEqual(sideMarks('not_in_paper', ['1']), {1: 'worse'});
assert.equal(voteText('B'), 'B is better');
assert.equal(voteText(null), '');
""")


def test_scores_show_a_percentage_and_explain_themselves():
    run_javascript("""
const score = value => ({value, explanation: 'how it was calculated'});
const table = renderScoreTable(fakeDocument, {
  groups: [{key: 'A', title: 'Extraction A'}, {key: 'B', title: 'Extraction B'}],
  metrics: [['precision', 'Precision']],
  rows: [{key: 'metrics', title: 'Device metrics', A: {precision: score(0.666)}, B: {precision: score(null)}},
    {key: 'total', title: 'All domains', A: {precision: score(0)}, B: {precision: score(1)}}],
});
const scores = all(table).filter(n => (n.className || '').split(' ').includes('score'));
assert.deepEqual(scores.map(n => n.children[0].textContent), ['67%', '–', '0%', '100%']);
assert.equal(scores[0].attributes['aria-label'], 'Precision, Extraction A, Device metrics: 67%. how it was calculated');
assert.equal(scores[0].children[1].textContent, 'how it was calculated');
assert.equal(scores[0].tabIndex, 0);
assert.equal(all(table).filter(n => n.className === 'score-total').length, 1);
""")


def test_counts_are_plain_numbers_with_explained_headings():
    run_javascript("""
const table = renderCountTable(fakeDocument, {
  groups: [{title: 'Extraction A', columns: [['Correct', 'found correct', row => row.A.correct], ['Wrong', 'found wrong', row => row.A.wrong]]}],
  rows: [{key: 'metrics', title: 'Device metrics', A: {correct: 2, wrong: 0}}, {key: 'total', title: 'All domains', A: {correct: 2, wrong: 0}}],
});
assert.deepEqual(all(table).filter(n => n.tag === 'td').map(n => n.textContent), ['2', '0', '2', '0']);
assert.equal(all(table).find(n => n.textContent === 'Wrong' && n.tag === 'th').title, 'found wrong');
assert.equal(all(table).filter(n => n.className === 'score-total').length, 1);
""")


def test_a_click_on_a_domain_opens_its_details_once():
    run_javascript("""
const made = [];
const options = {
  groups: [{key: 'A', title: 'A'}], metrics: [['precision', 'Precision']],
  rows: [{key: 'metrics', title: 'Device metrics', A: {precision: {value: 1, explanation: ''}}}],
  details: row => { made.push(row.key); return fakeDocument.createElement('div'); }, open: new Set(),
};
const table = renderScoreTable(fakeDocument, options);
const button = all(table).find(n => n.className === 'domain-toggle');
const extra = all(table).find(n => n.className === 'domain-details');
assert.equal(extra.hidden, true);
button.click();
assert.equal(extra.hidden, false);
assert.equal(button.attributes['aria-expanded'], 'true');
button.click(); button.click();
assert.deepEqual(made, ['metrics']);
// Choosing the other truth draws the table again and keeps the domain open.
assert.deepEqual([...options.open], ['metrics']);
assert.equal(all(renderScoreTable(fakeDocument, options)).find(n => n.className === 'domain-details').hidden, false);
""")


def test_pairs_show_how_they_count_for_the_chosen_truth():
    run_javascript("""
assert.equal(pairEffects('A').only_B.effect, 'lowers the precision of B');
assert.equal(pairEffects('B').only_B.effect, 'lowers the recall of A');
const row = {key: 'metrics', about: {compared: 'Everything.', equal: ['Same number.'], words: ['Other words.'], unequal: ['Other number.']}, pairs: [
  {result: 'value', subject: 'Scan', A: '1', B: '2', reason: 'Different numbers.', weight: 1},
  {result: 'only_B', subject: 'Test', A: null, B: '3 values', reason: 'No record.', weight: 3},
  {result: 'equal', subject: 'Scan', A: '4', B: '4.0', reason: 'Same number.', weight: 1},
]};
const root = renderPairs(fakeDocument, row, 'A');
const lines = all(root).filter(n => n.tag === 'tr' && n.dataset.tone);
assert.deepEqual(lines.map(n => n.dataset.tone), ['bad', 'extra', 'good']);
assert.equal(lines[1].textContent, 'Test–3 valuesOnly in B lowers the precision of B, counts as 3 valuesNo record.');
const filters = all(root).filter(n => n.className === 'pair-filter');
assert.deepEqual(filters.map(n => n.textContent), ['All (3)', 'Equal (1)', 'Different (1)', 'Only in B (1)']);
filters[1].click();
assert.deepEqual(lines.map(n => Boolean(n.hidden)), [true, true, false]);
filters[0].click();
assert.deepEqual(lines.map(n => Boolean(n.hidden)), [false, false, false]);
assert.equal(all(renderPairs(fakeDocument, {...row, pairs: []}, 'A')).filter(n => n.tag === 'table').length, 0);
""")


def test_sources_are_named_with_their_models_and_cost():
    run_javascript("""
const run = {kind: 'run', name: 'my-run', found: 'matched', models: {read: 'small', assemble: 'large'}, cost_usd: 1.2, elapsed_seconds: 90, values_removed: 0};
assert.equal(sourceTitle(run), 'Model run: my-run');
assert.equal(sourceTitle({kind: 'ground_truth', name: 'folder', revision: 7}), 'Ground truth: folder, revision 7');
assert.equal(sourceModels(run), 'read small, assemble large');
assert.equal(sourceModels({models: {read: 'one', assemble: 'one'}}), 'one');
assert.equal(sourceModels({}), '');
const details = Object.fromEntries(sourceDetails(run));
assert.equal(details.Cost, '$1.20');
assert.equal(details.Time, '1.5 min');
assert.equal(details['Values removed as not literally cited'], 0);
assert.equal(details.Identified, 'recognized by its hash in the run folders');
assert.deepEqual(sourceDetails({kind: 'run', name: 'x', found: 'recorded', models: {}}), []);
""")


def test_scorers_are_shown_side_by_side_per_domain():
    run_javascript("""
const score = value => ({precision: {value, explanation: ''}, recall: {value, explanation: ''}, f1: {value, explanation: ''}});
const scorers = [
  {key: 'one', rows: [{key: 'metrics', title: 'Device metrics', A_true: score(0.5), B_true: score(0.25)}, {key: 'total', title: 'All domains', A_true: score(1), B_true: score(1)}]},
  {key: 'two', rows: [{key: 'metrics', title: 'Device metrics', A_true: score(0.1), B_true: score(0.2)}, {key: 'own', title: 'Own domain', A_true: score(0.3), B_true: score(0.4)}]},
];
const rows = mergeScorers(scorers, 'A');
assert.deepEqual(rows.map(row => row.title), ['Device metrics', 'All domains', 'Own domain']);
assert.equal(rows[0].one.f1.value, 0.5);
assert.equal(rows[0].two.f1.value, 0.1);
assert.equal(rows[2].one.f1.value, null);
assert.equal(rows[2].rows.one, undefined);
assert.equal(mergeScorers(scorers, 'B')[0].one.f1.value, 0.25);
assert.equal(pairEffects('A', {value: 'Right value, not credited'}).value.title, 'Right value, not credited');
""")
