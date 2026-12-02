import { alignBlocks, renderBlock, sectionsOf, sourceName } from "/simple-view.js";

const $ = (id) => document.getElementById(id);
const TOKEN_KEY = "review-token";
const PUBLIC_TOKEN_KEY = "perla-public-ab-token";
const BG_LABELS = {
  pv_researcher: "PV researcher",
  materials_scientist: "Materials / chem",
  student: "Student",
  other: "Community",
};

const state = {
  authMode: "local",
  publicMode: false,
  publicConfig: null,
  publicParticipant: null,
  publicBackground: null,
  turnstileToken: "",
  turnstileWidgetId: null,
  clerk: null,
  clerkListenerAdded: false,
  starting: false,
  user: null,
  assignments: [],
  current: null,
  source: "main",
  page: 1,
  pageCount: 1,
  zoom: 1.35,
  pdfUrl: null,
  openedAt: null,
  openedPerf: 0,
  activeSeconds: 0,
  lastTick: Date.now(),
  pdfPageViews: 0,
  citationClicks: 0,
  sectionToggles: 0,
  syncingDetails: false,
  vote: {
    overall_preference: null,
    factual_correctness: null,
    coverage_completeness: null,
    chemical_detail: null,
  },
};

async function headers(extra = {}) {
  if (state.publicMode) {
    const pub = localStorage.getItem(PUBLIC_TOKEN_KEY);
    return pub ? { ...extra, Authorization: `Bearer ${pub}` } : extra;
  }
  const local = localStorage.getItem(TOKEN_KEY);
  if (local) return { ...extra, Authorization: `Bearer ${local}` };
  const token = await state.clerk?.session?.getToken();
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra;
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: await headers(options.headers || {}),
  });
  if (!response.ok) {
    const value = response.headers.get("content-type")?.includes("json")
      ? await response.json()
      : await response.text();
    const error = new Error(value.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return options.blob ? response.blob() : response.json();
}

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
  $("auth-help").textContent = "Use an available email sign-in method to continue.";
  state.clerk?.mountSignIn($("clerk-sign-in"));
}

function showSignIn(message = "") {
  $("comparison-app").hidden = true;
  $("auth-gate").hidden = false;
  $("auth-title").textContent = "Sign in to the A/B study";
  $("retry-auth").hidden = true;
  $("login-status").textContent = message;
  if (internalSignInEnabled()) showInternalSignIn();
  else showClerkSignIn();
}

function showAuthenticationError(error) {
  $("comparison-app").hidden = true;
  $("auth-gate").hidden = false;
  $("auth-title").textContent = "The sign-in service did not load";
  $("auth-help").textContent = "Your votes are unchanged. Check your connection and try again.";
  $("internal-sign-in").hidden = true;
  $("clerk-sign-in").hidden = true;
  $("use-email-sign-in").hidden = true;
  $("use-project-password").hidden = true;
  $("retry-auth").hidden = false;
  $("login-status").textContent = error?.message || String(error);
}

function showComparison() {
  $("public-gate").hidden = true;
  $("auth-gate").hidden = true;
  $("comparison-app").hidden = false;
}

async function showPublicGate(message = "") {
  $("comparison-app").hidden = true;
  $("auth-gate").hidden = true;
  $("public-gate").hidden = false;
  if (state.publicConfig?.study_title) {
    $("public-title").textContent = state.publicConfig.study_title;
  }
  $("public-status").textContent = message;
  const requiresCaptcha = Boolean(state.publicConfig?.captcha_required && state.publicConfig?.turnstile_site_key);
  $("turnstile-wrap").hidden = !requiresCaptcha;
  $("public-start-btn").disabled = requiresCaptcha && !state.turnstileToken;
  if (requiresCaptcha) {
    if (!window.turnstile) {
      await loadScript("https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit", { async: "true", defer: "true" });
    }
    if (window.turnstile && state.turnstileWidgetId === null) {
      state.turnstileWidgetId = window.turnstile.render("#turnstile-container", {
        sitekey: state.publicConfig.turnstile_site_key,
        callback: (token) => {
          state.turnstileToken = token;
          $("public-start-btn").disabled = false;
          $("public-status").textContent = "";
        },
        "expired-callback": () => {
          state.turnstileToken = "";
          $("public-start-btn").disabled = true;
        },
      });
    }
  }
}

