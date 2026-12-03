import { createApiClient } from "./api-client.js";
import { renderCoverage, readCoverage } from "./reference-coverage.js";
import { createReviewSession } from "./review-session.js";
import { renderRecordDetails, renderSubjectContext } from "./record-details.js";
import { createRecordEditor } from "./record-editor.js";
import { createJvTable } from "./jv-table.js";
import { readableGroundingError, stepProblems } from "./process-templates.js";
import { readableStabilityError, stabilityProblems } from "./stability-form.js";
import {
  JV_TABLE, annotationNextStep, annotationProgress, applyStaticLabels, nextActions, nextRecordKind,
  rememberMode, savedMode, textFor,
} from "./workflow-mode.js";
import { fillMaterialDatalists } from "./material-suggestions.js";
import { createFinalizationQueue } from "/adjudication.js";
import { schemaCompatibilityMessage, reviewProgress, recordEvidenceSection, sortByType } from "/review-state.js";

const $ = (id) => document.getElementById(id);
const REVIEW_TOKEN_KEY = "review-token";
const COLLECTIONS = {
  device_families: "Device families",
  individual_devices: "Individual devices",
  performance_observations: "Performance observations",
  population_statistics: "Population statistics",
  stability_tests: "Stability tests",
};
const FIGURE_CLASSES = {
  jv: "J–V",
  eqe: "EQE / integrated EQE",
  population_statistics: "Population statistics",
  stability: "Stability",
  characterization: "Characterization",
  device_structure: "Device structure",
  other: "Other",
};
const FIGURE_DATA_PRESENTATIONS = {
  no_numeric_data: "No numeric data",
  explicit_numeric_labels: "Explicit printed numbers",
  inset_table: "Inset table",
  plotted_values_only: "Plotted values only",
  mixed: "Mixed",
  uncertain: "Uncertain",
};
const FIGURE_EXTRACTION_FEASIBILITY = {
  straightforward: "Straightforward from printed values",
  partly_straightforward: "Some values are straightforward",
  requires_digitization: "Requires plot digitization",
  not_applicable: "No numeric extraction applicable",
  uncertain: "Uncertain",
};
const FIGURE_SCHEMA_DESTINATIONS = {
  jv: {
    label: "Performance observations → metrics",
    path: "/performance_observations/*/metrics",
    boundary: "Only reported device-performance values belong here; curve samples are not individual schema values.",
  },
  eqe: {
    label: "Performance observations → EQE-related metrics",
    path: "/performance_observations/*/metrics",
    boundary: "Integrated current or another explicitly reported EQE result can populate this section; the spectrum itself does not become a list of values.",
  },
  population_statistics: {
    label: "Population statistics",
    path: "/population_statistics/*",
    boundary: "The panel must report a device-population result, not merely compare a few selected specimens.",
  },
  stability: {
    label: "Stability tests → conditions and checkpoints",
    path: "/stability_tests/*",
    boundary: "Reported aging conditions, checkpoint times, or outcomes belong here; sampled curve points do not.",
  },
  device_structure: {
    label: "Device families → architecture, layers, and absorbers",
    path: "/device_families/*",
    boundary: "The schematic or annotated image must identify a storable part of the photovoltaic device.",
  },
  characterization: {
    label: "Usually outside the extraction schema",
    path: "/device_families/*/layers/*/reported_properties",
    boundary: "Only a clearly reported property tied to a specific device layer or absorber is in scope; characterization relevance alone is not enough.",
  },
  other: {
    label: "No default schema destination",
    path: null,
    boundary: "Mark this relevant only when the panel clearly reports a device, processing, performance, population, or stability fact stored by the schema.",
  },
};
const RECORD_GUIDANCE = {
  device_families: {
    census: "One complete photovoltaic design defined by its layer materials, absorber composition, and topology. A treatment condition, thickness, champion, scan, or mean is not another family when that design is unchanged. Characterization-only films and partial stacks are not device families.",
    review: "Check that this is a complete photovoltaic device design and that its shared stack, composition, and architecture are correct. Specimen-specific processing and performance belong in linked records.",
  },
  individual_devices: {
    census: "One particular measured specimen that the paper distinguishes, such as a champion, representative, or certified cell. Multiple measurements of the same cell are not additional devices.",
    review: "Check that this is a distinct specimen, that its family link and champion or selection status are supported, and that its treatment context and specimen-specific properties are correct.",
  },
  performance_observations: {
    census: "One measurement protocol on one device. Forward and reverse scans, stabilized output, and certification are separate observations—not separate devices.",
    review: "Check the linked device, measurement type, scan direction, measurement conditions, and each reported metric shown below.",
  },
  population_statistics: {
    census: "One reported aggregate over multiple devices, such as a mean, median, range, or distribution. Do not count it as an individual device.",
    review: "Check the family, cohort treatments, statistic and error-bar types, sample size, measurement conditions, and every aggregate metric. Do not accept a champion value as a population statistic.",
  },
  stability_tests: {
    census: "One aging experiment on a stated specimen or device group. Its checkpoints and multiple reported outcomes remain inside that test.",
    review: "Check what specimen was aged, how confidently it links to a device or family, all test-wide conditions, and every checkpoint's time, local conditions, and outcomes.",
  },
};
const JV_TABLE_TIP = "All reported results of one measured device, one row per measurement: reverse and forward scan, stabilized output, certified, EQE current. The device can be added in the same table. Averages over several cells are population statistics; measurement conditions are added afterwards by editing the saved observation.";
const DECISION_GUIDANCE = {
  verified: "All fields match the source",
  uncertain: "Cannot verify from the source",
  needs_correction: "One or more fields need correction",
};
const QUALITY_GATES = [
  "Main-paper device designs and experimental variants checked",
  "Supporting-information device designs and experimental variants checked",
  "Champion and representative devices kept distinct",
  "Individual observations and population statistics kept distinct",
  "Scan directions and stabilized measurements kept distinct",
  "Composition, layer stack, and processing details checked",
  "Stability specimens, conditions, and checkpoints checked",
  "Every retained reported value has source evidence",
  "Remaining uncertainty recorded without inventing a value",
];
const COMPOSITION_STATUS_TEXT = {
  accepted: {
    label: "Passed automated checks",
    explanation: "The proposed A/B/X assignment is internally consistent with the extracted formula. It still requires human comparison with the source.",
  },
  needs_review: {
    label: "Manual check needed",
    explanation: "Automated checks found an incomplete or ambiguous A/B/X assignment. Compare it with the source or leave the interpretation unresolved.",
  },
  rejected: {
    label: "Not usable downstream",
    explanation: "The proposed A/B/X assignment failed automated checks and will not be used for export.",
  },
};
const REPAIR_STATUS_TEXT = {
  accepted: "The targeted text reread proposed changes that passed automated validation and are included in this draft; they are not yet human-verified.",
  rejected: "The targeted text reread proposed changes, but they failed automated validation and were not included.",
  no_change: "The targeted text reread completed without changing the draft.",
  not_needed: "The automated audit found no targeted text reread to perform.",
  failed: "The targeted text reread failed; no repair result was applied.",
};
const SPLIT_LABELS = {
  dev: "Current review",
  calibration: "Legacy calibration",
  test: "Held-out test",
};
const api = createApiClient({
  getToken: async () => localStorage.getItem(REVIEW_TOKEN_KEY) || await state.clerk?.session?.getToken() || null,
});
const reviewSession = createReviewSession(api);
const state = {
  get split() { return reviewSession.split; },
  get paperId() { return reviewSession.paperId; },
  get bundle() { return reviewSession.bundle; },
  get pendingAction() { return reviewSession.pendingAction; },
  papers: [], user: null,
  page: 1, pageCount: 1, source: "main", tab: "inventory",
  queueIndex: 0, queueKey: null, evidenceCache: new Map(), annotations: null,
  studySchema: null, activeCitation: null, pdfRequest: 0, pdfAbortController: null,
  pdfObjectUrl: null, pdfDisplayed: null, censusDraft: null, editingCensus: false, loadingPaperId: null,
  annotationView: "current", authMode: "local", clerk: null,
  figureCensusProposals: {}, figureProposalPromises: new Map(),
  figureQueueIndex: 0, figureReviewFilter: "unreviewed", censusDirty: false,
  figurePanelRequest: 0, figurePanelAbortController: null, figurePanelObjectUrl: null,
  mode: "review", lastAddedKind: null, nextStep: null,
};

const LAPTOP_LAYOUT = "(max-width: 1400px)";
const PDF_VIEW_VERSION = 2;

function setPaperListOpen(open, remember = true) {
  document.querySelector("main").classList.toggle("paper-list-hidden", !open);
  const button = $("toggle-paper-list");
  button.setAttribute("aria-expanded", String(open));
  button.setAttribute("aria-label", open ? "Hide paper list" : "Show paper list");
  button.title = open ? "Hide paper list" : "Show paper list";
  button.textContent = "Papers";
  if (remember) sessionStorage.setItem("perla-paper-list-open", String(open));
}

function setWorkspaceView(view, remember = true) {
  if (!["split", "paper", "review"].includes(view)) return;
  document.querySelector(".workspace-grid").dataset.view = view;
  document.querySelectorAll("[data-workspace-view]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.workspaceView === view));
  });
  if (remember) sessionStorage.setItem("perla-workspace-view", view);
}

function initializeWorkspaceLayout() {
  const savedPaperList = sessionStorage.getItem("perla-paper-list-open");
  const paperListOpen = savedPaperList == null
    ? !window.matchMedia(LAPTOP_LAYOUT).matches
    : savedPaperList === "true";
  setPaperListOpen(paperListOpen, false);
  setWorkspaceView(sessionStorage.getItem("perla-workspace-view") || "split", false);
}

const annotating = () => state.mode === "annotate";
const modeText = () => textFor(state.mode);
const decisionText = decision => (annotating() ? modeText().decisionLabels[decision] : DECISION_GUIDANCE[decision]);

/** Switch between annotating and reviewing; nothing saved and no open draft is affected. */
function setWorkflowMode(mode) {
  state.mode = mode;
  state.nextStep = null;
  state.queueIndex = 0;
  $("record-status-filter").value = annotating() ? "all" : "remaining";
  $("record-kind-filter").value = "all";
  applyStaticLabels(document, mode);
  document.querySelector(".add-record-menu").open = annotating() && state.bundle.summary.record_count === 0;
  $("annotation-guidance").open = state.bundle.summary.record_count === 0;
  if (annotating()) chooseNextKind();
  recordEditor.relabel();
}

function chooseNextKind() {
  $("new-record-kind").value = nextRecordKind(state.bundle.ground_truth, state.lastAddedKind);
}

function presentRequestError(error) {
  if (error.code === "review_revision_conflict") showRevisionConflictActions();
  return error;
}

async function request(url, options = {}) {
  try { return await api.request(url, options); }
  catch (error) { throw presentRequestError(error); }
}

async function requestWithRetry(url, options = {}, attempts = 2) {
  try { return await api.requestWithRetry(url, options, attempts); }
  catch (error) { throw presentRequestError(error); }
}

async function loadPdfPage(url, signal) {
  const { blob, pageCount } = await requestWithRetry(url, { responseType: "pdfPage", signal });
  const objectUrl = URL.createObjectURL(blob);
  const preview = new Image();
  try {
    preview.src = objectUrl;
    await preview.decode();
    return { objectUrl, pageCount };
  } catch (error) {
    URL.revokeObjectURL(objectUrl);
    throw error;
  }
}

async function loadAuthenticatedImage(image, status, url) {
  state.figurePanelAbortController?.abort();
  if (state.figurePanelObjectUrl) URL.revokeObjectURL(state.figurePanelObjectUrl);
  state.figurePanelObjectUrl = null;
  const controller = new AbortController();
  state.figurePanelAbortController = controller;
  const requestId = ++state.figurePanelRequest;
  status.textContent = "Loading figure crop…";
  status.classList.remove("error");
  let objectUrl = null;
  try {
    const blob = await requestWithRetry(url, {
      responseType: "blob",
      signal: controller.signal,
    });
    objectUrl = URL.createObjectURL(blob);
    image.src = objectUrl;
    await image.decode();
    if (requestId !== state.figurePanelRequest || !image.isConnected) {
      URL.revokeObjectURL(objectUrl);
      return;
    }
    state.figurePanelObjectUrl = objectUrl;
    status.textContent = "Localized crop from the main paper";
  } catch (error) {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    if (error.name === "AbortError") return;
    image.removeAttribute("src");
    status.textContent = `Crop unavailable: ${error.message}. Use “Show figure in paper” below.`;
    status.classList.add("error");
  }
}

function element(tag, options = {}, children = []) {
  const result = document.createElement(tag);
  if (options.className) result.className = options.className;
  if (options.text != null) result.textContent = String(options.text);
  Object.assign(result, options.properties || {});
  Object.assign(result.dataset, options.dataset || {});
  for (const [name, value] of Object.entries(options.attributes || {})) result.setAttribute(name, value);
  for (const [name, listener] of Object.entries(options.events || {})) result.addEventListener(name, listener);
  result.append(...children.filter((child) => child != null));
  return result;
}

function pointerPart(value) { return String(value).replaceAll("~", "~0").replaceAll("/", "~1"); }
function entityId(kind, item, index) {
  const identifier = state.bundle.summary.record_identifiers[kind];
  return item[identifier] || `${kind} ${index + 1}`;
}
function recordKey(kind, item, index) { return `${kind}:${entityId(kind, item, index)}`; }
function recordDecision(kind, item, index) {
  return state.bundle.summary.record_decisions?.[state.user.id]?.[recordKey(kind, item, index)] || "";
}
function entityTitle(kind, item, index) { return item.label || item.specimen_label || entityId(kind, item, index); }
function metrics(item) { return (item.metrics || item.reported_properties || item.conditions || []).map((value) => `${value.name}: ${value.raw_value}`).slice(0, 5).join(" · "); }
function layerLabel(layer) {
  const form = layer.material_form && layer.material_form !== "not_reported"
    ? humanLabel(layer.material_form)
    : null;
  const constituents = (layer.constituents || []).map((item) => item.name).join(" + ");
  return [layer.material, form, constituents && constituents !== layer.material ? constituents : null]
    .filter(Boolean).join(" · ");
}
function entityDetail(kind, item) {
  if (kind === "device_families") return (item.layers || []).map(layerLabel).join(" / ") || item.full_stack_raw || item.variant;
  if (kind === "individual_devices") return metrics(item) || `${item.champion_status === "yes" ? "Champion · " : ""}${item.variant || "variant not reported"}`;
  if (kind === "stability_tests") {
    const conditionCount = (item.conditions || []).length;
    const checkpoints = item.checkpoints || [];
    const outcomeCount = checkpoints.reduce((count, checkpoint) => count + (checkpoint.outcomes || []).length, 0);
    return `${conditionCount} test-wide condition${conditionCount === 1 ? "" : "s"} · ${checkpoints.length} checkpoint${checkpoints.length === 1 ? "" : "s"} · ${outcomeCount} outcome${outcomeCount === 1 ? "" : "s"}`;
  }
  return metrics(item) || item.statistic_type || item.measurement_type || item.link_status || "";
}

function compositionProposal(family, absorber) {
  const familyIdentifier = state.bundle.summary.record_identifiers.device_families;
  const results = state.bundle.manifest.quality_artifacts?.enrichment?.composition_results || [];
  return results.find((result) => result.proposal?.absorber_id === absorber.absorber_id)
    || ((family.absorbers || []).length === 1
      ? results.find((result) => !result.proposal?.absorber_id && result.proposal?.[familyIdentifier] === family[familyIdentifier])
      : null);
}

function sourceComposition(absorber) {
  const formula = absorber.formula?.raw_value || "Formula not reported";
  const constituents = (absorber.constituents || []).map((constituent) => {
    const amount = constituent.amount?.raw_value;
    return amount ? `${constituent.name} (${amount})` : constituent.name;
  });
  return [element("strong", { text: formula }), ...(constituents.length ? [element("p", { text: `Reported constituents: ${constituents.join(" · ")}` })] : [])];
}

function interpretedComposition(result) {
  if (!result) return [element("p", { className: "muted", text: "No A/B/X-site proposal was supplied." })];
  const status = COMPOSITION_STATUS_TEXT[result.status] || {
    label: humanLabel(result.status),
    explanation: "This automated interpretation has an unknown status and requires manual review.",
  };
  const bySite = (result.proposal.ions || []).reduce((groups, ion) => {
    (groups[ion.site] ||= []).push(ion);
    return groups;
  }, {});
  const sites = ["A", "B", "X"].map((site) => {
    const ions = (bySite[site] || []).map((ion) => `${ion.abbreviation}${ion.coefficient === "1" ? "" : ion.coefficient}`);
    return `${site}: ${ions.length ? ions.join(" + ") : "—"}`;
  });
  return [
    element("span", { className: `proposal-status ${result.status}`, text: status.label, attributes: { title: status.explanation } }),
    element("p", { className: "proposal-explanation", text: status.explanation }),
    element("p", { text: sites.join(" · ") }),
    ...((result.issues || []).length ? [element("p", { className: "proposal-issues", text: result.issues.join(" · ") })] : []),
  ];
}

function compositionComparison(family) {
  const absorbers = family.absorbers || [];
  if (!absorbers.length) return element("p", { className: "muted", text: "No absorber composition was extracted." });
  return element("div", {}, absorbers.map((absorber) => {
    const result = compositionProposal(family, absorber);
    const scope = [absorber.label, absorber.layer_id].filter(Boolean).join(" · ");
    return element("section", { className: "composition-comparison" }, [
      element("div", {}, [element("span", { className: "eyebrow", text: `Source-reported composition${scope ? ` · ${scope}` : ""}` }), ...sourceComposition(absorber)]),
      element("div", {}, [element("span", { className: "eyebrow", text: "Proposed site interpretation" }), ...interpretedComposition(result)]),
    ]);
  }));
}

async function loadSession() {
  const payload = await request("/api/session");
  state.user = payload.user;
  $("reviewer").textContent = payload.user.name;
  $("download-all-feedback").hidden = false;
  $("open-finalization").hidden = !payload.user.can_finalize;
}

function loadScript(src, attributes = {}) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    Object.entries(attributes).forEach(([name, value]) => script.setAttribute(name, value));
    script.addEventListener("load", resolve, { once: true });
    script.addEventListener("error", () => reject(new Error("The sign-in service could not be loaded.")), { once: true });
    document.head.append(script);
  });
}

function internalSignInEnabled() {
  return state.authMode === "internal" || state.authMode === "internal_or_clerk";
}

function clerkSignInEnabled() {
  return state.authMode === "clerk" || state.authMode === "internal_or_clerk";
}

