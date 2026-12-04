# Change the reviewer UI

The workbench uses native browser modules and a Python backend. No frontend build
step or framework is required. Install the repository development environment
(`pip install -e '.[dev]'`) and Node.js 20 or newer for the behavioral frontend tests.
These tests fail clearly if Node is missing; they are part of the normal pytest suite.

## Start with an invented paper

From the repository root, run:

```bash
python -m review_workbench.demo
```

Open the printed local URL and select **10.0000--synthetic-ui-demo**. This command generates
its own one-page source PDF and evidence blocks. It needs no PDFs, provider keys,
network access or model calls. The server uses the normal local administrator
identity and real review storage. Its temporary workspace disappears when you stop
the command with Ctrl-C; each launch starts fresh. Use `--port 8766` if necessary.

1. Open **2 · Review records**, choose **Individual devices** in the record-type
   filter, then select **Correct fields** for **Champion cell**.
2. Change **Linked device family** from Control to Alternative. The source quote is
   already selected. Save the correction, reload the page, and check the saved owner.
3. Change the record-type filter to **Performance observations** and open the reverse-scan observation. Correct its PCE reported value from `21%` to
   `20%` and its numeric value from `21` to `20`. Save and check **My work & undo**.
4. To check conflict recovery, open the same correction in two tabs. Save a change
   in one tab, then save the older draft in the other. It should offer to discard
   the old edit and load the latest version.

Use the source text in this example only for development: it is an invented
scientific record. Production operation and imports are described in the
[deployment guide](../deployment/review-workbench.md).

## Follow one correction through the code

| Responsibility | File | Change here when |
| --- | --- | --- |
| Scientific field types and relationship constraints | `src/perla_extract/study_extraction/models.py` | The stored scientific contract changes |
| Field controls, draft, JSON mode, schema defaults, stack editor | `review_workbench/review_app/record-editor.js` | A field needs a different control or editing behavior |
| Quick entry of J-V, stabilized, certified and EQE results as one row per performance observation, optionally with a new individual device | `review_workbench/review_app/jv-table.js` | Rows need other metrics, units or measurement types |
| Processing-step categories, their methods and parameters (names the scorer and NOMAD export recognize), copying steps between families | `review_workbench/review_app/process-templates.js` | A category, method or parameter is added or renamed, or layer matching for copies changes |
| The typed card of one processing step in the family editor | `review_workbench/review_app/process-step-card.js` | Step editing behaves differently |
| The stability-test form: aged devices and link, type of test, standard condition and outcome names, time points, evidence per section | `review_workbench/review_app/stability-form.js` | A type of test, condition or outcome is added or renamed |
| Blinded 5-section A/B viewer, clickable citations, and timing telemetry (`/compare`) | `review_workbench/review_app/{comparison,simple-view}.js`, `review_workbench/{ab_overview,study_overview,public_ab}.py` | Sectioned-table layout, blinding projection, or public session telemetry changes |
| Auth-gated live A/B admin dashboard (`/compare-admin`) | `review_workbench/review_app/compare-admin.js`, `review_workbench/expert_comparison.py` | Leaderboard statistics, bootstrap/Wilson CIs, position-bias diagnostics, or unblinded inspection changes |
| A step's solution (solvents, solutes, ratios as printed) stored as materials plus `<A:B> volume/molar ratio` conditions | `review_workbench/review_app/process-solution.js` | How a solution is written to or read from a step changes |
| Material spellings as papers write them, as separate lists for layer materials, constituents and step materials (solvents only in steps) | `review_workbench/review_app/material-suggestions.js` | A common spelling or material is missing, or appears in the wrong field |
| Values, treatment context, measurement conditions and statistics shown on review cards | `review_workbench/review_app/record-details.js` | A stored scientific field must be visible before acceptance |
| Wording, defaults and next steps of the two routines (annotate from zero, review an extraction) | `review_workbench/review_app/workflow-mode.js` | A label, tip or step differs between annotating and reviewing |
| Pure relationship choices and review calculations | `review_workbench/review_app/review-state.js` | Owner options or review calculations change |
| Authentication headers, endpoint methods, structured HTTP errors | `review_workbench/review_app/api-client.js` | The HTTP contract changes |
| Selected paper, saved bundle/revision, pending action and record save | `review_workbench/review_app/review-session.js` | A save or navigation transition changes |
| Page composition, evidence/PDF navigation and presentation messages | `review_workbench/review_app/app.js` | Screens need to connect differently |
| Dialog structure and styles | `review_workbench/review_app/index.html`, `styles.css` | Markup, accessibility or layout changes |
| Validation, audit history and persistence | `review_workbench/study_review.py` | Accepted mutations or revision semantics change |