function applyPublicChrome() {
  $("admin-nav-link").hidden = true;
  $("review-nav-link").hidden = true;
  $("open-import").hidden = true;
  $("download-all").hidden = true;
  $("download-analysis").hidden = true;
  $("sign-out").hidden = true;
  $("sidebar-heading").textContent = "Open-access papers";
  const bg = state.publicParticipant?.background;
  $("reviewer").textContent = bg && BG_LABELS[bg]
    ? `${BG_LABELS[bg]} · Anonymous`
    : "Anonymous participant";
}

function resetVoteState() {
  state.vote = {
    overall_preference: null,
    factual_correctness: null,
    coverage_completeness: null,
    chemical_detail: null,
  };
}

function clearComparison() {
  state.user = null;
  state.assignments = [];
  state.current = null;
  resetVoteState();
  if (state.pdfUrl) URL.revokeObjectURL(state.pdfUrl);
  state.pdfUrl = null;
  $("pdf-page").removeAttribute("src");
  $("citation-banner").hidden = true;
  $("aligned-sections").replaceChildren();
  $("json-a").textContent = "";
  $("json-b").textContent = "";
  $("comparison-workspace").hidden = true;
  $("comparison-empty").hidden = false;
}

async function initializeAuth() {
  const forceStaff = new URLSearchParams(window.location.search).get("staff") === "1";
  if (!forceStaff) {
    try {
      const pubResp = await fetch("/api/public/config");
      if (pubResp.ok) {
        const pubCfg = await pubResp.json();
        if (pubCfg.enabled) {
          state.publicMode = true;
          state.publicConfig = pubCfg;
          if (localStorage.getItem(PUBLIC_TOKEN_KEY)) {
            try {
              const listing = await request("/api/public/comparisons");
              state.publicParticipant = listing.participant;
              state.assignments = listing.comparisons;
              showComparison();
              applyPublicChrome();
              return true;
            } catch (error) {
              if (error.status === 401) {
                localStorage.removeItem(PUBLIC_TOKEN_KEY);
              } else {
                throw error;
              }
            }
          }
          await showPublicGate();
          return false;
        }
      }
    } catch {
      // Fall through to normal workbench auth when public config is unavailable
    }
  }
  state.publicMode = false;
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
      crossorigin: "anonymous",
      "data-clerk-publishable-key": config.publishable_key,
    });
    await window.Clerk.load({ ui: { ClerkUI: window.__internal_ClerkUICtor } });
    state.clerk = window.Clerk;
    if (!state.clerkListenerAdded) {
      state.clerk.addListener(({ session }) => {
        if (session && !state.user) startComparison().catch(showAuthenticationError);
      });
      state.clerkListenerAdded = true;
    }
  }
  try {
    state.user = (await request("/api/session")).user;
  } catch (error) {
    if (error.status === 401 && localStorage.getItem(TOKEN_KEY)) {
      localStorage.removeItem(TOKEN_KEY);
      return initializeAuth();
    }
    if (error.status === 401) {
      showSignIn();
      return false;
    }
    throw error;
  }
  showComparison();
  $("reviewer").textContent = state.user.name;
  const isAdmin = state.user.role === "admin";
  $("admin-nav-link").hidden = !isAdmin;
  $("open-import").hidden = !isAdmin;
  $("download-all").hidden = !isAdmin;
  return true;
}

async function startComparison() {
  if (state.starting) return;
  state.starting = true;
  try {
    if (!await initializeAuth()) return;
    if (!state.publicMode) {
      state.assignments = (await request("/api/comparisons")).comparisons;
    }
    renderList();
    const firstPending = state.assignments.find((a) => a.assigned && a.status !== "complete")
      || state.assignments.find((a) => a.assigned);
    if (firstPending && !state.current) {
      await openComparison(firstPending.comparison_id);
    }
  } finally {
    state.starting = false;
  }
}

function updateTimer() {
  const now = Date.now();
  if (state.current && !state.current.review && document.visibilityState === "visible") {
    state.activeSeconds += Math.min(5, Math.round((now - state.lastTick) / 1000));
  }
  state.lastTick = now;
}
setInterval(updateTimer, 1000);
document.addEventListener("visibilitychange", () => { state.lastTick = Date.now(); });

