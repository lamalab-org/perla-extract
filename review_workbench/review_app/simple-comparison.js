import {
  alignBlocks, citationLineIndexes, doiFromPaperId, mergeScorers, missingVotes, paperFromCrossref,
  openQuestions, questionTexts, renderBlock, renderCountTable, renderPairs, renderReferences,
  renderScoreTable, sectionsOf,
  sideMarks, sourceDetails, sourceModels, sourceName, sourceTitle, statementBlocks, voteText,
} from "./simple-view.js";

const $ = (id) => document.getElementById(id);
const TOKEN_KEY = "review-token";
const PAPER_HEIGHT_KEY = "simple-comparison-paper-height";
const DRAFT_KEY = "simple-comparison-draft";
const SCORER_KEY = "simple-comparison-scorers";
const LABELS = ["A", "B"];
const VOTES = [["A", "A is better"], ["B", "B is better"], ["equal", "Equal"], ["cannot_judge", "Cannot judge"]];
// The same page shows both views; the server decides who may see the transparent one.
const VIEW = window.location.pathname.endsWith("/transparent") ? "transparent" : "reviewer";
const TRANSPARENT = VIEW === "transparent";
const state = {
  authMode: "local", clerk: null, clerkListenerAdded: false, starting: false, user: null,
  comparisons: [], current: null, source: "main", page: 1, pageCount: 1, pdfUrl: null,
  pageLines: null, activeCitation: null, activeSeconds: 0, lastTick: Date.now(),
  pageRequest: 0, votes: {}, sections: [],
  answers: {}, step: 1, truth: "A", openDomains: new Set(), scorers: null,
};

// ---- Transport and sign-in (same contract as the other review pages) ----

