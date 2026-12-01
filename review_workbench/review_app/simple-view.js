/**
 * Pure building blocks of the simplified A/B comparison page.
 *
 * Nothing here touches global state: prose rendering takes the document to build
 * with, and scroll alignment works on plain section offsets, so every piece can be
 * tested without a browser.
 */

const SOURCE_NAMES = { main: "Main paper", supplement: "Supporting information" };

export function sourceName(source) {
  return SOURCE_NAMES[source] || "Unknown source";
}

/** Fold case, dashes and punctuation so a quote can be found in PDF text lines. */
export function normalizedCitation(value) {
  let result = "";
  const text = String(value || "").normalize("NFKC").replaceAll("−", "-").replaceAll("–", "-").replaceAll("—", "-");
  for (const character of text) {
    for (const folded of character.toLocaleLowerCase()) {
      if (/[\p{L}\p{N}_.%<>~=+\/-]/u.test(folded)) result += folded;
    }
  }
  return result;
}

const MINIMUM_LINE = 20;

/** Indexes of the page text lines that together contain the quote; empty if absent. */
export function citationLineIndexes(lines, quote) {
  const needle = normalizedCitation(quote);
  if (!needle) return [];
  let haystack = "";
  const owners = [];
  lines.forEach((line, index) => {
    const normalized = normalizedCitation(line.text);
    haystack += normalized;
    for (let position = 0; position < normalized.length; position += 1) owners.push(index);
  });
  const start = haystack.indexOf(needle);
  if (start >= 0) return [...new Set(owners.slice(start, start + needle.length))];
  // Parsers join hyphenated words and lose symbols, so a long quote may differ from the
  // page in a few characters. Show the whole lines of the page it does contain.
  return lines.flatMap((line, index) => {
    const part = normalizedCitation(line.text).replace(/-$/, "");
    return part.length >= MINIMUM_LINE && needle.includes(part) ? [index] : [];
  });
}

/** Paper identifiers are DOIs with "/" written as "--" (10.1021--acsaem.1c00413). */
export function doiFromPaperId(paperId) {
  const value = String(paperId || "");
  return /^10\.\d{4,9}--/.test(value) ? value.replace("--", "/") : null;
}

/** Turn a Crossref "message" into the comparison's publication metadata. */
export function paperFromCrossref(message) {
  const authors = (message?.author || []).map(author =>
    [author.given, author.family].filter(Boolean).join(" ") || author.name || "").filter(Boolean);
  const parts = message?.issued?.["date-parts"]?.[0] || message?.published?.["date-parts"]?.[0] || [];
  return {
    title: message?.title?.[0] || null,
    authors,
    journal: message?.["container-title"]?.[0] || null,
    year: Number.isInteger(parts[0]) ? parts[0] : null,
    doi: message?.DOI || null,
  };
}

/**
 * Rows of one subhead: blocks of A and B with the same key share a row.
 *
 * The order of A is kept and blocks only B has follow the block they follow in B, so
 * one layer, table or test always stands next to its counterpart.
 */
export function alignBlocks(first, second) {
  const a = new Map(first.map(block => [block.key, block]));
  const b = new Map(second.map(block => [block.key, block]));
  const order = first.map(block => block.key);
  let previous = null;
  for (const { key } of second) {
    if (!a.has(key)) order.splice(previous == null ? 0 : order.indexOf(previous) + 1, 0, key);
    previous = key;
  }
  return order.map(key => ({ key, A: a.get(key) || null, B: b.get(key) || null }));
}

/** Comparisons frozen before subheads existed, as sections without votes. */
export function sectionsOf(prose) {
  if (prose.format) return prose.sections;
  return (prose.sections || []).map(section => ({
    key: section.key,
    title: section.title,
    blocks: (section.paragraphs || []).map((paragraph, index) => ({
      kind: "text", key: `${section.key}-${index}`, label: null, segments: paragraph.segments,
    })),
  }));
}

/** Titles of the subheads that still need a vote. */
export function missingVotes(sections, voted, votes) {
  return sections.filter(section => voted.includes(section.key) && !votes[section.key]?.choice)
    .map(section => section.title);
}

function citationLabel(numbers) {
  return `[${numbers.join(",")}]`;
}

function maker(document) {
  return (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };
}