function showInternalSignIn() {
  $("internal-sign-in").hidden = !internalSignInEnabled();
  $("clerk-sign-in").hidden = true;
  $("use-email-sign-in").hidden = !clerkSignInEnabled();
  $("use-project-password").hidden = true;
  $("auth-help").textContent = "Use the review password provided by the project team.";
}

function showClerkSignIn() {
  $("internal-sign-in").hidden = true;
  $("clerk-sign-in").hidden = false;
  $("use-email-sign-in").hidden = true;
  $("use-project-password").hidden = !internalSignInEnabled();
  $("auth-help").textContent = "Sign in with your email account. Choose Forgot password in the form to receive a recovery code.";
}

function showSignIn(message = "") {
  $("workbench").hidden = true;
  $("auth-gate").hidden = false;
  $("login-status").textContent = message;
  if (internalSignInEnabled()) showInternalSignIn();
  else if (clerkSignInEnabled()) showClerkSignIn();
}

function showWorkbench() {
  $("auth-gate").hidden = true;
  $("workbench").hidden = false;
  $("sign-out").hidden = !localStorage.getItem(REVIEW_TOKEN_KEY);
}

async function initializeAuthentication() {
  const response = await fetch("/api/auth/config");
  if (!response.ok) throw new Error("The sign-in service is temporarily unavailable.");
  const config = await response.json();
  state.authMode = config.enabled ? config.mode : "local";
  if (state.authMode === "internal") {
    if (!localStorage.getItem(REVIEW_TOKEN_KEY)) {
      showSignIn();
      return false;
    }
    return true;
  }
  if (state.authMode === "internal_or_clerk" && localStorage.getItem(REVIEW_TOKEN_KEY)) return true;
  if (state.authMode === "internal_or_clerk") showSignIn();
  if (clerkSignInEnabled()) {
    await loadScript(`${config.frontend_api}/npm/@clerk/ui@1/dist/ui.browser.js`, { crossorigin: "anonymous" });
    await loadScript(`${config.frontend_api}/npm/@clerk/clerk-js@6/dist/clerk.browser.js`, {
      crossorigin: "anonymous", "data-clerk-publishable-key": config.publishable_key,
    });
    await window.Clerk.load({
      ui: { ClerkUI: window.__internal_ClerkUICtor },
      appearance: {
        options: { elevation: "flush", socialButtonsPlacement: "bottom" },
        variables: {
          colorPrimary: "#176b52",
          colorForeground: "#17201d",
          colorMutedForeground: "#66716d",
          colorBackground: "#ffffff",
          borderRadius: "0.5rem",
          fontFamily: "Inter, ui-sans-serif, system-ui, sans-serif",
        },
      },
    });
    state.clerk = window.Clerk;
    if (!state.clerk.isSignedIn) {
      if (state.authMode === "clerk") showSignIn();
      state.clerk.mountSignIn($("clerk-sign-in"));
      return false;
    }
    state.clerk.mountUserButton($("clerk-user-button"));
  }
  return true;
}

async function loadStudySchema() {
  const schema = await api.schema();
  if (!schema?.properties || !schema?.$defs) throw new Error("The server returned an incomplete study schema.");
  state.studySchema = schema;
  return schema;
}

async function ensureStudySchema() {
  return state.studySchema || loadStudySchema();
}

function paperCacheKey() { return `perla-paper-list:${state.split}`; }

function savePaperCache() {
  try { localStorage.setItem(paperCacheKey(), JSON.stringify(state.papers)); }
  catch (error) { console.warn("Could not cache the paper list", error); }
}

async function loadFigureCensusProposal(paperId) {
  if (Object.hasOwn(state.figureCensusProposals, paperId)) return;
  try {
    const payload = await request(`/api/figure-census-proposal/${encodeURIComponent(paperId)}`);
    state.figureCensusProposals[paperId] = payload.proposal || null;
  } catch {
    state.figureProposalPromises.delete(paperId);
  }
}

function ensureFigureCensusProposal(paperId) {
  if (!state.figureProposalPromises.has(paperId)) {
    state.figureProposalPromises.set(paperId, loadFigureCensusProposal(paperId));
  }
  return state.figureProposalPromises.get(paperId);
}

async function loadPapers() {
  const status = $("paper-load-status");
  if (!state.paperId) setPaperListOpen(true, false);
  status.hidden = false;
  status.textContent = "Loading papers…";
  if (!state.papers.length) {
    try {
      state.papers = JSON.parse(localStorage.getItem(paperCacheKey()) || "[]");
      if (state.papers.length) renderPapers();
    } catch { localStorage.removeItem(paperCacheKey()); }
  }
  try {
    const payload = await request(`/api/papers?split=${encodeURIComponent(state.split)}`);
    const known = new Map(state.papers.map((paper) => [paper.id, paper]));
    state.papers = payload.papers.map((paper) => {
      const cached = known.get(paper.id);
      return cached?.revision === paper.revision ? { ...cached, ...paper } : paper;
    });
    savePaperCache();
    renderPapers();
    status.hidden = true;
  } catch (error) {
    if (!state.papers.length) throw error;
    status.textContent = "Showing the saved paper list while the latest list reconnects.";
  }
}

function renderPapers() {
  const query = $("paper-filter").value.toLowerCase();
  const papers = state.papers.filter((paper) => paper.id.toLowerCase().includes(query));
  $("paper-count").textContent = papers.length;
  const cards = papers.map((paper) => {
    const completed = paper.completed_stages ? Object.keys(paper.completed_stages) : [];
    const hasCounts = Number.isInteger(paper.device_families)
      && Number.isInteger(paper.individual_devices)
      && Number.isInteger(paper.performance_observations);
    const loading = paper.id === state.loadingPaperId;
    return element("button", {
      className: `paper-card ${paper.id === state.paperId ? "selected" : ""} ${loading ? "loading" : ""}`,
      properties: { disabled: loading },
      attributes: loading ? { "aria-busy": "true" } : {},
      events: { click: () => selectPaper(paper.id) },
    }, [
      element("strong", { text: paper.id }),
      element("span", { text: hasCounts
        ? `${paper.device_families} families · ${paper.individual_devices} individual devices · ${paper.performance_observations} observations`
        : "Open to inspect extracted records" }),
      element("span", { text: loading
        ? "Loading review…"
        : `${paper.completed_stages ? `${completed.length}/4 review stages · ` : ""}revision ${paper.revision}` }),
    ]);
  });
  $("paper-list").replaceChildren(...(cards.length ? cards : [element("p", { className: "muted", text: "No imported papers in this split." })]));
}

/** The record editor is not modal, so leaving the paper must not silently drop unsaved work. */
function leaveRecordEditor() {
  if ($("record-dialog").open) {
    if (recordEditor.changed && !window.confirm("Discard your unsaved changes to this record?")) return false;
    $("record-dialog").close();
  }
  if ($("jv-dialog").open) {
    if (jvTable.changed && !window.confirm("Discard the J-V rows you have not saved?")) return false;
    $("jv-dialog").close();
  }
  return true;
}

async function selectPaper(paperId) {
  if (state.loadingPaperId) return;
  if (!leaveRecordEditor()) return;
  state.loadingPaperId = paperId;
  renderPapers();
  if (state.bundle) setStatus(`Loading ${paperId}…`);
  else {
    $("empty-title").textContent = "Loading paper…";
    $("empty-message").textContent = "Fetching the review records. The paper will appear as soon as they are ready.";
  }
  let bundle;
  try {
    [bundle] = await Promise.all([
      api.paper(state.split, paperId),
      ensureFigureCensusProposal(paperId),
    ]);
  } catch (error) {
    if (state.bundle) setStatus(`Could not open ${paperId}: ${error.message}`, true);
    else {
      $("empty-title").textContent = "Could not open this paper";
      $("empty-message").textContent = error.message;
      $("empty-state").hidden = false;
    }
    return;
  } finally {
    state.loadingPaperId = null;
    renderPapers();
  }
  reviewSession.select(paperId, bundle);
  state.queueIndex = 0;
  state.queueKey = null;
  state.evidenceCache.clear();
  state.activeCitation = null;
  state.censusDraft = null;
  state.editingCensus = false;
  state.figureQueueIndex = 0;
  state.figureReviewFilter = "unreviewed";
  state.censusDirty = false;
  state.figurePanelAbortController?.abort();
  state.figurePanelAbortController = null;
  state.figurePanelRequest += 1;
  if (state.figurePanelObjectUrl) URL.revokeObjectURL(state.figurePanelObjectUrl);
  state.figurePanelObjectUrl = null;
  if (state.pdfObjectUrl) URL.revokeObjectURL(state.pdfObjectUrl);
  state.pdfObjectUrl = null;
  state.pdfDisplayed = null;
  $("pdf-page").removeAttribute("src");
  state.source = state.bundle.sources.includes("main") ? "main" : state.bundle.sources[0];
  state.page = 1;
  $("empty-state").hidden = true;
  $("workspace").hidden = false;
  state.lastAddedKind = null;
  setWorkflowMode(savedMode(localStorage, state.split, paperId, bundle));
  renderStudy();
  if (window.matchMedia(LAPTOP_LAYOUT).matches) setPaperListOpen(false, false);
  savePaperCache();
  try { await renderPdf(); }
  catch (error) { setStatus(`The records are ready, but the PDF page did not load: ${error.message}`, true); }
}

function hasAudit() { return Boolean(state.bundle?.summary.inventory_audits?.[state.user.id]); }

function renderStudy() {
  const truth = state.bundle.ground_truth;
  const paper = state.papers.find((candidate) => candidate.id === state.paperId);
  if (paper) Object.assign(paper, state.bundle.summary, { revision: state.bundle.revision });
  renderPapers();
  $("paper-split").textContent = SPLIT_LABELS[state.split] || state.split;
  $("paper-title").textContent = truth.paper.title || state.paperId;
  $("paper-doi").textContent = truth.paper.doi || "DOI not reported";
  $("revision").textContent = `Version ${state.bundle.revision}`;
  const compatibility = state.bundle.schema_compatibility;
  const compatibilityNotice = $("schema-compatibility");
  compatibilityNotice.textContent = schemaCompatibilityMessage(compatibility);
  compatibilityNotice.hidden = !compatibilityNotice.textContent;
  $("pdf-source").replaceChildren(...state.bundle.sources.map((source) => element("option", {
    text: source === "main" ? "Main paper" : "Supporting information (SI)",
    properties: { value: source, selected: source === state.source },
  })));
  $("download-main-pdf").hidden = !state.bundle.sources.includes("main");
  $("download-supplement-pdf").hidden = !state.bundle.sources.includes("supplement");
  $("census-form").hidden = hasAudit() && !state.editingCensus;
  $("inventory-revealed").hidden = !hasAudit();
  renderInventoryForm();
  renderReviewQueue();
  if (hasAudit()) {
    renderInventoryComparison();
    renderQualityArtifacts();
  }
  renderStageControls();
  renderPendingAction();
  renderQualityGates();
  renderHistory();
}

function renderQualityArtifacts() {
  const artifacts = state.bundle.manifest.quality_artifacts || {};
  const coverage = artifacts.coverage_audit;
  const refinement = artifacts.refinement_audit;
  const repair = artifacts.targeted_repair;
  const sections = [];
  if (coverage?.counts) {
    sections.push(element("p", {
      className: "callout",
      text: `Extractor recall audit: ${coverage.counts.covered || 0} covered · ${coverage.counts.possible_match || 0} possible · ${coverage.counts.unmatched || 0} unmatched inventory candidates.`,
    }));
  }
  const changes = refinement?.collections || {};
  const changed = Object.entries(changes).flatMap(([kind, value]) => {
    const count = (value.added_ids || []).length + (value.removed_ids || []).length + (value.changed_ids || []).length;
    return count ? [`${COLLECTIONS[kind] || kind}: ${count}`] : [];
  });
  if (changed.length) {
    sections.push(element("p", {
      className: "callout",
      text: `Final record check changed the current draft (${changed.join(" · ")}). Compare these records with their evidence; a change is a review priority, not a correctness claim.`,
    }));
  }
  if (repair?.status) {
    const itemCount = repair.worklist?.items?.length || 0;
    sections.push(element("p", {
      className: "callout",
      text: `${REPAIR_STATUS_TEXT[repair.status] || `Targeted text reread status: ${humanLabel(repair.status)}.`} ${itemCount} audit item${itemCount === 1 ? "" : "s"} prompted this step.`,
    }));
  }
  $("quality-artifacts").replaceChildren(...sections);
}

function proposalPanelId(panel, index) {
  return panel.proposal_panel_id || [
    panel.image_sha256 || panel.caption_block_id || "proposal",
    panel.figure_number || "figure",
    panel.panel_label || "panel",
    index,
  ].join(":").slice(0, 200);
}

function normalizeFigurePanels(panels, fromProposal = false) {
  return (panels || []).map((panel, index) => {
    const reviewStatus = panel.review_status || (fromProposal ? "unreviewed" : "legacy_unspecified");
    return {
      ...structuredClone(panel),
      proposal_panel_id: panel.proposal_panel_id || (fromProposal ? proposalPanelId(panel, index) : null),
      review_status: reviewStatus,
      schema_relevant: reviewStatus === "unreviewed" ? conservativeFigureRelevance(panel) : Boolean(panel.schema_relevant),
    };
  });
}

function conservativeFigureRelevance(panel) {
  // Keep this rule aligned with figure_labels.conservative_schema_relevance.
  if (panel.figure_class === "device_structure") return true;
  const schemaResultClasses = new Set(["jv", "eqe", "population_statistics", "stability"]);
  const directlyReported = new Set(["explicit_numeric_labels", "inset_table", "mixed"]);
  return schemaResultClasses.has(panel.figure_class) && directlyReported.has(panel.data_presentation);
}

function renderFigureSchemaDestination(figureClass) {
  const destination = FIGURE_SCHEMA_DESTINATIONS[figureClass] || FIGURE_SCHEMA_DESTINATIONS.other;
  return element("aside", { className: "figure-schema-destination" }, [
    element("span", { className: "eyebrow", text: "Where this maps in the schema" }),
    element("strong", { text: destination.label }),
    ...(destination.path ? [element("code", { text: destination.path })] : []),
    element("p", { text: destination.boundary }),
  ]);
}

function censusDraftKey() {
  return `perla-census-draft:${state.user.id}:${state.split}:${state.paperId}`;
}

function censusDraftSource() {
  return state.bundle.manifest?.seed_sha256 || `revision:${state.bundle.revision}`;
}

function mergeNewProposalPanels(draft) {
  const savedPanels = draft?.main_text_figure_census?.panels;
  const proposedPanels = state.figureCensusProposals[state.paperId]?.panels;
  if (!Array.isArray(savedPanels) || !Array.isArray(proposedPanels)) return draft;
  const identities = new Set(savedPanels.flatMap((panel) => [
    panel.proposal_panel_id ? `id:${panel.proposal_panel_id}` : null,
    `label:${String(panel.figure_number).toLowerCase()}:${String(panel.panel_label || "").toLowerCase()}`,
  ].filter(Boolean)));
  for (const panel of normalizeFigurePanels(proposedPanels, true)) {
    const labelIdentity = `label:${String(panel.figure_number).toLowerCase()}:${String(panel.panel_label || "").toLowerCase()}`;
    if (identities.has(`id:${panel.proposal_panel_id}`) || identities.has(labelIdentity)) continue;
    savedPanels.push(panel);
    identities.add(`id:${panel.proposal_panel_id}`);
    identities.add(labelIdentity);
  }
  return draft;
}

function restoreLocalCensusDraft() {
  try {
    const saved = JSON.parse(localStorage.getItem(censusDraftKey()) || "null");
    if (saved?.source !== censusDraftSource() || !saved?.draft) return null;
    state.censusDirty = true;
    return mergeNewProposalPanels(structuredClone(saved.draft));
  } catch {
    try { localStorage.removeItem(censusDraftKey()); } catch { /* Storage is optional. */ }
    return null;
  }
}

function persistLocalCensusDraft() {
  if (!state.censusDraft) return;
  try {
    localStorage.setItem(censusDraftKey(), JSON.stringify({
      source: censusDraftSource(),
      draft: state.censusDraft,
    }));
    $("figure-draft-status").textContent = "Draft saved in this browser.";
  } catch {
    $("figure-draft-status").textContent = "This browser could not save the draft. Save this step before leaving.";
  }
}

function clearLocalCensusDraft() {
  try { localStorage.removeItem(censusDraftKey()); } catch { /* The server copy is saved. */ }
  state.censusDirty = false;
}

function savedCensusDraft() {
  const localDraft = restoreLocalCensusDraft();
  if (localDraft) return localDraft;
  const audit = state.bundle?.summary.inventory_audits?.[state.user.id];
  const proposal = state.figureCensusProposals[state.paperId];
  if (audit) {
    const figureCensus = structuredClone(audit.main_text_figure_census || {});
    if (!figureCensus.panels?.length && proposal?.panels?.length) {
      figureCensus.panels = normalizeFigurePanels(proposal.panels, true);
    } else {
      figureCensus.panels = normalizeFigurePanels(figureCensus.panels);
    }
    return {
      expected_counts: structuredClone(audit.expected_counts || {}),
      coverage: structuredClone(audit.coverage || {}),
      main_text_figure_census: figureCensus,
      missing_or_ambiguous: audit.missing_or_ambiguous || "",
    };
  }
  return {
    expected_counts: {},
    coverage: {},
    main_text_figure_census: proposal ? {
      figures_reviewed: 0,
      schema_relevant_figures: 0,
      figure_only_records: 0,
      figure_only_atomic_values: 0,
      panels: normalizeFigurePanels(proposal.panels, true),
      notes: "",
    } : {},
    missing_or_ambiguous: "",
  };
}

function emptyFigurePanel() {
  return {
    proposal_panel_id: null, review_status: "unreviewed",
    figure_number: "", panel_label: "", page: state.source === "main" ? state.page : null, caption_block_id: null, figure_class: "other",
    description: "", x_axis_label: null, y_axis_label: null,
    data_presentation: "uncertain", extraction_feasibility: "uncertain",
    schema_relevant: false, figure_only_records: 0, figure_only_atomic_values: 0,
  };
}

function figurePanelField(label, field, control) {
  control.dataset.figureField = field;
  return element("label", {}, [element("span", { text: label }), control]);
}

function figurePanelSelect(label, field, value, options) {
  const select = element("select", { properties: { value }, dataset: { figureField: field } },
    Object.entries(options).map(([key, text]) => element("option", { properties: { value: key, selected: key === value }, text })));
  return element("label", {}, [element("span", { text: label }), select]);
}

