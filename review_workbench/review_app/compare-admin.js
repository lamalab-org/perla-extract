import { alignBlocks, renderBlock, sectionsOf } from "/simple-view.js";

const $ = (id) => document.getElementById(id);
const ADMIN_TOKEN_KEY = "perla-ab-admin-token";
const STAFF_TOKEN_KEY = "review-token";
const BG_LABELS = {
  pv_researcher: "PV researcher",
  materials_scientist: "Materials / chemistry",
  student: "Student",
  other: "Other",
  unspecified: "Unspecified",
};

const state = {
  summary: null,
  selectedId: null,
};

function authHeaders(extra = {}) {
  const headers = { ...extra };
  const adminToken = sessionStorage.getItem(ADMIN_TOKEN_KEY);
  if (adminToken) headers["X-Admin-Token"] = adminToken;
  const staffToken = localStorage.getItem(STAFF_TOKEN_KEY);
  if (staffToken && !headers.Authorization) {
    headers.Authorization = `Bearer ${staffToken}`;
  }
  return headers;
}

async function apiFetch(url, { raw = false } = {}) {
  const resp = await fetch(url, { headers: authHeaders() });
  if (!resp.ok) {
    let msg = `Request failed (${resp.status})`;
    try {
      const data = await resp.json();
      if (data?.error) msg = data.error;
    } catch {
      // ignore non-json error body
    }
    const err = new Error(msg);
    err.status = resp.status;
    throw err;
  }
  return raw ? resp : resp.json();
}