/** Every citation number of a block, in order of first use. */
export function blockCitations(block) {
  const segments = block.kind === "table" ? block.rows.flat(2) : block.kind === "details"
    ? block.blocks.flatMap(item => blockCitations(item).map(number => ({ citations: [number] })))
    : block.segments || [];
  return [...new Set(segments.flatMap(segment => segment.citations || []))];
}

/**
 * Render one block of one candidate.
 *
 * Cited text is clickable: it opens its quote in the paper, and clicking again shows
 * the next one. A single marker at the end of the row lists all its quotes, so
 * reference numbers do not interrupt reading. ``onCite`` receives the reference.
 */
export function renderBlock(document, block, options) {
  const { label, references, onCite = () => {}, onToggle = () => {} } = options;
  const make = maker(document);
  const describe = reference => `${sourceName(reference.source)}${reference.page ? `, p. ${reference.page}` : ""}: “${reference.quote}”`;
  const citable = (node, numbers) => {
    const cited = numbers.map(number => references.get(number)).filter(Boolean);
    if (!cited.length) return node;
    let next = 0;
    const open = event => {
      event?.preventDefault?.();
      onCite(cited[next], label, node);
      next = (next + 1) % cited.length;
    };
    node.className = `${node.className} cited`.trim();
    node.title = cited.map(describe).join("\n");
    node.dataset.references = numbers.join(" ");
    node.tabIndex = 0;
    node.setAttribute("role", "button");
    node.addEventListener("click", open);
    node.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") open(event); });
    return node;
  };
  const write = (node, segments, inherited = []) => {
    for (const segment of segments || []) {
      const numbers = segment.citations?.length ? segment.citations : inherited;
      node.append(numbers.length ? citable(make("span", "", segment.text), numbers) : document.createTextNode(segment.text));
    }
    return node;
  };
  // The marker and its list of quotes; the list is filled when it is first opened.
  const marked = (node, numbers) => {
    if (!numbers.length) return [node];
    const marker = make("button", "quotes", `❝${numbers.length}`);
    marker.type = "button";
    marker.title = `Show the ${numbers.length === 1 ? "quote" : `${numbers.length} quotes`} of this row`;
    marker.setAttribute("aria-expanded", "false");
    const list = make("ul", "quote-list");
    list.hidden = true;
    marker.addEventListener("click", () => {
      if (!list.children.length) {
        for (const number of numbers) {
          const reference = references.get(number);
          if (!reference) continue;
          const button = make("button", "reference", `[${number}] ${describe(reference)}`);
          button.type = "button";
          button.dataset.reference = String(number);
          button.addEventListener("click", () => onCite(reference, label));
          const item = make("li", "");
          item.append(button);
          list.append(item);
        }
      }
      list.hidden = !list.hidden;
      marker.setAttribute("aria-expanded", String(!list.hidden));
    });
    node.append(document.createTextNode(" "), marker);
    return [node, list];
  };

  if (block.kind === "details") {
    const node = make("details", "block-details");
    node.dataset.details = block.key;
    const values = `${block.count} value${block.count === 1 ? "" : "s"}`;
    node.append(make("summary", "", `${block.label} (${values})`));
    for (const item of block.blocks) node.append(renderBlock(document, item, options));
    node.addEventListener("toggle", () => onToggle(block.key, node.open));
    return node;
  }
  const wrap = make("div", "block");
  if (block.kind === "table") {
    const title = make("p", "block-text");
    title.append(make("strong", "block-label", block.label || ""));
    const table = make("table", "");
    const head = make("tr", "");
    for (const column of block.columns) head.append(make("th", "", column));
    const thead = make("thead", "");
    thead.append(head);
    const body = make("tbody", "");
    for (const row of block.rows) {
      const line = make("tr", "");
      // A cell without quotes of its own is supported by the quotes of its row.
      const own = [...new Set(row[0].flatMap(segment => segment.citations || []))];
      row.forEach((cell, index) => line.append(write(make(index ? "td" : "th", ""), cell, cell[0]?.text === "–" ? [] : own)));
      body.append(line);
    }
    table.append(thead, body);
    const scroller = make("div", "block-table");
    scroller.append(table);
    wrap.append(...marked(title, blockCitations(block)), scroller);
    return wrap;
  }
  const node = make(block.kind === "heading" ? "h4" : "p", block.kind === "heading" ? "block-heading" : "block-text");
  if (block.label) node.append(make("strong", "block-label", block.label), document.createTextNode(" "));
  wrap.append(...marked(write(node, block.segments), blockCitations(block)));
  return wrap;
}

