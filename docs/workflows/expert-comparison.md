# Blinded A/B study & live admin dashboard

PERLA provides a unified blinded A/B evaluation workflow on **`/compare`** (supporting both
**Perovskite DB vs. LLM** and **model-vs-model** comparisons) paired with an auth-gated
live results dashboard on **`/compare-admin`**.

## Key properties

- **Unified 5-section aligned-table view:** Both Extraction A and Extraction B render side-by-side in five deterministic sections (*Investigated devices*, *Fabrication workflow*, *Device metrics*, *Other characterization*, *Stability*) aligned row-for-row next to the PDF viewer.
- **Strict blinding symmetry:**
  - *Historical Perovskite DB vs. LLM:* both sides render through the blinded common reduced schema with zero citations so citation presence never leaks origin.
  - *Model vs. Model (`StudyExtraction` vs. `StudyExtraction`):* both sides render full rich tables with clickable PDF citations that jump the PDF viewer and display the source quote.
- **No login required for public crowdsourcing (`PUBLIC_AB_MODE=1`):** Anonymous HMAC-signed `pub-*` sessions, optional Cloudflare Turnstile CAPTCHA, optional participant background tag, and a paper-diversified randomized least-voted-first queue.
- **Timing & interaction telemetry:** Every vote logs `opened_at`, wall-clock `elapsed_seconds`, active visible-tab `active_seconds`, `pdf_page_views`, `citation_clicks`, `section_toggles`, optional sub-criteria picks, and rationale.
- **Live statistical monitoring (`/compare-admin`):** Bradley-Terry ratings with 95% bootstrap CIs, Wilson 95% win-rate CIs, head-to-head pairwise matrix, displayed A-vs-B position-bias check (exact two-sided binomial p-value), one-click fast-click (`<15s`) exclusion filter, unblinded side-by-side matchup inspector, and live CSV/JSON export.

## 1. Try locally right away

```bash
PYTHONPATH=. python review_workbench/demo.py --public-ab --port 8765
```

- Blinded public viewer: `http://127.0.0.1:8765/compare` (seeds both a Perovskite DB vs. LLM pair and a model-vs-model pair with clickable citations)
- Live admin dashboard: `http://127.0.0.1:8765/compare-admin` (demo token: `demo-admin`, or set `AB_ADMIN_TOKEN`)

## 2. Prepare a multi-model or Perovskite DB study from TOML

`review_workbench/prepare_ab_study.py` imports PDFs (plus optional SI and `document.json`)
and freezes randomized blinded comparisons. It supports both historical-vs-LLM pairs and
arbitrary multi-model candidate maps (`pair_mode = "all_pairs"` or `"vs_first"`):

```toml
pdf_dir = "review_pdfs"
data_dir = "review_data"
split = "dev"
public = true
pair_mode = "all_pairs"
randomization_seed = "replace-with-secret-seed"

[[papers]]
doi = "10.1038/s41467-019-10985-5"
license = "CC-BY-4.0"
pdf = "pdfs/10.1038--s41467-019-10985-5.pdf"

[papers.candidates]
perovskite_db = "review_workbench/ab_shortlist/historical/10.1038--s41467-019-10985-5.json"
gpt-5.4 = "runs/gpt54/10.1038--s41467-019-10985-5/extraction.json"
claude-sonnet-4-6 = "runs/sonnet/10.1038--s41467-019-10985-5/extraction.json"
```

Run the batch builder:

```bash
PYTHONPATH=.:src python -m review_workbench.prepare_ab_study ab_study.toml
```

A curated shortlist of **18 CC-BY open-access perovskite papers** with pre-fetched
Perovskite DB human extractions lives in `review_workbench/ab_shortlist/`.

## 3. Public deployment & admin security

Set these environment variables on Vercel (see [Review workbench deployment](../deployment/review-workbench.md#public-ab-study-mode)):

| Variable | Purpose |
| --- | --- |
| `PUBLIC_AB_MODE=1` | Enable loginless participation on `/compare` |
| `PUBLIC_AB_SESSION_SECRET` | Random 32+ byte secret for HMAC-signing anonymous sessions |
| `AB_ADMIN_TOKEN` | Secret token unlocking `/compare-admin` and `/api/comparisons/admin/*` |
| `TURNSTILE_SITE_KEY` / `TURNSTILE_SECRET_KEY` | Optional Cloudflare Turnstile bot protection |
| `REVIEW_COMPARISON_HOSTS` | Optional dedicated hostname landing directly on `/compare` |

In `PUBLIC_AB_MODE=1`, `/api/comparisons/admin/*` **fails closed (`HTTP 403`)** unless the
caller authenticates as a staff admin or provides `AB_ADMIN_TOKEN` via `X-Admin-Token` or
`Authorization: Bearer`. Private workbench routes (`/api/papers`, `/api/comparison-export-all`)
remain inaccessible to anonymous public tokens.

## Legacy 3-stage expert study (`mode = "staged"`)

For formal staff-only studies requiring independent scalar-claim verification before seeing
both candidates, comparisons created with `mode = "staged"` retain the original three-stage
flow: (1) single-candidate common-schema claim accuracy (`Correct` / `Incorrect` /
`Unsupported` / `Cannot tell`), (2) native-JSON utility ratings, and (3) blinded A/B
rubric preferences, unblinded via `GET /api/comparison-export/<comparison_id>` once every
assigned reviewer finishes.
