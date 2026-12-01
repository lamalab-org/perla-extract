# Nature Energy Experiment & Plotting Suite

Implements the two-stage **Frontier-Teacher Dev → 15-Paper Deeply Reviewed Human Test** protocol and publication plotting styled with [`lamalab-org/lama-aesthetics`](https://github.com/lamalab-org/lama-aesthetics).

## Protocol

1. **Held-out human test set (15 papers)**: [cohorts/human_reviewed_15_test.json](cohorts/human_reviewed_15_test.json) freezes the 15 click-by-click expert-reviewed `v2` papers. Never tune on these.
2. **Frontier-teacher dev set (`frontier_dev`)**: Run the 3-pass frontier teacher (`plan-teacher` → `run` → `promote-teacher`) on a strictly disjoint unlabelled PDF cohort (any overlap with the 15 test papers is blocked by `paper_id` and PDF SHA-256).
3. **Cost-reduction ladder on `frontier_dev`**: `plan-dev` → `run` → `analyze` compares 6 arms (`frontier_teacher`, `frontier_distilled`, `frontier_1pass_adaptive`, `hybrid_cheap_reader`, `frontier_direct_no_claims`, `cheap_full`) using paired paper-level bootstrap 95% CIs, sign-flip permutation $p$-values, non-inferiority screening, and Pareto analysis.
4. **One confirmation on the 15 human test papers**: `plan-test` → `run` → `analyze` evaluates the winning dev arm(s) vs. the frontier baseline.

## Live Commands

```bash
# 1. Extract unlabelled dev papers with the 3-pass frontier teacher
PYTHONPATH=.:src python experiments/nature_energy/campaign.py plan-teacher \
  --cohort cohorts/unlabelled_dev_pdfs.json \
  --output runs/frontier_teacher \
  --frontier-model PROVIDER/FRONTIER_MODEL

# Preflight 1 paper first (confirm credentials & cost_tracking_complete=true)
PYTHONPATH=.:src python experiments/nature_energy/campaign.py run \
  --plan runs/frontier_teacher/teacher_plan.json --limit 1 --workers 1

# Finish remaining teacher papers in parallel (safe to resume)
PYTHONPATH=.:src python experiments/nature_energy/campaign.py run \
  --plan runs/frontier_teacher/teacher_plan.json --workers 4 --resume

# 2. Freeze verified teacher runs into frontier_dev/
PYTHONPATH=.:src python experiments/nature_energy/campaign.py promote-teacher \
  --teacher-runs-dir runs/frontier_teacher/runs \
  --cohort cohorts/unlabelled_dev_pdfs.json \
  --output data/study_extraction/frontier_dev

# 3. Screen the 6-arm cost-reduction ladder on frontier_dev
PYTHONPATH=.:src python experiments/nature_energy/campaign.py plan-dev \
  --cohort data/study_extraction/frontier_dev/dev_cohort.json \
  --output runs/dev_ladder \
  --frontier-model PROVIDER/FRONTIER_MODEL \
  --cheap-model PROVIDER/CHEAP_MODEL
PYTHONPATH=.:src python experiments/nature_energy/campaign.py run \
  --plan runs/dev_ladder/campaign_plan.json --workers 4 --resume
PYTHONPATH=.:src python experiments/nature_energy/campaign.py analyze \
  --plan runs/dev_ladder/campaign_plan.json \
  --output experiments/nature_energy/data/dev_ladder

# 4. Run ONE confirmation on the 15 deeply reviewed human test papers
PYTHONPATH=.:src python experiments/nature_energy/campaign.py plan-test \
  --cohort cohorts/human_test_15_pdfs.json \
  --output runs/human_test_15 \
  --frontier-model PROVIDER/FRONTIER_MODEL \
  --cheap-model PROVIDER/CHEAP_MODEL \
  --arms frontier_teacher --arms hybrid_cheap_reader
PYTHONPATH=.:src python experiments/nature_energy/campaign.py run \
  --plan runs/human_test_15/campaign_plan.json --workers 4 --resume
PYTHONPATH=.:src python experiments/nature_energy/campaign.py analyze \
  --plan runs/human_test_15/campaign_plan.json \
  --output experiments/nature_energy/data/human_test_15
```

## Offline Audits & LamaLab-Styled Figures

```bash
# Real offline audits on the 15-paper test set & cached parsed papers (zero API cost)
PYTHONPATH=src python experiments/nature_energy/run_offline_validation.py

# Render Nature Energy PDF/PNG/SVG figures using lama-aesthetics (`pip install -e '.[analysis]'`)
python experiments/nature_energy/plot_perla_figures.py \
  --data-dir experiments/nature_energy/data \
  --arms-dir experiments/nature_energy/data/human_test_15 \
  --style main \
  --output-dir experiments/nature_energy/figures
```