/** The numbered reference list of one candidate. */
export function renderReferences(document, prose, { label, onCite = () => {} }) {
  const make = maker(document);
  const list = make("section", "prose-references");
  list.append(make("h4", "block-heading", `References of ${label}`));
  if (!(prose.references || []).length) list.append(make("p", "muted", "No citations."));
  const ordered = make("ol", "");
  for (const reference of prose.references || []) {
    const item = make("li", "");
    item.value = reference.number;
    const button = make("button", "reference", "");
    button.type = "button";
    button.dataset.reference = String(reference.number);
    button.append(
      make("span", "reference-place", reference.page
        ? `${citationLabel([reference.number])} ${sourceName(reference.source)}, p. ${reference.page}`
        : `${citationLabel([reference.number])} Source block not found`),
      make("q", "", reference.quote),
    );
    button.addEventListener("click", () => onCite(reference, label));
    item.append(button);
    ordered.append(item);
  }
  list.append(ordered);
  return list;
}

const ANSWERS = {
  value: { 1: "Statement 1 is correct", 2: "Statement 2 is correct", both: "Both are correct", neither: "Neither is correct", cannot_judge: "Cannot judge" },
  missing: { correct: "Correct", wrong: "Wrong", not_in_paper: "Not in the paper", not_relevant: "Correct, but not relevant", cannot_judge: "Cannot judge" },
  wording: { 1: "Statement 1 is more accurate", 2: "Statement 2 is more accurate", both: "Equally accurate", neither: "Neither is accurate", cannot_judge: "Cannot judge" },
};
const QUESTIONS = {
  value: "The extractions state different things. Which is correct?",
  missing: "Only one extraction states this. Is it correct?",
  wording: "The extractions use different words. Which is more accurate?",
};

/** The text of a question and of its possible answers. */
export function questionTexts(question) {
  return {
    title: QUESTIONS[question.kind],
    answers: question.answers.map(value => [value, ANSWERS[question.kind][value] || value]),
  };
}

/**
 * The statements of a question as blocks, with references numbered from 1.
 *
 * The numbers of the original lists would reveal which extraction a statement is from.
 */
export function statementBlocks(question) {
  return question.statements.map((statement, index) => {
    const references = statement.references.map((reference, position) => ({ ...reference, number: position + 1 }));
    return {
      references: new Map(references.map(reference => [reference.number, reference])),
      block: {
        kind: "text", key: `${question.id}-${index}`,
        label: question.statements.length > 1 ? `Statement ${index + 1}` : "Statement",
        segments: [{ text: statement.text, citations: references.map(reference => reference.number) }],
      },
    };
  });
}

/** How many questions still need an answer. */
export function openQuestions(questions, answers) {
  return questions.filter(question => !answers[question.id]?.answer).length;
}

/**
 * How a vote or an answer marks each side: "better", "worse", "equal", "unclear" or null.
 *
 * ``sides`` are the names of both columns, for example A and B or statement 1 and 2.
 */
export function sideMarks(choice, sides = ["A", "B"]) {
  const both = mark => Object.fromEntries(sides.map(side => [side, mark]));
  if (sides.includes(choice)) return Object.fromEntries(sides.map(side => [side, side === choice ? "better" : "worse"]));
  return both({
    equal: "equal", both: "better", neither: "worse", cannot_judge: "unclear",
    correct: "better", wrong: "worse", not_in_paper: "worse", not_relevant: "equal",
  }[choice] || null);
}

/** Words for the marks, so that colour is never the only signal. */
export function voteText(choice) {
  return { A: "A is better", B: "B is better", equal: "Equal", cannot_judge: "Cannot judge" }[choice] || "";
}

/** One score as a focusable value whose tooltip explains how it was calculated. */
export function renderScore(document, name, score) {
  const make = maker(document);
  const known = score.value != null;
  const node = make("span", `score${known ? "" : " score-missing"}`);
  node.tabIndex = 0;
  node.setAttribute("aria-label", `${name}: ${known ? `${Math.round(100 * score.value)}%` : "not defined"}. ${score.explanation}`);
  if (known) node.style.setProperty("--share", `${100 * score.value}%`);
  node.append(
    make("span", "score-value", known ? `${Math.round(100 * score.value)}%` : "–"),
    make("span", "score-tip", score.explanation),
  );
  return node;
}

/**
 * A table of scores: one row per domain, grouped columns for the two sides.
 *
 * With ``details``, a click on a domain opens what the function returns for its row.
 */