function renderList() {
  const list = $("comparison-list");
  list.replaceChildren();
  const assigned = state.assignments.filter((a) => a.assigned);
  const doneCount = assigned.filter((a) => a.status === "complete").length;
  $("batch-progress").textContent = `${doneCount} / ${assigned.length} voted`;

  if (!state.assignments.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No papers are assigned to you yet.";
    list.append(empty);
    return;
  }

  state.assignments.forEach((item) => {
    const card = document.createElement(item.assigned ? "button" : "article");
    card.className = `paper-card${state.current?.comparison_id === item.comparison_id ? " selected" : ""}`;
    if (item.assigned) card.type = "button";

    const top = document.createElement("div");
    top.className = "paper-card-top";
    const title = document.createElement("strong");
    title.textContent = item.title;
    const dot = document.createElement("span");
    const isComplete = item.status === "complete" || item.batch_ready;
    dot.className = `status-dot${isComplete ? " voted" : ""}`;
    dot.textContent = item.assigned ? (item.status === "complete" ? "Voted" : "Pending") : item.status.replaceAll("_", " ");
    top.append(title, dot);

    const meta = document.createElement("span");
    meta.className = "paper-doi";
    meta.textContent = item.doi || item.paper_id;
    card.append(top, meta);

    if (item.assigned) {
      card.onclick = () => openComparison(item.comparison_id);
    } else if (item.batch_ready) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = "Export results";
      btn.onclick = () => downloadJson(`/api/comparison-export/${encodeURIComponent(item.comparison_id)}`, `${item.comparison_id}.ab-results.json`);
      card.append(btn);
    }
    list.append(card);
  });
}

async function downloadJson(url, filename) {
  try {
    const payload = await request(url);
    const blobUrl = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(blobUrl);
  } catch (error) {
    $("save-state").textContent = error.message;
  }
}

/* ---------- Aligned Sectioned-Table Renderer (via simple-view.js) ---------- */

function formatArch(arch) {
  if (arch === "pin") return "p-i-n";
  if (arch === "nip") return "n-i-p";
  return arch;
}

function summarizeCandidate(label, container) {
  container.replaceChildren();
  const cand = state.current?.candidates?.[label];
  const view = state.current?.overview?.[label];
  const cells = cand?.common_payload?.cells || [];
  const chips = [];
  if (cells.length) {
    chips.push(`${cells.length} ${cells.length === 1 ? "record" : "records"}`);
    const pces = cells.map((c) => c.pce?.value).filter((v) => typeof v === "number");
    if (pces.length) chips.push(`Peak PCE ${Math.max(...pces).toFixed(2).replace(/\.?0+$/, "")}%`);
    const archs = [...new Set(cells.map((c) => c.device_architecture).filter(Boolean).map(formatArch))];
    if (archs.length) chips.push(archs.join(", "));
  }
  const refCount = (view?.references || []).length;
  if (refCount > 0) {
    chips.push(`${refCount} ${refCount === 1 ? "citation" : "citations"}`);
  }
  chips.forEach((text) => {
    const span = document.createElement("span");
    span.className = "summary-chip";
    span.textContent = text;
    container.append(span);
  });
}

function handleCitationClick(reference, _label, clickedNode) {
  if (!reference) return;
  state.citationClicks += 1;
  document.querySelectorAll(".cited.active-cite").forEach((el) => el.classList.remove("active-cite"));
  if (clickedNode) clickedNode.classList.add("active-cite");

  const place = reference.page
    ? `${sourceName(reference.source)}, p. ${reference.page}`
    : "Source citation";
  $("citation-banner-place").textContent = place;
  $("citation-banner-quote").textContent = reference.quote || "";
  $("citation-banner").hidden = false;

  if (reference.page) {
    const targetSource = reference.source === "supplement" ? "supplement" : "main";
    const changed = state.source !== targetSource || state.page !== reference.page;
    state.source = targetSource;
    state.page = reference.page;
    $("pdf-source").value = targetSource;
    $("page-number").value = reference.page;
    if (changed) loadPdf({ countView: true });
  }
}