function proposedFigurePanel(panel) {
  const proposals = state.figureCensusProposals[state.paperId]?.panels || [];
  return proposals.find((candidate, index) =>
    proposalPanelId(candidate, index) === panel.proposal_panel_id) || proposals.find((candidate) =>
    String(candidate.figure_number).toLowerCase() === String(panel.figure_number).toLowerCase()
    && String(candidate.panel_label || "").toLowerCase() === String(panel.panel_label || "").toLowerCase());
}

function renderVisualCandidateEvidence(panel) {
  const proposal = proposedFigurePanel(panel);
  const candidates = proposal?.visual_candidates || [];
  const notes = proposal?.visual_notes || [];
  if (!candidates.length && !notes.length) return null;
  const rows = candidates.map((candidate) => element("li", {}, [
    element("strong", { text: `${candidate.name}: ${candidate.raw_value}` }),
    element("span", {
      text: candidate.text_comparison === "exact_text_match"
        ? "Also found verbatim in extracted text; do not count it as figure-only."
        : "Not found verbatim in extracted text; compare the figure with the paper before counting it.",
    }),
  ]));
  return element("aside", { className: "figure-visual-evidence" }, [
    element("strong", { text: "Values visibly printed in this panel" }),
    ...(rows.length ? [element("ul", {}, rows)] : []),
    ...notes.map((note) => element("p", { text: note })),
  ]);
}

function readFigurePanel(card, reviewStatus = card.dataset.reviewStatus) {
  const value = (name) => card.querySelector(`[data-figure-field="${name}"]`);
  const optionalText = (name) => value(name).value.trim() || null;
  return {
    proposal_panel_id: card.dataset.proposalPanelId || null,
    review_status: reviewStatus,
    figure_number: value("figure_number").value.trim(),
    panel_label: value("panel_label").value.trim(),
    page: value("page").value ? Number(value("page").value) : null,
    caption_block_id: card.dataset.captionBlockId || null,
    figure_class: value("figure_class").value,
    description: value("description").value.trim(),
    x_axis_label: optionalText("x_axis_label"),
    y_axis_label: optionalText("y_axis_label"),
    data_presentation: value("data_presentation").value,
    extraction_feasibility: value("extraction_feasibility").value,
    schema_relevant: value("schema_relevant").checked,
    figure_only_records: Number(value("figure_only_records").value),
    figure_only_atomic_values: Number(value("figure_only_atomic_values").value),
  };
}

function figureCensusTotals(panels) {
  const figureNumbers = new Set(panels.map((panel) => panel.figure_number.trim().toLowerCase()).filter(Boolean));
  const relevantFigures = new Set(panels.filter((panel) => panel.schema_relevant)
    .map((panel) => panel.figure_number.trim().toLowerCase()).filter(Boolean));
  return {
    figures_reviewed: figureNumbers.size,
    schema_relevant_figures: relevantFigures.size,
    figure_only_records: panels.reduce((total, panel) => total + panel.figure_only_records, 0),
    figure_only_atomic_values: panels.reduce((total, panel) => total + panel.figure_only_atomic_values, 0),
  };
}

function renderFigureCensusSummary() {
  const panels = state.censusDraft.main_text_figure_census.panels || [];
  const totals = panels.length ? figureCensusTotals(panels) : state.censusDraft.main_text_figure_census;
  const legacy = !panels.length && !state.censusDraft.main_text_figure_census.panels?.length
    && (totals.figures_reviewed || totals.schema_relevant_figures || totals.figure_only_records || totals.figure_only_atomic_values);
  const proposal = state.figureCensusProposals[state.paperId];
  const savedPanels = state.bundle?.summary.inventory_audits?.[state.user.id]
    ?.main_text_figure_census?.panels;
  const unresolvedCaptions = proposal?.captions_without_region?.length || 0;
  const proposalPrefix = proposal && !savedPanels?.length
    ? `${proposal.proposal_method === "caption_and_figure" ? "Figure-and-caption" : "Caption"}-derived draft—check every entry against the rendered figure. `
    : "";
  const localizationWarning = unresolvedCaptions
    ? `${unresolvedCaptions} numbered figure caption${unresolvedCaptions === 1 ? " has" : "s have"} no automatic image match; add ${unresolvedCaptions === 1 ? "it" : "them"} manually. `
    : "";
  $("figure-census-summary").textContent = proposalPrefix + localizationWarning + (legacy
    ? `Earlier aggregate census: ${totals.figures_reviewed || 0} figures · ${totals.schema_relevant_figures || 0} schema-relevant · ${totals.figure_only_records || 0} figure-only records · ${totals.figure_only_atomic_values || 0} individual field values shown only in figures. Add subfigures to replace it.`
    : `${panels.length} subfigure${panels.length === 1 ? "" : "s"} · ${totals.figures_reviewed || 0} main figure${totals.figures_reviewed === 1 ? "" : "s"} · ${totals.schema_relevant_figures || 0} schema-relevant · ${totals.figure_only_records || 0} figure-only record${totals.figure_only_records === 1 ? "" : "s"} · ${totals.figure_only_atomic_values || 0} individual field value${totals.figure_only_atomic_values === 1 ? "" : "s"} shown only in figures`);
}

function figurePanelNeedsAttention(panel) {
  const proposal = proposedFigurePanel(panel);
  return panel.data_presentation === "uncertain"
    || panel.extraction_feasibility === "uncertain"
    || (proposal?.visual_candidates || []).some((candidate) => candidate.text_comparison !== "exact_text_match");
}

function filteredFigureIndexes() {
  const panels = state.censusDraft.main_text_figure_census.panels || [];
  return panels.flatMap((panel, index) => {
    const matches = state.figureReviewFilter === "all"
      || (state.figureReviewFilter === "unreviewed" && ["unreviewed", "legacy_unspecified"].includes(panel.review_status))
      || (state.figureReviewFilter === "attention" && figurePanelNeedsAttention(panel))
      || (state.figureReviewFilter === "schema_relevant" && panel.schema_relevant);
    return matches ? [index] : [];
  });
}

function checkedFigurePanelCount() {
  return (state.censusDraft.main_text_figure_census.panels || [])
    .filter((panel) => ["confirmed", "corrected"].includes(panel.review_status)).length;
}

function setFigureLossVisibility(card, relevant) {
  const box = card.querySelector(".figure-loss-box");
  if (!box) return;
  box.hidden = !relevant;
  box.querySelectorAll("input").forEach((input) => { input.disabled = !relevant; });
}

function renderFigureReviewToolbar() {
  const panels = state.censusDraft.main_text_figure_census.panels || [];
  const visible = filteredFigureIndexes();
  const position = visible.indexOf(state.figureQueueIndex);
  $("figure-review-toolbar").hidden = !panels.length;
  const queuePosition = position >= 0
    ? `${position + 1} of ${visible.length} shown`
    : visible.length
      ? `editing current · ${visible.length} unchecked remain`
      : "queue complete";
  $("figure-review-progress").textContent = `${checkedFigurePanelCount()} of ${panels.length} checked · ${queuePosition}`;
  $("figure-review-filter").value = state.figureReviewFilter;
  $("previous-figure-panel").disabled = position <= 0;
  $("next-figure-panel").disabled = position < 0 || position >= visible.length - 1;
  if (!state.censusDirty) $("figure-draft-status").textContent = "Changes are kept in this browser until you save this step.";
}

function selectFigurePanel(index) {
  updateCensusDraft();
  state.figureQueueIndex = index;
  renderFigurePanels();
}

function moveFigurePanel(offset) {
  const visible = filteredFigureIndexes();
  const position = visible.indexOf(state.figureQueueIndex);
  const next = visible[position + offset];
  if (next !== undefined) selectFigurePanel(next);
}

function confirmCurrentFigurePanel() {
  const current = state.censusDraft.main_text_figure_census.panels[state.figureQueueIndex];
  if (!current) return;
  const invalid = document.querySelector("[data-figure-panel] :invalid");
  if (invalid) {
    invalid.reportValidity();
    invalid.focus();
    return;
  }
  const status = current.review_status === "corrected" ? "corrected" : "confirmed";
  updateCensusDraft({ panelStatus: status, persist: true });
  const remaining = filteredFigureIndexes();
  if (state.figureReviewFilter === "unreviewed" && !remaining.length) {
    state.figureReviewFilter = "all";
    renderFigurePanels();
    return;
  }
  const next = remaining.find((index) => index > state.figureQueueIndex) ?? remaining[0];
  if (next !== undefined) state.figureQueueIndex = next;
  renderFigurePanels();
}

function renderFigurePanels() {
  const panels = state.censusDraft.main_text_figure_census.panels || [];
  const visible = filteredFigureIndexes();
  if (!visible.includes(state.figureQueueIndex)) state.figureQueueIndex = visible[0] ?? 0;
  const panel = panels[state.figureQueueIndex];
  if (!panel || !visible.length) {
    const message = panels.length
      ? "No subfigures match this filter. Choose All subfigures to revisit checked panels."
      : "No subfigures are listed. Add one when the paper contains a numbered main-text figure.";
    $("figure-panels").replaceChildren(element("p", { className: "figure-review-empty", text: message }));
    renderFigureReviewToolbar();
    renderFigureCensusSummary();
    return;
  }
  const index = state.figureQueueIndex;
    const relevant = element("input", {
      properties: { type: "checkbox", checked: panel.schema_relevant },
      dataset: { figureField: "schema_relevant" },
    });
    const visualEvidence = renderVisualCandidateEvidence(panel);
    const proposal = proposedFigurePanel(panel);
    const previewImage = proposal?.figure_bbox_pdf && panel.proposal_panel_id
      ? element("img", {
        attributes: {
          alt: `Cropped view of Figure ${panel.figure_number}${panel.panel_label || ""}`,
        },
      })
      : null;
    const previewStatus = previewImage
      ? element("figcaption", { text: "Loading figure crop…" })
      : null;
    const preview = previewImage
      ? element("figure", { className: "figure-panel-preview" }, [
        previewImage,
        previewStatus,
      ])
      : null;
    const statusLabel = panel.review_status === "confirmed" ? "Confirmed" : panel.review_status === "corrected" ? "Corrected" : "Unchecked";
    const card = element("section", { className: "figure-panel-card", dataset: { figurePanel: String(index), captionBlockId: panel.caption_block_id || "", proposalPanelId: panel.proposal_panel_id || "", reviewStatus: panel.review_status } }, [
      element("div", { className: "figure-panel-heading" }, [
        element("div", {}, [
          element("strong", { text: `${panel.figure_number ? `Figure ${panel.figure_number}` : "New subfigure"}${panel.panel_label ? panel.panel_label : ""} · ${FIGURE_CLASSES[panel.figure_class]}` }),
          element("span", { text: panel.proposal_panel_id ? "Model suggestion" : "Added by reviewer" }),
        ]),
        element("span", { className: `figure-review-state ${panel.review_status}`, text: statusLabel }),
      ]),
      element("div", { className: "figure-panel-fields" }, [
        ...(preview ? [preview] : []),
        element("div", { className: "figure-panel-grid compact" }, [
          figurePanelField("Main figure number", "figure_number", element("input", { properties: { value: panel.figure_number, required: true, placeholder: "2" } })),
          figurePanelField("Panel label", "panel_label", element("input", { properties: { value: panel.panel_label, placeholder: "a (optional)" } })),
          figurePanelField("PDF page", "page", element("input", { properties: { type: "number", min: "1", value: panel.page ?? "", placeholder: "optional" } })),
          figurePanelSelect("Figure class", "figure_class", panel.figure_class, FIGURE_CLASSES),
        ]),
        figurePanelField("What the panel shows", "description", element("textarea", { properties: { value: panel.description, required: true, rows: 2, placeholder: "Brief scientific description" } })),
        element("details", { className: "figure-panel-details" }, [
          element("summary", { text: "Axes and extraction details" }),
          element("div", { className: "figure-panel-grid" }, [
            figurePanelField("X-axis label", "x_axis_label", element("input", { properties: { value: panel.x_axis_label || "", placeholder: "As printed; optional" } })),
            figurePanelField("Y-axis label", "y_axis_label", element("input", { properties: { value: panel.y_axis_label || "", placeholder: "As printed; optional" } })),
            figurePanelSelect("How numbers are shown", "data_presentation", panel.data_presentation, FIGURE_DATA_PRESENTATIONS),
            figurePanelSelect("Effort needed to extract numbers", "extraction_feasibility", panel.extraction_feasibility, FIGURE_EXTRACTION_FEASIBILITY),
          ]),
        ]),
        renderFigureSchemaDestination(panel.figure_class),
        element("label", { className: "figure-relevance" }, [relevant, element("span", { text: "This panel contributes a storable value or fact" })]),
        element("p", { className: "figure-relevance-help", text: "Check this only when omitting the figure would leave a record or populated field incomplete. Being scientifically relevant to solar cells is not enough." }),
        ...(visualEvidence ? [visualEvidence] : []),
        element("div", { className: "figure-loss-box" }, [
          element("strong", { text: "What would text-only extraction miss here?" }),
          element("p", { text: "Count complete records separately from individual populated fields. A field is one item such as PCE, Voc, layer thickness, or stability duration—not points sampled from a curve." }),
          element("div", { className: "figure-panel-grid compact figure-loss-counts" }, [
            figurePanelField("Complete records shown only here", "figure_only_records", element("input", { properties: { type: "number", min: "0", value: panel.figure_only_records } })),
            figurePanelField("Individual field values shown only here", "figure_only_atomic_values", element("input", { properties: { type: "number", min: "0", value: panel.figure_only_atomic_values } })),
          ]),
        ]),
        ...(panel.page ? [element("button", { properties: { type: "button" }, text: "Show figure in paper", events: { click: () => {
          setWorkspaceView("split");
          navigatePdf("main", panel.page);
        } } })] : []),
        element("button", { className: "primary confirm-figure-panel", properties: { type: "button" }, text: "Confirm and next", events: { click: confirmCurrentFigurePanel } }),
        element("button", { className: "danger-link", properties: { type: "button" }, text: "Remove subfigure", events: { click: () => {
          updateCensusDraft();
          state.censusDraft.main_text_figure_census.panels.splice(index, 1);
          state.censusDirty = true;
          persistLocalCensusDraft();
          renderFigurePanels();
        } } }),
      ]),
    ]);
    card.querySelectorAll("input, textarea, select").forEach((input) => input.addEventListener("input", () => {
      if (input.dataset.figureField === "schema_relevant" && !input.checked) {
        card.querySelector('[data-figure-field="figure_only_records"]').value = 0;
        card.querySelector('[data-figure-field="figure_only_atomic_values"]').value = 0;
      }
      if (input.dataset.figureField === "schema_relevant") setFigureLossVisibility(card, input.checked);
      if (input.dataset.figureField === "figure_class") {
        card.querySelector(".figure-schema-destination").replaceWith(renderFigureSchemaDestination(input.value));
      }
      updateCensusDraft({ panelStatus: "corrected", persist: true });
      card.dataset.reviewStatus = "corrected";
      const badge = card.querySelector(".figure-review-state");
      badge.className = "figure-review-state corrected";
      badge.textContent = "Corrected";
      renderFigureCensusSummary();
      renderFigureReviewToolbar();
    }));
  setFigureLossVisibility(card, relevant.checked);
  $("figure-panels").replaceChildren(card);
  if (previewImage && previewStatus) {
    const url = `/api/figure-panel-image/${encodeURIComponent(state.paperId)}/${encodeURIComponent(panel.proposal_panel_id)}?split=${encodeURIComponent(state.split)}`;
    loadAuthenticatedImage(previewImage, previewStatus, url);
  }
  renderFigureReviewToolbar();
  renderFigureCensusSummary();
}

function updateCensusDraft({ panelStatus = null, persist = false } = {}) {
  if (!document.querySelector("[data-count]")) return;
  const card = document.querySelector("[data-figure-panel]");
  if (card && state.censusDraft.main_text_figure_census.panels[state.figureQueueIndex]) {
    state.censusDraft.main_text_figure_census.panels[state.figureQueueIndex] = readFigurePanel(card, panelStatus || card.dataset.reviewStatus);
  }
  const panels = state.censusDraft.main_text_figure_census.panels || [];
  const previousFigures = state.censusDraft?.main_text_figure_census || {};
  const totals = panels.length ? figureCensusTotals(panels) : {
    figures_reviewed: previousFigures.figures_reviewed || 0,
    schema_relevant_figures: previousFigures.schema_relevant_figures || 0,
    figure_only_records: previousFigures.figure_only_records || 0,
    figure_only_atomic_values: previousFigures.figure_only_atomic_values || 0,
  };
  state.censusDraft = {
    coverage: readCoverage($("reference-coverage")),
    expected_counts: Object.fromEntries([...document.querySelectorAll("[data-count]")].map((input) => [input.dataset.count, Number(input.value)])),
    main_text_figure_census: {
      ...totals,
      panels,
      notes: $("figure-census-notes").value,
    },
    missing_or_ambiguous: $("inventory-notes").value,
  };
  if (persist) {
    state.censusDirty = true;
    persistLocalCensusDraft();
  }
}

function renderInventoryForm() {
  state.censusDraft ||= savedCensusDraft();
  const draft = state.censusDraft;
  const definitions = Object.entries(COLLECTIONS)
    .map(([key, label]) => element("article", {}, [
      element("strong", { text: label }),
      element("p", { text: RECORD_GUIDANCE[key].census }),
    ]));
  $("inventory-definitions").replaceChildren(...definitions);
  const inputs = Object.entries(COLLECTIONS)
    .map(([key, label]) => element("label", {}, [
      element("strong", { text: label }),
      element("span", { text: RECORD_GUIDANCE[key].census }),
      element("input", { properties: { type: "number", min: "0", value: String(draft.expected_counts[key] ?? 0) }, dataset: { count: key } }),
    ]));
  $("inventory-counts").replaceChildren(...inputs);
  renderCoverage($("reference-coverage"), draft.coverage, element,
    () => updateCensusDraft({ persist: true }));
  const figures = draft.main_text_figure_census;
  figures.panels ||= [];
  $("figure-census-notes").value = figures.notes || "";
  $("inventory-notes").value = draft.missing_or_ambiguous;
  renderFigurePanels();
  for (const input of document.querySelectorAll("#inventory-counts input, #figure-census-notes, #inventory-notes")) {
    input.addEventListener("input", () => updateCensusDraft({ persist: true }));
  }
  $("submit-audit").textContent = hasAudit() ? "Update paper & figure check" : "Save paper & figure check";
}