function fmtDuration(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const s = Math.round(Number(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}m ${rem}s`;
}

function fmtPct(rate) {
  if (rate === null || rate === undefined) return "—";
  return `${(rate * 100).toFixed(1)}%`;
}

function showGate(message = "") {
  $("admin-app").hidden = true;
  $("admin-gate").hidden = false;
  $("admin-gate-status").textContent = message;
}

function showDashboard() {
  $("admin-gate").hidden = true;
  $("admin-app").hidden = false;
  $("lock-btn").hidden = !sessionStorage.getItem(ADMIN_TOKEN_KEY);
}

function makeModelTag(label, origin = "") {
  const span = document.createElement("span");
  const isHist = origin === "historical_database" || label === "historical_database" || label === "perovskite_db";
  span.className = `model-tag${isHist ? " hist" : ""}`;
  span.textContent = label;
  return span;
}

function renderKpis(totals, positionBias) {
  const grid = $("kpi-grid");
  grid.replaceChildren();
  const posDecided = positionBias?.decided || 0;
  const posText = posDecided > 0 ? `${(positionBias.a_rate * 100).toFixed(0)}% A` : "—";
  const posSub = posDecided > 0
    ? `${positionBias.a_picks} A vs ${positionBias.b_picks} B · p=${positionBias.binomial_p}`
    : "Order bias check";
  const posWarn = posDecided >= 10 && positionBias.binomial_p != null && positionBias.binomial_p < 0.05;
  const voteSub = totals.excluded_fast_votes > 0
    ? `${totals.unique_participants} participant${totals.unique_participants === 1 ? "" : "s"} (${totals.excluded_fast_votes} fast excluded)`
    : `${totals.unique_participants} unique participant${totals.unique_participants === 1 ? "" : "s"}`;
  const cards = [
    {
      label: "Total Votes",
      value: String(totals.total_votes),
      sub: voteSub,
    },
    {
      label: "Matchup Coverage",
      value: `${totals.voted_comparisons} / ${totals.total_comparisons}`,
      sub: `${totals.public_comparisons} public comparison${totals.public_comparisons === 1 ? "" : "s"}`,
    },
    {
      label: "Median Review Time",
      value: fmtDuration(totals.median_elapsed_seconds),
      sub: totals.mean_elapsed_seconds != null
        ? `Mean ${fmtDuration(totals.mean_elapsed_seconds)}`
        : "No timing data yet",
    },
    {
      label: "Fast Clicks (<15s)",
      value: String(totals.fast_votes_under_15s),
      sub: totals.raw_total_votes
        ? `${((totals.fast_votes_under_15s / totals.raw_total_votes) * 100).toFixed(0)}% of raw votes`
        : "Quality check",
      warn: totals.fast_votes_under_15s > 0,
    },
    {
      label: "Position Bias (A vs B)",
      value: posText,
      sub: posSub,
      warn: posWarn,
    },
  ];
  for (const item of cards) {
    const card = document.createElement("article");
    card.className = `admin-kpi-card${item.warn ? " warn" : ""}`;
    const lbl = document.createElement("span");
    lbl.className = "admin-kpi-label";
    lbl.textContent = item.label;
    const val = document.createElement("strong");
    val.className = "admin-kpi-value";
    val.textContent = item.value;
    const sub = document.createElement("span");
    sub.className = "admin-kpi-sub";
    sub.textContent = item.sub;
    card.append(lbl, val, sub);
    grid.append(card);
  }
}

function renderBackgrounds(counts) {
  const entries = Object.entries(counts || {});
  $("bg-strip").hidden = !entries.length;
  const root = $("bg-pills");
  root.replaceChildren();
  for (const [key, count] of entries.sort((a, b) => b[1] - a[1])) {
    const pill = document.createElement("span");
    pill.className = "summary-chip";
    pill.textContent = `${BG_LABELS[key] || key}: ${count}`;
    root.append(pill);
  }
}

function renderLeaderboard(rows) {
  const body = $("leaderboard-body");
  body.replaceChildren();
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 7;
    td.className = "muted";
    td.textContent = "No models or comparisons found yet.";
    tr.append(td);
    body.append(tr);
    return;
  }
  rows.forEach((row, index) => {
    const tr = document.createElement("tr");

    const rankTd = document.createElement("td");
    rankTd.textContent = String(index + 1);

    const modelTd = document.createElement("td");
    modelTd.append(makeModelTag(row.model));

    const btTd = document.createElement("td");
    const btStrong = document.createElement("strong");
    btStrong.textContent = row.bradley_terry != null ? Number(row.bradley_terry).toFixed(1) : "—";
    btTd.append(btStrong);
    if (Array.isArray(row.bradley_terry_ci) && row.bradley_terry_ci.length === 2) {
      const ci = document.createElement("div");
      ci.className = "muted";
      ci.style.fontSize = "0.7rem";
      ci.textContent = `[${row.bradley_terry_ci[0].toFixed(0)}, ${row.bradley_terry_ci[1].toFixed(0)}]`;
      btTd.append(ci);
    }

    const rateTd = document.createElement("td");
    const wrap = document.createElement("div");
    wrap.className = "rate-bar-wrap";
    const bar = document.createElement("div");
    bar.className = "rate-bar";
    const fill = document.createElement("div");
    fill.className = "rate-bar-fill";
    fill.style.width = row.win_rate != null ? `${Math.round(row.win_rate * 100)}%` : "0%";
    bar.append(fill);
    const pct = document.createElement("span");
    pct.textContent = fmtPct(row.win_rate);
    wrap.append(bar, pct);
    rateTd.append(wrap);
    if (Array.isArray(row.win_rate_ci) && row.win_rate_ci.length === 2) {
      const ci = document.createElement("div");
      ci.className = "muted";
      ci.style.fontSize = "0.7rem";
      ci.textContent = `95% CI ${(row.win_rate_ci[0] * 100).toFixed(0)}–${(row.win_rate_ci[1] * 100).toFixed(0)}%`;
      rateTd.append(ci);
    }

    const wltTd = document.createElement("td");
    wltTd.textContent = `${row.wins} / ${row.losses} / ${row.ties}`;

    const otherTd = document.createElement("td");
    otherTd.textContent = `${row.both_inadequate} / ${row.cannot_judge}`;

    const totalTd = document.createElement("td");
    totalTd.textContent = String(row.appearances);

    tr.append(rankTd, modelTd, btTd, rateTd, wltTd, otherTd, totalTd);
    body.append(tr);
  });
}

function renderMatrix(rows) {
  const body = $("matrix-body");
  body.replaceChildren();
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 6;
    td.className = "muted";
    td.textContent = "No pairwise matchups configured yet.";
    tr.append(td);
    body.append(tr);
    return;
  }
  for (const row of rows) {
    const tr = document.createElement("tr");

    const pairTd = document.createElement("td");
    pairTd.append(
      makeModelTag(row.left_model),
      document.createTextNode(" vs "),
      makeModelTag(row.right_model)
    );

    const totalTd = document.createElement("td");
    totalTd.textContent = String(row.total_votes);

    const leftTd = document.createElement("td");
    leftTd.textContent = String(row.left_wins);

    const tieTd = document.createElement("td");
    tieTd.textContent = String(row.ties);

    const rightTd = document.createElement("td");
    rightTd.textContent = String(row.right_wins);

    const splitTd = document.createElement("td");
    const bar = document.createElement("div");
    bar.className = "rate-bar";
    const denom = row.left_wins + row.ties + row.right_wins;
    if (denom > 0) {
      const l = document.createElement("div");
      l.className = "rate-bar-fill";
      l.style.width = `${(row.left_wins / denom) * 100}%`;
      const t = document.createElement("div");
      t.className = "rate-bar-tie";
      t.style.width = `${(row.ties / denom) * 100}%`;
      const r = document.createElement("div");
      r.className = "rate-bar-right";
      r.style.width = `${(row.right_wins / denom) * 100}%`;
      bar.append(l, t, r);
    }
    splitTd.append(bar);

    tr.append(pairTd, totalTd, leftTd, tieTd, rightTd, splitTd);
    body.append(tr);
  }
}

function renderComparisons(rows) {
  const body = $("comparisons-body");
  body.replaceChildren();
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 8;
    td.className = "muted";
    td.textContent = "No comparisons created yet.";
    tr.append(td);
    body.append(tr);
    return;
  }
  for (const row of rows) {
    const tr = document.createElement("tr");
    if (state.selectedId === row.comparison_id) tr.className = "selected";
    tr.onclick = () => inspectComparison(row.comparison_id);

    const idTd = document.createElement("td");
    const code = document.createElement("code");
    code.textContent = row.comparison_id;
    idTd.append(code);

    const paperTd = document.createElement("td");
    const title = document.createElement("strong");
    title.textContent = row.title;
    const meta = document.createElement("div");
    meta.className = "muted";
    meta.textContent = row.doi || row.paper_id;
    paperTd.append(title, meta);

    const matchTd = document.createElement("td");
    matchTd.append(
      makeModelTag(`A: ${row.model_a}`, row.origin_a),
      document.createTextNode(" vs "),
      makeModelTag(`B: ${row.model_b}`, row.origin_b)
    );

    const scopeTd = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = `scope-pill ${row.public ? "public" : "staff"}`;
    pill.textContent = row.public ? "Public" : "Staff";
    scopeTd.append(pill);

    const votesTd = document.createElement("td");
    votesTd.textContent = String(row.vote_count);

    const tallyTd = document.createElement("td");
    tallyTd.textContent = `${row.wins_a} / ${row.ties} / ${row.wins_b}`;

    const timeTd = document.createElement("td");
    timeTd.textContent = fmtDuration(row.median_seconds);

    const actionTd = document.createElement("td");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Inspect";
    btn.onclick = (e) => {
      e.stopPropagation();
      inspectComparison(row.comparison_id);
    };
    actionTd.append(btn);

    tr.append(idTd, paperTd, matchTd, scopeTd, votesTd, tallyTd, timeTd, actionTd);
    body.append(tr);
  }
}

async function inspectComparison(comparisonId) {
  state.selectedId = comparisonId;
  if (state.summary) renderComparisons(state.summary.comparisons);

  const panel = $("inspector-panel");
  panel.hidden = false;
  $("inspector-title").textContent = `Loading ${comparisonId}…`;
  $("inspector-meta").textContent = "";
  $("votes-body").replaceChildren();
  $("inspector-sections").replaceChildren();

  try {
    const detail = await apiFetch(`/api/comparisons/admin/detail/${encodeURIComponent(comparisonId)}`);
    $("inspector-title").textContent = detail.title;
    $("inspector-meta").textContent = [
      detail.comparison_id,
      detail.doi ? `doi:${detail.doi}` : detail.paper_id,
      `${detail.votes.length} vote${detail.votes.length === 1 ? "" : "s"}`,
    ].join(" · ");

    const candA = detail.candidates.A;
    const candB = detail.candidates.B;
    $("inspector-badge-a").textContent = `Extraction A · ${candA.model_label}`;
    $("inspector-origin-a").textContent = `Origin: ${candA.origin}`;
    $("inspector-badge-b").textContent = `Extraction B · ${candB.model_label}`;
    $("inspector-origin-b").textContent = `Origin: ${candB.origin}`;

    const vBody = $("votes-body");
    vBody.replaceChildren();
    if (!detail.votes.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "muted";
      td.textContent = "No votes recorded for this matchup yet.";
      tr.append(td);
      vBody.append(tr);
    } else {
      for (const vote of detail.votes) {
        const tr = document.createElement("tr");
        const res = vote.resolved_preferences || {};

        const whoTd = document.createElement("td");
        const code = document.createElement("code");
        code.textContent = vote.reviewer_id;
        whoTd.append(code);

        const bgTd = document.createElement("td");
        bgTd.textContent = BG_LABELS[vote.participant_background] || vote.participant_background || "—";

        const winTd = document.createElement("td");
        const overall = res.overall_preference || "—";
        winTd.append(makeModelTag(overall));

        const subTd = document.createElement("td");
        const subs = [
          ["Acc", res.factual_correctness],
          ["Comp", res.coverage_completeness],
          ["Detail", res.chemical_detail],
        ].filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`);
        subTd.textContent = subs.length ? subs.join(" · ") : "—";

        const timeTd = document.createElement("td");
        const primarySec = vote.elapsed_seconds != null ? vote.elapsed_seconds : vote.active_seconds;
        timeTd.textContent = `${fmtDuration(vote.elapsed_seconds)} / ${fmtDuration(vote.active_seconds)}`;
        if (primarySec != null && primarySec < 15) {
          const flag = document.createElement("span");
          flag.className = "fast-flag";
          flag.textContent = "Fast";
          timeTd.append(flag);
        }

        const telTd = document.createElement("td");
        telTd.textContent = [
          vote.pdf_page_views != null ? `${vote.pdf_page_views}p` : "—",
          vote.citation_clicks != null ? `${vote.citation_clicks}c` : "—",
          vote.section_toggles != null ? `${vote.section_toggles}t` : "—",
        ].join(" / ");

        const ratTd = document.createElement("td");
        ratTd.textContent = vote.rationale || "—";

        const atTd = document.createElement("td");
        atTd.textContent = vote.submitted_at ? vote.submitted_at.slice(0, 19).replace("T", " ") : "—";

        tr.append(whoTd, bgTd, winTd, subTd, timeTd, telTd, ratTd, atTd);
        vBody.append(tr);
      }
    }

    // Render unblinded 5-section aligned tables using Simon's simple-view.js
    const root = $("inspector-sections");
    root.replaceChildren();
    const viewA = detail.overview?.A;
    const viewB = detail.overview?.B;
    if (viewA && viewB) {
      const refsA = new Map((viewA.references || []).map((r) => [r.number, r]));
      const refsB = new Map((viewB.references || []).map((r) => [r.number, r]));
      const secsA = sectionsOf(viewA);
      const byKeyB = new Map(sectionsOf(viewB).map((s) => [s.key, s]));
      for (const secA of secsA) {
        const secB = byKeyB.get(secA.key) || { key: secA.key, title: secA.title, blocks: [] };
        const aligned = alignBlocks(secA.blocks || [], secB.blocks || []);
        const secEl = document.createElement("section");
        secEl.className = "ab-section";
        const head = document.createElement("div");
        head.className = "ab-section-head";
        const h3 = document.createElement("h3");
        h3.textContent = secA.title;
        head.append(h3);
        secEl.append(head);
        if (!aligned.length) {
          const empty = document.createElement("p");
          empty.className = "ab-section-empty";
          empty.textContent = "Not reported in either extraction.";
          secEl.append(empty);
        } else {
          for (const row of aligned) {
            const rowEl = document.createElement("div");
            rowEl.className = "ab-aligned-row";
            [["A", row.A, refsA], ["B", row.B, refsB]].forEach(([label, block, refs]) => {
              const cell = document.createElement("div");
              cell.className = `ab-aligned-cell${block ? "" : " missing-block"}`;
              if (block) {
                cell.append(renderBlock(document, block, { label, references: refs }));
              } else {
                cell.textContent = "— Not reported";
              }
              rowEl.append(cell);
            });
            secEl.append(rowEl);
          }
        }
        root.append(secEl);
      }
    }
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    $("inspector-title").textContent = error.message;
  }
}

