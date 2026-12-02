# Compare the historical database with a new extraction

Use the workbench's **Extractor study** for a blinded expert comparison. This is an
evaluation workflow, not a shortcut for creating ground truth: its responses are
stored separately and never modify reviewed scientific records.

The app collects source-supported correctness judgments, then ratings of the full
extractions, then paired preferences. Responses remain separate from scientific
reference records.

```mermaid
flowchart LR
    O[Historical PERLA JSON] --> N[Validate reduced schema]
    X[New StudyExtraction] --> P[Deterministic reduced projection]
    N --> B[Neutralize row order and identifiers]
    P --> B
    B --> A[Balanced single-candidate assignments]
    A --> R[Independent expert review against PDF and SI]
    R --> I[Lock independent accuracy and utility responses]
    I --> Q[Blinded A/B preference by rubric]
    Q --> F[Lock all responses]
    F --> U[Reveal origins and export analysis]
```

## Assignment and visibility

Each reviewer initially sees one anonymous candidate per paper. The workbench
balances assignments across reviewers and randomizes A/B mapping per paper.
Candidate and source hashes identify the inputs. Final independent responses are
locked before the paired preference stage becomes available.

## Prepare a comparison in the app

An administrator opens **Extractor study → Create comparison** and supplies:

1. an existing review-app paper ID and dataset split;
2. the corresponding historical `PerovskiteSolarCells` JSON;
3. the new rich `StudyExtraction` JSON;
4. exact reviewer IDs; and
5. a randomization seed.

The server validates the historical payload directly. It projects the rich payload
through `to_reduced_with_report`, freezes projection issues, hashes the reviewed PDF
and SI, randomizes A/B, and stores only the seed's SHA-256 hash. Invalid input is not
accepted as a comparison.

The reduced schema is a deliberate common denominator for the primary accuracy
comparison. It does not imply that the reduced model is the new extractor's preferred
output. Relationship and NOMAD usefulness ratings preserve that limitation as a
separate outcome, and projection issues remain in the analysis export.

The scored projection omits free-text compatibility notes, catch-all additional
parameters, evidence IDs, and internal record IDs. Those remain hash-protected in the
native payload. Identical path/value claims repeated across flat rows are shown once;
experts count duplicate rows and wrong relationships separately. This prevents
provenance bookkeeping and repeated stack descriptions from dominating the accuracy
score or revealing which workflow produced an output.

## Relationship to the rich-schema benchmark

This workflow scores claims in a shared reduced-schema projection and separately
collects native-utility and A/B preferences. It is not the rich-schema scorer:
numeric values and unit fields are separate claims here, whereas the rich scorer
checks scientific quantities together with their context. Do not compare their
precision numbers as if they used the same denominator. See the [scoring reference](evaluation.md).

## Expert task

For every displayed scalar claim, select:

- **Correct** — the source supports both value and meaning;
- **Incorrect** — the field is relevant but its value or interpretation is wrong;
- **Unsupported** — the candidate asserts something the source does not report; or
- **Cannot tell** — the source does not permit a reliable decision.

Numbers and units are separate atomic claims. An incorrect or unsupported judgment
requires a main-paper or SI page. Add omitted schema-relevant facts separately and
count extra/missing records and wrong links. **Save draft** keeps an immutable
revision; **Submit final review** locks the common-schema response.

Only then does the app reveal the assigned workflow's complete native JSON—not its
identity. The expert rates chemical detail, relationships, verification ease, NOMAD
usefulness, and whether the result is suitable as a starting point for expert database
curation. This second immutable response measures native utility without letting the
richer representation influence the primary accuracy judgments.

After that independent rating is locked, the app shows anonymous candidates A and B
together. The expert records a separate preference for each stored rubric:

- factual correctness;
- coverage and completeness;
- chemical detail;
- relationships between records;
- evidence traceability;
- NOMAD readiness;
- expert curation effort; and
- overall preference.