function editSavedCensus() {
  state.censusDraft = savedCensusDraft();
  state.editingCensus = true;
  renderStudy();
  $("census-form").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderInventoryComparison() {
  const audit = state.bundle.summary.inventory_audits[state.user.id];
  const rows = Object.entries(COLLECTIONS).map(([key, label]) => {
    const expected = audit.expected_counts[key] ?? 0;
    const extracted = state.bundle.summary[key] ?? 0;
    const difference = expected === extracted ? "match" : `${extracted - expected > 0 ? "+" : ""}${extracted - expected}`;
    return element("tr", {}, [
      element("td", { text: label }),
      element("td", { text: expected }),
      element("td", { text: extracted }),
      element("td", { className: expected === extracted ? "match" : "difference", text: difference }),
    ]);
  });
  const header = element("tr", {}, ["Record type", "Your census", "Current records", "Difference"].map((label) => element("th", { text: label })));
  const comparison = [
    element("h3", { text: "Saved census versus current records" }),
    element("table", {}, [element("thead", {}, [header]), element("tbody", {}, rows)]),
  ];
  const figures = audit.main_text_figure_census;
  comparison.push(figures
    ? element("section", { className: "figure-census-result" }, [
      element("h4", { text: "Main-text subfigure census" }),
      element("p", { text: `${figures.schema_relevant_figures} of ${figures.figures_reviewed} reviewed figures contained schema-relevant information. A text-only extraction would miss ${figures.figure_only_records} complete record${figures.figure_only_records === 1 ? "" : "s"} and ${figures.figure_only_atomic_values} individual field value${figures.figure_only_atomic_values === 1 ? "" : "s"} reported only in those figures.` }),
      ...((figures.panels || []).length ? [element("div", { className: "saved-figure-panels" }, figures.panels.map((panel) => element("article", {}, [
        element("div", { className: "saved-figure-panel-heading" }, [
          element("strong", { text: `Figure ${panel.figure_number}${panel.panel_label || ""} · ${FIGURE_CLASSES[panel.figure_class] || humanLabel(panel.figure_class)}` }),
          panel.page ? element("button", { properties: { type: "button" }, text: `Show page ${panel.page}`, events: { click: () => navigatePdf("main", panel.page) } }) : null,
        ]),
        element("p", { text: panel.description }),
        element("p", { className: "muted", text: [
          panel.review_status === "confirmed" ? "confirmed by reviewer" : panel.review_status === "corrected" ? "corrected by reviewer" : "review status predates panel tracking",
          panel.page ? `page ${panel.page}` : null,
          panel.x_axis_label ? `x: ${panel.x_axis_label}` : null,
          panel.y_axis_label ? `y: ${panel.y_axis_label}` : null,
          FIGURE_DATA_PRESENTATIONS[panel.data_presentation],
          FIGURE_EXTRACTION_FEASIBILITY[panel.extraction_feasibility],
          FIGURE_SCHEMA_DESTINATIONS[panel.figure_class]?.label,
          panel.schema_relevant ? `${panel.figure_only_records} figure-only records · ${panel.figure_only_atomic_values} individual field values` : "Outside schema",
        ].filter(Boolean).join(" · ") }),
      ])))] : [element("p", { className: "muted", text: "This earlier census contains aggregate totals only. Add subfigures when updating it." })]),
      ...(figures.notes ? [element("p", { className: "callout", text: figures.notes })] : []),
    ])
    : element("p", { className: "callout", text: "This legacy inventory did not record a main-text figure census." }));
  if (audit.missing_or_ambiguous) comparison.push(element("p", { className: "callout", text: audit.missing_or_ambiguous }));
  $("inventory-comparison").replaceChildren(...comparison);
}

/** All records by type; within a type, records of one family or device stay together. */
function recordEntries() {
  const truth = state.bundle.ground_truth;
  const entries = Object.fromEntries(Object.keys(COLLECTIONS).map((kind) => [kind, truth[kind].map((item, index) => ({ kind, item, index }))]));
  const familyField = state.bundle.summary.record_identifiers.device_families;
  const deviceField = state.bundle.summary.record_identifiers.individual_devices;
  const ordered = [];
  const added = new Set();
  const push = (entry) => {
    const key = recordKey(entry.kind, entry.item, entry.index);
    if (!added.has(key)) { ordered.push({ ...entry, key }); added.add(key); }
  };
  for (const family of entries.device_families) {
    push(family);
    entries.population_statistics.filter((entry) => entry.item[familyField] === family.item[familyField]).forEach(push);
    for (const device of entries.individual_devices.filter((entry) => entry.item[familyField] === family.item[familyField])) {
      push(device);
      entries.performance_observations.filter((entry) => entry.item[deviceField] === device.item[deviceField]).forEach(push);
      entries.stability_tests.filter((entry) => entry.item[deviceField] === device.item[deviceField]).forEach(push);
    }
    entries.stability_tests.filter((entry) => !entry.item[deviceField] && entry.item[familyField] === family.item[familyField]).forEach(push);
  }
  for (const device of entries.individual_devices) {
    push(device);
    entries.performance_observations.filter((entry) => entry.item[deviceField] === device.item[deviceField]).forEach(push);
    entries.stability_tests.filter((entry) => entry.item[deviceField] === device.item[deviceField]).forEach(push);
  }
  Object.values(entries).flat().forEach(push);
  return sortByType(ordered, Object.keys(COLLECTIONS));
}

function attentionReasons(entry) {
  const reasons = [];
  const decision = recordDecision(entry.kind, entry.item, entry.index);
  if (decision === "needs_correction") reasons.push({
    label: "You marked this for correction",
    explanation: "You selected Correct fields for this record. Save the correction, remove the unsupported record, or choose another review decision.",
  });
  if (annotating()) return reasons; // the remaining flags describe a model extraction
  const changes = state.bundle.manifest.quality_artifacts?.refinement_audit?.collections?.[entry.kind];
  const identifier = entityId(entry.kind, entry.item, entry.index);
  if (changes?.added_ids?.includes(identifier)) reasons.push({
    label: "Added during the final record check",
    explanation: "This record was absent from the first model draft and added during the final record check. Compare every field with the cited source.",
  });
  if (changes?.changed_ids?.includes(identifier)) reasons.push({
    label: "Revised during the final record check",
    explanation: "The record existed in the first model draft, but one or more fields changed during the final record check. The current values still need human verification.",
  });
  if (entry.kind === "device_families") {
    const results = (entry.item.absorbers || []).map((absorber) => compositionProposal(entry.item, absorber)).filter(Boolean);
    if (results.some((result) => result.status !== "accepted")) reasons.push({
      label: "A/B/X assignment needs checking",
      explanation: "At least one automated perovskite-site interpretation is incomplete, ambiguous, or rejected. Review the source formula and the proposed assignment below.",
    });
  }
  return reasons;
}

function filteredEntries() {
  const kind = $("record-kind-filter").value;
  const status = $("record-status-filter").value;
  return recordEntries().filter((entry) => {
    const decision = recordDecision(entry.kind, entry.item, entry.index);
    if (kind !== "all" && entry.kind !== kind) return false;
    if (status === "remaining") return decision !== "verified" && decision !== "uncertain";
    if (status === "unresolved") return decision !== "verified";
    if (status === "attention") return attentionReasons(entry).length > 0;
    if (status === "all") return true;
    return decision === status;
  });
}

function relatedContext(entry) {
  const truth = state.bundle.ground_truth;
  const familyField = state.bundle.summary.record_identifiers.device_families;
  const deviceField = state.bundle.summary.record_identifiers.individual_devices;
  const find = (kind, value) => value ? truth[kind].find((item) => item[state.bundle.summary.record_identifiers[kind]] === value) : null;
  let device = entry.kind === "individual_devices" ? entry.item : null;
  if (!device && (entry.kind === "performance_observations" || entry.kind === "stability_tests")) device = find("individual_devices", entry.item[deviceField]);
  let family = entry.kind === "device_families" ? entry.item : find("device_families", entry.item[familyField]);
  if (!family && device) family = find("device_families", device[familyField]);
  return { family, device };
}

function recordJsonPath(entry, ...parts) {
  return `/${[entry.kind, entry.index, ...parts].map(pointerPart).join("/")}`;
}

function reportedValueItem(entry, value, path) {
  const normalized = value.value_number == null
    ? "No unambiguous numeric normalization"
    : `Parsed as ${value.value_number}${value.unit ? ` ${value.unit}` : ""}`;
  const citations = value.evidence || [];
  return element("li", { className: "reported-value" }, [
    element("div", {}, [
      element("strong", { text: value.name }),
      element("span", { className: "reported-raw", text: value.raw_value }),
      element("span", { className: "muted", text: normalized }),
      element("code", { className: "json-path", text: recordJsonPath(entry, ...path) }),
    ]),
    citations.length ? element("div", { className: "value-evidence-actions" }, citations.map((citation, index) => element("button", {
      text: citations.length === 1 ? "Show value in paper" : `Show source ${index + 1}`,
      properties: { type: "button" },
      events: { click: () => focusCitation(citation) },
    }))) : null,
  ]);
}

function reportedValueGroup(entry, title, values, path, emptyText = "None reported", indexed = true) {
  return element("section", { className: "reported-value-group" }, [
    element("h5", { text: `${title} (${values.length})` }),
    ...(values.length
      ? [element("ul", {}, values.map((value, index) => reportedValueItem(entry, value, indexed ? [...path, index] : path)))]
      : [element("p", { className: "muted", text: emptyText })]),
  ]);
}

function recordDetailsUI() {
  return {
    element, contextField, humanLabel, reportedValueGroup,
    identifiers: state.bundle.summary.record_identifiers,
  };
}

function renderReviewTarget(entry) {
  return element("section", { className: "review-target" }, [
    element("p", { className: "review-instruction", text: RECORD_GUIDANCE[entry.kind].review }),
    ...renderRecordDetails(entry, recordDetailsUI()),
  ]);
}

function contextField(label, value) {
  return value ? element("div", { className: "context-field" }, [element("span", { text: label }), element("strong", { text: value })]) : null;
}

function renderDeviceContext(entry) {
  const { family, device } = relatedContext(entry);
  if (!family && !device) return element("p", { className: "muted", text: "This record is not linked to a specific device or family." });
  const fields = [
    contextField("Device family", family?.label),
    contextField("Individual device", device?.label),
    contextField("Device status", device ? `${device.champion_status === "yes" ? "Champion" : "Not marked champion"} · ${device.selection_basis.replaceAll("_", " ")}` : null),
    contextField("Device-specific values", (device?.reported_properties || []).map((value) => `${value.name}: ${value.raw_value}`).join(" · ")),
    contextField("Architecture", family?.architecture || (family?.polarity === "not_reported" ? "Not reported" : family?.polarity)),
    contextField("Layer stack", (family?.layers || []).map(layerLabel).join(" / ") || family?.full_stack_raw),
    contextField("Absorbers", (family?.absorbers || []).map((absorber) => absorber.formula?.raw_value || absorber.label).join(" · ")),
  ];
  const primaryDeviceRecord = ["device_families", "individual_devices"].includes(entry.kind);
  return element("details", { className: "device-context", properties: { open: primaryDeviceRecord } }, [
    element("summary", { text: primaryDeviceRecord ? "Device structure and composition" : "Related device context (expand if needed)" }),
    element("div", { className: "context-grid" }, fields),
    device && entry.kind !== "individual_devices" ? renderSubjectContext(
      { kind: "individual_devices", index: state.bundle.ground_truth.individual_devices.indexOf(device), item: device },
      device.subject_context, ["subject_context"], recordDetailsUI(), "Linked specimen treatment",
    ) : null,
    family ? compositionComparison(family) : null,
  ]);
}

function recordReferences(entry) {
  const keys = new Set(state.bundle.summary.record_references?.[entry.key] || []);
  return recordEntries().filter((candidate) => keys.has(candidate.key));
}

function linkedRecordSummary(references) {
  const counts = references.reduce((result, reference) => {
    result[reference.kind] = (result[reference.kind] || 0) + 1;
    return result;
  }, {});
  return Object.entries(counts).map(([kind, count]) => {
    const label = count === 1 ? singularCollection(kind) : COLLECTIONS[kind];
    return `${count} ${label.toLowerCase()}`;
  }).join(" and ");
}

function normalizedCitation(value) {
  let result = "";
  for (const character of String(value || "").normalize("NFKC").replaceAll("−", "-").replaceAll("–", "-").replaceAll("—", "-")) {
    for (const folded of character.toLocaleLowerCase()) {
      if (/[\p{L}\p{N}_.%<>~=+\/-]/u.test(folded)) result += folded;
    }
  }
  return result;
}

function citationLineIndexes(lines, quote) {
  const needle = normalizedCitation(quote);
  if (!needle) return new Set();
  let haystack = "";
  const owners = [];
  lines.forEach((line, index) => {
    const normalized = normalizedCitation(line.text);
    haystack += normalized;
    owners.push(...Array(normalized.length).fill(index));
  });
  const start = haystack.indexOf(needle);
  return start < 0 ? new Set() : new Set(owners.slice(start, start + needle.length));
}

function renderCitationLocation(lines = []) {
  const citation = state.activeCitation;
  const visible = citation && citation.source === state.source && citation.page === state.page;
  $("citation-location").hidden = !visible;
  document.querySelector(".pdf-panel").classList.toggle("citation-active", Boolean(visible));
  if (!visible) return $("pdf-highlights").replaceChildren();
  $("citation-page-label").textContent = `${citation.source === "main" ? "Main paper" : "Supplement"} · page ${citation.page}`;
  $("citation-block-label").textContent = citation.block_id;
  $("citation-location-quote").textContent = citation.quote;
  const indexes = citationLineIndexes(lines, citation.quote);
  const highlights = [...indexes].flatMap((index) => {
    const box = lines[index]?.bbox;
    if (!box || ![box.x, box.y, box.width, box.height].every(Number.isFinite)) return [];
    return [element("span", {
      className: "pdf-highlight",
      attributes: { style: `left:${box.x * 100}%;top:${box.y * 100}%;width:${box.width * 100}%;height:${box.height * 100}%` },
    })];
  });
  $("pdf-highlights").replaceChildren(...highlights);
  $("citation-match-label").textContent = highlights.length
    ? "Matching text highlighted on this page"
    : "Page opened; the exact quote could not be matched to the PDF text layer";
}

function clearCitation() {
  state.activeCitation = null;
  renderCitationLocation();
}

async function navigatePdf(source, page) {
  clearCitation();
  const sourceChanged = source !== state.source;
  state.source = source;
  const requestedPage = Number(page);
  state.page = Number.isFinite(requestedPage)
    ? Math.max(1, sourceChanged ? requestedPage : Math.min(state.pageCount, requestedPage))
    : 1;
  $("pdf-source").value = state.source;
  try {
    if (await renderPdf()) setStatus(`Showing ${state.source === "main" ? "the main paper" : "the supplement"}, page ${state.page}.`);
  }
  catch (error) { setStatus(`Could not render this PDF page: ${error.message}`, true); }
}

async function focusCitation(citation, selectForCorrection = false, scroll = true) {
  if (!citation?.block_id) return setStatus("This record has no evidence block to show.", true);
  try {
    let block = state.evidenceCache.get(citation.block_id);
    if (!block) {
      block = await request(`/api/evidence-block/${state.split}/${encodeURIComponent(state.paperId)}/${encodeURIComponent(citation.block_id)}`);
      state.evidenceCache.set(citation.block_id, block);
    }
    const page = Number(block.page);
    if (!state.bundle.sources.includes(block.source)) throw new Error(`The ${block.source} PDF is not available for this paper.`);
    if (!Number.isInteger(page) || page < 1) throw new Error(`Evidence block ${block.block_id} has no valid PDF page.`);
    state.source = block.source;
    state.page = page;
    state.activeCitation = { block_id: block.block_id, source: block.source, page, quote: citation.quote || block.text };
    $("pdf-source").value = state.source;
    if (selectForCorrection) {
      $("citation-block").value = block.block_id;
      $("citation-quote").value = citation.quote || block.text.slice(0, 1600);
    }
    if (document.querySelector(".workspace-grid").dataset.view === "review") {
      setWorkspaceView(window.matchMedia("(max-width: 920px)").matches ? "paper" : "split", false);
    }
    if (!await renderPdf()) return false;
    if (scroll) {
      const panel = document.querySelector(".pdf-panel");
      panel.scrollTo({ top: 0, behavior: "smooth" });
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
    setStatus(`Showing ${block.block_id} in ${block.source === "main" ? "the main paper" : "the supplement"}, page ${page}.`);
    return true;
  } catch (error) {
    setStatus(`Could not show this citation: ${error.message}`, true);
    return false;
  }
}

function renderRecordEvidence(entry) {
  return recordEvidenceSection(entry.item.evidence, element, focusCitation,
    blockId => state.evidenceCache.get(blockId));
}

function currentEntry() {
  const entries = filteredEntries();
  if (state.queueKey) {
    const preserved = entries.findIndex((entry) => entry.key === state.queueKey);
    if (preserved >= 0) state.queueIndex = preserved;
  }
  state.queueIndex = Math.max(0, Math.min(state.queueIndex, entries.length - 1));
  const entry = entries[state.queueIndex] || null;
  state.queueKey = entry?.key || null;
  return { entries, entry };
}

function renderReviewQueue() {
  if ($("record-kind-filter").options.length === 1) {
    $("record-kind-filter").append(...Object.entries(COLLECTIONS).map(([value, text]) => element("option", { text, properties: { value } })));
  }
  const { entries, entry } = currentEntry();
  const total = state.bundle.summary.record_count;
  const decisions = state.bundle.summary.record_decisions?.[state.user.id] || {};
  const completed = Object.values(decisions).filter((value) => value === "verified" || value === "uncertain").length;
  $("queue-progress").textContent = annotating() ? `${total} record${total === 1 ? "" : "s"} · ${completed} checked or unsure` : `${completed} of ${total} reviewed · ${total - completed} remaining`;
  $("queue-progress-bar").max = Math.max(total, 1);
  $("queue-progress-bar").value = completed;
  $("queue-position").textContent = entries.length ? `${state.queueIndex + 1} / ${entries.length}` : "0 / 0";
  $("previous-record").disabled = state.queueIndex <= 0;
  $("next-record").disabled = state.queueIndex >= entries.length - 1;
  renderNextStep();
  if (!entry && annotating() && total === 0) {
    $("review-queue").replaceChildren(element("div", { className: "empty-queue" }, [
      element("h3", { text: "No records yet" }),
      element("p", { text: "Start with the control device family: its layers, absorber and processing steps." }),
      element("button", { className: "primary", text: "Add the first device family", properties: { type: "button" }, events: { click: () => startRecord("device_families") } }),
    ]));
    return;
  }
  if (!entry) {
    $("review-queue").replaceChildren(element("div", { className: "empty-queue" }, [element("h3", { text: "No records match this view" }), element("p", { text: "Change the filters or continue to the completeness check." })]));
    return;
  }
  const decision = recordDecision(entry.kind, entry.item, entry.index);
  const attention = attentionReasons(entry);
  const flags = attention.map((reason) => element("span", { className: "attention-flag", text: reason.label, attributes: { title: reason.explanation } }));
  const context = relatedContext(entry);
  const mergeCandidates = state.bundle.ground_truth[entry.kind]
    .map((item, index) => ({ item, index }))
    .filter(({ index }) => index !== entry.index);
  const recordOptions = element("details", { className: "record-options" }, [
    element("summary", { text: "Record options" }),
    element("div", { className: "record-management-actions" }, [
      ...(mergeCandidates.length ? [element("button", { text: "Merge duplicate", events: { click: () => beginMerge(entry, mergeCandidates) } })] : []),
      element("button", { text: "Change type", events: { click: () => beginReclassification(entry) } }),
      element("button", { text: modeText().duplicate, events: { click: () => copyMissingRecord(entry) } }),
      element("button", { className: "remove-extra", text: "Remove record", events: { click: () => beginRemoval(entry) } }),
      ...(context.device ? [element("button", {
        text: "Download this device as Excel",
        attributes: { title: "Includes this device, its family, linked performance, family statistics, and linked stability tests." },
        events: { click: (event) => runDownload(
          event.currentTarget,
          "Preparing the device review workbook…",
          "Downloaded an Excel workbook for this device and its linked context.",
          () => downloadReviewWorkbook(context.device[state.bundle.summary.record_identifiers.individual_devices]),
        ) },
      })] : []),
    ]),
  ]);
  const actions = element("div", { className: "queue-actions" }, [
    element("div", { className: "decision-actions" }, [
      element("button", { className: decision === "verified" ? "active" : "", attributes: { title: decisionText("verified"), "aria-label": annotating() ? `${decisionText("verified")} (V)` : "All fields match source (V)" }, events: { click: () => decideEntry(entry, "verified") } }, [element("span", { text: modeText().decisions.verified }), element("kbd", { text: "V" })]),
      element("button", { className: decision === "uncertain" ? "active" : "", attributes: { title: decisionText("uncertain"), "aria-label": annotating() ? `${decisionText("uncertain")} (U)` : "Cannot verify from source (U)" }, events: { click: () => decideEntry(entry, "uncertain") } }, [element("span", { text: modeText().decisions.uncertain }), element("kbd", { text: "U" })]),
      element("button", { className: decision === "needs_correction" ? "active" : "", attributes: { title: decisionText("needs_correction"), "aria-label": `${modeText().decisions.needs_correction} (C)` }, events: { click: () => beginCorrection(entry) } }, [element("span", { text: modeText().decisions.needs_correction }), element("kbd", { text: "C" })]),
    ]),
    recordOptions,
  ]);
  $("review-queue").replaceChildren(element("article", { className: "queue-card" }, [
    element("div", { className: "queue-heading" }, [
      element("div", {}, [element("span", { className: "eyebrow", text: `${COLLECTIONS[entry.kind]} · ${entityId(entry.kind, entry.item, entry.index)}` }), element("h3", { text: entityTitle(entry.kind, entry.item, entry.index) }), element("p", { text: entityDetail(entry.kind, entry.item) })]),
      element("div", { className: "attention-flags" }, flags),
    ]),
    ...(attention.length ? [element("div", { className: "attention-explanations" }, attention.map((reason) => element("p", {}, [
      element("strong", { text: `${reason.label}: ` }),
      reason.explanation,
    ])))] : []),
    renderReviewTarget(entry),
    renderRecordEvidence(entry),
    renderDeviceContext(entry),
    element("p", { className: "decision-help", text: !annotating() ? "Choose one outcome for the complete record."
      : decision === "verified" ? "Checked. Choose Unsure if the paper does not settle it, or Edit record to change it."
        : decision === "uncertain" ? "You are unsure about this record. Choose Checked once the paper settles it."
          : "Not checked yet. Compare it with the paper, then choose Checked." }),
    element("p", { className: "queue-decision-status", attributes: { id: "queue-decision-status", role: "status" } }),
    actions,
  ]));
}

async function moveQueue(delta) {
  const { entries } = currentEntry();
  state.queueIndex = Math.max(0, Math.min(state.queueIndex + delta, entries.length - 1));
  state.queueKey = entries[state.queueIndex]?.key || null;
  state.nextStep = null;
  renderReviewQueue();
  const entry = currentEntry().entry;
  if (entry?.item.evidence?.[0]) await focusCitation(entry.item.evidence[0], false, false);
}

function renderQualityGates() {
  const completed = state.bundle.summary.completed_stages.completeness || [];
  const complete = completed.includes(state.user.id);
  $("quality-gates").replaceChildren(...QUALITY_GATES.map((label, index) => element("label", {}, [
    element("input", { properties: { type: "checkbox", checked: complete, disabled: complete }, dataset: { gate: String(index) } }),
    label,
  ])));
}

function renderStageControls() {
  const stages = state.bundle.summary.completed_stages;
  const mine = (stage) => (stages[stage] || []).includes(state.user.id);
  const progress = reviewProgress(state.bundle.summary, state.bundle.events, state.user);
  const { remaining, unresolved } = progress;
  $("review-progress").textContent = annotating() ? annotationProgress(progress) : `${progress.reviewed} of ${progress.total} records reviewed · ${progress.uncertain} cannot verify · ${unresolved} not yet verified. Paper check ${progress.paperChecked ? "complete" : "pending"}. Your review ${progress.reviewCompleted ? "saved as complete" : "in progress"}. Final truth ${progress.finalized ? "finalized" : "awaiting final review"}.`;
  $("review-next-step").textContent = annotating() ? annotationNextStep(progress, state.user.can_finalize) : progress.finalized
    ? (state.user.can_finalize ? "Finalized truth is ready to export." : "An authorized finalizer can export the finalized truth.")
    : progress.reviewCompleted && !state.user.can_finalize
      ? "Your review is saved. An authorized finalizer must resolve outstanding records and complete final review."
      : "Verify outstanding records against the paper before finalizing truth.";
  $("show-unresolved").hidden = unresolved === 0;
  const labels = modeText().stages;
  document.querySelectorAll(".complete-stage").forEach((button) => {
    const prerequisites = { inventory: hasAudit(), fields: mine("inventory") && remaining === 0, completeness: mine("fields"), adjudication: mine("completeness") && unresolved === 0 };
    button.disabled = mine(button.dataset.stage) || !prerequisites[button.dataset.stage];
    button.textContent = labels[button.dataset.stage][mine(button.dataset.stage) ? 1 : 0];
    if (button.dataset.stage === "fields" && remaining > 0 && !mine("fields")) button.textContent = modeText().remaining(remaining);
    if (button.dataset.stage === "adjudication" && unresolved > 0) button.textContent = `Resolve ${unresolved} record${unresolved === 1 ? "" : "s"} before finalizing`;
  });
  $("complete-adjudication").hidden = !state.user.can_finalize;
  $("download-truth").hidden = !state.user.can_finalize;
  $("download-truth").disabled = !progress.canExport;
  $("final-export-help").hidden = !state.user.can_finalize || progress.canExport;
  $("add-record").disabled = false;
  $("new-record-kind").disabled = false;
  renderNewRecordSources();
  const recordsTab = document.querySelector('[data-tab="records"]');
  recordsTab.disabled = false;
  recordsTab.title = modeText().recordsTab;
  const completenessTab = document.querySelector('[data-tab="completeness"]');
  completenessTab.disabled = !hasAudit();
  completenessTab.title = hasAudit() ? "" : "Save the paper and figure check before finishing this paper.";
}

function renderHistory() {
  const events = [...state.bundle.events].reverse().map((event) => {
    const subject = event.path || event.details?.record_key || event.details?.stage || event.note || "";
    const decision = event.details?.decision ? ` · ${DECISION_GUIDANCE[event.details.decision] || humanLabel(event.details.decision)}` : "";
    return element("article", { className: "event" }, [
      element("div", {}, [
        element("strong", { text: `r${event.revision} · ${event.kind.replaceAll("_", " ")}` }),
        element("span", { text: `${event.reviewer_id} · ${new Date(event.timestamp).toLocaleString()}` }),
      ]),
      element("p", { text: subject + decision }),
    ]);
  });
  $("event-history").replaceChildren(...events);
}

async function renderPdf() {
  if (!state.paperId || !state.source) return false;
  state.pdfAbortController?.abort();
  const controller = new AbortController();
  state.pdfAbortController = controller;
  const requestId = ++state.pdfRequest;
  const paperId = state.paperId;
  const source = state.source;
  const page = state.page;
  const split = state.split;
  const sourceLabel = source === "supplement" ? "supporting information" : "main paper";
  const query = `source=${source}&split=${split}&page=${page}&scale=1.5&view=${PDF_VIEW_VERSION}`;
  const image = $("pdf-page");
  const message = $("pdf-message");
  const sourceStatus = $("pdf-current-source");
  const displayed = state.pdfDisplayed;
  $("pdf-stage").setAttribute("aria-busy", "true");
  message.hidden = false;
  message.className = "pdf-message";
  message.textContent = `Loading ${sourceLabel}, page ${page}… Large SI files can take a few seconds the first time.`;
  sourceStatus.textContent = `Loading ${sourceLabel} · page ${page}`;
  $("retry-pdf").hidden = true;
  $("pdf-canvas").hidden = !displayed || displayed.paperId !== paperId;
  $("pdf-text").textContent = "";
  for (const control of [$("previous-page"), $("next-page"), $("page-number")]) control.disabled = true;
  $("pdf-source").disabled = false;
  try {
    const loadedPage = await loadPdfPage(
      `/api/pdf-page/${encodeURIComponent(paperId)}?${query}`,
      controller.signal,
    );
    if (requestId !== state.pdfRequest || paperId !== state.paperId || source !== state.source || page !== state.page) {
      URL.revokeObjectURL(loadedPage.objectUrl);
      return false;
    }
    if (state.pdfObjectUrl) URL.revokeObjectURL(state.pdfObjectUrl);
    state.pdfObjectUrl = loadedPage.objectUrl;
    image.src = loadedPage.objectUrl;
    if (loadedPage.pageCount) state.pageCount = loadedPage.pageCount;
    state.pdfDisplayed = { paperId, source, page, pageCount: state.pageCount };
    refreshEvidenceLists();
    $("page-number").value = page;
    $("page-number").max = state.pageCount;
    $("page-count").textContent = `/ ${state.pageCount}`;
    sourceStatus.textContent = `${source === "main" ? "Main paper" : "Supporting information"} · page ${page} of ${state.pageCount}`;
    $("pdf-canvas").hidden = false;
    message.hidden = true;
    for (const control of [$("previous-page"), $("next-page"), $("page-number")]) control.disabled = false;

    const text = await requestWithRetry(
      `/api/pdf-text/${encodeURIComponent(paperId)}?source=${source}&split=${split}&page=${page}&view=${PDF_VIEW_VERSION}`,
      { signal: controller.signal },
    ).then((value) => ({ value })).catch((error) => ({ error }));
    if (requestId !== state.pdfRequest || paperId !== state.paperId || source !== state.source || page !== state.page) return false;
    if (text.value) {
      if (text.value.page_count) {
        state.pageCount = text.value.page_count;
        state.pdfDisplayed.pageCount = state.pageCount;
        sourceStatus.textContent = `${source === "main" ? "Main paper" : "Supporting information"} · page ${page} of ${state.pageCount}`;
      }
      $("page-number").max = state.pageCount;
      $("page-count").textContent = `/ ${state.pageCount}`;
      $("pdf-text").textContent = text.value.text;
      renderCitationLocation(text.value.lines || []);
    } else if (text.error?.name !== "AbortError") {
      $("pdf-text").textContent = "Selectable text is temporarily unavailable. The PDF page above is still ready for review.";
      renderCitationLocation([]);
    }
    return true;
  } catch (error) {
    if (error.name === "AbortError" || requestId !== state.pdfRequest) return false;
    controller.abort();
    if (displayed?.paperId === paperId) {
      state.source = displayed.source;
      state.page = displayed.page;
      state.pageCount = displayed.pageCount;
      $("pdf-source").value = displayed.source;
      $("page-number").value = displayed.page;
      $("page-number").max = displayed.pageCount;
      $("page-count").textContent = `/ ${displayed.pageCount}`;
      sourceStatus.textContent = `${displayed.source === "main" ? "Main paper" : "Supporting information"} · page ${displayed.page} of ${displayed.pageCount}`;
      $("pdf-canvas").hidden = false;
    } else {
      sourceStatus.textContent = `${source === "main" ? "Main paper" : "Supporting information"} unavailable`;
    }
    message.className = "pdf-message error";
    message.textContent = `Could not open the ${sourceLabel}. ${error.message}${displayed?.paperId === paperId ? " The previous page is still shown." : ""}`;
    $("retry-pdf").hidden = false;
    throw error;
  } finally {
    if (requestId === state.pdfRequest) {
      $("pdf-stage").setAttribute("aria-busy", "false");
      $("pdf-source").disabled = false;
      if (!$("pdf-canvas").hidden) {
        for (const control of [$("previous-page"), $("next-page"), $("page-number")]) control.disabled = false;
      }
      if (state.pdfAbortController === controller) state.pdfAbortController = null;
    }
  }
}

async function submitAudit() {
  updateCensusDraft();
  const panels = state.censusDraft.main_text_figure_census.panels;
  const incompleteIndex = panels.findIndex((panel) => !panel.figure_number.trim() || !panel.description.trim());
  if (incompleteIndex >= 0) {
    state.figureReviewFilter = "all";
    state.figureQueueIndex = incompleteIndex;
    renderFigurePanels();
    setStatus("Complete the figure number and description for this subfigure before saving.", true);
    return;
  }
  const unchecked = state.censusDraft.main_text_figure_census.panels
    .filter((panel) => !["confirmed", "corrected"].includes(panel.review_status));
  if (unchecked.length) {
    state.figureReviewFilter = "unreviewed";
    state.figureQueueIndex = state.censusDraft.main_text_figure_census.panels.indexOf(unchecked[0]);
    renderFigurePanels();
    setStatus(`Check ${unchecked.length} remaining subfigure${unchecked.length === 1 ? "" : "s"} before saving the census.`, true);
    return;
  }
  const invalid = document.querySelector("#census-form :invalid");
  if (invalid) {
    invalid.reportValidity();
    invalid.scrollIntoView({ behavior: "smooth", block: "center" });
    return;
  }
  const draft = state.censusDraft;
  try {
    reviewSession.replaceBundle(await request(`/api/inventory-audits/${state.split}/${encodeURIComponent(state.paperId)}`, { method: "POST", body: JSON.stringify({ base_revision: state.bundle.revision, review_scope_sources: state.bundle.sources, ...draft }) }));
    clearLocalCensusDraft();
    state.censusDraft = savedCensusDraft();
    state.editingCensus = false;
    renderStudy();
    setStatus("Paper and main-text figure check saved.");
  } catch (error) { setStatus(error.message, true); }
}

function humanLabel(value) {
  const preferred = {
    raw_value: "Reported value",
    value_number: "Numeric value",
    full_stack_raw: "Stack as reported",
    subject_context: "Specimen treatment",
    subjects: "Cohort treatments",
    measurement_conditions: "Measurement conditions",
    error_bar_type: "Meaning of error bars",
  };
  if (preferred[value]) return preferred[value];
  if (String(value).endsWith("_id")) {
    return `${String(value).slice(0, -3).replaceAll("_", " ")} record ID`
      .replace(/\b\w/g, (letter) => letter.toUpperCase());
  }
  if (String(value).endsWith("_ids")) {
    return `${String(value).slice(0, -4).replaceAll("_", " ")} links`
      .replace(/\b\w/g, (letter) => letter.toUpperCase());
  }
  return String(value).replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function singularCollection(kind) {
  const label = COLLECTIONS[kind];
  if (label.endsWith("ies")) return `${label.slice(0, -3)}y`;
  return label.endsWith("s") ? label.slice(0, -1) : label;
}

async function submitDecision(entry, decision, note = "") {
  try {
    return await api.decide(state.split, state.paperId, {
      collection: entry.kind, record_id: entityId(entry.kind, entry.item, entry.index),
      decision, base_revision: state.bundle.revision, note,
    });
  } catch (error) { throw presentRequestError(error); }
}

async function decideEntry(entry, decision) {
  const title = entityTitle(entry.kind, entry.item, entry.index);
  // A record that leaves the filtered list makes room for the next one at its position.
  const filter = $("record-status-filter").value;
  const keepPosition = filter === "remaining" || (annotating() && filter === "unresolved" && decision === "verified");
  const actionButtons = [...document.querySelectorAll(".queue-actions button")];
  try {
    actionButtons.forEach((button) => { button.disabled = true; });
    $("queue-decision-status").textContent = `Saving “${decisionText(decision)}”…`;
    setStatus(`Saving “${decisionText(decision)}” for ${title}…`);
    reviewSession.replaceBundle(await submitDecision(entry, decision));
    if (!keepPosition) state.queueIndex += 1;
    state.queueKey = null;
    renderStudy();
    const next = currentEntry().entry;
    if (next?.item.evidence?.[0]) await focusCitation(next.item.evidence[0], false, false);
    setStatus(`${title}: ${decisionText(decision)}.`);
  } catch (error) {
    $("queue-decision-status").textContent = error.message;
    $("queue-decision-status").className = "queue-decision-status error";
    actionButtons.forEach((button) => { button.disabled = false; });
    setStatus(error.message, true);
  }
}

/** While annotating, a saved record counts as checked: it was just entered from the paper.
 * A record marked Unsure stays so when it is edited. The server keeps its own decision rules.
 */
async function markSavedRecords(records) {
  const open = [];
  for (const { kind, id, decision = "verified" } of records) {
    const entry = recordEntries().find(item => item.kind === kind && entityId(kind, item.item, item.index) === id);
    if (!entry) continue;
    try { reviewSession.replaceBundle(await submitDecision(entry, decision, "Set when saved in the annotation view")); }
    catch (error) { open.push(`${entityTitle(kind, entry.item, entry.index)}: ${error.message}`); }
  }
  return open.length ? ` Saved, but not marked as checked: ${open.join("; ")}` : "";
}

/** Show what was just saved and offer the usual next step. */
function showSaved(kind, recordKind, id, message, familyId = null) {
  state.lastAddedKind = kind;
  $("annotation-guidance").open = false;
  state.nextStep = { message, actions: nextActions(kind, familyId) };
  $("record-kind-filter").value = "all";
  $("record-status-filter").value = "all";
  state.queueKey = `${recordKind}:${id}`;
  chooseNextKind();
}

function renderNextStep() {
  const section = $("annotation-next");
  section.hidden = !annotating() || !state.nextStep;
  if (section.hidden) return section.replaceChildren();
  section.replaceChildren(
    element("strong", { text: state.nextStep.message }),
    ...state.nextStep.actions.map(action => element("button", {
      text: action.label, properties: { type: "button" },
      events: { click: () => startRecord(action.kind, { familyId: action.familyId }) },
    })),
    element("button", { text: "Other record type…", properties: { type: "button" }, events: { click: () => {
      document.querySelector(".add-record-menu").open = true;
      $("new-record-kind").focus();
    } } }),
  );
}

/** Open the form of a record type; the J–V table is one of them. */
async function startRecord(kind, { familyId = "" } = {}) {
  if (kind === JV_TABLE) return openJvTable(familyId || "");
  if (!leaveRecordEditor()) return;
  document.querySelector(".add-record-menu").open = false;
  await openPreparedRecord(kind, null, null, "add");
}

async function openPreparedRecord(kind, index, template, intent) {
  try {
    state.studySchema = await ensureStudySchema();
    recordEditor.open(kind, index, template, intent);
  } catch (error) {
    setStatus(`Could not prepare the record editor: ${error.message}`, true);
  }
}

function beginCorrection(entry) {
  return openPreparedRecord(entry.kind, entry.index, null, "edit");
}

function beginRemoval(entry) {
  if (recordReferences(entry).length && !state.pendingAction) {
    reviewSession.beginPending("remove", entry);
    renderPendingAction();
  }
  return openPreparedRecord(entry.kind, entry.index, null, "remove");
}

function copyMissingRecord(entry) {
  return openPreparedRecord(entry.kind, null, entry.item, "copy");
}

function beginMerge(entry, candidates) {
  state.structuralEntry = entry;
  $("merge-target").replaceChildren(...candidates.map(({ item, index }) => element("option", {
    text: `${entityTitle(entry.kind, item, index)} · ${entityId(entry.kind, item, index)}`,
    properties: { value: entityId(entry.kind, item, index) },
  })));
  $("merge-note").value = "";
  $("merge-status").textContent = "";
  $("merge-dialog").showModal();
}

async function confirmMerge() {
  const entry = state.structuralEntry;
  const note = $("merge-note").value.trim();
  if (!entry || !note) {
    $("merge-status").textContent = "Explain why both records describe the same scientific object.";
    return;
  }
  const button = $("confirm-merge");
  button.disabled = true;
  try {
    reviewSession.replaceBundle(await api.merge(state.split, state.paperId, {
      collection: entry.kind,
      source_record_id: entityId(entry.kind, entry.item, entry.index),
      target_record_id: $("merge-target").value,
      note,
      base_revision: state.bundle.revision,
    }));
    $("merge-dialog").close();
    state.queueKey = null;
    renderStudy();
    setStatus("Merged the duplicate and moved its explicit links to the retained record.");
  } catch (error) {
    $("merge-status").textContent = presentRequestError(error).message;
  } finally { button.disabled = false; }
}

async function beginReclassification(entry) {
  const references = recordReferences(entry);
  if (references.length) {
    setStatus(`Relink the ${references.length} dependent record${references.length === 1 ? "" : "s"} before changing this record type.`, true);
    if (!state.pendingAction) reviewSession.beginPending("reclassify", entry);
    renderPendingAction();
    await openPreparedRecord(entry.kind, entry.index, null, "resolve-links");
    return;
  }
  try {
    await ensureStudySchema();
  } catch (error) {
    setStatus(`Could not prepare the record editor: ${error.message}`, true);
    return;
  }
  state.structuralEntry = entry;
  $("reclassify-target").replaceChildren(...Object.entries(COLLECTIONS)
    .filter(([kind]) => kind !== entry.kind)
    .map(([value, text]) => element("option", { text: singularCollection(value), properties: { value } })));
  $("reclassify-dialog").showModal();
}

function continueReclassification() {
  const entry = state.structuralEntry;
  if (!entry) return;
  const targetKind = $("reclassify-target").value;
  const draft = recordEditor.newDraft(targetKind);
  draft.evidence = structuredClone(entry.item.evidence || []);
  $("reclassify-dialog").close();
  recordEditor.open(targetKind, null, draft, "reclassify");
  recordEditor.setSource({
    kind: entry.kind,
    recordId: entityId(entry.kind, entry.item, entry.index),
  });
  $("record-title").textContent = `Change ${singularCollection(entry.kind).toLowerCase()} to ${singularCollection(targetKind).toLowerCase()}`;
  $("record-dialog-help").textContent = "Complete the corrected record. Saving removes the old record and adds this one in a single validated revision.";
  $("save-record").textContent = "Save new record type";
  $("mutation-note-label").textContent = "Reason for changing record type";
  $("mutation-note-help").textContent = "Required: explain why the original record type was wrong.";
}

/** What a new record can start from: empty, or a copy of a saved record of the chosen type. */
function renderNewRecordSources() {
  const kind = $("new-record-kind").value;
  const select = $("new-record-source");
  const table = kind === JV_TABLE;
  $("new-record-tip").textContent = table ? JV_TABLE_TIP : RECORD_GUIDANCE[kind].census;
  select.closest("label").hidden = table;
  $("add-record").textContent = table ? "Open table" : "Create draft";
  if (table) return;
  const chosen = select.dataset.kind === kind ? select.value : "";
  const records = (state.bundle?.ground_truth[kind] || []).map((item, index) => ({
    id: entityId(kind, item, index), title: entityTitle(kind, item, index),
  }));
  select.dataset.kind = kind;
  select.replaceChildren(
    element("option", { text: "Empty record", properties: { value: "" } }),
    ...records.map(({ id, title }) => element("option", {
      text: `Copy of ${title}${title === id ? "" : ` · ${id}`}`, properties: { value: id },
    })),
  );
  select.value = records.some(({ id }) => id === chosen) ? chosen : "";
}

async function addMissingRecord() {
  const kind = $("new-record-kind").value;
  if (kind === JV_TABLE) return openJvTable();
  const source = $("new-record-source").value;
  const template = source
    ? state.bundle.ground_truth[kind].find((item, index) => entityId(kind, item, index) === source) : null;
  if (!leaveRecordEditor()) return;
  document.querySelector(".add-record-menu").open = false;
  const button = $("add-record");
  try {
    if (!state.studySchema) {
      button.disabled = true;
      button.textContent = "Preparing…";
      await ensureStudySchema();
    }
    recordEditor.open(kind, null, template, template ? "copy" : "add");
    $("new-record-source").value = "";
  } catch (error) { setStatus(`Could not prepare a new record: ${error.message}`, true); }
  finally {
    button.disabled = false;
    button.textContent = $("new-record-kind").value === JV_TABLE ? "Open table" : "Create draft";
  }
}

async function reviewReferencedRecord(reference) {
  $("record-dialog").close();
  $("record-status-filter").value = "all";
  $("record-kind-filter").value = reference.kind;
  state.queueIndex = 0;
  state.queueKey = reference.key;
  renderReviewQueue();
  if (reference.item.evidence?.[0]) await focusCitation(reference.item.evidence[0], false, false);
  renderPendingAction();
  setStatus(`Reviewing the linked ${singularCollection(reference.kind).toLowerCase()}. Use Return to continue the original action after saving the link correction.`);
}

function renderPendingAction() {
  const pending = reviewSession.resolvePending(recordEntries(), recordReferences);
  const panel = $("pending-record-action");
  panel.hidden = !pending;
  if (!pending) return;
  const label = pending.operation === "reclassify" ? "Change type" : "Remove record";
  $("pending-action-title").textContent = `${label} · ${singularCollection(pending.kind)}${pending.entry ? ` · ${entityTitle(pending.kind, pending.entry.item, pending.entry.index)}` : ""}`;
  $("pending-action-help").textContent = !pending.entry
    ? "The original record no longer exists. Cancel this pending action."
    : pending.ready
      ? "The links are resolved. Return to complete the original action."
      : `${pending.references.length} linked record${pending.references.length === 1 ? " still needs" : "s still need"} correction. Saved corrections remain saved if you cancel this pending action.`;
  $("resume-record-action").textContent = `Return to ${label.toLowerCase()}`;
  $("resume-record-action").disabled = !pending.entry;
}

async function resumePendingAction() {
  const pending = reviewSession.resolvePending(recordEntries(), recordReferences);
  if (!pending?.entry) return;
  if ($("record-dialog").open) $("record-dialog").close();
  $("record-kind-filter").value = pending.kind;
  $("record-status-filter").value = "all";
  state.queueKey = pending.key;
  renderReviewQueue();
  if (pending.operation === "reclassify") await beginReclassification(pending.entry);
  else await beginRemoval(pending.entry);
}

function cancelPendingAction() {
  reviewSession.cancelPending();
  renderPendingAction();
  setStatus("Pending action cancelled. Any link corrections you already saved remain in the review history.");
}

const currentRecordValue = () => { try { return recordEditor.value(); } catch { return null; } };

async function saveRecord({ another = false } = {}) {
  const routine = state.mode;
  try {
    const value = recordEditor.value();
    const { kind, index } = recordEditor.edit;
    const blockId = $("citation-block").value.trim();
    const quote = $("citation-quote").value.trim();
    if (!blockId || !quote) throw new Error("Choose an evidence block and provide an exact quote.");
    const citation = { block_id: blockId, quote };
    const note = $("mutation-note").value.trim();
    const reclassifying = recordEditor.edit.intent === "reclassify";
    if (reclassifying && !note) throw new Error("Explain why the original record type was wrong.");
    if (kind === "device_families") {
      // Each processing step is cited with its own sentence before the family is saved.
      const steps = value.processing_steps || [];
      const problems = steps.flatMap((step, position) => stepProblems(step, `Processing step ${step.sequence ?? position + 1}`));
      if (problems.length) throw new Error(problems.join(" "));
      const unfinished = recordEditor.unfinishedSteps();
      if (unfinished.length) {
        throw new Error(`Not saved: confirm the evidence of every processing step first. ${unfinished.join(" ")} `
          + 'In each of these steps, select its sentence in the paper and click "Use selected evidence & save step".');
      }
    }
    if (kind === "stability_tests") {
      const problems = stabilityProblems(value);
      if (problems.length) throw new Error(`Not saved. ${problems.join(" ")}`);
    }
    const previous = index == null ? "" : recordDecision(kind, value, index);
    await reviewSession.saveRecord({ edit: recordEditor.edit, value, citation, note });
    $("record-dialog").close();
    if (routine === "annotate") {
      const id = entityId(kind, value, index);
      const decision = previous === "uncertain" ? "uncertain" : "verified";
      const unmarked = await markSavedRecords([{ kind, id, decision }]);
      const message = `Saved ${entityTitle(kind, value, index)}${unmarked ? "." : decision === "verified" ? " as checked." : "; it stays marked Unsure."}${unmarked}`;
      if (index == null && !reclassifying) showSaved(kind, kind, id, message, kind === "device_families" ? id : null);
      renderStudy();
      setStatus(message, Boolean(unmarked));
      if (another) {
        await openPreparedRecord(kind, null, null, "add");
        $("citation-block").value = blockId;
        $("citation-quote").value = quote;
      }
      return;
    }
    renderStudy();
    setStatus(reclassifying
      ? "Record type changed and saved. Review the updated record, then choose Matches source."
      : index == null
        ? `Added the missing ${singularCollection(kind).toLowerCase()}. Review the new record, then choose Matches source.`
        : "Correction saved for administrators. Review the updated record, then choose Matches source; undo remains available in My work & undo.");
  } catch (error) {
    const value = currentRecordValue();
    const message = readableGroundingError(presentRequestError(error).message, value);
    $("dialog-status").textContent = recordEditor.edit?.kind === "stability_tests" ? readableStabilityError(message, value) : message;
  }
}

async function removeRecord() {
  const note = $("mutation-note").value.trim();
  if (recordEditor.edit.references.length) return $("dialog-status").textContent = "Open and resolve each linked record listed above. This record can then be removed safely.";
  if (!note) {
    $("dialog-status").textContent = "Explain why the paper does not support this record before removing it.";
    $("mutation-note").focus();
    return;
  }
  const title = entityTitle(recordEditor.edit.kind, recordEditor.edit.value, recordEditor.edit.index);
  if (!window.confirm(`Remove ${title}? Only this record will be deleted; linked records are never removed automatically.`)) return;
  try {
    await reviewSession.removeRecord(recordEditor.edit, note);
    $("record-dialog").close();
    renderStudy();
    setStatus(`Removed ${title}. No linked records were deleted.`);
  } catch (error) { $("dialog-status").textContent = presentRequestError(error).message; }
}

// The record editor uses the plain ids; the J-V panel the same ids with a "jv-" prefix.
const evidenceStatus = prefix => (prefix ? `${prefix}status` : "dialog-status");

/** Evidence search covers the page shown in the paper view unless "Show all blocks" is ticked. */
const evidenceScope = prefix => ($(`${prefix}evidence-all`).checked || !state.source
  ? "" : `&source=${encodeURIComponent(state.source)}&page=${state.page}`);
const evidenceSearches = { "": 0, "jv-": 0 };

async function searchEvidence(prefix = "") {
  const search = ++evidenceSearches[prefix];
  const { paperId, source, page } = state;
  const scope = evidenceScope(prefix);
  try {
    const payload = await request(`/api/evidence/${state.split}/${encodeURIComponent(paperId)}?q=${encodeURIComponent($(`${prefix}evidence-query`).value)}${scope}`);
    if (search !== evidenceSearches[prefix] || paperId !== state.paperId) return;
    const runsOn = block => Boolean(scope) && block.page !== page;
    const runningOn = payload.blocks.some(runsOn);
    const count = `${payload.blocks.length} block${payload.blocks.length === 1 ? "" : "s"}`;
    const where = scope ? `on ${source === "main" ? "main paper" : "supplement"} page ${page}` : "in all pages";
    const summary = element("p", { className: "muted", text: payload.blocks.length || !scope
      ? `${count} ${where}${runningOn ? `, including the end of page ${page - 1}` : ""}`
      : `No blocks found ${where}. Turn to another page or tick “Show all blocks”.` });
    const results = payload.blocks.map((block) => element("button", {
      className: "evidence-result",
      properties: { type: "button" },
      events: { click: () => chooseEvidence(block, prefix, !runsOn(block)) },
    }, [element("span", { text: `${block.source} · p.${block.page}${runsOn(block) ? " · end of previous page" : ""}` }), block.text]));
    $(`${prefix}evidence-results`).dataset.scope = scope;
    $(`${prefix}evidence-results`).replaceChildren(summary, ...results);
    $(`${prefix}evidence-results`).scrollTop = 0;
  } catch (error) { if (search === evidenceSearches[prefix]) $(evidenceStatus(prefix)).textContent = error.message; }
}

/** A list that is already shown follows the paper view to another page. Choosing a block
 * on the same page leaves the list and its scroll position alone. */
function refreshEvidenceLists() {
  for (const prefix of Object.keys(evidenceSearches)) {
    const list = $(`${prefix}evidence-results`);
    if (list.childElementCount && list.dataset.scope !== evidenceScope(prefix)) searchEvidence(prefix);
  }
}

/** A block running on from the previous page is chosen without leaving the page in view. */
function chooseEvidence(block, prefix = "", showPage = true) {
  $(`${prefix}citation-block`).value = block.block_id;
  $(`${prefix}citation-quote`).value = block.text.slice(0, 1600);
  if (showPage && state.bundle.sources.includes(block.source)) {
    state.source = block.source;
    state.page = block.page;
    $("pdf-source").value = state.source;
    renderPdf().catch((error) => { $(evidenceStatus(prefix)).textContent = `Could not render this evidence page: ${error.message}`; });
  }
}

function openJvTable(familyId = "") {
  if (!leaveRecordEditor()) return;
  document.querySelector(".add-record-menu").open = false;
  jvTable.open({ familyId });
}

/** Each row becomes its own performance observation; saved one after another. */
async function saveJvTable() {
  const { device, observations, citation, problems } = jvTable.collect();
  if (problems.length) return $("jv-status").textContent = problems.join(" ");
  const button = $("save-jv");
  button.disabled = true;
  let saved = 0;
  let deviceAdded = false;
  const routine = state.mode;
  const marked = [];
  const added = (kind, item) => marked.push({ kind, id: entityId(kind, item, null) });
  try {
    const targetSplit = reviewSession.split;
    const targetPaperId = reviewSession.paperId;
    if (device) {
      $("jv-status").textContent = `Saving the device ${device.label}…`;
      await reviewSession.saveRecord({
        edit: { kind: "individual_devices", index: null, intent: "add", baseRevision: reviewSession.bundle.revision },
        value: device, citation, note: "Added with the J-V table",
      });
      deviceAdded = true;
      added("individual_devices", device);
      jvTable.deviceSaved(device);
    }
    for (const observation of observations) {
      if (reviewSession.paperId !== targetPaperId || reviewSession.split !== targetSplit) {
        throw new Error("The selected paper changed before every row was saved.");
      }
      $("jv-status").textContent = `Saving row ${saved + 1} of ${observations.length}…`;
      await reviewSession.saveRecord({
        edit: { kind: "performance_observations", index: null, intent: "add", baseRevision: reviewSession.bundle.revision },
        value: observation, citation, note: "Added with the J-V table",
      });
      saved += 1;
      added("performance_observations", observation);
    }
    $("jv-dialog").close();
    if (routine === "annotate") {
      const unmarked = await markSavedRecords(marked);
      const message = `Saved ${deviceAdded ? `the device ${device.label} and ` : ""}${saved} performance observation${saved === 1 ? "" : "s"}${unmarked ? "." : " as checked."}${unmarked}`;
      showSaved(JV_TABLE, marked[0].kind, marked[0].id, message);
      renderStudy();
      setStatus(message, Boolean(unmarked));
      return;
    }
    renderStudy();
    setStatus(`Added ${deviceAdded ? `the device ${device.label} and ` : ""}${saved} performance observation${saved === 1 ? "" : "s"}. Review them, then choose Matches source.`);
  } catch (error) {
    if (saved) jvTable.removeSaved(saved);
    if (routine === "annotate") await markSavedRecords(marked);
    if (saved || deviceAdded) renderStudy();
    if (device && !deviceAdded) { $("jv-status").textContent = `The device was not saved: ${presentRequestError(error).message}`; return; }
    $("jv-status").textContent = `${deviceAdded ? `The device ${device.label} is saved and selected. ` : ""}${saved ? `Saved ${saved} row${saved === 1 ? "" : "s"}; they were removed from the table. ` : ""}Row ${saved + 1} was not saved: ${presentRequestError(error).message}`;
  } finally { button.disabled = false; }
}

async function completeStage(stage) {
  if (stage === "completeness" && [...document.querySelectorAll("[data-gate]")].some((input) => !input.checked)) return setStatus("Confirm every checklist item first.", true);
  try {
    reviewSession.replaceBundle(await request(`/api/stages/${state.split}/${encodeURIComponent(state.paperId)}`, { method: "POST", body: JSON.stringify({ stage, base_revision: state.bundle.revision, note: $("stage-note").value }) }));
    renderStudy();
    if (stage === "inventory") setTab("records");
    if (stage === "fields") setTab("completeness");
    setStatus(stage === "completeness" ? modeText().stageDone : `${humanLabel(stage)} completed.`);
  } catch (error) { setStatus(error.message, true); }
}

function setTab(tab) {
  if (tab === "completeness" && !hasAudit()) {
    setStatus("Save the paper and figure check before finishing this paper.", true);
    return;
  }
  state.tab = tab;
  document.querySelectorAll("[data-tab]").forEach((button) => button.classList.toggle("active", button.dataset.tab === tab));
  for (const name of ["inventory", "records", "completeness", "history"]) $(`${name}-tab`).hidden = name !== tab;
  if (tab === "records") {
    renderReviewQueue();
    const citation = currentEntry().entry?.item.evidence?.[0];
    if (citation) focusCitation(citation, false, false);
  }
}

function showRevisionConflictActions() {
  $("reload-paper").hidden = false;
  $("reload-paper-dialog").hidden = false;
}

function clearRevisionConflictActions() {
  $("reload-paper").hidden = true;
  $("reload-paper-dialog").hidden = true;
}

function setStatus(message, error = false) {
  $("status").textContent = message;
  $("status").className = error ? "error" : "success";
  if (!error) clearRevisionConflictActions();
}

async function reloadLatestPaper() {
  if (!state.paperId) return;
  $("reload-paper").disabled = true;
  $("reload-paper-dialog").disabled = true;
  if ($("record-dialog").open) $("record-dialog").close();
  setStatus("Loading the latest saved version…");
  try {
    await selectPaper(state.paperId);
    setStatus("Latest saved version loaded. Review your change again before saving.");
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    $("reload-paper").disabled = false;
    $("reload-paper-dialog").disabled = false;
  }
}

function annotationSubject(event) {
  if (event.kind === "mutation") return event.details?.undoes_event_id
    ? "Reversed an earlier saved correction"
    : `${event.action} ${event.path}`;
  if (event.kind === "structural_mutation") {
    if (event.details?.undoes_event_id) return "Reversed an earlier structural correction";
    if (event.details?.operation === "merge_records") return `Merged ${event.details.source_record_id} into ${event.details.target_record_id}`;
    if (event.details?.operation === "reclassify_record") return `Changed ${event.details.source_record_id} from ${humanLabel(event.details.source_collection)} to ${humanLabel(event.details.target_collection)}`;
    return "Structural record correction";
  }
  if (event.kind === "spreadsheet_review") {
    if (event.details?.undoes_event_id) return "Reversed an earlier reviewed workbook";
    const corrections = event.details?.changed_fields?.length || 0;
    const decisions = event.details?.decisions?.length || 0;
    const scope = event.details?.scope?.device ? ` for device ${event.details.scope.device}` : "";
    return `${corrections} scalar correction${corrections === 1 ? "" : "s"} and ${decisions} record decision${decisions === 1 ? "" : "s"}${scope}`;
  }
  if (event.kind === "record_decision") return `${event.details.record_key} · ${DECISION_GUIDANCE[event.details.decision] || humanLabel(event.details.decision)}`;
  if (event.kind === "stage_complete") return `${humanLabel(event.details.stage)} stage completed`;
  if (event.kind === "review_reset") {
    const cleared = event.details?.cleared_record_decisions || 0;
    const census = event.details?.cleared_inventory_audit ? " · census cleared" : "";
    const stages = event.details?.cleared_stages?.length || 0;
    return `${cleared} record decision${cleared === 1 ? "" : "s"} cleared${census} · ${stages} completed stage${stages === 1 ? "" : "s"} cleared`;
  }
  if (event.kind === "inventory_audit") {
    const counts = Object.entries(event.details.expected_counts || {}).map(([name, count]) => `${humanLabel(name)}: ${count}`);
    const figures = event.details.main_text_figure_census;
    if (figures) counts.push(`Individual field values shown only in main-text figures: ${figures.figure_only_atomic_values}`);
    return counts.join(" · ") || "Census saved";
  }
  return event.note || humanLabel(event.kind);
}

function annotationIsCurrent(paper, event) {
  if (["record_decision", "inventory_audit", "stage_complete"].includes(event.kind)) return paper.current_event_ids?.includes(event.event_id) || false;
  return null;
}

function annotationMutationState(paper, event) {
  if (paper.undone_event_ids?.includes(event.event_id)) return "already undone";
  if (paper.undoable_event_ids?.includes(event.event_id)) return "undo available";
  return "kept in history";
}

function annotationValue(value) {
  if (value === undefined) return "Not recorded";
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 2);
}

function annotationActionHelp(paper, event, canUndo, current) {
  if (canUndo) return "This correction is still the current version and can be safely reversed.";
  if (event.kind === "record_decision") return current
    ? "To change this decision, open the paper's Records tab and choose a different outcome."
    : "This decision is no longer part of your current review state; it remains here as history.";
  if (event.kind === "inventory_audit") return current
    ? "To change these counts, open the paper's Census tab and choose Edit saved census."
    : "A newer census replaced these counts; this entry remains as history.";
  if (event.kind === "stage_complete") return "Review milestones remain in the audit history and are not field edits.";
  if (event.kind === "review_reset") return "The reset cleared reviewer-specific progress without changing the shared scientific data.";
  if (paper.undone_event_ids?.includes(event.event_id)) return "This correction has already been undone.";
  if (["mutation", "structural_mutation", "spreadsheet_review"].includes(event.kind)) return "This older correction cannot be safely undone because the affected record changed afterward.";
  return "This saved action is part of the audit history and has no reversible data change.";
}

function annotationEvent(paper, event) {
  const current = annotationIsCurrent(paper, event);
  const stateLabel = ["mutation", "structural_mutation", "spreadsheet_review"].includes(event.kind)
    ? annotationMutationState(paper, event)
    : event.kind === "record_decision"
      ? current === true ? "current decision" : "no longer current"
      : current === true ? "current" : current === false ? "superseded" : "saved";
  const stateClass = stateLabel.replaceAll(" ", "-");
  const canUndo = paper.undoable_event_ids?.includes(event.event_id);
  const actionHelp = annotationActionHelp(paper, event, canUndo, current);
  return element("article", { className: "annotation-event" }, [
    element("div", { className: "annotation-event-heading" }, [
      element("strong", { text: `r${event.revision} · ${humanLabel(event.kind)}` }),
      element("span", { className: `annotation-state ${stateClass}`, text: stateLabel }),
    ]),
    element("p", { text: annotationSubject(event) }),
    element("span", { className: "muted", text: new Date(event.timestamp).toLocaleString() }),
    ...(event.note ? [element("p", { className: "annotation-note", text: event.note })] : []),
    ...(event.kind === "mutation" ? [element("div", { className: "annotation-change" }, [
      element("div", {}, [element("span", { className: "eyebrow", text: "Before" }), element("pre", { text: annotationValue(event.before) })]),
      element("div", {}, [element("span", { className: "eyebrow", text: "After" }), element("pre", { text: annotationValue(event.after) })]),
    ])] : []),
    ...(event.kind === "spreadsheet_review" && event.details?.record_replacements?.length ? [element("details", { className: "annotation-json" }, [
      element("summary", { text: `Inspect ${event.details.record_replacements.length} corrected record${event.details.record_replacements.length === 1 ? "" : "s"}` }),
      element("pre", { text: JSON.stringify(event.details.record_replacements, null, 2) }),
    ])] : []),
    element("p", { className: "annotation-action-help", text: actionHelp }),
    ...(canUndo ? [element("button", {
      text: "Undo this saved edit",
      properties: { type: "button" },
      events: { click: (clickEvent) => undoAnnotation(paper, event, clickEvent.currentTarget) },
    })] : []),
    element("details", { className: "annotation-json" }, [
      element("summary", { text: "Inspect exact saved event" }),
      element("pre", { text: JSON.stringify(event, null, 2) }),
    ]),
  ]);
}

async function undoAnnotation(paper, event, button) {
  if (!window.confirm("Undo this saved correction? The workbench will preserve both the original edit and the undo in its history.")) return;
  button.disabled = true;
  $("annotation-status").textContent = "Undoing and validating the complete study…";
  $("annotation-status").className = "";
  try {
    const bundle = await request(`/api/mutation-undos/${state.split}/${encodeURIComponent(paper.paper_id)}`, {
      method: "POST",
      body: JSON.stringify({ event_id: event.event_id, base_revision: paper.current_revision }),
    });
    if (state.paperId === paper.paper_id) {
      reviewSession.replaceBundle(bundle);
      renderStudy();
    }
    await loadReviewerProgress();
    $("annotation-status").textContent = "Saved edit undone. Both actions remain visible in the audit history.";
    $("annotation-status").className = "success";
  } catch (error) {
    if (error.code === "review_revision_conflict") {
      await loadReviewerProgress();
      if (state.paperId === paper.paper_id) {
        reviewSession.replaceBundle(await request(`/api/paper/${state.split}/${encodeURIComponent(paper.paper_id)}`));
        renderStudy();
      }
      clearRevisionConflictActions();
    }
    $("annotation-status").textContent = error.code === "review_revision_conflict"
      ? "This paper changed in another session. The latest activity is loaded; check the edit and try Undo again."
      : error.message;
    $("annotation-status").className = "error";
  } finally {
    button.disabled = false;
  }
}

function paperCurrentCounts(paper) {
  return {
    decisions: Object.keys(paper.current_record_decisions || {}).length,
    census: Number(paper.current_inventory_audit != null),
    stages: paper.completed_stages?.length || 0,
    corrections: paper.undoable_event_ids?.length || 0,
  };
}

async function openProgressPaper(paper, tab = "records") {
  $("annotations-dialog").close();
  try {
    if (state.paperId !== paper.paper_id) await selectPaper(paper.paper_id);
    if (state.paperId !== paper.paper_id) return;
    setTab(tab);
  } catch (error) { setStatus(`Could not open ${paper.paper_id}: ${error.message}`, true); }
}

function currentWorkPaper(paper) {
  const counts = paperCurrentCounts(paper);
  const decisionItems = Object.entries(paper.current_record_decisions || {}).map(([key, decision]) => element("li", {}, [
    element("code", { text: key }),
    element("span", { text: DECISION_GUIDANCE[decision] || humanLabel(decision) }),
  ]));
  const corrections = paper.events.filter((event) => paper.undoable_event_ids?.includes(event.event_id));
  return element("section", { className: "annotation-paper current-work-paper" }, [
    element("div", { className: "annotation-paper-heading" }, [
      element("div", {}, [
        element("strong", { text: paper.paper_id }),
        element("span", { className: "muted", text: `Last saved ${new Date(paper.last_saved_at).toLocaleString()}` }),
      ]),
      element("span", { className: "pill", text: `${counts.decisions + counts.census + counts.stages} progress item${counts.decisions + counts.census + counts.stages === 1 ? "" : "s"}` }),
    ]),
    element("div", { className: "current-work-counts" }, [
      element("span", { text: `${counts.decisions} record decision${counts.decisions === 1 ? "" : "s"}` }),
      element("span", { text: counts.census ? "Census saved" : "No census saved" }),
      element("span", { text: `${counts.stages} stage${counts.stages === 1 ? "" : "s"} completed` }),
      ...(counts.corrections ? [element("span", { text: `${counts.corrections} reversible scientific edit${counts.corrections === 1 ? "" : "s"}` })] : []),
    ]),
    ...(decisionItems.length ? [element("details", { className: "current-decisions" }, [
      element("summary", { text: `Inspect ${decisionItems.length} current record decision${decisionItems.length === 1 ? "" : "s"}` }),
      element("ul", {}, decisionItems),
    ])] : []),
    ...(paper.completed_stages.length ? [element("p", { className: "muted", text: `Completed: ${paper.completed_stages.map(humanLabel).join(" · ")}` })] : []),
    ...(corrections.length ? [element("div", { className: "current-corrections" }, [
      element("strong", { text: "Scientific edits that can still be undone" }),
      ...corrections.map((event) => annotationEvent(paper, event)),
    ])] : []),
    element("div", { className: "annotation-paper-actions" }, [
      element("button", { text: "Continue reviewing records", properties: { type: "button" }, events: { click: () => openProgressPaper(paper, "records") } }),
      element("button", { text: counts.census ? "Open saved census" : "Open census", properties: { type: "button" }, events: { click: () => openProgressPaper(paper, "inventory") } }),
      ...(paper.resettable_review_count ? [element("button", { className: "danger", text: "Reset this paper", properties: { type: "button" }, events: { click: (event) => resetPaperProgress(paper, event.currentTarget) } })] : []),
    ]),
  ]);
}

function historyPaper(paper) {
  return element("section", { className: "annotation-paper" }, [
    element("div", { className: "annotation-paper-heading" }, [
      element("div", {}, [
        element("strong", { text: paper.paper_id }),
        element("span", { className: "muted", text: `Current paper revision ${paper.current_revision}` }),
      ]),
      element("span", { className: "pill", text: `${paper.events.length} saved` }),
    ]),
    ...[...paper.events].reverse().map((event) => annotationEvent(paper, event)),
  ]);
}

function renderReviewerProgress(progress) {
  state.annotations = progress;
  const history = [...progress.papers].sort((left, right) => right.last_saved_at.localeCompare(left.last_saved_at));
  const current = history.filter((paper) => paper.resettable_review_count > 0 || paper.undoable_event_ids?.length);
  const reversibleEdits = current.reduce((count, paper) => count + (paper.undoable_event_ids?.length || 0), 0);
  const showingCurrent = state.annotationView === "current";
  $("show-current-annotations").classList.toggle("active", showingCurrent);
  $("show-current-annotations").setAttribute("aria-pressed", String(showingCurrent));
  $("show-annotation-history").classList.toggle("active", !showingCurrent);
  $("show-annotation-history").setAttribute("aria-pressed", String(!showingCurrent));
  $("annotation-help").textContent = showingCurrent
    ? "Continue a paper or reset reviewer-only progress here. Reset clears your decisions, census, and completed stages; it does not alter scientific corrections or the audit history."
    : "This is the complete append-only history of what you saved. Current and superseded labels describe whether an action still affects your review state.";
  $("annotation-summary").replaceChildren(element("p", { text: showingCurrent
    ? `${progress.resettable_review_count} current decision or progress item${progress.resettable_review_count === 1 ? "" : "s"} and ${reversibleEdits} reversible scientific edit${reversibleEdits === 1 ? "" : "s"} across ${current.length} paper${current.length === 1 ? "" : "s"}.`
    : `${progress.annotation_count} saved action${progress.annotation_count === 1 ? "" : "s"} across ${progress.paper_count} paper${progress.paper_count === 1 ? "" : "s"}.` }));
  $("reset-annotations").hidden = !showingCurrent;
  $("reset-annotations").disabled = progress.resettable_review_count === 0;
  const papers = showingCurrent ? current : history;
  const cards = papers.map(showingCurrent ? currentWorkPaper : historyPaper);
  $("annotation-list").replaceChildren(...(cards.length ? cards : [element("div", { className: "empty-queue" }, [
    element("strong", { text: showingCurrent ? "No current review work" : "No saved activity" }),
    element("p", { text: showingCurrent ? "Your decisions, census, and completed stages are clear in this dataset. Open History to inspect earlier actions." : "You have not saved review activity in this dataset yet." }),
  ])]));
}

function setAnnotationView(view) {
  state.annotationView = view;
  if (state.annotations) renderReviewerProgress(state.annotations);
}

async function applyReviewerResets(papers, button) {
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  const failures = [];
  let resetCount = 0;
  for (const paper of papers) {
    try {
      const bundle = await request(`/api/reviewer-resets/${state.split}/${encodeURIComponent(paper.paper_id)}`, {
        method: "POST",
        body: JSON.stringify({ base_revision: paper.current_revision }),
      });
      resetCount += 1;
      if (state.paperId === paper.paper_id) reviewSession.replaceBundle(bundle);
    } catch (error) { failures.push(`${paper.paper_id}: ${error.message}`); }
  }
  await loadReviewerProgress();
  if (state.bundle) renderStudy();
  button.removeAttribute("aria-busy");
  return { resetCount, failures };
}

function reportReviewerReset({ resetCount, failures }) {
  if (failures.length) {
    $("annotation-status").textContent = `${resetCount} paper${resetCount === 1 ? "" : "s"} reset. Could not reset ${failures.join("; ")}`;
    $("annotation-status").className = "error";
  } else {
    $("annotation-status").textContent = `Current review progress reset for ${resetCount} paper${resetCount === 1 ? "" : "s"}. Saved history is unchanged.`;
    $("annotation-status").className = "success";
  }
}

async function resetPaperProgress(paper, button) {
  if (!window.confirm(`Reset your current record decisions, census, and completed stages for ${paper.paper_id}? Scientific corrections and saved history are kept.`)) return;
  $("annotation-status").textContent = `Resetting current progress for ${paper.paper_id}…`;
  $("annotation-status").className = "";
  try { reportReviewerReset(await applyReviewerResets([paper], button)); }
  catch (error) { $("annotation-status").textContent = error.message; $("annotation-status").className = "error"; button.disabled = false; button.removeAttribute("aria-busy"); }
}

async function resetReviewerProgress() {
  const button = $("reset-annotations");
  try {
    const progress = await loadReviewerProgress();
    const papers = progress.papers.filter((paper) => paper.resettable_review_count > 0);
    if (!papers.length) return;
    if (!window.confirm(`Reset all ${progress.resettable_review_count} current decision or progress item${progress.resettable_review_count === 1 ? "" : "s"} across ${papers.length} paper${papers.length === 1 ? "" : "s"} in ${progress.split}? Scientific corrections and saved history are kept.`)) return;
    $("annotation-status").textContent = "Resetting current review progress…";
    $("annotation-status").className = "";
    reportReviewerReset(await applyReviewerResets(papers, button));
  } catch (error) { $("annotation-status").textContent = error.message; $("annotation-status").className = "error"; button.disabled = false; button.removeAttribute("aria-busy"); }
}

function reviewerProgressCacheKey() { return `perla-review-progress:${state.user.id}:${state.split}`; }

function saveReviewerProgressCache(progress) {
  try { sessionStorage.setItem(reviewerProgressCacheKey(), JSON.stringify(progress)); }
  catch (error) { console.warn("Could not cache review progress", error); }
}

function cachedReviewerProgress() {
  try { return JSON.parse(sessionStorage.getItem(reviewerProgressCacheKey()) || "null"); }
  catch { sessionStorage.removeItem(reviewerProgressCacheKey()); return null; }
}

async function loadReviewerProgress() {
  const progress = await request(`/api/reviewer-progress/${encodeURIComponent(state.split)}`);
  state.annotations = progress;
  saveReviewerProgressCache(progress);
  renderReviewerProgress(progress);
  return progress;
}

async function openReviewerProgress() {
  if (!state.user) {
    setStatus("Sign in before opening saved review progress.", true);
    return;
  }
  state.annotationView = "current";
  $("annotations-dialog").showModal();
  const cached = state.annotations || cachedReviewerProgress();
  if (cached) renderReviewerProgress(cached);
  else {
    $("annotation-summary").replaceChildren(element("p", { className: "muted", text: "Loading your current review work…" }));
    $("annotation-list").replaceChildren();
  }
  $("annotation-status").textContent = cached ? "Refreshing saved progress…" : "";
  $("annotation-status").className = "";
  try { await loadReviewerProgress(); $("annotation-status").textContent = ""; }
  catch (error) { $("annotation-status").textContent = error.message; $("annotation-status").className = "error"; }
}

async function downloadReviewerProgress() {
  const progress = await loadReviewerProgress();
  const blob = new Blob([`${JSON.stringify(progress, null, 2)}\n`], { type: "application/json" });
  saveBlob(blob, `perla-${state.user.id}-${state.split}-annotations.json`);
}

async function downloadAllFeedback() {
  await downloadResponse(
    "/api/reviewer-feedback-export",
    "perla-reviewer-feedback.zip",
  );
}

function saveBlob(blob, filename) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 0);
}