function handleDetailsToggle(key, isOpen) {
  if (state.syncingDetails) return;
  state.sectionToggles += 1;
  state.syncingDetails = true;
  try {
    document.querySelectorAll(`details.block-details[data-details="${CSS.escape(key)}"]`).forEach((el) => {
      if (el.open !== isOpen) el.open = isOpen;
    });
  } finally {
    state.syncingDetails = false;
  }
}

function applyDetailsExpansion(expand) {
  state.syncingDetails = true;
  try {
    document.querySelectorAll("#aligned-sections details.block-details").forEach((el) => {
      el.open = expand;
    });
  } finally {
    state.syncingDetails = false;
  }
}

function renderCandidates() {
  if (!state.current) return;
  const expandDetails = $("toggle-details").checked;
  const showJson = $("toggle-json").checked;

  summarizeCandidate("A", $("summary-a"));
  summarizeCandidate("B", $("summary-b"));

  const sectionsRoot = $("aligned-sections");
  const jsonColumns = $("json-columns");
  sectionsRoot.hidden = showJson;
  jsonColumns.hidden = !showJson;

  if (showJson) {
    $("json-a").textContent = JSON.stringify(state.current.candidates.A.common_payload || { cells: [] }, null, 2);
    $("json-b").textContent = JSON.stringify(state.current.candidates.B.common_payload || { cells: [] }, null, 2);
    syncVoteHighlight();
    return;
  }

  sectionsRoot.replaceChildren();
  const viewA = state.current.overview?.A;
  const viewB = state.current.overview?.B;
  if (!viewA || !viewB) {
    const msg = document.createElement("p");
    msg.className = "empty-cells";
    msg.textContent = "Overview unavailable; toggle Normalized JSON to inspect raw fields.";
    sectionsRoot.append(msg);
    syncVoteHighlight();
    return;
  }

  const refsA = new Map((viewA.references || []).map((r) => [r.number, r]));
  const refsB = new Map((viewB.references || []).map((r) => [r.number, r]));
  const secsA = sectionsOf(viewA);
  const secsB = sectionsOf(viewB);
  const byKeyB = new Map(secsB.map((s) => [s.key, s]));

  for (const secA of secsA) {
    const secB = byKeyB.get(secA.key) || { key: secA.key, title: secA.title, blocks: [] };
    const aligned = alignBlocks(secA.blocks || [], secB.blocks || []);

    const sectionEl = document.createElement("section");
    sectionEl.className = "ab-section";
    sectionEl.dataset.section = secA.key;

    const head = document.createElement("div");
    head.className = "ab-section-head";
    const h3 = document.createElement("h3");
    h3.textContent = secA.title;
    const count = document.createElement("span");
    count.className = "ab-section-count";
    count.textContent = aligned.length
      ? `${aligned.length} aligned ${aligned.length === 1 ? "item" : "items"}`
      : "Empty";
    head.append(h3, count);
    sectionEl.append(head);

    if (!aligned.length) {
      const empty = document.createElement("p");
      empty.className = "ab-section-empty";
      empty.textContent = "Not reported in either extraction.";
      sectionEl.append(empty);
      sectionsRoot.append(sectionEl);
      continue;
    }

    for (const row of aligned) {
      const rowEl = document.createElement("div");
      rowEl.className = "ab-aligned-row";

      [["A", row.A, refsA], ["B", row.B, refsB]].forEach(([label, block, refs]) => {
        const cell = document.createElement("div");
        cell.className = `ab-aligned-cell${block ? "" : " missing-block"}`;
        cell.dataset.candidate = label;
        if (block) {
          cell.append(
            renderBlock(document, block, {
              label,
              references: refs,
              onCite: handleCitationClick,
              onToggle: handleDetailsToggle,
            })
          );
        } else {
          cell.textContent = "— Not reported in this extraction";
        }
        rowEl.append(cell);
      });

      sectionEl.append(rowEl);
    }

    sectionsRoot.append(sectionEl);
  }

  if (expandDetails) applyDetailsExpansion(true);
  syncVoteHighlight();
}

/* ---------- Vote Bar Logic ---------- */

