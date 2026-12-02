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
  activeSeconds: 0,
  lastTick: Date.now(),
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
  $("cards-a").replaceChildren();
  $("cards-b").replaceChildren();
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
    // Auto-open the first unreviewed assigned paper so scientists land directly in the A/B view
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

/* ---------- Scientific Card Renderer (100% identical for A and B) ---------- */

function formatArch(arch) {
  if (arch === "pin") return "p-i-n";
  if (arch === "nip") return "n-i-p";
  return arch;
}

function formatUnitParts(obj, fallbackUnit = "") {
  if (!obj || obj.value === null || obj.value === undefined) return null;
  const val = typeof obj.value === "number" ? Number(obj.value.toPrecision(4)).toString() : String(obj.value);
  const unit = (obj.unit || fallbackUnit || "").replace("cm^-2", "cm⁻²").replace("cm^2", "cm²").replace("mm^2", "mm²");
  return { val, unit };
}

function formatUnitValue(obj, fallbackUnit = "") {
  const parts = formatUnitParts(obj, fallbackUnit);
  if (!parts) return null;
  return parts.unit === "%" ? `${parts.val}%` : (parts.unit ? `${parts.val} ${parts.unit}` : parts.val);
}

function appendFormula(container, text) {
  // Keep each ion/element + subscript token unbreakable (handles FA, MA, PEA, Cs, Pb, etc.).
  const regex = /(FA|MA|GA|PEA|BA|DMA|[A-Z][a-z]?|\([^)]+\)|[)\]])(\d+(?:\.\d+)?)/g;
  let lastIndex = 0;
  let match;
  while ((match = regex.exec(text)) !== null) {
    if (match.index > lastIndex) container.append(text.slice(lastIndex, match.index));
    const tok = document.createElement("span");
    tok.className = "chem-tok";
    tok.append(match[1]);
    const sub = document.createElement("sub");
    sub.textContent = match[2];
    tok.append(sub);
    container.append(tok);
    lastIndex = regex.lastIndex;
  }
  if (lastIndex < text.length) container.append(text.slice(lastIndex));
}

function summarizeCandidate(cells, container) {
  container.replaceChildren();
  const chips = [];
  chips.push(`${cells.length} ${cells.length === 1 ? "cell" : "cells"}`);
  const pces = cells.map((c) => c.pce?.value).filter((v) => typeof v === "number");
  if (pces.length) chips.push(`Peak PCE ${Math.max(...pces).toFixed(2).replace(/\.?0+$/, "")}%`);
  const archs = [...new Set(cells.map((c) => c.device_architecture).filter(Boolean).map(formatArch))];
  if (archs.length) chips.push(archs.join(", "));
  if (cells.some((c) => c.stability && Object.keys(c.stability).length)) chips.push("Stability ✓");
  chips.forEach((label) => {
    const span = document.createElement("span");
    span.className = "summary-chip";
    span.textContent = label;
    container.append(span);
  });
}

function formatStep(step) {
  const parts = [];
  if (step.method) parts.push(step.method);
  else if (step.step_name) parts.push(step.step_name);
  const temp = formatUnitValue(step.temperature);
  const dur = formatUnitValue(step.duration);
  if (temp) parts.push(temp);
  if (dur) parts.push(dur);
  if (step.atmosphere) parts.push(step.atmosphere);
  if (step.antisolvent) parts.push(`antisolvent: ${step.antisolvent}`);
  if (step.solution?.solvents?.length) {
    const solv = step.solution.solvents.map((s) => s.name).filter(Boolean).join("/");
    if (solv) parts.push(`solvents: ${solv}`);
  }
  if (step.solution?.solutes?.length) {
    const sol = step.solution.solutes
      .map((s) => [s.name, formatUnitValue(s.concentration)].filter(Boolean).join(" "))
      .filter(Boolean)
      .join(", ");
    if (sol) parts.push(`solutes: ${sol}`);
  }
  return parts.join(" · ");
}