Every rubric accepts **Candidate A**, **Candidate B**, **Tie**, **Both inadequate**, or
**Cannot judge**. The interface also records confidence, rationale, and active time.
This paired stage answers which trade-offs experts actually prefer without replacing
the independent accuracy measurements or forcing one global winner.

The interface places a reproducible decision rubric beside every criterion. Each one
states its minimum acceptable bar and the specific evidence that warrants preferring
one candidate. Across all criteria, select A or B only for a meaningful advantage;
select **Tie** when both are adequate but no reliable advantage remains; select **Both
inadequate** when neither reaches the stated minimum; and select **Cannot judge** when
the source, outputs, or reviewer expertise cannot support the comparison. These rules
are stored with each comparison when it is created. The page renders those stored
definitions, and both analysis exports preserve them, so an active study cannot
silently inherit later wording changes.

## Outcomes and reveal

Candidate identity stays sealed until every assigned response for that paper is
final. The administrator endpoint
`GET /api/comparison-export/<comparison_id>` then returns candidate and source hashes,
the A/B mapping, every accuracy, native-utility, and pairwise-preference response,
projection issues, active time, structural-error counts, rating means,
curation-suitability counts, rubric-level preference counts, and supported atomic
precision:

```text
supported-claim precision = correct / (correct + incorrect + unsupported)
```

`cannot_determine` is reported but excluded from that denominator. Omission counts are
useful diagnostics, not source-relative recall, unless a separate adjudicated ground
truth establishes the complete denominator. The export does not perform a paired statistical comparison.

## Simplified A/B: ground truth against an extractor

The **Simplified A/B** page (`/simple-compare`) asks which of two extractions of the
same paper is better, subhead by subhead and then overall. It is meant for quick,
larger-scale preference checks, for example between the finalized workbench ground
truth and a new extractor run. It does not measure atomic precision; use the blinded
extractor study above when that is the question.

### What reviewers see

The paper is shown on top, rendered from the same PDF and supporting information as
the ground-truth review. Below it, both extractions stand side by side, written by
one deterministic renderer (`review_workbench/study_overview.py`) under five subheads:

1. **Investigated devices**: families, layer stacks, absorbers and devices.
2. **Fabrication workflow**: one row per layer in stack order. Steps without a layer,
   or covering most layers, are listed under "General". When few steps name a layer,
   the steps are numbered instead.
3. **Device metrics**: J–V scans, stabilized and certified output, populations.
4. **Other characterization**: EQE, impedance and other measurements, and findings
   reported in words without a value.
5. **Stability**: conditions and outcomes of each aging test.

The same layer, table or test shares a row in A and B, and a missing one stays visible
as "–". Cited text is underlined: clicking it opens and highlights its quote in the
paper, and clicking again opens the next quote. One marker per row (❝3) lists all its
quotes.

**Table or text.** A group of records is a table when either candidate has at least
three records, at least two properties occur in half of a candidate's records, the
cells are short, and at least 60% of the cells are filled. Otherwise it is text. A
stability test becomes a table from three checkpoints on. The rule looks at both
candidates and gives both the same format and columns.

**Shorter text.** Conditions shared by a whole group are written once. A quantity name
is left out when its unit implies it (`3000 rpm for 30 s`), unless two values would then
read the same. Units are written once. Characters a parser could not read stay visible.
Devices are numbered (D1, D2, …) and named in full once per subhead.

