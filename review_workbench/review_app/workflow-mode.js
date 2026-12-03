/** The two routines of the workbench: "annotate" (records built from zero) and "review"
 * (extracted records compared with the paper). Both use the same page, data and checks.
 * Only wording, defaults and the step after saving differ, and they are defined here.
 *
 * Static texts keep their review wording in index.html (`data-label`); this module holds
 * the annotation wording that replaces them.
 */
export const MODES = ["annotate", "review"];
export const JV_TABLE = "jv_table";

const STATIC_LABELS = {
  "app-title": "Study ground-truth annotation",
  "tab-inventory": "1 · Plan records",
  "tab-records": "2 · Annotate records",
  "tab-completeness": "3 · Check & finish",
  "inventory-help": "Read the paper and SI once, then write down how many records you expect and check each main-text figure panel. You can start annotating in the next tab at any time; these counts are your checklist at the end.",
  "records-title": "Annotate records",
  "add-record": "Add record",
  "filter-remaining": "Not checked",
  "filter-unresolved": "Not checked or unsure",
  "filter-verified": "Checked",
  "filter-uncertain": "Unsure",
  "finish-help": "Compare your records with the counts from step 1, confirm the checklist, note anything that remains uncertain, and complete the annotation.",
  "show-unresolved": "Show records that are not checked",
};

const TEXT = {
  review: {
    addTitle: name => `Add missing ${name}`,
    addHelp: "Fill the missing record from the paper. The draft shape comes from the current schema; blank required fields must be completed before it can be saved.",
    copyHelp: "This is a new record copied from the current one as a structurally valid starting point. The original stays unchanged. Check every copied value and its evidence before saving.",
    editHelp: "Change only the fields that are wrong. The existing source evidence stays attached unless you replace it below.",
    editEvidence: "Source evidence for this correction",
    addNote: "Optional: explain why this record was missing.",
    editNoteLabel: "Reason for correction",
    editNote: "Explain what the extraction got wrong.",
    addPlaceholder: "Why was this record added?",
    editPlaceholder: "What did the extraction get wrong?",
    addButton: "Add missing record", editButton: "Save my correction",
    editDefaultNote: "", removeDefaultNote: "",
    decisions: { verified: "Matches source", uncertain: "Cannot verify", needs_correction: "Correct fields" },
    decisionLabels: { verified: "All fields match source", uncertain: "Cannot verify from source", needs_correction: "Correct fields" },
    duplicate: "Duplicate as missing",
    recordsTab: "Review extracted records at any time.",
    stages: {
      inventory: ["Continue to record review", "Paper & figures checked"],
      fields: ["Continue to finish", "Records reviewed"],
      completeness: ["Complete paper review", "Paper review completed"],
      adjudication: ["Complete adjudication", "Adjudication completed"],
    },
    remaining: count => `Review ${count} remaining record${count === 1 ? "" : "s"}`,
    stageDone: "Paper review completed.",
  },
  annotate: {
    addTitle: name => `Add ${name}`,
    addHelp: "Fill in what the paper reports, exactly as printed, and leave the rest empty. Select the sentence it comes from as evidence. Saving marks the record as checked.",
    copyHelp: "A copy of a saved record. Change what differs and check that every copied value and its evidence belong to this record. Saving marks it as checked.",
    editHelp: "Change what you need. The evidence stays attached unless you replace it below.",
    editEvidence: "Source evidence for this change",
    addNote: "Optional.",
    editNoteLabel: "Reason for the change",
    editNote: "Keep this text, or say what changed.",
    addPlaceholder: "Optional note",
    editPlaceholder: "What changed?",
    addButton: "Save record", editButton: "Save changes",
    editDefaultNote: "Edited during annotation", removeDefaultNote: "Removed during annotation",
    decisions: { verified: "Checked", uncertain: "Unsure", needs_correction: "Edit record" },
    decisionLabels: { verified: "Checked against the paper", uncertain: "Unsure from the paper", needs_correction: "Edit record" },
    duplicate: "Duplicate",
    recordsTab: "Add records at any time.",
    stages: {
      inventory: ["Continue to annotation", "Paper & figures checked"],
      fields: ["Continue to finish", "Records annotated"],
      completeness: ["Complete annotation", "Annotation completed"],
      adjudication: ["Finalize ground truth", "Ground truth finalized"],
    },
    remaining: count => `Check ${count} remaining record${count === 1 ? "" : "s"}`,
    stageDone: "Annotation completed.",
  },
};

