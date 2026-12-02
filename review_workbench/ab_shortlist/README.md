# Public A/B Study Shortlist (CC-BY Open Access)

This directory contains a curated shortlist of **18 open-access (CC-BY) perovskite solar cell papers** and their pre-fetched human extractions from the original **Perovskite Solar Cells Database** (Jacobsson et al., *Nature Energy* 2022, hosted on NOMAD).

Every paper in `shortlist.toml` was verified for:
- **CC-BY license** (safe to render publicly in a global, loginless A/B web app with DOI and license attribution).
- **Original human curation** (`part_of_initial_dataset: true`, spanning 13 distinct human curators).
- **Focused review size** (3–12 cells per paper; 97 cells total).
- **Scientific diversity** across architectures (`n-i-p`, `p-i-n`, dual `n-i-p`/`p-i-n`, HTL-free, carbon electrodes), compositions (triple-cation Cs/FA/MA, FA-based, quasi-2D/3D, all-inorganic CsPbI₂Br/CsBaPbBrI, Pb–Sn, lead-free Sn, MAPbI₃), stability reporting, and 6 Gold-OA journals.

## 1. Refresh human extractions from NOMAD (already pre-fetched in `historical/`)

```bash
PYTHONPATH=.:src python -m review_workbench.perovskite_db shortlist review_workbench/ab_shortlist/shortlist.toml
```

## 2. Extract the same papers with `perla-extract` & build the public A/B batch

Download the CC-BY PDFs (links in `shortlist.toml`), run `perla-extract` on them, and write a TOML manifest with `public = true`:

```toml
pdf_dir = "review_pdfs"
data_dir = "review_data"
split = "dev"
public = true
randomization_seed = "change-me-to-a-secret-seed"

[[papers]]
doi = "10.1038/s41467-019-10985-5"
license = "CC-BY-4.0"
pdf = "pdfs/10.1038--s41467-019-10985-5.pdf"
historical_json = "review_workbench/ab_shortlist/historical/10.1038--s41467-019-10985-5.json"
extracted_json = "runs/10.1038--s41467-019-10985-5/extraction.json"
```

Then freeze the blinded A/B study:

```bash
PYTHONPATH=.:src python -m review_workbench.prepare_ab_study ab_study.toml
```

## 3. Run publicly with Cloudflare Turnstile (no login required)

Preview locally:

```bash
PYTHONPATH=.:src python -m review_workbench.demo --port 8765 --public-ab
```

Deploy on Vercel (`review_workbench/`) with these environment variables:

| Variable | Purpose |
| --- | --- |
| `PUBLIC_AB_MODE=1` | Enables loginless public participation on `/compare` (private workbench & admin export stay locked). |
| `PUBLIC_AB_SESSION_SECRET` | Random 32+ byte secret used to HMAC-sign anonymous participant sessions. |
| `TURNSTILE_SITE_KEY` | Cloudflare Turnstile site key (optional; omit to disable CAPTCHA). |
| `TURNSTILE_SECRET_KEY` | Cloudflare Turnstile secret key verified server-side on `POST /api/public/session`. |
| `REVIEW_COMPARISON_HOSTS` | Dedicated public hostname (e.g. `compare.example.org`) that lands directly on `/compare`. |
| `PUBLIC_AB_TITLE` | Optional custom heading for the public welcome card. |

Staff / admins can still access the authenticated view on the same deployment via `/compare?staff=1` or export unblinded crowd results via `GET /api/comparison-export-all`.