async function downloadResponse(url, filename) {
  try { saveBlob(await api.download(url), filename); }
  catch (error) { throw presentRequestError(error); }
}

async function downloadStudyJson() {
  const { paperId, split } = state;
  const bundle = await request(`/api/paper/${split}/${encodeURIComponent(paperId)}`);
  const blob = new Blob([`${JSON.stringify(bundle.ground_truth, null, 2)}\n`], { type: "application/json" });
  saveBlob(blob, `${paperId}.${split}.revision-${bundle.revision}.study.json`);
  return bundle.revision;
}

async function downloadReviewWorkbook(deviceId = null) {
  const { paperId, split } = state;
  const query = deviceId ? `?device=${encodeURIComponent(deviceId)}` : "";
  const scope = deviceId ? `.${deviceId}` : "";
  await downloadResponse(
    `/api/review-workbook/${split}/${encodeURIComponent(paperId)}${query}`,
    `${paperId}${scope}.review.xlsx`,
  );
}

async function uploadReviewWorkbook(file) {
  if (!file) return;
  if (!window.confirm("Upload this reviewed workbook? Valid corrections and record decisions will be saved together as one review revision.")) {
    $("review-workbook-file").value = "";
    return;
  }
  const form = new FormData();
  form.append("workbook", file);
  form.append("filename", file.name);
  setStatus("Validating the workbook and the complete study…");
  try {
    reviewSession.replaceBundle(await request(
      `/api/review-workbook/${state.split}/${encodeURIComponent(state.paperId)}`,
      { method: "POST", body: form },
    ));
    renderStudy();
    await loadReviewerProgress();
    const importMode = state.bundle.events.at(-1)?.details?.workbook_import_mode;
    setStatus(
      state.bundle.workbook_archived === false
        ? "Review changes were saved, but the original Excel file could not be archived. Please keep your local copy and contact the administrator."
        : importMode === "comments_only_from_older_workbook"
          ? "Excel comments and the original workbook were saved. Because the workbook was based on an older paper revision, its value edits were not applied."
          : "Reviewed workbook saved as one validated revision and archived. The import is visible in My work & undo.",
      state.bundle.workbook_archived === false,
    );
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    $("review-workbook-file").value = "";
  }
}