export const textFor = mode => TEXT[mode] || TEXT.review;

/** Papers imported as an empty draft are annotated from zero; all others are reviewed. */
export const defaultMode = bundle => (
  bundle?.manifest?.extraction_configuration?.annotation_seed?.kind === "empty" ? "annotate" : "review"
);

const storageKey = (split, paperId) => `perla-workflow-mode:${split}:${paperId}`;

/** The mode chosen for this paper in this browser, else its default. */
export function savedMode(storage, split, paperId, bundle) {
  try {
    const value = storage.getItem(storageKey(split, paperId));
    if (MODES.includes(value)) return value;
  } catch { /* storage may be blocked; the default applies */ }
  return defaultMode(bundle);
}

export function rememberMode(storage, split, paperId, mode) {
  try { storage.setItem(storageKey(split, paperId), mode); } catch { /* only a convenience */ }
}

const reviewLabels = new WeakMap();

/** Put the mode's wording on the page; review restores what index.html says. */
export function applyStaticLabels(document, mode) {
  for (const node of document.querySelectorAll("[data-label]")) {
    if (!reviewLabels.has(node)) reviewLabels.set(node, node.textContent);
    node.textContent = (mode === "annotate" && STATIC_LABELS[node.dataset.label]) || reviewLabels.get(node);
  }
  for (const node of document.querySelectorAll("[data-only-mode]")) node.hidden = node.dataset.onlyMode !== mode;
  for (const node of document.querySelectorAll("[data-workflow-mode]")) node.setAttribute("aria-pressed", String(node.dataset.workflowMode === mode));
}

/** What to add next when annotating: a family first, then results, then more of the same. */
export function nextRecordKind(truth, lastKind = null) {
  if (!truth?.device_families?.length) return "device_families";
  if (lastKind) return lastKind;
  return truth.performance_observations?.length ? "device_families" : JV_TABLE;
}

/** The actions offered after a record was saved while annotating. */
export function nextActions(kind, familyId = null) {
  const again = { label: "Add another of this type", kind };
  const jv = { label: "Add J–V results", kind: JV_TABLE };
  if (kind === "device_families") return [{ label: "Add J–V results of this family", kind: JV_TABLE, familyId }, { label: "Add another family", kind }];
  if (kind === JV_TABLE) return [{ label: "Add another device's results", kind: JV_TABLE }, { label: "Add a population statistic", kind: "population_statistics" }, { label: "Add a stability test", kind: "stability_tests" }];
  if (kind === "individual_devices") return [jv, { label: "Add another device", kind }];
  if (kind === "performance_observations") return [again, jv];
  if (kind === "population_statistics") return [{ label: "Add another population statistic", kind }, { label: "Add a stability test", kind: "stability_tests" }];
  return [{ label: "Add another stability test", kind }];
}

/** Progress in words while annotating. */
export function annotationProgress(progress) {
  const open = progress.total - progress.verified - progress.uncertain;
  return [
    `${progress.total} record${progress.total === 1 ? "" : "s"}`,
    `${progress.verified} checked`,
    open ? `${open} not checked` : null,
    progress.uncertain ? `${progress.uncertain} unsure (must be settled before finalizing)` : null,
  ].filter(Boolean).join(" · ") + `. Paper check ${progress.paperChecked ? "complete" : "pending"}. Annotation ${progress.reviewCompleted ? "complete" : "in progress"}${progress.finalized ? "; ground truth finalized" : ""}.`;
}

export function annotationNextStep(progress, canFinalize) {
  if (progress.finalized) return canFinalize ? "The finalized ground truth is ready to export." : "An authorized finalizer can export the finalized ground truth.";
  if (!progress.total) return "Add the first device family in step 2.";
  if (progress.verified + progress.uncertain < progress.total) return "Some records are not checked yet, for example because they were saved in the review view.";
  if (!progress.paperChecked) return "Add further records, and save the paper and figure check in step 1 before finishing.";
  if (!progress.reviewCompleted) return "When nothing is missing, continue to step 3.";
  return canFinalize ? "Finalize the ground truth in step 3." : "Your annotation is complete. An authorized finalizer can finalize it.";
}