function renderCellCard(cell, index, expandDetails) {
  const card = document.createElement("article");
  card.className = "cell-card";

  // 1. Header: Cell index, chemical formula, architecture/aggregation/bandgap pills
  const head = document.createElement("div");
  head.className = "cell-card-head";
  const titleGroup = document.createElement("div");
  titleGroup.className = "cell-title-group";
  const idxSpan = document.createElement("span");
  idxSpan.className = "cell-index";
  idxSpan.textContent = `Cell ${index + 1}`;
  const formulaSpan = document.createElement("span");
  formulaSpan.className = "cell-formula";
  const rawFormula = cell.perovskite_composition?.formula;
  if (rawFormula) appendFormula(formulaSpan, rawFormula);
  else formulaSpan.textContent = "Composition not reported";
  titleGroup.append(idxSpan, formulaSpan);

  const badges = document.createElement("div");
  badges.className = "cell-badges";
  if (cell.performance_aggregation) {
    const b = document.createElement("span");
    b.className = "tag-pill accent";
    b.textContent = cell.performance_aggregation.replaceAll("_", " ");
    badges.append(b);
  }
  if (cell.device_architecture) {
    const b = document.createElement("span");
    b.className = "tag-pill";
    b.textContent = formatArch(cell.device_architecture);
    badges.append(b);
  }
  const bg = formatUnitValue(cell.perovskite_composition?.bandgap);
  if (bg) {
    const b = document.createElement("span");
    b.className = "tag-pill";
    b.textContent = `Eg ${bg}`;
    badges.append(b);
  }
  if (cell.perovskite_composition?.dimensionality) {
    const b = document.createElement("span");
    b.className = "tag-pill";
    b.textContent = cell.perovskite_composition.dimensionality;
    badges.append(b);
  }
  head.append(titleGroup, badges);
  card.append(head);

  // 2. KPI Performance Strip (PCE, Voc, Jsc, FF)
  const kpi = document.createElement("div");
  kpi.className = "kpi-grid";
  [
    ["PCE", formatUnitParts(cell.pce, "%")],
    ["Voc", formatUnitParts(cell.voc)],
    ["Jsc", formatUnitParts(cell.jsc)],
    ["FF", formatUnitParts(cell.ff, "%")],
  ].forEach(([label, parts]) => {
    const box = document.createElement("div");
    box.className = "kpi-cell";
    const lbl = document.createElement("span");
    lbl.textContent = label;
    const strong = document.createElement("strong");
    box.append(lbl, strong);
    if (parts) {
      if (parts.unit === "%" || parts.unit === "V") {
        strong.textContent = parts.unit === "%" ? `${parts.val}%` : `${parts.val} ${parts.unit}`;
      } else {
        strong.textContent = parts.val;
        if (parts.unit) {
          const u = document.createElement("small");
          u.className = "kpi-unit";
          u.textContent = parts.unit;
          box.append(u);
        }
      }
    } else {
      strong.textContent = "—";
      strong.className = "missing";
    }
    kpi.append(box);
  });
  card.append(kpi);

  // 3. Visual Device Stack
  const layers = cell.layers || [];
  if (layers.length) {
    const stackSec = document.createElement("div");
    stackSec.className = "stack-section";
    const kicker = document.createElement("span");
    kicker.className = "section-kicker";
    kicker.textContent = "Device stack";
    const chain = document.createElement("div");
    chain.className = "stack-chain";
    layers.forEach((layer, idx) => {
      const stepWrap = document.createElement("span");
      stepWrap.className = "stack-step";
      const chip = document.createElement("span");
      chip.className = "layer-chip";
      if (layer.functionality) chip.title = layer.functionality;
      const dot = document.createElement("span");
      dot.className = "layer-dot";
      if (layer.functionality) dot.dataset.role = layer.functionality;
      const thick = formatUnitValue(layer.thickness);
      const nameText = layer.name || layer.functionality || "Layer";
      const labelSpan = document.createElement("span");
      if (layer.functionality === "Absorber") appendFormula(labelSpan, nameText);
      else labelSpan.textContent = nameText;
      if (thick) labelSpan.append(` (${thick})`);
      chip.append(dot, labelSpan);
      stepWrap.append(chip);
      if (idx < layers.length - 1) {
        const arrow = document.createElement("span");
        arrow.className = "layer-arrow";
        arrow.textContent = "→";
        stepWrap.append(arrow);
      }
      chain.append(stepWrap);
    });
    stackSec.append(kicker, chain);
    card.append(stackSec);
  }

  // 4. Measurement & Stability Strip
  const metaItems = [];
  const area = formatUnitValue(cell.active_area);
  if (area) metaItems.push(["Area", area]);
  if (cell.number_devices) metaItems.push(["n", `${cell.number_devices} devices`]);
  if (cell.light_source) {
    const ls = [cell.light_source.type, formatUnitValue(cell.light_source.light_intensity)].filter(Boolean).join(" · ");
    if (ls) metaItems.push(["Light", ls]);
  }
  if (cell.encapsulated !== undefined && cell.encapsulated !== null) {
    metaItems.push(["Encapsulated", cell.encapsulated ? "Yes" : "No"]);
  }
  if (cell.stability) {
    const s = cell.stability;
    const sParts = [
      formatUnitValue(s.PCE_T80) ? `T80 ${formatUnitValue(s.PCE_T80)}` : null,
      formatUnitValue(s.time) ? `${formatUnitValue(s.time)}` : null,
      formatUnitValue(s.temperature),
      formatUnitValue(s.humidity, "%") ? `RH ${formatUnitValue(s.humidity, "%")}` : null,
      s.potential_bias,
      formatUnitValue(s.PCE_at_the_end_of_experiment, "%") ? `end ${formatUnitValue(s.PCE_at_the_end_of_experiment, "%")}` : null,
    ].filter(Boolean);
    if (sParts.length) metaItems.push(["Stability", sParts.join(" · ")]);
  }
  if (metaItems.length) {
    const strip = document.createElement("div");
    strip.className = "meta-strip";
    metaItems.forEach(([k, v]) => {
      const span = document.createElement("span");
      const strong = document.createElement("strong");
      strong.textContent = `${k}: `;
      span.append(strong, v);
      strip.append(span);
    });
    card.append(strip);
  }

  // 5. Expandable Layer Processing & Additives
  const detailedLayers = layers.filter((l) => (l.deposition && l.deposition.length) || l.additional_treatment);
  const additive = cell.perovskite_composition?.additives;
  const impurity = cell.perovskite_composition?.impurities;
  if (detailedLayers.length || additive || impurity) {
    const drawer = document.createElement("details");
    drawer.className = "details-drawer";
    drawer.open = expandDetails;
    const sum = document.createElement("summary");
    sum.textContent = `Processing & chemistry (${detailedLayers.length} layer${detailedLayers.length === 1 ? "" : "s"})`;
    const ul = document.createElement("ul");
    ul.className = "layer-detail-list";
    if (additive?.abbreviation) {
      const li = document.createElement("li");
      li.textContent = `Additive: ${additive.abbreviation}${formatUnitValue(additive.concentration) ? ` (${formatUnitValue(additive.concentration)})` : ""}`;
      ul.append(li);
    }
    if (impurity?.abbreviation) {
      const li = document.createElement("li");
      li.textContent = `Impurity/dopant: ${impurity.abbreviation}${formatUnitValue(impurity.concentration) ? ` (${formatUnitValue(impurity.concentration)})` : ""}`;
      ul.append(li);
    }
    detailedLayers.forEach((layer) => {
      const li = document.createElement("li");
      const headStrong = document.createElement("strong");
      headStrong.textContent = `${layer.name || layer.functionality || "Layer"}`;
      li.append(headStrong);
      if (layer.functionality) li.append(` (${layer.functionality})`);
      if (layer.additional_treatment) li.append(` — ${layer.additional_treatment}`);
      (layer.deposition || []).forEach((step) => {
        const text = formatStep(step);
        if (text) {
          const br = document.createElement("div");
          br.textContent = `• ${text}`;
          li.append(br);
        }
      });
      ul.append(li);
    });
    drawer.append(sum, ul);
    card.append(drawer);
  }

  return card;
}