function syncVoteHighlight() {
  const locked = Boolean(state.current?.review);
  const overall = state.vote.overall_preference;

  document.querySelectorAll("[data-candidate]").forEach((el) => {
    el.classList.toggle("chosen", overall === el.dataset.candidate);
  });

  $("vote-overall").querySelectorAll("button").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.choice === overall));
    btn.disabled = locked;
  });

  document.querySelectorAll(".sub-criterion").forEach((row) => {
    const dim = row.dataset.dim;
    const selected = state.vote[dim];
    row.querySelectorAll("button").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.choice === selected));
      btn.disabled = locked;
    });
  });

  $("vote-rationale").disabled = locked;
  $("submit-vote").hidden = locked;
  $("submit-vote").disabled = locked || !overall;

  const hasNext = Boolean(nextUnreviewedId());
  $("next-paper").hidden = !locked || !hasNext;
}

function nextUnreviewedId() {
  const currentId = state.current?.comparison_id;
  const candidate = state.assignments.find(
    (a) => a.assigned && a.status !== "complete" && a.comparison_id !== currentId
  );
  return candidate ? candidate.comparison_id : null;
}

function hydrateVote(review) {
  resetVoteState();
  if (review) {
    state.vote.overall_preference = review.preferences.overall_preference || null;
    state.vote.factual_correctness = review.preferences.factual_correctness || null;
    state.vote.coverage_completeness = review.preferences.coverage_completeness || null;
    state.vote.chemical_detail = review.preferences.chemical_detail || null;
    $("vote-rationale").value = review.rationale || "";
    $("save-state").textContent = "Vote recorded · locked";
  } else {
    $("vote-rationale").value = "";
    $("save-state").textContent = "Ready to vote";
  }
  syncVoteHighlight();
}

/* ---------- PDF Viewer ---------- */

async function loadPdf({ countView = false } = {}) {
  if (!state.current) return;
  if (countView) state.pdfPageViews += 1;
  $("pdf-status").textContent = "Loading source…";
  $("pdf-status").hidden = false;
  $("zoom-level").textContent = `${Math.round((state.zoom / 1.35) * 100)}%`;
  try {
    const query = new URLSearchParams({
      source: state.source,
      page: String(state.page),
      split: state.current.split,
      scale: state.zoom.toFixed(2),
    });
    const pdfEndpoint = state.publicMode ? "/api/public/pdf-page" : "/api/pdf-page";
    const response = await fetch(
      `${pdfEndpoint}/${encodeURIComponent(state.current.paper_id)}?${query}`,
      { headers: await headers() }
    );
    if (!response.ok) {
      throw new Error(response.status === 404 ? "This source is not available." : "Could not load page.");
    }
    const blob = await response.blob();
    if (state.pdfUrl) URL.revokeObjectURL(state.pdfUrl);
    state.pdfUrl = URL.createObjectURL(blob);
    $("pdf-page").src = state.pdfUrl;
    state.pageCount = Number(response.headers.get("X-PDF-Pages")) || 1;
    $("page-count").textContent = `/ ${state.pageCount}`;
    $("page-number").value = state.page;
    $("pdf-status").hidden = true;
  } catch (error) {
    $("pdf-status").textContent = error.message;
  }
}

async function openComparison(id) {
  $("save-state").textContent = "Loading…";
  $("citation-banner").hidden = true;
  try {
    const endpoint = state.publicMode
      ? `/api/public/comparisons/${encodeURIComponent(id)}`
      : `/api/pairwise-comparisons/${encodeURIComponent(id)}`;
    state.current = await request(endpoint);
    state.source = "main";
    state.page = 1;
    state.openedAt = new Date().toISOString();
    state.openedPerf = performance.now();
    state.activeSeconds = state.current.review?.active_seconds || 0;
    state.lastTick = Date.now();
    state.pdfPageViews = 1;
    state.citationClicks = 0;
    state.sectionToggles = 0;
    $("pdf-source").value = "main";
    $("comparison-empty").hidden = true;
    $("comparison-workspace").hidden = false;
    $("comparison-title").textContent = state.current.title;
    if (state.current.doi) {
      $("comparison-doi").textContent = `doi:${state.current.doi}`;
      $("comparison-doi").href = `https://doi.org/${state.current.doi}`;
      $("comparison-doi").hidden = false;
      $("comparison-meta").textContent = "";
    } else {
      $("comparison-doi").hidden = true;
      $("comparison-meta").textContent = state.current.paper_id;
    }
    if (state.current.license) {
      $("comparison-license").textContent = state.current.license.toUpperCase();
      $("comparison-license").hidden = false;
    } else {
      $("comparison-license").hidden = true;
    }
    const listEntry = state.assignments.find((item) => item.comparison_id === id);
    $("download-analysis").hidden = Boolean(
      state.publicMode || !(state.user?.role === "admin" && listEntry?.batch_ready)
    );
    hydrateVote(state.current.review);
    renderCandidates();
    renderList();
    $("ab-columns-scroll").scrollTop = 0;
    await loadPdf();
  } catch (error) {
    $("save-state").textContent = error.message;
  }
}