The server returns the authoritative JSON Schema from `/api/study-schema` and
record identifiers/references in each paper bundle. The editor clones a record
into one draft; field controls and JSON mode update that draft. Invalid raw JSON
does not replace the last valid draft and cannot be saved. The editor exposes a
snapshot and the revision at which it opened. The session builds the mutation,
and adopts a new bundle only after the backend accepts it. HTTP failures carry
`status` and `code`; the page decides how to display them.

For a new scalar field, add its Python schema definition, then check the generated
draft and field control. Controls use schema types for nullable numbers and enums.
Top-level family/device links use `relationshipChoices` and the server identifier
map; record identity fields stay editable IDs. A new relationship kind or nested
relationship needs an explicit extension to that helper and editor, plus a test.
Keep scientific relationship constraints on the backend. The specialized device
stack editor lives with the other record controls.

## Run focused checks

```bash
node --version
python -m pytest -q review_workbench/tests/test_review_modules.py review_workbench/tests/test_review_state.py review_workbench/tests/test_demo.py
```

The module tests import real JavaScript functions and cover draft isolation,
owner selection, field/JSON switching, reordering, request errors, and stale-save
behavior. The demo test saves and reloads an owner correction through the real
backend. Keep assertions on behavior rather than function placement or copied
source snippets. After changing a user journey, repeat it in the synthetic UI;
the lightweight DOM test fixture does not establish browser layout or accessibility.

New browser modules must be included in `server.py`'s static-asset allowlist. `test_process_steps.py` checks this for every module imported from `app.js`.
`prepare.py` copies the complete `review_app` directory into deployment bundles.

Optional nested objects have **Add** and **Clear** controls. Lists have item controls
that respect schema minimum/maximum lengths; ordered items retain their sequence.
New nested values receive the selected citation when saved, while existing citations
stay intact. Check that this passage supports each added value before saving.

## Annotate and Review

Both routines use the same page, data, validation and evidence rules. **Annotate | Review**
in the paper heading switches between them; the choice is kept per paper in the browser.
Papers imported with an empty draft (`annotation_seed.kind == "empty"`) start in Annotate.
`index.html` holds the review wording; `workflow-mode.js` replaces texts marked with
`data-label` and shows elements marked with `data-only-mode`.

In Annotate, a saved record is also marked as checked: after a successful save the client
sends the ordinary `verified` decision with the note "Set when saved in the annotation
view". A record marked Unsure stays so when it is edited. The server's decision, stage and
export rules are the same in both routines.

## Processing steps

In the family editor, each processing step is a card: its category (recognized from
`operation`, never stored) decides the method suggestions and parameter fields. Filled
parameters become `conditions`; empty ones are never saved. Annealing is entered in the
deposition step or as an `+ Annealing` step; a step with several targets can be split into
one step per layer.

**Finding evidence.** The evidence search in the record editor and the J-V panel covers the
page shown in the paper view (`source` and `page` of `GET /api/evidence/{split}/{paper_id}`),
and a shown list follows the view to another page. Blocks that may run on from the page
before it come first (`blocks_running_on` in `server.py`). **Show all blocks** searches every page.

**Evidence per step.** A step is confirmed only with **Use selected evidence & save step**:
the selected sentence is sent with the step's uncited (or failed) values to
`POST /api/grounding-checks/{split}/{paper_id}`. That endpoint (`grounding_check.py`) uses
`reported_value_support`, the function the save validation uses, so a value it accepts is
accepted on save. Found values get the sentence as evidence; others stay uncited and the
step lists the value with a hint (printed differently, only inside a longer number, case,
numbers in the quote). Each step shows its state (done, needs evidence, value not in its
quote, old problem). New steps, copies and the family save wait until no step needs
evidence; problems that existed when the record was opened are shown but do not block.
Save errors that still name JSON paths are rewritten to step and value
(`readableGroundingError`).

The **J–V results (table)** entry of the record types opens the J-V table in both routines.
**Add missing record → Start from** opens an empty draft or a full copy of a saved record
of the chosen type, like **Record options → Duplicate as missing**. A copy gets a new
record ID, and a copied family new step and absorber IDs
and a label ending in "(copy)" until it is renamed.

**Copy steps from** appends another family's saved steps. Each copied step targets the
layer of this family with the same material, otherwise the layer with the same function
at the same rank (only when both families have equally many layers of that function).
Steps whose layer has no counterpart are not copied and are listed in the status line.
Copies keep values and citations and get new step identifiers.

`test_process_steps.py` sends families built this way through the Python model,
grounding validation, NOMAD export and scorer.