**Differences between families.** A family that shares at least half of its layers,
absorbers and steps with an earlier, fully written family is written as its differences
from it ("As F1: FTO, SnO2"; "Without: passivation layer"; "as F1, except annealing:
temperature 150 °C (F1: 100 °C)"). Families whose steps do not follow the layer order,
or have no layers, are written in full in the fabrication workflow.
Matching families of A and B share a number. A family that one side hardly describes
comes after the others, so the families written in full stand next to each other.

**Collapsed parts.** The stack as written in the paper, compositions and layer details,
values that do not fit a table's columns, measurement conditions of other
characterization, and findings without a value are collapsed, with the number of values
they contain. They open on both sides together. Nothing is removed.

### Page 1: votes and verdict

Each subhead is voted on with **A is better**, **B is better**, **Equal** or **Cannot
judge**, and an optional comment. The verdict, A or B, unlocks after all subheads are
voted, is not calculated from them, and needs a justification of at least ten
characters. Submitting locks page 1; until then, votes are kept as a draft in the
browser. The active time per subhead and the collapsed parts a reviewer opened are
recorded.

### Page 2: differences

After the verdict, the reviewer checks up to *n* differences between both
extractions in the paper. `review_workbench/study_diffs.py` finds them when the
comparison is created:

| Kind | Meaning | Answers |
|---|---|---|
| value | both state the same thing with different values or assignments | statement 1, 2, both, neither |
| missing | only one extraction states it | correct, wrong, not in the paper, correct but not relevant |
| wording | both state it in different words, or with and without an uncertainty | statement 1 or 2 is more accurate, equally, neither |

Every question can also be answered **Cannot judge**. Records are paired by content,
because identifiers and labels differ between extractors. Values that agree are counted
and not asked; a difference that repeats over several records is asked once. Pairing is
approximate: it decides what is asked, never what is correct.

Questions are drawn at random with the comparison's seed: about 45% values, 40% missing
and 15% wording, balanced over subheads and, for missing statements, over both
extractions. Places a kind cannot fill go to the others, values first. Statements appear
in random order and without A or B. A reviewer who returns to page 1 may still recognize
their origin.

There is no second verdict, because the questions do not show which extraction a
statement is from. The export contains per extraction how many checked statements were
correct, wrong, less accurate, missed or rightly absent. These counts describe the
checked sample; the numbers of available differences and of agreeing values are given
with them. Comparisons finished while page 2 had its own verdict keep both.

Votes and answers colour both sides: better (green), worse (red), equal (blue) and
cannot judge (hatched), always together with words.

### Reviewer view and transparent view

| | Reviewer view | Transparent view |
|---|---|---|
| Page | `/simple-compare/reviewer` | `/simple-compare/transparent` |
| API | `/api/reviewer-comparisons[/<id>]` | `/api/transparent-comparisons[/<id>]` |
| Who | assigned reviewers | administrators |
| Sides | A and B | A and B with their source: annotation folder and revision, or run, models, cost and time |
| Voting | pages 1 and 2 | read-only, with the votes and answers of a chosen reviewer |
| Results | never | page 3 |

Administrators switch between both views of a comparison in the header. Append
`?comparison=<id>` to open one directly. The server decides who may see the transparent
view, so a reviewer cannot get sources or results from the reviewer endpoint.

An assigned reviewer who opens the transparent view before voting, or before checking the
differences, is asked first. It is then recorded once per stage, shown in both views, and
part of the export, because the review is no longer blind. A comparison ID that contains
the name of a run tells reviewers which run is compared, though not which side it is.

A comparison stores the sources of both sides when it is created. For older ones, the
local server recognizes a run by the hash of its `extraction.json` below `--runs-dir`
(`results` unless changed).

### Page 3: results, in the transparent view

Similarity is shown at any time; the scores from a reviewer's answers follow once they
are submitted.

- **Similarity**, per domain, takes one extraction as true, chosen on the page, and
  scores the other. Choosing the other extraction swaps precision and recall. Buttons
  select one or several scoring functions, which are then shown side by side:

  | Scoring | A statement counts as correct if |
  |---|---|
  | Content matching | the matched record of the other extraction states the same value, or the same in other words |
  | perla-evaluate, attributed | its value, its record and the conditions that define it match |
  | perla-evaluate, recovery | the same property has the same value anywhere in the other extraction |

  A click on a domain opens every tested pair, coloured by its evaluation, with one
  legend and the rules of each scoring. The pairs add up to the scores. A switch per
  domain chooses between two views:

  - **One table** has a row per fact and a column per scoring, at first only the facts
    the scorings disagree on. "Why" shows each scoring's reason. Scorings compare
    different things: "not scored" is not an error, "paired with another fact" or
    "counted under" another domain says where a scoring counts the fact, and a cell can
    hold several results if a scoring splits the fact.
  - **One table per scoring** lists the pairs of each scoring separately.

  Every scoring shows its version and always runs with the current code on the frozen extractions. The facts of `perla-evaluate`
  are regrouped by the record they belong to; its totals stay the same as on the
  command line without a benchmark manifest.
- **Reviewer precision and recall** use only the answers of page 2, over all domains.
  Precision is the share of an extraction's checked statements that were found correct;
  recall is the share of confirmed facts that it states correctly. "Cannot judge" and
  "neither" add no fact, and "correct but not relevant" is not required of the other
  extraction. Domains have too few questions for scores of their own, so they show
  counts of correct, wrong and missed statements instead.
- **Estimate for the whole paper** extends the shares of every kind of difference to all
  differences of that kind and takes agreeing values as correct. It is left out when a
  kind that occurs was not checked. With few questions it is rough.

To add a scoring function, implement `Scorer` in `review_workbench/scorers.py`: it turns
two extractions into tested pairs, each with a domain, a result and a reason. Give each
pair the JSON pointers of its statements (`paths`); without them its facts get rows of
their own in the shared table. Append it to `SCORERS`; its button, scores, explanations and lists follow from the pairs.

Comparisons created before page 2 existed keep their single submission and show only
the similarity.
Comparisons created before subheads existed keep their frozen prose and single vote.

### Blinding

- Both candidates pass through the same renderer. Records are ordered by their
  scientific content, and identifiers, free-text notes and run metadata are never
  shown, so wording and order do not reveal the origin.
- Title, authors, journal and year come from the comparison itself and are identical
  above A and B, even when only one extraction recorded them.
- The A/B mapping is randomized from a seed; only the seed's SHA-256 is stored.
- Reviewers receive only the rendered text and its hash, never the native payloads.
  Origins are shown only to administrators, in the transparent view, and in the export
  after every assigned reviewer has submitted.

### Create a comparison

Administrators use **Create comparison** on the page. A comparison needs:

1. a paper whose ground-truth review is **finalized** (the same gate as the
   ground-truth export: adjudication completed, every record verified, evidence
   validated);
2. the extractor side: either the run the paper was imported from (the original
   extraction), or another run uploaded as its `extraction.json` and `document.json`;
   each side's citations resolve against its own evidence blocks;
3. publication metadata, which **Look up the DOI on Crossref** can prefill from the
   paper ID (this sends only the DOI to Crossref) and which the administrator checks;
4. the number of differences to check (12 unless changed), reviewer IDs and a
   randomization seed.

Both candidates are validated against the current study schema, rendered, hashed and
frozen. `GET /api/simple-comparison-export/<comparison_id>` (or **Download results**)
returns the origins, the hashes of the native payloads, documents and rendered texts,
each reviewer's votes, comments, justification and active times, and the number of
votes per origin for every subhead and overall.

### Try it locally

```bash
python -m review_workbench.demo --simple-ab --port 8799
```

This invents a three-page paper on pristine and 1D/3D-capped perovskite cells, with
fabrication steps, J–V scans, device statistics, EQE, PL and two stability tests,
finalizes it as ground truth, and compares it with an extraction that makes six
typical mistakes, such as a device linked to the wrong family, a value in the wrong
unit, a missing processing step or an invented condition. A random seed chooses the
numbers and the mistakes; the demo prints it, and `--seed <n>` shows the same demo
again. Open the printed URL, click citations, choose, and justify. The transparent
view lists both sides' origins. The paper, its numbers and the mistakes are invented.