async function downloadPaper(source) {
  const { paperId, split } = state;
  const suffix = source === "supplement" ? ".supplement.pdf" : ".pdf";
  const url = `/api/pdf/${encodeURIComponent(paperId)}?source=${source}&split=${encodeURIComponent(split)}`;
  await downloadResponse(url, `${paperId}${suffix}`);
}

async function runDownload(button, loadingMessage, completeMessage, operation) {
  const label = button.textContent;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.textContent = "Preparing…";
  setFileStatus(loadingMessage);
  try {
    const result = await operation();
    setFileStatus(typeof completeMessage === "function" ? completeMessage(result) : completeMessage);
  } catch (error) {
    setFileStatus(error.message, true);
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.textContent = label;
  }
}

function setFileStatus(message, error = false) {
  for (const id of ["file-action-status", "files-status"]) {
    const status = $(id);
    status.hidden = false;
    status.textContent = message;
    status.className = error ? "error" : "success";
  }
  setStatus(message, error);
}

async function downloadGroundTruth() {
  await downloadResponse(
    `/api/ground-truth-export/${state.split}/${encodeURIComponent(state.paperId)}`,
    `${state.paperId}.ground-truth.zip`,
  );
}

async function importPaper(event) {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  try {
    $("import-status").textContent = "Importing and validating…";
    const bundle = await request("/api/papers/import", { method: "POST", body: form });
    reviewSession.reset(form.get("split"));
    $("split").value = state.split;
    $("import-dialog").close();
    await loadPapers();
    await selectPaper(bundle.paper_id);
  } catch (error) { $("import-status").textContent = error.message; }
}