export function renderScoreTable(document, { groups, metrics, rows, heading = "Domain", details = null, open = new Set() }) {
  const make = maker(document);
  const table = make("table", "score-table");
  const top = make("tr", "");
  top.append(make("th", ""));
  const second = make("tr", "");
  second.append(make("th", "", heading));
  for (const group of groups) {
    const head = make("th", "score-group", group.title);
    head.colSpan = metrics.length;
    top.append(head);
    metrics.forEach(([, name], index) => second.append(make("th", index ? "" : "score-first", name)));
  }
  const thead = make("thead", "");
  thead.append(top, second);
  const body = make("tbody", "");
  for (const row of rows) {
    const line = make("tr", row.key === "total" ? "score-total" : "");
    const title = make("th", "");
    line.append(title);
    for (const group of groups) {
      metrics.forEach(([key, name], index) => {
        const cell = make("td", index ? "" : "score-first");
        cell.append(renderScore(document, `${name}, ${group.title}, ${row.title}`, row[group.key][key]));
        line.append(cell);
      });
    }
    body.append(line);
    if (!details) { title.textContent = row.title; continue; }
    const button = make("button", "domain-toggle", row.title);
    button.type = "button";
    title.append(button);
    const extra = make("tr", "domain-details");
    const cell = make("td", "");
    cell.colSpan = 1 + groups.length * metrics.length;
    extra.append(cell);
    body.append(extra);
    const show = (visible) => {
      if (visible && !cell.children.length) cell.append(details(row));
      extra.hidden = !visible;
      button.setAttribute("aria-expanded", String(visible));
      if (visible) open.add(row.key);
      else open.delete(row.key);
    };
    button.addEventListener("click", () => show(extra.hidden));
    show(open.has(row.key));
  }
  table.append(thead, body);
  return table;
}

/** How each kind of pair counts when one extraction is taken as true. */
export function pairEffects(truth, titles = {}) {
  const scored = truth === "A" ? "B" : "A";
  return {
    equal: { title: "Equal", tone: "good", effect: `counts as correct for ${scored}` },
    wording: { title: "Same in other words", tone: "fair", effect: `counts as correct for ${scored}` },
    value: { title: titles.value || "Different", tone: "bad", effect: `lowers precision and recall of ${scored}` },
    [`only_${scored}`]: { title: `Only in ${scored}`, tone: "extra", effect: `lowers the precision of ${scored}` },
    [`only_${truth}`]: { title: `Only in ${truth}`, tone: "missed", effect: `lowers the recall of ${scored}` },
    repeated: { title: "Repeated", tone: "none", effect: "not counted again" },
  };
}

/** The description of a domain and every pair that was tested in it. */
export function renderPairs(document, row, truth, titles = {}) {
  const make = maker(document);
  const root = make("div", "pairs");
  root.append(make("p", "", row.about.compared));
  const effects = pairEffects(truth, titles);
  for (const [title, tone, lines] of [
    ["Counts as equal", "good", row.about.equal],
    ["Counts as the same in other words (also correct)", "fair", row.about.words],
    ["Does not count as equal", "bad", row.about.unequal],
  ]) {
    if (!lines.length) continue;
    const block = make("div", "pair-rule");
    block.dataset.tone = tone;
    block.append(make("strong", "", title));
    const list = make("ul", "");
    for (const line of lines) list.append(make("li", "", line));
    block.append(list);
    root.append(block);
  }
  if (!row.pairs.length) return root;

  const table = make("table", "pair-table");
  const head = make("tr", "");
  for (const name of ["Where", "Extraction A", "Extraction B", "Evaluation", "Why"]) head.append(make("th", "", name));
  const thead = make("thead", "");
  thead.append(head);
  const body = make("tbody", "");
  const lines = row.pairs.map(pair => {
    const { title, tone, effect } = effects[pair.result];
    const line = make("tr", "");
    line.dataset.tone = tone;
    line.dataset.result = pair.result;
    const verdict = make("td", "");
    const many = pair.weight > 1 ? `, counts as ${pair.weight} values` : "";
    verdict.append(make("strong", "", title), make("span", "pair-effect", ` ${effect}${many}`));
    line.append(make("td", "", pair.subject), make("td", "", pair.A ?? "–"), make("td", "", pair.B ?? "–"), verdict, make("td", "pair-why", pair.reason));
    body.append(line);
    return line;
  });
  table.append(thead, body);

  // Filters: each kind of pair with its number of tested pairs.
  const filters = make("div", "pair-filters");
  const buttons = [["all", "All", "none", row.pairs.length], ...Object.entries(effects).map(([key, { title, tone }]) =>
    [key, title, tone, row.pairs.filter(pair => pair.result === key).length])].filter(([, , , count]) => count);
  const nodes = buttons.map(([key, title, tone, count]) => {
    const button = make("button", "pair-filter", `${title} (${count})`);
    button.type = "button";
    button.dataset.tone = tone;
    button.setAttribute("aria-pressed", String(key === "all"));
    button.addEventListener("click", () => {
      for (const line of lines) line.hidden = key !== "all" && line.dataset.result !== key;
      for (const other of nodes) other.setAttribute("aria-pressed", String(other === button));
    });
    filters.append(button);
    return button;
  });
  const scroller = make("div", "pair-scroll");
  scroller.append(table);
  root.append(filters, scroller);
  return root;
}