function renderCandidates() {
  if (!state.current) return;
  const expandDetails = $("toggle-details").checked;
  const showJson = $("toggle-json").checked;

  [["A", "cards-a", "summary-a", "json-a"], ["B", "cards-b", "summary-b", "json-b"]].forEach(
    ([label, cardsId, summaryId, jsonId]) => {
      const payload = state.current.candidates[label].common_payload || { cells: [] };
      const cells = payload.cells || [];
      summarizeCandidate(cells, $(summaryId));
      const cardsEl = $(cardsId);
      cardsEl.replaceChildren();
      cardsEl.hidden = showJson;
      const jsonEl = $(jsonId);
      jsonEl.hidden = !showJson;
      if (showJson) {
        jsonEl.textContent = JSON.stringify(payload, null, 2);
      } else if (!cells.length) {
        const empty = document.createElement("p");
        empty.className = "empty-cells";
        empty.textContent = "No solar cell records extracted.";
        cardsEl.append(empty);
      } else {
        cells.forEach((cell, idx) => cardsEl.append(renderCellCard(cell, idx, expandDetails)));
      }
    }
  );
  syncVoteHighlight();
}

/* ---------- Vote Bar Logic ---------- */

function syncVoteHighlight() {
  const locked = Boolean(state.current?.review);
  const overall = state.vote.overall_preference;

  document.querySelectorAll(".candidate-col").forEach((col) => {
    col.classList.toggle("chosen", overall === col.dataset.candidate);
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

async function loadPdf() {
  if (!state.current) return;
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
  try {
    const endpoint = state.publicMode
      ? `/api/public/comparisons/${encodeURIComponent(id)}`
      : `/api/pairwise-comparisons/${encodeURIComponent(id)}`;
    state.current = await request(endpoint);
    state.source = "main";
    state.page = 1;
    state.activeSeconds = state.current.review?.active_seconds || 0;
    state.lastTick = Date.now();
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
    await loadPdf();
  } catch (error) {
    $("save-state").textContent = error.message;
  }
}

async function submitVote() {
  if (!state.current || state.current.review || !state.vote.overall_preference) return;
  updateTimer();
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
          active_seconds: state.activeSeconds,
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
$("toggle-details").onchange = renderCandidates;
$("toggle-json").onchange = renderCandidates;

$("pdf-source").onchange = () => { state.source = $("pdf-source").value; state.page = 1; loadPdf(); };
$("previous-page").onclick = () => { if (state.page > 1) { state.page -= 1; loadPdf(); } };
$("next-page").onclick = () => { if (state.page < state.pageCount) { state.page += 1; loadPdf(); } };
$("page-number").onchange = () => {
  state.page = Math.max(1, Math.min(state.pageCount, Number($("page-number").value) || 1));
  loadPdf();
};
$("zoom-out").onclick = () => { state.zoom = Math.max(0.85, state.zoom - 0.2); loadPdf(); };
$("zoom-in").onclick = () => { state.zoom = Math.min(2.4, state.zoom + 0.2); loadPdf(); };

document.addEventListener("keydown", (event) => {
  if (!state.current || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
  if (event.key === "ArrowLeft" && state.page > 1) { state.page -= 1; loadPdf(); }
  if (event.key === "ArrowRight" && state.page < state.pageCount) { state.page += 1; loadPdf(); }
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