const jvTable = createJvTable({ document, element, context: () => ({ bundle: state.bundle }), humanLabel });
fillMaterialDatalists(document, element);
const recordEditor = createRecordEditor({
  document, element, context: () => ({ bundle: state.bundle, studySchema: state.studySchema, mode: state.mode }),
  collections: COLLECTIONS, humanLabel, singularCollection, recordKey, recordReferences,
  entityTitle, linkedRecordSummary, reviewReferencedRecord, focusCitation,
  checkGrounding: async values => (await request(
    `/api/grounding-checks/${encodeURIComponent(state.split)}/${encodeURIComponent(state.paperId)}`,
    { method: "POST", body: JSON.stringify({ values }) },
  )).results,
});

$("split").addEventListener("change", async (event) => { if (!leaveRecordEditor()) { event.target.value = state.split; return; } state.pdfAbortController?.abort(); reviewSession.reset(event.target.value); state.papers = []; state.annotations = null; state.censusDraft = null; state.editingCensus = false; $("workspace").hidden = true; $("empty-title").textContent = "Choose a paper"; $("empty-message").textContent = "Review the extracted records beside the paper, record what is missing, and count information that appears only in main-text figures."; $("empty-state").hidden = false; try { await loadPapers(); } catch (error) { showStartupError(error); } });
$("toggle-paper-list").addEventListener("click", () => setPaperListOpen(document.querySelector("main").classList.contains("paper-list-hidden")));
document.querySelectorAll("[data-workspace-view]").forEach((button) => button.addEventListener("click", () => setWorkspaceView(button.dataset.workspaceView)));
$("paper-filter").addEventListener("input", renderPapers);
$("submit-audit").addEventListener("click", submitAudit);
$("edit-census").addEventListener("click", editSavedCensus);
$("figure-review-filter").addEventListener("change", (event) => {
  updateCensusDraft();
  state.figureReviewFilter = event.target.value;
  state.figureQueueIndex = filteredFigureIndexes()[0] ?? 0;
  renderFigurePanels();
});
$("previous-figure-panel").addEventListener("click", () => moveFigurePanel(-1));
$("next-figure-panel").addEventListener("click", () => moveFigurePanel(1));
$("add-figure-panel").addEventListener("click", () => {
  updateCensusDraft();
  state.censusDraft.main_text_figure_census.panels.push(emptyFigurePanel());
  state.figureReviewFilter = "all";
  state.figureQueueIndex = state.censusDraft.main_text_figure_census.panels.length - 1;
  state.censusDirty = true;
  persistLocalCensusDraft();
  renderFigurePanels();
  $("figure-panels").scrollIntoView({ behavior: "smooth", block: "nearest" });
});
$("retry-pdf").addEventListener("click", () => navigatePdf(state.source, state.page));
$("pdf-source").addEventListener("change", (event) => navigatePdf(event.target.value, 1));
$("previous-page").addEventListener("click", () => navigatePdf(state.source, state.page - 1));
$("next-page").addEventListener("click", () => navigatePdf(state.source, state.page + 1));
$("page-number").addEventListener("change", (event) => navigatePdf(state.source, Number(event.target.value)));
$("page-number").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    navigatePdf(state.source, Number(event.target.value));
  }
});
$("clear-citation").addEventListener("click", clearCitation);
document.querySelectorAll("[data-tab]").forEach((button) => button.addEventListener("click", () => setTab(button.dataset.tab)));
document.querySelectorAll(".complete-stage").forEach((button) => button.addEventListener("click", () => completeStage(button.dataset.stage)));
$("add-record").addEventListener("click", addMissingRecord);
$("new-record-kind").addEventListener("change", renderNewRecordSources);
$("record-status-filter").addEventListener("change", () => { state.queueIndex = 0; state.queueKey = null; renderReviewQueue(); });
$("record-kind-filter").addEventListener("change", () => { state.queueIndex = 0; state.queueKey = null; renderReviewQueue(); });
$("previous-record").addEventListener("click", () => moveQueue(-1));
$("next-record").addEventListener("click", () => moveQueue(1));
$("show-fields-editor").addEventListener("click", () => recordEditor.setMode("fields"));
$("show-json-editor").addEventListener("click", () => recordEditor.setMode("json"));
$("resume-record-action").addEventListener("click", resumePendingAction);
$("cancel-record-action").addEventListener("click", cancelPendingAction);
$("show-unresolved").addEventListener("click", () => {
  $("record-status-filter").value = "unresolved";
  $("record-kind-filter").value = "all";
  state.queueKey = null;
  state.queueIndex = 0;
  setTab("records");
  renderReviewQueue();
});
$("close-record").addEventListener("click", leaveRecordEditor);
$("cancel-record").addEventListener("click", leaveRecordEditor);
$("save-record").addEventListener("click", () => saveRecord());
$("save-record-another").addEventListener("click", () => saveRecord({ another: true }));
$("remove-record").addEventListener("click", removeRecord);
$("confirm-merge").addEventListener("click", confirmMerge);
$("continue-reclassify").addEventListener("click", continueReclassification);
$("reload-paper").addEventListener("click", reloadLatestPaper);
$("reload-paper-dialog").addEventListener("click", reloadLatestPaper);
$("search-evidence").addEventListener("click", () => searchEvidence());
$("evidence-query").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); searchEvidence(); } });
$("jv-search-evidence").addEventListener("click", () => searchEvidence("jv-"));
$("jv-evidence-query").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); searchEvidence("jv-"); } });
for (const prefix of ["", "jv-"]) {
  $(`${prefix}evidence-all`).addEventListener("change", () => searchEvidence(prefix));
}
document.querySelectorAll("[data-workflow-mode]").forEach((button) => button.addEventListener("click", () => {
  if (!state.bundle || button.dataset.workflowMode === state.mode) return;
  rememberMode(localStorage, state.split, state.paperId, button.dataset.workflowMode);
  setWorkflowMode(button.dataset.workflowMode);
  renderStudy();
}));
$("save-jv").addEventListener("click", saveJvTable);
$("close-jv").addEventListener("click", leaveRecordEditor);
$("cancel-jv").addEventListener("click", leaveRecordEditor);

