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
  return start < 0 ? [] : [...new Set(owners.slice(start, start + needle.length))];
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

/**
 * Render one block of one candidate.
 *
 * Citations become buttons carrying their reference number; ``onCite`` receives the
 * reference so the page can open and highlight its quote.
 */
export function renderBlock(document, block, { label, references, onCite = () => {} }) {
  const make = maker(document);
  const write = (node, segments) => {
    for (const segment of segments || []) {
      node.append(document.createTextNode(segment.text));
      if (!segment.citations?.length) continue;
      const cite = make("sup", "citation");
      segment.citations.forEach((number, index) => {
        const reference = references.get(number);
        const button = make("button", "cite", String(number));
        button.type = "button";
        button.dataset.reference = String(number);
        button.title = reference ? `${sourceName(reference.source)}${reference.page ? `, p. ${reference.page}` : ""}: “${reference.quote}”` : "";
        button.setAttribute("aria-label", `Reference ${number} of extraction ${label}`);
        button.addEventListener("click", () => reference && onCite(reference, label));
        cite.append(index === 0 ? document.createTextNode("[") : document.createTextNode(","), button);
      });
      cite.append(document.createTextNode("]"));
      node.append(cite);
    }
    return node;
  };
  if (block.kind === "heading") return write(make("h4", "block-heading"), block.segments);
  if (block.kind === "table") {
    const wrap = make("div", "block-table");
    if (block.label) wrap.append(make("strong", "block-label", block.label));
    const table = make("table", "");
    const head = make("tr", "");
    for (const column of block.columns) head.append(make("th", "", column));
    const thead = make("thead", "");
    thead.append(head);
    const body = make("tbody", "");
    for (const row of block.rows) {
      const line = make("tr", "");
      row.forEach((cell, index) => line.append(write(make(index ? "td" : "th", ""), cell)));
      body.append(line);
    }
    table.append(thead, body);
    wrap.append(table);
    return wrap;
  }
  const paragraph = make("p", "block-text");
  if (block.label) paragraph.append(make("strong", "block-label", block.label), document.createTextNode(" "));
  return write(paragraph, block.segments);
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