async function submitVote() {
  if (!state.current || state.current.review || !state.vote.overall_preference) return;
  updateTimer();
  const elapsedSeconds = state.openedPerf
    ? Math.max(0, Math.round((performance.now() - state.openedPerf) / 1000))
    : state.activeSeconds;
  $("submit-vote").disabled = true;
  $("save-state").textContent = "Saving vote…";
  try {
    const voteEndpoint = state.publicMode
      ? `/api/public/comparisons/${encodeURIComponent(state.current.comparison_id)}/vote`
      : `/api/pairwise-preference-reviews/${encodeURIComponent(state.current.comparison_id)}`;
    const saved = await request(
      voteEndpoint,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          opened_at: state.openedAt,
          elapsed_seconds: elapsedSeconds,
          active_seconds: state.activeSeconds,
          pdf_page_views: state.pdfPageViews,
          citation_clicks: state.citationClicks,
          section_toggles: state.sectionToggles,
          preferences: { ...state.vote },
          rationale: $("vote-rationale").value.trim(),
        }),
      }
    );
    state.current.review = saved;
    const listEndpoint = state.publicMode ? "/api/public/comparisons" : "/api/comparisons";
    state.assignments = (await request(listEndpoint)).comparisons;
    hydrateVote(saved);
    renderList();
    const listEntry = state.assignments.find((i) => i.comparison_id === state.current.comparison_id);
    $("download-analysis").hidden = Boolean(
      state.publicMode || !(state.user?.role === "admin" && listEntry?.batch_ready)
    );
  } catch (error) {
    $("save-state").textContent = error.message;
    syncVoteHighlight();
  }
}

/* ---------- Event Wiring ---------- */

$("vote-overall").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-choice]");
  if (!btn || btn.disabled) return;
  state.vote.overall_preference = btn.dataset.choice;
  syncVoteHighlight();
});

document.querySelectorAll(".sub-criterion").forEach((row) => {
  row.addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-choice]");
    if (!btn || btn.disabled) return;
    const dim = row.dataset.dim;
    state.vote[dim] = state.vote[dim] === btn.dataset.choice ? null : btn.dataset.choice;
    syncVoteHighlight();
  });
});

$("submit-vote").onclick = submitVote;
$("next-paper").onclick = () => {
  const nextId = nextUnreviewedId();
  if (nextId) openComparison(nextId);
};

$("toggle-sidebar").onclick = () => {
  const collapsed = $("comparison-shell").classList.toggle("sidebar-collapsed");
  $("toggle-sidebar").setAttribute("aria-expanded", String(!collapsed));
};
$("toggle-details").onchange = () => {
  if (!$("toggle-json").checked) {
    applyDetailsExpansion($("toggle-details").checked);
    state.sectionToggles += 1;
  }
};
$("toggle-json").onchange = renderCandidates;
$("citation-banner-close").onclick = () => { $("citation-banner").hidden = true; };

$("pdf-source").onchange = () => { state.source = $("pdf-source").value; state.page = 1; loadPdf({ countView: true }); };
$("previous-page").onclick = () => { if (state.page > 1) { state.page -= 1; loadPdf({ countView: true }); } };
$("next-page").onclick = () => { if (state.page < state.pageCount) { state.page += 1; loadPdf({ countView: true }); } };
$("page-number").onchange = () => {
  state.page = Math.max(1, Math.min(state.pageCount, Number($("page-number").value) || 1));
  loadPdf({ countView: true });
};
$("zoom-out").onclick = () => { state.zoom = Math.max(0.85, state.zoom - 0.2); loadPdf(); };
$("zoom-in").onclick = () => { state.zoom = Math.min(2.4, state.zoom + 0.2); loadPdf(); };