$("open-files").addEventListener("click", () => $("files-dialog").showModal());
$("download-truth").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing the adjudicated PR bundle…",
  "Downloaded the adjudicated PR bundle.",
  downloadGroundTruth,
));
$("download-study-json").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing the latest validated study JSON…",
  (revision) => `Downloaded study JSON from revision ${revision}. Local changes are not saved in the workbench.`,
  downloadStudyJson,
));
$("download-review-workbook").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing an editable workbook for the latest paper revision…",
  "Downloaded the all-record Excel review workbook.",
  () => downloadReviewWorkbook(),
));
$("download-review-workbook-dialog").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing an editable workbook for the latest paper revision…",
  "Downloaded the all-record Excel review workbook.",
  () => downloadReviewWorkbook(),
));
$("review-workbook-file").addEventListener("change", (event) => uploadReviewWorkbook(event.target.files[0]));
$("download-main-pdf").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing the main paper PDF…",
  "Downloaded the main paper PDF.",
  () => downloadPaper("main"),
));
$("download-supplement-pdf").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing the supporting information PDF…",
  "Downloaded the supporting information PDF.",
  () => downloadPaper("supplement"),
));
$("open-annotations").addEventListener("click", openReviewerProgress);
const finalization = createFinalizationQueue({
  request,
  context: () => ({ split: state.split, paperId: state.paperId, papers: state.papers, canImportPlan: state.user.role === "admin" }),
  download: downloadResponse,
  saveBlob,
  openRecord: async (paperId, key) => {
    await selectPaper(paperId);
    state.queueKey = key || null;
    $("record-status-filter").value = "all";
    $("record-kind-filter").value = "all";
    setTab("records");
  },
  showCitation: async (paperId, citation) => { await selectPaper(paperId); await focusCitation(citation); },
});
$("open-finalization").addEventListener("click", () => finalization.open());

$("download-all-feedback").addEventListener("click", (event) => runDownload(
  event.currentTarget,
  "Preparing all reviewer feedback…",
  "Downloaded all reviewer feedback.",
  downloadAllFeedback,
));
$("show-current-annotations").addEventListener("click", () => setAnnotationView("current"));
$("show-annotation-history").addEventListener("click", () => setAnnotationView("history"));
$("reset-annotations").addEventListener("click", resetReviewerProgress);
$("download-annotations").addEventListener("click", async () => {
  try {
    await downloadReviewerProgress();
    $("annotation-status").textContent = "Downloaded your current persisted annotations.";
    $("annotation-status").className = "success";
  } catch (error) { $("annotation-status").textContent = error.message; $("annotation-status").className = "error"; }
});
$("open-import").addEventListener("click", () => $("import-dialog").showModal());
$("close-import").addEventListener("click", () => $("import-dialog").close());
$("cancel-import").addEventListener("click", () => $("import-dialog").close());
$("import-form").addEventListener("submit", importPaper);
document.addEventListener("keydown", (event) => {
  if (state.tab === "inventory" && !document.querySelector("dialog[open]") && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
    const key = event.key.toLowerCase();
    if (key === "arrowright" || key === "j") moveFigurePanel(1);
    else if (key === "arrowleft" || key === "k") moveFigurePanel(-1);
    else if (key === "v") confirmCurrentFigurePanel();
    else return;
    event.preventDefault();
    return;
  }
  if (state.tab !== "records" || $("record-dialog").open || ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) return;
  const entry = currentEntry().entry;
  if (!entry) return;
  const key = event.key.toLowerCase();
  if (key === "arrowright" || key === "j") moveQueue(1);
  else if (key === "arrowleft" || key === "k") moveQueue(-1);
  else if (key === "v") decideEntry(entry, "verified");
  else if (key === "u") decideEntry(entry, "uncertain");
  else if (key === "c") beginCorrection(entry);
  else return;
  event.preventDefault();
});

function showStartupError(error) {
  if (error.status === 401) {
    state.user = null;
    if (internalSignInEnabled()) localStorage.removeItem(REVIEW_TOKEN_KEY);
    showSignIn("Your session expired. Sign in again to continue; your saved reviews are unchanged.");
    return;
  }
  $("paper-load-status").hidden = true;
  $("empty-title").textContent = "The review workspace did not load";
  $("empty-message").textContent = `${error.message} Your saved reviews are unchanged.`;
  $("retry-startup").hidden = false;
  $("reviewer").textContent = state.user?.name || "Not connected";
}

async function startApp() {
  $("retry-startup").hidden = true;
  $("empty-title").textContent = "Loading review workspace…";
  $("empty-message").textContent = "Signing you in and fetching the paper list.";
  try {
    if (!state.user) await loadSession();
    await loadPapers();
    $("empty-title").textContent = "Choose a paper";
    $("empty-message").textContent = "Compare extracted records with the paper and correct anything that is wrong or missing.";
  } catch (error) { showStartupError(error); }
}

$("retry-startup").addEventListener("click", startApp);

$("use-email-sign-in").addEventListener("click", showClerkSignIn);
$("use-project-password").addEventListener("click", showInternalSignIn);

initializeWorkspaceLayout();

$("internal-sign-in").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  submit.disabled = true;
  $("login-status").textContent = "Signing in…";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: $("login-email").value, password: $("login-password").value }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "Sign-in failed.");
    localStorage.setItem(REVIEW_TOKEN_KEY, payload.token);
    state.user = payload.user;
    $("reviewer").textContent = payload.user.name;
    $("download-all-feedback").hidden = false;
    $("open-finalization").hidden = !payload.user.can_finalize;
    $("login-password").value = "";
    showWorkbench();
    await startApp();
  } catch (error) {
    showSignIn(error.message);
  } finally {
    submit.disabled = false;
  }
});

$("sign-out").addEventListener("click", () => {
  localStorage.removeItem(REVIEW_TOKEN_KEY);
  state.user = null;
  state.papers = [];
  showSignIn("Signed out.");
});

// Native details elements keep these lightweight menus keyboard-accessible. Closing
// an open menu when focus moves elsewhere gives them the predictable behaviour of
// an application popover without introducing a custom menu component.
document.addEventListener("click", (event) => {
  document.querySelectorAll("details.global-menu[open], details.record-options[open]").forEach((menu) => {
    if (!menu.contains(event.target)) menu.open = false;
  });
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const openMenus = [...document.querySelectorAll("details.global-menu[open], details.record-options[open]")];
  openMenus.forEach((menu) => { menu.open = false; });
  openMenus.at(-1)?.querySelector("summary")?.focus();
});

try {
  if (await initializeAuthentication()) {
    showWorkbench();
    await startApp();
  }
} catch (error) {
  showSignIn(error.message);
}