async function headers(extra = {}) {
  const local = localStorage.getItem(TOKEN_KEY);
  if (local) return { ...extra, Authorization: `Bearer ${local}` };
  const token = await state.clerk?.session?.getToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

async function request(url, options = {}) {
  const response = await fetch(url, { ...options, headers: await headers(options.headers || {}) });
  if (!response.ok) {
    const value = response.headers.get("content-type")?.includes("json") ? await response.json() : await response.text();
    const error = new Error(value.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return response;
}

const requestJson = async (url, options) => (await request(url, options)).json();

function loadScript(src, attributes = {}) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    Object.entries(attributes).forEach(([key, value]) => script.setAttribute(key, value));
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
}

const internalSignInEnabled = () => state.authMode === "internal" || state.authMode === "internal_or_clerk";
const clerkSignInEnabled = () => state.authMode === "clerk" || state.authMode === "internal_or_clerk";

async function initializeAuth() {
  const response = await fetch("/api/auth/config");
  if (!response.ok) throw new Error("The sign-in service is temporarily unavailable.");
  const config = await response.json();
  if (!config.enabled && config.mode !== "local") {
    throw new Error("Authentication is not completely configured for this deployment.");
  }
  state.authMode = config.enabled ? config.mode : "local";
  if (!localStorage.getItem(TOKEN_KEY) && clerkSignInEnabled() && !state.clerk) {
    await loadScript(`${config.frontend_api}/npm/@clerk/ui@1/dist/ui.browser.js`, { crossorigin: "anonymous" });
    await loadScript(`${config.frontend_api}/npm/@clerk/clerk-js@6/dist/clerk.browser.js`, {
      crossorigin: "anonymous", "data-clerk-publishable-key": config.publishable_key,
    });
    await window.Clerk.load({ ui: { ClerkUI: window.__internal_ClerkUICtor } });
    state.clerk = window.Clerk;
    if (!state.clerkListenerAdded) {
      state.clerk.addListener(({ session }) => {
        if (session && !state.user) start().catch(showAuthenticationError);
      });
      state.clerkListenerAdded = true;
    }
  }
  try {
    state.user = (await requestJson("/api/session")).user;
  } catch (error) {
    if (error.status === 401 && localStorage.getItem(TOKEN_KEY)) {
      localStorage.removeItem(TOKEN_KEY);
      return initializeAuth();
    }
    if (error.status === 401) { showSignIn(); return false; }
    throw error;
  }
  $("auth-gate").hidden = true;
  $("simple-app").hidden = false;
  $("reviewer").textContent = state.user.name;
  const admin = state.user.role === "admin";
  $("open-create").hidden = !admin;
  $("view-switch").hidden = !admin;
  $("download-export").hidden = !admin;
  return true;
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
  $("auth-help").textContent = "Use an available email sign-in method to continue.";
  state.clerk?.mountSignIn($("clerk-sign-in"));
}

function showSignIn(message = "") {
  $("simple-app").hidden = true;
  $("auth-gate").hidden = false;
  $("retry-auth").hidden = true;
  $("login-status").textContent = message;
  if (internalSignInEnabled()) showInternalSignIn();
  else showClerkSignIn();
}

function showAuthenticationError(error) {
  $("simple-app").hidden = true;
  $("auth-gate").hidden = false;
  $("auth-title").textContent = "The sign-in service did not load";
  $("auth-help").textContent = "Your answers are unchanged. Check your connection and try again.";
  for (const id of ["internal-sign-in", "clerk-sign-in", "use-email-sign-in", "use-project-password"]) $(id).hidden = true;
  $("retry-auth").hidden = false;
  $("login-status").textContent = error?.message || String(error);
}

// ---- Assignment list ----

async function refreshList() {
  state.comparisons = (await requestJson(`/api/${VIEW}-comparisons`)).comparisons;
  renderList();
}

const reviewText = (review) => `${review.reviewer_id}: ${review.status}${review.unblinded.length ? ", not blind" : ""}`;

function listItem(item) {
  const button = element("button");
  button.type = "button";
  button.setAttribute("aria-current", String(item.comparison_id === state.current?.comparison_id));
  if (TRANSPARENT) {
    button.append(element("strong", "", item.comparison_id));
    for (const label of LABELS) {
      const source = item.candidates[label];
      const models = sourceModels(source);
      button.append(element("small", "list-source", `${label}: ${sourceTitle(source)}${models ? ` (${models})` : ""}`));
    }
    const created = item.created_at.slice(0, 16).replace("T", " ");
    button.append(element("small", "", `${created} · ${item.reviews.map(reviewText).join("; ")}`));
    button.title = item.title;
  } else {
    const progress = item.progress ? ` · ${item.progress.submitted}/${item.progress.assigned} answered` : "";
    button.append(
      element("strong", "", item.title),
      element("small", "", `${item.assigned ? (item.submitted ? "Answered" : "Open") : "Not assigned to you"}${progress}`),
    );
    button.disabled = !item.assigned;
  }
  button.onclick = () => openComparison(item.comparison_id);
  return button;
}

function renderList() {
  $("list-title").textContent = TRANSPARENT ? "All comparisons" : "Assigned papers";
  if (TRANSPARENT) $("list-hint").textContent = "With the source of both sides, newest first. Nothing can be voted on here.";
  $("comparison-list").replaceChildren(...(state.comparisons.length
    ? state.comparisons.map(listItem)
    : [element("p", "muted", TRANSPARENT ? "There are no comparisons yet." : "No comparisons are assigned to you yet.")]));
}

/** Both views of the same comparison, one click apart. */
function renderViewSwitch() {
  const id = state.current?.comparison_id;
  document.querySelectorAll("#view-switch a").forEach((link) => {
    const query = id ? `?comparison=${encodeURIComponent(id)}` : "";
    link.href = `/simple-compare/${link.dataset.view}${query}`;
    link.setAttribute("aria-current", String(link.dataset.view === VIEW));
  });
}

/** Opening the transparent view before voting cannot be undone, so ask first. */
function confirmUnblinding(event) {
  const review = state.current;
  if (TRANSPARENT || !review || review.preference || review.unblinded.length) return;
  const left = review.evaluation ? "checked the differences" : "voted";
  if (!confirm(`You have not ${left} yet. The transparent view shows where A and B come from, so your review is recorded as not blind. Open it anyway?`)) event.preventDefault();
}

// ---- Opening one comparison ----

async function openComparison(id) {
  setStatus("Loading…");
  try {
    state.current = await requestJson(`/api/${VIEW}-comparisons/${encodeURIComponent(id)}`);
  } catch (error) { setStatus(error.message, "error"); return; }
  if (TRANSPARENT) chooseReview(state.current.reviews.find((review) => review.reviewer_id === state.user.id) || state.current.reviews[0]);
  try { window.history.replaceState(null, "", `/simple-compare/${VIEW}?comparison=${encodeURIComponent(id)}`); } catch { /* the address is a convenience */ }
  state.activeCitation = null;
  state.lastTick = Date.now();
  $("simple-empty").hidden = true;
  $("simple-workspace").hidden = false;
  $("download-export").disabled = false;
  const select = $("pdf-source");
  select.replaceChildren(...(state.current.sources.length ? state.current.sources : ["main"]).map((source) => {
    const option = document.createElement("option");
    option.value = source;
    option.textContent = sourceName(source);
    return option;
  }));
  renderAll();
  showStep(TRANSPARENT ? 3 : state.current.evaluation ? 2 : 1);
  renderList();
  renderViewSwitch();
  setCitationStatus("Click underlined text in A or B to see its quote in the paper. Click again for its next quote.");
  await showPage("main", 1);
}

function renderAll() {
  restoreDraft();
  renderComparison();
  renderDecision();
  renderQuestions();
  renderResults();
  renderSources();
}

// ---- Transparent view ----

/** Show one reviewer's votes and answers; the rest of the page does not depend on it. */
function chooseReview(review) {
  state.review = review;
  Object.assign(state.current, { evaluation: review?.evaluation || null, preference: review?.preference || null });
}

/** "A" for reviewers; "A · Model run: sol-only" in the transparent view. */
function sideTitle(label) {
  const source = state.current.candidates[label].source;
  return source ? `Extraction ${label} · ${sourceTitle(source)}` : `Extraction ${label}`;
}

function renderSources() {
  const { unblinded, reviews } = state.current;
  const panel = $("source-panel");
  panel.hidden = !TRANSPARENT;
  const stages = TRANSPARENT ? state.review?.unblinded || [] : unblinded;
  $("unblinded-note").hidden = !stages.length;
  $("unblinded-note").textContent = stages.length
    ? `${TRANSPARENT ? `${state.review.reviewer_id} opened this view` : "You opened the transparent view"} before ${stages.includes("before_verdict") ? "voting" : "checking the differences"}. The review is recorded as not blind.`
    : "";
  if (!TRANSPARENT) return;
  const cards = LABELS.map((label) => {
    const { source } = state.current.candidates[label];
    const card = element("details", "source-card");
    card.append(element("summary", "", sideTitle(label)));
    const list = element("dl");
    for (const [name, value] of sourceDetails(source)) list.append(element("dt", "", name), element("dd", "", String(value)));
    card.append(list);
    const models = sourceModels(source);
    if (models) card.querySelector("summary").append(element("small", "", ` ${models}${source.cost_usd != null ? `, $${source.cost_usd.toFixed(2)}` : ""}`));
    return card;
  });
  const choose = element("label", "review-choice", "Votes and answers of ");
  const select = element("select");
  for (const review of reviews) {
    const option = element("option", "", reviewText(review));
    option.value = review.reviewer_id;
    select.append(option);
  }
  select.value = state.review?.reviewer_id || "";
  select.onchange = () => {
    const { step } = state;
    chooseReview(reviews.find((review) => review.reviewer_id === select.value));
    renderAll();
    showStep(step);
  };
  choose.append(select);
  panel.replaceChildren(...cards, choose);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/** One row with the same block of A and B; a missing block stays visible. */
function comparisonRow(nodes, kind = "", missing = "–") {
  const row = element("div", `comparison-row ${kind}`.trim());
  for (const label of LABELS) {
    const cell = element("div", "comparison-cell prose");
    cell.dataset.label = label;
    cell.append(nodes[label] || element("p", "muted not-reported", missing));
    row.append(cell);
  }
  return row;
}

function renderComparison() {
  const prose = Object.fromEntries(LABELS.map((label) => [label, state.current.candidates[label].prose]));
  const options = Object.fromEntries(LABELS.map((label) => [label, {
    label, onCite: showCitation, onToggle: toggleDetails,
    references: new Map((prose[label].references || []).map((reference) => [reference.number, reference])),
  }]));
  const sides = Object.fromEntries(LABELS.map((label) => [label, sectionsOf(prose[label])]));
  state.sections = sides.A;
  const titles = comparisonRow(Object.fromEntries(LABELS.map((label) => [label, element("strong", "candidate-title", sideTitle(label))])));
  $("comparison-titles").replaceChildren(...titles.childNodes);
  const intro = comparisonRow(Object.fromEntries(LABELS.map((label) => [label, element("p", "", prose[label].intro || "")])));
  $("comparison-intro").replaceChildren(...intro.childNodes);
  $("comparison-intro").hidden = !prose.A.intro;

  $("subheads").replaceChildren(...sides.A.map((section, index) => {
    const node = element("section", "subhead");
    node.id = `subhead-${section.key}`;
    node.dataset.subhead = section.key;
    node.append(element("h3", "", `${index + 1}  ${section.title}`));
    const other = sides.B.find((item) => item.key === section.key)?.blocks || [];
    const rows = alignBlocks(section.blocks, other);
    if (!rows.length) node.append(comparisonRow({}));
    for (const row of rows) {
      node.append(comparisonRow(Object.fromEntries(LABELS.map((label) => [
        label, row[label] && renderBlock(document, row[label], options[label]),
      ])), (row.A || row.B).kind === "heading" ? "heading-row" : "", (row.A || row.B).kind === "details" ? `${(row.A || row.B).label} (none)` : "–"));
    }
    if (state.current.voted_subheads.includes(section.key)) {
      node.append(voteBar(section));
      markVote(node, section.key);
    }
    return node;
  }));
  $("references").replaceChildren(...comparisonRow(Object.fromEntries(LABELS.map((label) => [
    label, renderReferences(document, prose[label], options[label]),
  ]))).childNodes);
  $("subhead-nav").replaceChildren(...sides.A.map((section, index) => {
    const button = element("button", "", `${index + 1} ${section.title}`);
    button.type = "button";
    button.dataset.subhead = section.key;
    button.onclick = () => $(`subhead-${section.key}`).scrollIntoView({ block: "start", behavior: "smooth" });
    return button;
  }));
  $("comparison-scroll").scrollTop = 0;
}

/** Colour the cells of both columns, and name the choice in the heading. */
function markSides(root, choice, sides, attribute) {
  const marks = sideMarks(choice, sides);
  root.querySelectorAll(`[data-${attribute}]`).forEach((node) => {
    const mark = marks[node.dataset[attribute]];
    if (mark) node.dataset.mark = mark;
    else delete node.dataset.mark;
  });
}

function markVote(node, key) {
  const choice = state.votes[key]?.choice;
  markSides(node, choice, LABELS, "label");
  const title = node.querySelector("h3");
  title.querySelector(".vote-badge")?.remove();
  if (choice) title.append(element("span", `vote-badge vote-${choice}`, voteText(choice)));
}

/** The overall choice colours the column titles, which stay in view. */
function markOverall() {
  markSides($("comparison-titles"), document.querySelector('input[name="choice"]:checked')?.value, LABELS, "label");
}

/** Open or close a collapsed part on both sides, and remember that it was opened. */
function toggleDetails(key, open) {
  for (const node of document.querySelectorAll("#subheads [data-details]")) {
    if (node.dataset.details !== key) continue;
    node.open = open;
    const subhead = node.closest("[data-subhead]").dataset.subhead;
    if (!open || evaluated() || !state.current.voted_subheads.includes(subhead)) continue;
    const opened = (vote(subhead).opened_details ||= []);
    if (!opened.includes(key)) { opened.push(key); saveDraft(); }
  }
}

// ---- Votes per subhead ----

/** Whether the votes of page 1 are locked. */
const evaluated = () => TRANSPARENT || Boolean(state.current?.preference || state.current?.evaluation);

function vote(key) {
  state.votes[key] ||= { choice: null, comment: "", active_seconds: 0, opened_details: [] };
  return state.votes[key];
}

function voteBar(section) {
  const bar = element("fieldset", "vote-bar");
  bar.disabled = evaluated();
  bar.append(element("legend", "visually-hidden", `Your vote on ${section.title}`));
  const choices = element("div", "decision-choices");
  for (const [value, text] of VOTES) {
    const label = element("label");
    const input = element("input");
    input.type = "radio";
    input.name = `vote-${section.key}`;
    input.value = value;
    input.checked = vote(section.key).choice === value;
    input.onchange = () => {
      vote(section.key).choice = value;
      markVote($(`subhead-${section.key}`), section.key);
      saveDraft();
      renderProgress();
    };
    label.append(input, document.createTextNode(` ${text}`));
    choices.append(label);
  }
  const comment = element("input", "vote-comment");
  comment.type = "text";
  comment.maxLength = 5000;
  comment.placeholder = "Comment (optional)";
  comment.setAttribute("aria-label", `Comment on ${section.title}`);
  comment.value = vote(section.key).comment;
  comment.oninput = () => { vote(section.key).comment = comment.value; saveDraft(); };
  // Enter in a comment must not submit all votes.
  comment.onkeydown = (event) => { if (event.key === "Enter") event.preventDefault(); };
  bar.append(element("strong", "decision-question", section.title), choices, comment);
  return bar;
}

const draftKey = () => `${DRAFT_KEY}:${state.user.id}:${state.current.comparison_id}`;

/** Unsent votes stay in this browser, bound to the texts they were given for. */
function saveDraft() {
  if (TRANSPARENT || !state.current || state.current.preference) return;
  try {
    localStorage.setItem(draftKey(), JSON.stringify({
      hashes: LABELS.map((label) => state.current.candidates[label].prose_sha256),
      votes: state.votes, activeSeconds: state.activeSeconds,
      choice: document.querySelector('input[name="choice"]:checked')?.value || null,
      justification: $("justification").value,
      answers: state.answers,
    }));
  } catch { /* storage is optional */ }
}

function restoreDraft() {
  state.votes = {};
  state.activeSeconds = 0;
  state.draft = null;
  state.answers = {};
  const { preference, evaluation } = state.current;
  if (preference || evaluation) state.votes = structuredClone((evaluation || preference).subheads || {});
  if (preference) { state.answers = structuredClone(preference.answers || {}); return; }
  if (TRANSPARENT) return;
  try {
    const draft = JSON.parse(localStorage.getItem(draftKey()) || "null");
    const hashes = LABELS.map((label) => state.current.candidates[label].prose_sha256);
    if (!draft || String(draft.hashes) !== String(hashes)) return;
    if (!evaluation) state.votes = draft.votes || {};
    state.answers = draft.answers || {};
    state.activeSeconds = draft.activeSeconds || 0;
    state.draft = draft;
  } catch { /* storage is optional */ }
}

function renderProgress() {
  const voted = state.current.voted_subheads;
  const missing = missingVotes(state.sections, voted, state.votes);
  const done = evaluated();
  $("vote-progress").hidden = !voted.length;
  $("vote-progress").textContent = `${voted.length - missing.length} of ${voted.length} voted`;
  $("decision-fields").disabled = done || missing.length > 0;
  $("overall-hint").textContent = missing.length && !done
    ? `Vote on these subheads first: ${missing.join(", ")}.`
    : voted.length ? "Your overall choice is independent of the votes above." : "";
  document.querySelectorAll("#subhead-nav button").forEach((button) => {
    button.classList.toggle("voted", Boolean(state.votes[button.dataset.subhead]?.choice));
  });
}

function renderDecision() {
  const { preference, evaluation, two_steps: twoSteps } = state.current;
  const submitted = evaluation || preference;
  const entered = submitted || state.draft;
  document.querySelectorAll('input[name="choice"]').forEach((input) => { input.checked = input.value === entered?.choice; });
  $("justification").value = entered?.justification || "";
  $("submit-choice").textContent = submitted ? "Verdict submitted" : twoSteps ? "Submit verdict and check differences" : "Submit all votes";
  const who = TRANSPARENT ? state.review?.reviewer_id : "You";
  setStatus(submitted ? `${who} chose ${submitted.choice} overall. Submitted votes cannot be changed.` : TRANSPARENT ? `${who || "Nobody"} has not voted yet. Votes are given in the reviewer view.` : "", submitted ? "done" : "");
  markOverall();
  renderProgress();
}

// ---- Page 2: differences ----

function showStep(step) {
  const { two_steps: twoSteps, evaluation } = state.current;
  // Reviewers never see the results; the transparent view has all pages open.
  const open = { 1: true, 2: twoSteps && (TRANSPARENT || Boolean(evaluation)), 3: TRANSPARENT };
  state.step = open[step] ? step : 1;
  $("decision").hidden = state.step !== 1;
  $("verdict").hidden = state.step !== 2;
  $("results").hidden = state.step !== 3;
  document.querySelectorAll(".step-tabs").forEach((tabs) => { tabs.hidden = !twoSteps && !TRANSPARENT; });
  document.querySelectorAll(".step-tabs button").forEach((button) => {
    const number = Number(button.dataset.step);
    button.hidden = (number === 2 && !twoSteps) || (number === 3 && !TRANSPARENT);
    button.setAttribute("aria-current", String(number === state.step));
    button.disabled = !open[number];
    button.title = open[number] ? "" : "Submit your verdict on page 1 first.";
  });
}

// ---- Page 3: scores ----

/** The chosen scoring functions; at least one, and all of them at first. */
function chosenScorers() {
  const available = state.current.results.scorers;
  if (!state.scorers) {
    try { state.scorers = JSON.parse(localStorage.getItem(SCORER_KEY) || "null"); } catch { /* storage is optional */ }
  }
  const chosen = available.filter(({ key }) => !Array.isArray(state.scorers) || state.scorers.includes(key));
  return chosen.length ? chosen : available;
}

function renderScorerButtons(chosen) {
  const keys = chosen.map(({ key }) => key);
  $("scorer-buttons").replaceChildren(...state.current.results.scorers.map((scorer) => {
    const button = element("button", "scorer-button", scorer.title);
    button.type = "button";
    button.title = `${scorer.summary} Version: ${scorer.version}.`;
    button.setAttribute("aria-pressed", String(keys.includes(scorer.key)));
    button.onclick = () => {
      const next = keys.includes(scorer.key) ? keys.filter((key) => key !== scorer.key) : [...keys, scorer.key];
      if (!next.length) return;
      state.scorers = next;
      try { localStorage.setItem(SCORER_KEY, JSON.stringify(next)); } catch { /* storage is optional */ }
      renderSimilarity();
    };
    return button;
  }));
  $("scorer-notes").replaceChildren(...chosen.map((scorer) => {
    const line = element("li");
    line.append(element("strong", "", `${scorer.title} `), document.createTextNode(`(version ${scorer.version}): ${[scorer.summary, ...scorer.notes].join(" ")}`));
    return line;
  }));
}

/** The scores of one extraction against the one that is taken as true. */
function renderSimilarity() {
  const scored = state.truth === "A" ? "B" : "A";
  const chosen = chosenScorers();
  renderScorerButtons(chosen);
  document.querySelectorAll('input[name="truth"]').forEach((input) => { input.checked = input.value === state.truth; });
  document.querySelectorAll(".truth-choice label").forEach((label) => {
    const input = label.querySelector("input");
    label.replaceChildren(input, document.createTextNode(` ${sideTitle(input.value)}`));
  });
  $("similarity-intro").textContent = `Scores of ${sideTitle(scored)}. Point at a score to read how it came about. Click a domain to see what each scoring compares, and every tested pair.`;
  $("similarity-scores").replaceChildren(renderScoreTable(document, {
    groups: chosen.map(({ key, title }) => ({ key, title })),
    metrics: [["precision", "Precision"], ["recall", "Recall"], ["f1", "F1"]],
    rows: mergeScorers(chosen, state.truth),
    details: (row) => {
      const all = element("div");
      for (const scorer of chosen) {
        if (!row.rows[scorer.key]) continue;
        const part = element("section", "scorer-details");
        part.append(element("h4", "", scorer.title), renderPairs(document, row.rows[scorer.key], state.truth, scorer.result_titles));
        all.append(part);
      }
      return all;
    },
    open: state.openDomains,
  }));
}

function renderResults() {
  if (!TRANSPARENT) return;
  renderSimilarity();
  const results = state.review?.results;
  $("reviewer-results").hidden = !results?.reviewer;
  if (!results?.reviewer) return;
  $("reviewer-scores").replaceChildren(renderScoreTable(document, {
    heading: "Based on",
    groups: LABELS.map((label) => ({ key: label, title: sideTitle(label) })),
    metrics: [["precision", "Precision"], ["recall", "Recall"]],
    rows: [
      { key: "checked", title: "Checked differences", ...results.reviewer.scores },
      { key: "estimate", title: "Whole paper (estimate)", ...results.estimated },
    ],
  }));
  $("reviewer-counts").replaceChildren(renderCountTable(document, {
    groups: [
      { title: "Questions", columns: [
        ["Asked", "Differences checked in this domain", (row) => row.questions],
        ["Cannot judge", "Questions that could not be decided; they count for neither side", (row) => row.undecided],
      ] },
      ...LABELS.map((label) => ({ title: sideTitle(label), columns: [
        ["Correct", `Statements of ${label} found correct, including less accurate wording`, (row) => row[label].correct],
        ["Wrong", `Statements of ${label} found wrong or not in the paper`, (row) => row[label].wrong],
        ["Missed", `Confirmed facts that ${label} does not state`, (row) => row[label].missed],
      ] })),
    ],
    rows: results.reviewer.counts,
  }));
}

function questionCard(question, index) {
  const { questions, preference } = state.current;
  const texts = questionTexts(question);
  const card = element("section", "question");
  card.dataset.question = question.id;
  const subhead = state.sections.find((section) => section.key === question.subhead)?.title || "";
  card.append(element("h3", "", `${index + 1} of ${questions.length}  ${question.subject}`));
  const body = element("div", "question-body prose");
  const where = question.records > 1 ? ` · concerns ${question.records} records` : "";
  body.append(element("p", "muted", `${subhead}${where}`), element("p", "decision-question", texts.title));
  const statements = statementBlocks(question);
  const sides = statements.map((_, position) => String(position + 1));
  const mark = () => markSides(card, state.answers[question.id]?.answer, sides, "statement");
  statements.forEach(({ block, references }, position) => {
    const statement = element("div", "statement");
    statement.dataset.statement = String(position + 1);
    if (question.stated_by) statement.append(element("small", "statement-source", sideTitle(question.stated_by[position])));
    statement.append(renderBlock(document, block, { label: block.label, references, onCite: showCitation }));
    body.append(statement);
  });
  const fields = element("fieldset", "vote-bar");
  fields.disabled = TRANSPARENT || Boolean(preference);
  fields.append(element("legend", "visually-hidden", `Your answer to question ${index + 1}`));
  const choices = element("div", "decision-choices");
  const given = state.answers[question.id] || { answer: null, comment: "" };
  const update = (change) => {
    state.answers[question.id] = { answer: null, comment: "", ...state.answers[question.id], ...change };
    mark();
    saveDraft();
    renderVerdict();
  };
  for (const [value, text] of texts.answers) {
    const label = element("label");
    const input = element("input");
    input.type = "radio";
    input.name = `question-${question.id}`;
    input.value = value;
    input.checked = given.answer === value;
    input.onchange = () => update({ answer: value });
    label.append(input, document.createTextNode(` ${text}`));
    choices.append(label);
  }
  const comment = element("input", "vote-comment");
  comment.type = "text";
  comment.maxLength = 5000;
  comment.placeholder = "Comment (optional), for example the correct value";
  comment.setAttribute("aria-label", `Comment on question ${index + 1}`);
  comment.value = given.comment || "";
  comment.oninput = () => update({ comment: comment.value });
  comment.onkeydown = (event) => { if (event.key === "Enter") event.preventDefault(); };
  fields.append(choices, comment);
  card.append(body, fields);
  mark();
  return card;
}

function renderQuestions() {
  const { questions, evaluation, preference } = state.current;
  $("question-intro").textContent = questions.length
    ? TRANSPARENT ? "The questions of the reviewer view, with the source of every statement." : "Check each statement in the paper. Statements are in random order and do not show which extraction they come from."
    : "The extractions do not differ in anything that can be asked.";
  $("questions").replaceChildren(...questions.map(questionCard));
  $("submit-verdict").textContent = preference ? "Answers submitted" : "Submit answers";
  setVerdictStatus(preference && evaluation && !TRANSPARENT ? "Thank you, your review is finished. Your answers cannot be changed." : "", "done");
  $("verdict-scroll").scrollTop = 0;
  renderVerdict();
}

function renderVerdict() {
  const { questions, evaluation, preference } = state.current;
  const open = openQuestions(questions, state.answers);
  $("question-progress").textContent = `${questions.length - open} of ${questions.length} answered`;
  $("verdict-fields").disabled = TRANSPARENT || Boolean(preference) || open > 0;
  $("verdict-hint").textContent = TRANSPARENT ? "Answers are given in the reviewer view." : open && !preference
    ? `Answer all questions first: ${open} open.`
    : evaluation ? `Your verdict from page 1 stays: ${evaluation.choice} is better.` : "";
}

function setVerdictStatus(text, tone = "") {
  $("verdict-status").textContent = text;
  $("verdict-status").dataset.tone = tone;
}

async function submitVerdict(event) {
  event.preventDefault();
  if (!state.current || state.current.preference) return;
  const open = openQuestions(state.current.questions, state.answers);
  if (open) { setVerdictStatus(`Answer all questions first: ${open} open.`, "error"); return; }
  if (!confirm("Submit your answers? You cannot change them afterwards.")) return;
  tick();
  setVerdictStatus("Submitting…");
  try {
    const known = new Set(state.current.questions.map((question) => question.id));
    state.current = await postJson("preference", {
      answers: Object.fromEntries(Object.entries(state.answers).filter(([id]) => known.has(id))),
    });
    try { localStorage.removeItem(draftKey()); } catch { /* storage is optional */ }
    renderQuestions();
    renderSources();
    await refreshList();
  } catch (error) { setVerdictStatus(error.message, "error"); }
}

/** Send one submission, bound to the texts that were shown. */
function postJson(kind, body) {
  return requestJson(`/api/simple-comparisons/${encodeURIComponent(state.current.comparison_id)}/${kind}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...body, active_seconds: state.activeSeconds,
      candidate_hashes: Object.fromEntries(LABELS.map((label) => [label, state.current.candidates[label].prose_sha256])),
    }),
  });
}

function setStatus(text, tone = "") {
  $("decision-status").textContent = text;
  $("decision-status").dataset.tone = tone;
}

// ---- Paper panel and citations ----

function setCitationStatus(text, citation = null) {
  const status = $("citation-status");
  status.replaceChildren();
  if (citation) {
    const strong = document.createElement("strong");
    strong.textContent = LABELS.includes(citation.label) ? `${citation.label} [${citation.number}] ` : `${citation.label} `;
    status.append(strong);
  }
  status.append(document.createTextNode(text));
  status.title = status.textContent;
}

async function showPage(source, page) {
  const ticket = ++state.pageRequest;
  state.source = source;
  state.page = page;
  $("pdf-source").value = source;
  $("page-number").value = page;
  $("pdf-status").textContent = "Loading source…";
  $("pdf-status").hidden = false;
  $("pdf-highlights").replaceChildren();
  const { paper_id: paperId, split } = state.current;
  const base = `${encodeURIComponent(paperId)}?${new URLSearchParams({ source, page: String(page), split })}`;
  try {
    const [image, text] = await Promise.all([
      request(`/api/pdf-page/${base}&scale=1.6`),
      requestJson(`/api/pdf-text/${base}`).catch(() => null),
    ]);
    if (ticket !== state.pageRequest) return;
    const blob = await image.blob();
    if (state.pdfUrl) URL.revokeObjectURL(state.pdfUrl);
    state.pdfUrl = URL.createObjectURL(blob);
    $("pdf-page").src = state.pdfUrl;
    state.pageCount = Number(image.headers.get("X-PDF-Pages")) || text?.page_count || 1;
    state.pageLines = text?.lines || [];
    $("page-count").textContent = `/ ${state.pageCount}`;
    $("pdf-status").hidden = true;
    highlightCitation();
  } catch (error) {
    if (ticket !== state.pageRequest) return;
    $("pdf-status").textContent = error.status === 404 ? "This source is not available." : error.message;
  }
}

function showCitation(reference, label, node = null) {
  document.querySelectorAll(".cited[aria-current], .reference[aria-current]").forEach((node) => node.removeAttribute("aria-current"));
  document.querySelectorAll(`[data-label="${label}"] [data-reference="${reference.number}"]`).forEach((item) => item.setAttribute("aria-current", "true"));
  node?.setAttribute("aria-current", "true");
  state.activeCitation = { ...reference, label };
  if (!reference.source || !reference.page) {
    $("paper-panel").classList.remove("citation-active");
    $("pdf-highlights").replaceChildren();
    setCitationStatus(`The cited block is not in this paper's document: “${reference.quote}”`, state.activeCitation);
    return;
  }
  setCitationStatus(`${sourceName(reference.source)}, p. ${reference.page}: “${reference.quote}”`, state.activeCitation);
  if (reference.source === state.source && reference.page === state.page) highlightCitation();
  else showPage(reference.source, reference.page);
}

function highlightCitation() {
  const citation = state.activeCitation;
  const visible = citation && citation.source === state.source && citation.page === state.page;
  $("paper-panel").classList.toggle("citation-active", Boolean(visible));
  if (!visible) { $("pdf-highlights").replaceChildren(); return; }
  const indexes = citationLineIndexes(state.pageLines || [], citation.quote);
  const boxes = indexes.flatMap((index) => {
    const box = state.pageLines[index]?.bbox;
    if (!box || ![box.x, box.y, box.width, box.height].every(Number.isFinite)) return [];
    const node = document.createElement("span");
    node.className = "pdf-highlight";
    node.style.cssText = `left:${box.x * 100}%;top:${box.y * 100}%;width:${box.width * 100}%;height:${box.height * 100}%`;
    return [node];
  });
  $("pdf-highlights").replaceChildren(...boxes);
  if (boxes.length) {
    requestAnimationFrame(() => boxes[0].scrollIntoView({ block: "center", behavior: "smooth" }));
  } else {
    setCitationStatus(`${sourceName(citation.source)}, p. ${citation.page}: the quote could not be matched to the page text. “${citation.quote}”`, citation);
  }
}

// ---- Layout: resizable paper panel and narrow-screen tabs ----

function setPaperHeight(pixels) {
  const workspace = $("simple-workspace");
  const limit = Math.max(160, window.innerHeight - 280);
  const height = Math.round(Math.min(limit, Math.max(140, pixels)));
  workspace.style.setProperty("--paper-height", `${height}px`);
  try { localStorage.setItem(PAPER_HEIGHT_KEY, String(height)); } catch { /* storage is optional */ }
}

function restorePaperHeight() {
  try {
    const saved = Number(localStorage.getItem(PAPER_HEIGHT_KEY));
    if (saved > 0) setPaperHeight(saved);
  } catch { /* storage is optional */ }
}

function startResize(event) {
  event.preventDefault();
  const startY = event.clientY;
  const startHeight = $("paper-panel").getBoundingClientRect().height;
  const move = (moveEvent) => setPaperHeight(startHeight + moveEvent.clientY - startY);
  const stop = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", stop); };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", stop);
}

function showTab(label) {
  $("comparison-scroll").dataset.show = label;
  document.querySelectorAll(".candidate-tabs [data-show]").forEach((tab) => tab.setAttribute("aria-selected", String(tab.dataset.show === label)));
}

// ---- Decision ----

function tick() {
  const now = Date.now();
  if (state.current && !TRANSPARENT && !state.current.preference && document.visibilityState === "visible" && document.hasFocus()) {
    const seconds = Math.min(5, Math.round((now - state.lastTick) / 1000));
    state.activeSeconds += seconds;
    const reading = evaluated() ? null : subheadInView();
    if (reading && state.current.voted_subheads.includes(reading)) vote(reading).active_seconds += seconds;
  }
  state.lastTick = now;
}

/** The subhead at the middle of the visible comparison. */
function subheadInView() {
  const pane = $("comparison-scroll").getBoundingClientRect();
  const middle = pane.top + pane.height / 2;
  return [...document.querySelectorAll("#subheads [data-subhead]")].find((node) => {
    const box = node.getBoundingClientRect();
    return box.top <= middle && box.bottom > middle;
  })?.dataset.subhead;
}

async function submitChoice(event) {
  event.preventDefault();
  if (!state.current || evaluated()) return;
  const choice = document.querySelector('input[name="choice"]:checked')?.value;
  const justification = $("justification").value.trim();
  if (!choice) { setStatus("Choose A or B first.", "error"); return; }
  if (justification.length < 10) { setStatus("Explain your choice in at least 10 characters.", "error"); $("justification").focus(); return; }
  const missing = missingVotes(state.sections, state.current.voted_subheads, state.votes);
  if (missing.length) { setStatus(`Vote on every subhead first: ${missing.join(", ")}.`, "error"); return; }
  const twoSteps = state.current.two_steps;
  if (!confirm(`Submit all votes, with ${choice} as the better extraction overall? You cannot change them afterwards.${twoSteps ? " Next, you check differences." : ""}`)) return;
  tick();
  setStatus("Submitting…");
  try {
    const submitted = await postJson(twoSteps ? "evaluation" : "preference", {
      subheads: Object.fromEntries(state.current.voted_subheads.map((key) => [key, state.votes[key]])),
      choice, justification,
    });
    try { localStorage.removeItem(draftKey()); } catch { /* storage is optional */ }
    state.current = submitted;
    state.activeSeconds = 0;
    state.draft = null;
    document.querySelectorAll("#subheads .vote-bar").forEach((bar) => { bar.disabled = true; });
    renderDecision();
    renderQuestions();
    showStep(twoSteps ? 2 : 1);
    await refreshList();
  } catch (error) { setStatus(error.message, "error"); }
}

// ---- Administration: create and export ----

async function loadPapers() {
  const split = $("create-split").value;
  const select = $("create-paper");
  select.replaceChildren();
  try {
    const papers = (await requestJson(`/api/papers?split=${encodeURIComponent(split)}`)).papers;
    select.append(...papers.map((paper) => {
      const option = document.createElement("option");
      option.value = paper.id;
      option.textContent = paper.title ? `${paper.id} — ${paper.title}` : paper.id;
      return option;
    }));
    if (!papers.length) $("create-status").textContent = `No papers in ${split}.`;
  } catch (error) { $("create-status").textContent = error.message; }
}

async function lookupDoi() {
  const form = $("create-form");
  const doi = form.elements.doi.value.trim() || doiFromPaperId($("create-paper").value);
  if (!doi) { $("lookup-status").textContent = "Enter a DOI first."; return; }
  $("lookup-status").textContent = "Looking up…";
  try {
    const response = await fetch(`https://api.crossref.org/works/${encodeURIComponent(doi)}`);
    if (!response.ok) throw new Error(response.status === 404 ? "Crossref does not know this DOI." : `Crossref answered ${response.status}.`);
    const paper = paperFromCrossref((await response.json()).message);
    form.elements.title.value = paper.title || "";
    form.elements.authors.value = paper.authors.join("\n");
    form.elements.journal.value = paper.journal || "";
    form.elements.year.value = paper.year || "";
    form.elements.doi.value = paper.doi || doi;
    $("lookup-status").textContent = "Filled in from Crossref. Check before creating.";
  } catch (error) { $("lookup-status").textContent = error.message; }
}

async function readJsonFile(file, name) {
  if (!file || !file.size) throw new Error(`Choose the run's ${name}.`);
  try { return JSON.parse(await file.text()); } catch { throw new Error(`${name} is not valid JSON.`); }
}

async function createComparison(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  $("create-status").textContent = "Checking the ground truth and freezing both extractions…";
  try {
    const kind = data.get("extractor_kind");
    const extractor = kind === "run"
      ? { kind, extraction: await readJsonFile(data.get("extraction"), "extraction.json"), document: await readJsonFile(data.get("document"), "document.json"), source: data.get("run_name").trim() ? { name: data.get("run_name").trim() } : null }
      : { kind: "seed" };
    const year = Number(data.get("year"));
    const created = await requestJson("/api/simple-comparisons", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        comparison_id: data.get("comparison_id"), split: data.get("split"), paper_id: data.get("paper_id"),
        extractor,
        paper: {
          title: data.get("title").trim() || null,
          authors: data.get("authors").split("\n").map((name) => name.trim()).filter(Boolean),
          journal: data.get("journal").trim() || null,
          year: Number.isInteger(year) && year > 0 ? year : null,
          doi: data.get("doi").trim() || null,
        },
        reviewer_ids: data.get("reviewer_ids").split(",").map((value) => value.trim()).filter(Boolean),
        randomization_seed: data.get("randomization_seed"),
        question_count: Number(data.get("question_count")),
      }),
    });
    $("create-status").textContent = `Created ${created.comparison_id} for ${created.assigned_reviewers} reviewer(s).`;
    await refreshList();
  } catch (error) { $("create-status").textContent = error.message; }
}