document.addEventListener("keydown", (event) => {
  if (!state.current || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
  if (event.key === "ArrowLeft" && state.page > 1) { state.page -= 1; loadPdf({ countView: true }); }
  if (event.key === "ArrowRight" && state.page < state.pageCount) { state.page += 1; loadPdf({ countView: true }); }
});

$("open-import").onclick = () => $("import-dialog").showModal();
$("close-import").onclick = $("cancel-import").onclick = () => $("import-dialog").close();
$("download-analysis").onclick = () => {
  if (state.current) {
    downloadJson(
      `/api/comparison-export/${encodeURIComponent(state.current.comparison_id)}`,
      `${state.current.comparison_id}.ab-results.json`
    );
  }
};
$("download-all").onclick = () => downloadJson("/api/comparison-export-all", "perla-ab-study-results.json");

$("import-form").onsubmit = async (event) => {
  event.preventDefault();
  $("import-status").textContent = "Validating and creating…";
  const form = new FormData($("import-form"));
  try {
    await request("/api/comparisons", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        comparison_id: form.get("comparison_id"),
        paper_id: form.get("paper_id"),
        doi: form.get("doi") || null,
        title: form.get("title"),
        split: form.get("split"),
        historical: JSON.parse(await form.get("historical").text()),
        extracted: JSON.parse(await form.get("extracted").text()),
        reviewer_ids: String(form.get("reviewer_ids")).split(",").map((v) => v.trim()).filter(Boolean),
        randomization_seed: form.get("randomization_seed"),
        mode: "direct_ab",
      }),
    });
    $("import-status").textContent = "Added to A/B study.";
    state.assignments = (await request("/api/comparisons")).comparisons;
    renderList();
    $("import-dialog").close();
  } catch (error) {
    $("import-status").textContent = error.message;
  }
};

$("public-bg-choices").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-bg]");
  if (!btn) return;
  const chosen = btn.dataset.bg;
  state.publicBackground = state.publicBackground === chosen ? null : chosen;
  $("public-bg-choices").querySelectorAll("button[data-bg]").forEach((el) => {
    el.classList.toggle("active", el.dataset.bg === state.publicBackground);
    el.setAttribute("aria-pressed", String(el.dataset.bg === state.publicBackground));
  });
});

$("public-start-btn").onclick = async () => {
  $("public-start-btn").disabled = true;
  $("public-status").textContent = "Starting anonymous session…";
  try {
    const response = await fetch("/api/public/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        turnstile_token: state.turnstileToken,
        background: state.publicBackground,
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "Could not start session.");
    localStorage.setItem(PUBLIC_TOKEN_KEY, payload.token);
    state.publicParticipant = payload.participant;
    await startComparison();
  } catch (error) {
    $("public-status").textContent = error.message;
    $("public-start-btn").disabled = false;
    if (window.turnstile && state.turnstileWidgetId !== null) {
      window.turnstile.reset(state.turnstileWidgetId);
      state.turnstileToken = "";
    }
  }
};

$("internal-sign-in").onsubmit = async (event) => {
  event.preventDefault();
  $("login-status").textContent = "Signing in…";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: $("login-email").value, password: $("login-password").value }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "Sign-in failed.");
    localStorage.setItem(TOKEN_KEY, payload.token);
    $("login-password").value = "";
    await startComparison();
  } catch (error) {
    $("login-status").textContent = error.message;
  }
};
$("use-email-sign-in").onclick = () => showClerkSignIn();
$("use-project-password").onclick = () => showInternalSignIn();
$("retry-auth").onclick = () => startComparison().catch(showAuthenticationError);
$("sign-out").onclick = async () => {
  localStorage.removeItem(TOKEN_KEY);
  await state.clerk?.signOut();
  clearComparison();
  if (state.authMode === "local") startComparison().catch(showAuthenticationError);
  else showSignIn("Signed out.");
};

startComparison().catch(showAuthenticationError);