/** Plain numbers per domain; ``columns`` of a group are [heading, explanation, value of a row]. */
export function renderCountTable(document, { groups, rows }) {
  const make = maker(document);
  const table = make("table", "score-table");
  const top = make("tr", "");
  top.append(make("th", ""));
  const second = make("tr", "");
  second.append(make("th", "", "Domain"));
  for (const group of groups) {
    const head = make("th", "score-group", group.title);
    head.colSpan = group.columns.length;
    top.append(head);
    group.columns.forEach(([name, explanation], index) => {
      const cell = make("th", index ? "" : "score-first", name);
      cell.title = explanation;
      second.append(cell);
    });
  }
  const thead = make("thead", "");
  thead.append(top, second);
  const body = make("tbody", "");
  for (const row of rows) {
    const line = make("tr", row.key === "total" ? "score-total" : "");
    line.append(make("th", "", row.title));
    for (const group of groups) {
      group.columns.forEach(([, , value], index) => line.append(make("td", index ? "" : "score-first", String(value(row)))));
    }
    body.append(line);
  }
  table.append(thead, body);
  return table;
}

const KINDS = { ground_truth: "Ground truth", run: "Model run", seed: "Imported run" };

/** One line that names where an extraction comes from. */
export function sourceTitle(source) {
  const revision = source.revision != null ? `, revision ${source.revision}` : "";
  return `${KINDS[source.kind] || source.kind}: ${source.name}${revision}`;
}

/** The models of a run: one name if all stages use the same, otherwise per stage. */
export function sourceModels(source) {
  const models = Object.entries(source.models || {});
  const names = [...new Set(models.map(([, model]) => model))];
  return names.length > 1 ? models.map(([stage, model]) => `${stage} ${model}`).join(", ") : names[0] || "";
}

/** What is known about a source, as [name, value] pairs. */
export function sourceDetails(source) {
  const minutes = source.elapsed_seconds != null ? `${(source.elapsed_seconds / 60).toFixed(1)} min` : null;
  const found = { matched: source.kind === "run" ? "recognized by its hash in the run folders" : "from this annotation folder",
    unknown: "not stored, and not found in the run folders" }[source.found];
  return [
    ["Models", sourceModels(source) || null],
    ["Cost", source.cost_usd != null ? `$${source.cost_usd.toFixed(2)}` : null],
    ["Time", minutes],
    ["Calls", source.calls],
    ["Status", source.status],
    ["Values removed as not literally cited", source.values_removed],
    ["Started", source.started_at ? source.started_at.slice(0, 16).replace("T", " ") : null],
    ["Run ID", source.run_id],
    ["Identified", found],
  ].filter(([, value]) => value != null);
}

/**
 * One row per domain with the scores of every chosen scorer.
 *
 * Scorers share their domains, but a domain only one of them has still gets a row.
 */
export function mergeScorers(scorers, truth) {
  const keys = [...new Set(scorers.flatMap(scorer => scorer.rows.map(row => row.key)))];
  const none = { value: null, explanation: "This scoring does not have this domain." };
  return keys.map(key => {
    const found = Object.fromEntries(scorers.map(scorer => [scorer.key, scorer.rows.find(row => row.key === key)]));
    const title = Object.values(found).find(Boolean).title;
    return { key, title, rows: found, ...Object.fromEntries(scorers.map(({ key: name }) => [
      name, found[name]?.[`${truth}_true`] || { precision: none, recall: none, f1: none },
    ])) };
  });
}