async function downloadExport() {
  if (!state.current) return;
  const id = state.current.comparison_id;
  try {
    const payload = await requestJson(`/api/simple-comparison-export/${encodeURIComponent(id)}`);
    const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${id}-simple-ab.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { setStatus(error.message, "error"); }
}

// ---- Wiring ----

async function start() {
  if (state.starting) return;
  state.starting = true;
  try {
    if (!await initializeAuth()) return;
    await refreshList();
    const requested = new URLSearchParams(window.location.search).get("comparison");
    renderViewSwitch();
    if (requested && state.comparisons.some((item) => item.comparison_id === requested && (TRANSPARENT || item.assigned))) await openComparison(requested);
  } finally { state.starting = false; }
}

$("pdf-source").onchange = () => showPage($("pdf-source").value, 1);
$("previous-page").onclick = () => { if (state.page > 1) showPage(state.source, state.page - 1); };
$("next-page").onclick = () => { if (state.page < state.pageCount) showPage(state.source, state.page + 1); };
$("page-number").onchange = () => showPage(state.source, Math.max(1, Math.min(state.pageCount, Number($("page-number").value) || 1)));
$("justification").oninput = saveDraft;
document.querySelectorAll('input[name="choice"]').forEach((input) => { input.onchange = () => { markOverall(); saveDraft(); }; });
window.addEventListener("pagehide", saveDraft);
$("splitter").addEventListener("pointerdown", startResize);
$("splitter").addEventListener("keydown", (event) => {
  if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
  event.preventDefault();
  setPaperHeight($("paper-panel").getBoundingClientRect().height + (event.key === "ArrowDown" ? 40 : -40));
});
document.querySelectorAll(".candidate-tabs [data-show]").forEach((tab) => { tab.onclick = () => showTab(tab.dataset.show); });
// Tooltips are placed next to their score and kept inside the window.
function placeTip(event) {
  const score = event.target.closest?.(".score");
  if (!score) return;
  const tip = score.querySelector(".score-tip");
  const box = score.getBoundingClientRect();
  const width = Math.min(430, window.innerWidth * 0.86);
  tip.style.left = `${Math.max(8, Math.min(window.innerWidth - width - 8, box.right - width))}px`;
  const below = box.bottom + 6 + tip.offsetHeight < window.innerHeight;
  tip.style.top = below ? `${box.bottom + 6}px` : `${Math.max(8, box.top - tip.offsetHeight - 6)}px`;
}
for (const kind of ["mouseover", "focusin"]) $("results").addEventListener(kind, placeTip);

document.querySelector('#view-switch [data-view="transparent"]').addEventListener("click", confirmUnblinding);
$("decision").onsubmit = submitChoice;
$("verdict").onsubmit = submitVerdict;
document.querySelectorAll('input[name="truth"]').forEach((input) => {
  input.onchange = () => { state.truth = input.value; renderSimilarity(); };
});
document.querySelectorAll(".step-tabs button").forEach((button) => { button.onclick = () => showStep(Number(button.dataset.step)); });
setInterval(tick, 1000);
restorePaperHeight();

$("open-create").onclick = () => { $("create-dialog").showModal(); loadPapers(); };
$("close-create").onclick = $("cancel-create").onclick = () => $("create-dialog").close();
$("create-split").onchange = loadPapers;
$("create-form").onsubmit = createComparison;
$("lookup-doi").onclick = lookupDoi;
document.querySelectorAll('input[name="extractor_kind"]').forEach((input) => {
  input.onchange = () => { $("run-files").hidden = document.querySelector('input[name="extractor_kind"]:checked').value !== "run"; };
});
$("download-export").onclick = downloadExport;

$("use-email-sign-in").onclick = showClerkSignIn;
$("use-project-password").onclick = showInternalSignIn;
$("retry-auth").onclick = () => window.location.reload();
$("internal-sign-in").onsubmit = async (event) => {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  submit.disabled = true;
  $("login-status").textContent = "Signing in…";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: $("login-email").value, password: $("login-password").value }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "Sign-in failed.");
    localStorage.setItem(TOKEN_KEY, payload.token);
    $("login-password").value = "";
    await start();
  } catch (error) { showSignIn(error.message); } finally { submit.disabled = false; }
};
$("sign-out").onclick = async () => {
  localStorage.removeItem(TOKEN_KEY);
  try { await state.clerk?.signOut(); } finally {
    state.user = null; state.current = null;
    $("simple-workspace").hidden = true;
    $("simple-empty").hidden = false;
    showSignIn("Signed out.");
  }
};

try { await start(); } catch (error) { showAuthenticationError(error); }