async function loadSummary() {
  try {
    const excludeFast = Boolean($("filter-fast")?.checked);
    const url = excludeFast
      ? "/api/comparisons/admin/summary?min_seconds=15"
      : "/api/comparisons/admin/summary";
    const data = await apiFetch(url);
    state.summary = data;
    showDashboard();
    $("last-updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
    renderKpis(data.totals, data.position_bias);
    renderBackgrounds(data.background_counts);
    renderLeaderboard(data.leaderboard);
    renderMatrix(data.pairwise_matrix);
    renderComparisons(data.comparisons);
    if (state.selectedId) {
      await inspectComparison(state.selectedId);
    }
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      showGate(sessionStorage.getItem(ADMIN_TOKEN_KEY) ? error.message : "");
      return;
    }
    showGate(error.message);
  }
}

async function downloadExport(url, filename) {
  const resp = await apiFetch(url, { raw: true });
  const blob = await resp.blob();
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(blobUrl);
}

$("admin-token-form").onsubmit = async (event) => {
  event.preventDefault();
  const token = $("admin-token-input").value.trim();
  if (!token) return;
  sessionStorage.setItem(ADMIN_TOKEN_KEY, token);
  $("admin-gate-status").textContent = "Verifying…";
  $("admin-token-input").value = "";
  await loadSummary();
};

$("refresh-btn").onclick = () => loadSummary();
$("filter-fast").onchange = () => loadSummary();
$("export-csv-btn").onclick = () => downloadExport("/api/comparisons/admin/export.csv", "perla-ab-votes.csv");
$("export-json-btn").onclick = () => downloadExport("/api/comparisons/admin/export.json", "perla-ab-results.json");
$("close-inspector").onclick = () => {
  state.selectedId = null;
  $("inspector-panel").hidden = true;
  if (state.summary) renderComparisons(state.summary.comparisons);
};
$("lock-btn").onclick = () => {
  sessionStorage.removeItem(ADMIN_TOKEN_KEY);
  showGate("Dashboard locked.");
};

loadSummary();
