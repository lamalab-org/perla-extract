"""Render two study extractions as short, cited, comparable text.

Both candidates of a simplified A/B comparison are rendered together, so any
difference a reviewer sees comes from the extracted content, never from wording or
layout. The renderer is deterministic and blind:

* the subheads appear in the same order, also when they are empty;
* records are ordered by their scientific content, not by the order an extractor or
  a reviewer happened to write them;
* a group of records becomes a table or text by one rule (``choose_columns``) that
  looks at both candidates, so a group never has two formats in one comparison;
* publication metadata comes from the comparison, never from either candidate, so a
  missing title on one side cannot reveal which side is which;
* record identifiers, unresolved notes, and run metadata are never rendered; and
* citations become numbered references to a page and a quote, so they look the
  same whether they came from a parser block of the reviewed document or of a run.

Text is shortened only by rules that keep every value: conditions shared by a whole
group are written once, a quantity name is left out when its unit implies it ("spin
speed of 3000 rpm" becomes "3000 rpm"), a family is written as its differences from a
similar earlier family, and secondary details are collapsed but never dropped.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from statistics import median
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from perla_extract.study_extraction.models import EvidenceBlock, StudyExtraction
from review_workbench.study_text import (
    _compact,
    _split_quantity,
    _squashed,
    pair_families,
)

# Section keys of comparisons frozen before subheads were voted on.
SectionKey = Literal["study", "devices", "results", "stability"]
ViewKey = Literal["devices", "fabrication", "metrics", "characterization", "stability"]
SUBHEADS: list[tuple[ViewKey, str]] = [
    ("devices", "Investigated devices"),
    ("fabrication", "Fabrication workflow"),
    ("metrics", "Device metrics"),
    ("characterization", "Other characterization"),
    ("stability", "Stability"),
]

ROLES = {
    "transparent_electrode": "transparent electrode",
    "hole_transport_layer": "HTL",
    "electron_transport_layer": "ETL",
    "back_electrode": "back electrode",
    "recombination_layer": "recombination layer",
    "buffer_layer": "buffer layer",
}
MEASUREMENTS = {
    "jv_scan": "J–V scans",
    "stabilized_power_output": "Stabilized output",
    "certified_measurement": "Certified measurements",
    "eqe_integrated_current": "EQE-integrated current",
    "other": "Other measurements",
    "not_reported": "Measurements of unreported type",
}
METRIC_TYPES = ["jv_scan", "stabilized_power_output", "certified_measurement"]
CORE_METRICS = {
    "pce": "PCE",
    "powerconversionefficiency": "PCE",
    "voc": "Voc",
    "opencircuitvoltage": "Voc",
    "jsc": "Jsc",
    "shortcircuitcurrentdensity": "Jsc",
    "ff": "FF",
    "fillfactor": "FF",
}
CORE_ORDER = ["PCE", "Voc", "Jsc", "FF"]

# A quantity name is redundant when the unit can only mean that quantity.
IMPLIED = [
    ({"rpm", "rmin1"}, {"speed"}, "speed"),
    ({"c", "k"}, {"temperature"}, "temperature"),
    ({"s", "sec", "min", "h", "hr"}, {"duration", "time"}, "duration"),
    ({"l", "ml", "μl", "ul"}, {"volume"}, "volume"),
    ({"nm", "μm", "um", "å"}, {"thickness"}, "thickness"),
    (
        {"m", "mm", "mgml", "mgml1", "gml", "gml1", "mol", "moll1", "wt%"},
        {"concentration"},
        "concentration",
    ),
]
# When a table reads better than sentences; see ``choose_columns``.
MIN_ROWS = 3
MIN_COLUMNS = 2
MAX_COLUMNS = 8
MIN_FILL = 0.6
MAX_CELL = 24
# A family is written as differences when it shares this much with an earlier one.
MIN_SIMILARITY = 0.5


class PaperInfo(BaseModel):
    """Publication metadata shared by both candidates of one comparison."""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=800)
    authors: list[str] = Field(default_factory=list, max_length=200)
    journal: str | None = Field(default=None, max_length=300)
    year: int | None = Field(default=None, ge=1900, le=2100)
    doi: str | None = Field(default=None, max_length=300)


class Segment(BaseModel):
    """A run of text followed by the references that support it."""

    model_config = ConfigDict(extra="forbid")
    text: str
    citations: list[int] = []


class Paragraph(BaseModel):
    model_config = ConfigDict(extra="forbid")
    segments: list[Segment]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: SectionKey
    title: str
    paragraphs: list[Paragraph]


class Reference(BaseModel):
    """A numbered citation; source and page are None when the block is unknown."""

    model_config = ConfigDict(extra="forbid")
    number: int
    source: str | None
    page: int | None
    quote: str


class ProseDocument(BaseModel):
    """The prose of comparisons frozen before subheads existed; only ever read."""

    model_config = ConfigDict(extra="forbid")
    sections: list[Section]
    references: list[Reference]


class HeadingBlock(BaseModel):
    """A family name above the rows that belong to it."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["heading"] = "heading"
    key: str
    segments: list[Segment]


class TextBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["text"] = "text"
    key: str
    label: str | None = None
    segments: list[Segment]


class TableBlock(BaseModel):
    """One record per row; the first column names the record."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["table"] = "table"
    key: str
    label: str | None = None
    columns: list[str]
    rows: list[list[list[Segment]]]


class DetailsBlock(BaseModel):
    """Secondary content, collapsed until a reader opens it."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["details"] = "details"
    key: str
    label: str
    count: int = Field(ge=0)
    blocks: list[Annotated[TextBlock | TableBlock, Field(discriminator="kind")]]


Block = Annotated[
    HeadingBlock | TextBlock | TableBlock | DetailsBlock, Field(discriminator="kind")
]


class ViewSection(BaseModel):
    """A subhead; blocks with the same key are shown next to each other in A and B."""

    model_config = ConfigDict(extra="forbid")
    key: ViewKey
    title: str
    blocks: list[Block]


class StudyView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["subheads-1"] = "subheads-1"
    intro: str
    sections: list[ViewSection]
    references: list[Reference]


def _reported(value: object) -> bool:
    return bool(value) and value not in {"not_reported", "other"}


def _sequence_order(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the reported sequence; unsequenced items follow in their given order."""

    indexed = list(enumerate(items))
    indexed.sort(
        key=lambda pair: (
            pair[1].get("sequence") is None,
            pair[1].get("sequence") or 0,
            pair[0],
        )
    )
    return [item for _, item in indexed]


def _surname(author: str) -> str:
    author = _compact(author)
    if "," in author:
        return author.split(",", 1)[0].strip()
    return author.split(" ")[-1] if author else ""


def authors_phrase(authors: list[str]) -> str:
    """ "Zhao", "Zhao and Li", or "Zhao et al."; "The authors" when none are known."""

    names = [_surname(author) for author in authors if _surname(author)]
    if not names:
        return "The authors"
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return f"{names[0]} et al."


class _Writer:
    """Number references by first use across one candidate's prose."""

    def __init__(self, blocks: list[EvidenceBlock]) -> None:
        self.blocks = {block.block_id: block for block in blocks}
        self.references: list[Reference] = []
        self.numbers: dict[tuple[object, ...], int] = {}

    def cite(self, evidence: list[dict[str, Any]] | None) -> list[int]:
        numbers: list[int] = []
        for citation in evidence or []:
            quote = _compact(str(citation.get("quote") or ""))
            if not quote:
                continue
            block = self.blocks.get(str(citation.get("block_id")))
            key: tuple[object, ...] = (
                (block.source, block.page, quote)
                if block
                else ("unknown", str(citation.get("block_id")), quote)
            )
            if key not in self.numbers:
                self.numbers[key] = len(self.references) + 1
                self.references.append(
                    Reference(
                        number=self.numbers[key],
                        source=block.source if block else None,
                        page=block.page if block else None,
                        quote=quote,
                    )
                )
            if self.numbers[key] not in numbers:
                numbers.append(self.numbers[key])
        return numbers


def _natural(*parts: object) -> tuple[tuple[tuple[int, int, str], ...], ...]:
    """Sort text with its numbers in numeric order: 1, 3, 10 instead of 1, 10, 3."""

    return tuple(
        tuple(
            (0, int(token), "") if token.isdecimal() else (1, 0, token)
            for token in re.findall(r"\d+|\D+", _compact(str(part or "")).casefold())
        )
        for part in parts
    )


def _quantity(value: dict[str, Any]) -> str:
    number, unit = _split_quantity(value)
    return f"{number}{'' if unit in {'', '%'} else ' '}{unit}"


def _plural(number: int, singular: str, plural: str | None = None) -> str:
    return f"{number} {singular if number == 1 else plural or singular + 's'}"


def _metric(name: object) -> str:
    """One spelling for the four core metrics; every other name as reported."""

    text = _compact(str(name or ""))
    known = CORE_METRICS.get(_squashed(text))
    if known:
        return known
    # "Reverse-scan fill factor FF (Table 2)": the same metric with its symbol, its scan
    # and where it is reported. Anything else in the name keeps it as reported.
    plain = _squashed(re.sub(r"\([^()]*\)", "", text))
    for word in ("reverse", "forward", "scan", "champion"):
        plain = plain.replace(word, "")
    found = set()
    for key in sorted(CORE_METRICS, key=len, reverse=True):
        if key in plain:
            plain = plain.replace(key, "", 1)
            found.add(CORE_METRICS[key])
    return found.pop() if len(found) == 1 and not plain else text


def _column_key(name: object) -> str:
    return _metric(name).casefold()


def _same(value: dict[str, Any]) -> tuple[str, str]:
    number, unit = _split_quantity(value)
    return _column_key(value.get("name")), f"{number.casefold()} {unit}".strip()


class _Line:
    """Text with citations; the same citations in a row are written only once."""

    def __init__(self, writer: _Writer) -> None:
        self.writer = writer
        self.segments: list[Segment] = []

    def add(self, text: str, evidence: list[dict[str, Any]] | None = None) -> _Line:
        citations = self.writer.cite(evidence)
        last = self.segments[-1] if self.segments else None
        if last is not None and not last.citations:
            last.text += text
            last.citations = citations
        else:
            self.segments.append(Segment(text=text, citations=citations))
        return self

    def record(self, evidence: list[dict[str, Any]] | None) -> _Line:
        """Cite a record's own evidence unless its values already cited it."""

        cited = {n for segment in self.segments for n in segment.citations}
        missing = [n for n in self.writer.cite(evidence) if n not in cited]
        if missing and self.segments:
            self.segments[-1].citations += missing
        return self

    def build(self) -> list[Segment]:
        result: list[Segment] = []
        for segment in self.segments:
            citations = sorted(set(segment.citations))
            if result and result[-1].citations and result[-1].citations == citations:
                result[-1].text += segment.text
            else:
                result.append(Segment(text=segment.text, citations=citations))
        if result:
            result[0].text = result[0].text.lstrip()
            result[-1].text = result[-1].text.rstrip()
        return [segment for segment in result if segment.text or segment.citations]


@dataclass
class _Row:
    """One record of a group: its name, its values, and where they apply."""

    name: str
    values: list[dict[str, Any]]
    note: str = ""
    conditions: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    extra: list[dict[str, Any]] = field(default_factory=list)
    extra_lead: str = ""
    short: str = ""


@dataclass
class _Group:
    key: str
    label: str
    rows: list[_Row] = field(default_factory=list)
    shared: list[dict[str, Any]] = field(default_factory=list)
    minimum_columns: int = MIN_COLUMNS
    short: str = ""


@dataclass(frozen=True)
class _Table:
    """The columns both candidates show for one group."""

    names: list[str]
    notes: bool


def choose_columns(
    first: list[_Row], second: list[_Row], minimum_columns: int = MIN_COLUMNS
) -> _Table | None:
    """One table layout for both candidates, or None when text reads better.

    A table helps when several records report the same short values. It is used when
    either candidate has at least three records, at least two properties occur in
    half of a candidate's records, the cells are short, and at least 60% of all
    cells are filled. Otherwise the same content is written as text. Swapping the
    candidates never changes the result.
    """

    sides = [rows for rows in (first, second) if rows]
    if max((len(rows) for rows in sides), default=0) < MIN_ROWS:
        return None
    columns: Counter[str] = Counter()
    names: dict[str, str] = {}
    for row in (row for rows in sides for row in rows):
        for value in row.values:
            key, name = _column_key(value.get("name")), _metric(value.get("name"))
            names[key] = min(names.get(key, name), name)
    for rows in sides:
        counts = Counter(
            key
            for row in rows
            for key in {_column_key(v.get("name")) for v in row.values}
        )
        columns.update({k: n for k, n in counts.items() if 2 * n >= len(rows)})
    core = [name.casefold() for name in CORE_ORDER]
    ordered = sorted(
        columns,
        key=lambda key: (
            core.index(key) if key in core else len(core),
            -columns[key],
            key,
        ),
    )
    if not minimum_columns <= len(ordered) <= MAX_COLUMNS:
        return None
    cells = [
        _quantity(value)
        for rows in sides
        for row in rows
        for value in row.values
        if _column_key(value.get("name")) in columns
    ]
    filled = sum(
        len({_column_key(v.get("name")) for v in row.values} & set(ordered))
        for rows in sides
        for row in rows
    )
    slots = len(ordered) * sum(len(rows) for rows in sides)
    if filled < MIN_FILL * slots or median(map(len, cells)) > MAX_CELL:
        return None
    return _Table(
        names=[names[key] for key in ordered],
        notes=any(row.note for rows in sides for row in rows),
    )


def _shared_conditions(rows: list[_Row]) -> list[dict[str, Any]]:
    """Conditions that every row of a group reports identically; removed from rows."""

    if len(rows) < 2:
        return []
    common = set.intersection(*({_same(v) for v in row.conditions} for row in rows))
    shared = {}
    for row in rows:
        for value in row.conditions:
            if _same(value) in common:
                kept = shared.setdefault(_same(value), {**value, "evidence": []})
                kept["evidence"] = [*kept["evidence"], *(value.get("evidence") or [])]
        row.conditions = [v for v in row.conditions if _same(v) not in common]
    return list(shared.values())


def _write_values(line: _Line, values: list[dict[str, Any]], lead: str = "") -> None:
    for index, value in enumerate(values):
        line.add(
            f"{lead if index == 0 else ', '}{_metric(value.get('name'))} "
            f"{_quantity(value)}",
            value.get("evidence"),
        )


def _write_row(line: _Line, row: _Row, values: list[dict[str, Any]]) -> None:
    """Write "reverse: PCE 19%, Voc 1.14 V (scan rate 20 mV/s)" after the name."""

    if row.note:
        line.add(f" {row.note}:")
    _write_values(line, values, " ")
    if row.conditions:
        _write_values(line, row.conditions, " (")
        line.add(")")
    if row.extra:
        _write_values(line, row.extra, f" [{row.extra_lead}")
        line.add("]")
    line.record(row.evidence)


class _Names:
    """Write a device's full name once per subhead and its number afterwards."""

    def __init__(self, seen: set[str] | None = None) -> None:
        self.seen = set(seen or ())

    def __call__(self, name: str, short: str) -> str:
        if not short:
            return name
        if short in self.seen:
            return short
        self.seen.add(short)
        return name


def _write_group(
    writer: _Writer, group: _Group, table: _Table | None, names: _Names
) -> list[TextBlock | TableBlock]:
    blocks: list[TextBlock | TableBlock] = []
    if group.shared and (table is not None or not group.rows):
        line = _Line(writer)
        _write_values(line, group.shared)
        blocks.append(
            TextBlock(
                key=f"{group.key}:shared",
                label=f"{group.label}, all" if group.label else "All",
                segments=line.build(),
            )
        )
    if not group.rows:
        return blocks
    if table is None:
        line = _Line(writer)
        previous = None
        for row in group.rows:
            if row.name == previous:
                line.add(";")
            else:
                name = names(row.name, row.short)
                line.add(f"{'. ' if previous is not None else ''}{name}")
                line.add(
                    "" if not (row.values or row.note) else ":" if not row.note else ","
                )
            _write_row(line, row, row.values)
            previous = row.name
        line.add(".")
        if group.shared:
            _write_values(line, group.shared, " All: ")
            line.add(".")
        blocks.append(
            TextBlock(key=group.key, label=group.label or None, segments=line.build())
        )
        return blocks

    columns = [name.casefold() for name in table.names]
    units: dict[str, set[str]] = {key: set() for key in columns}
    picked: list[tuple[_Row, dict[str, dict[str, Any]], list[dict[str, Any]]]] = []
    for row in group.rows:
        cells: dict[str, dict[str, Any]] = {}
        rest = []
        for value in row.values:
            key = _column_key(value.get("name"))
            if key in units and key not in cells:
                cells[key] = value
                units[key].add(_split_quantity(value)[1])
            else:
                rest.append(value)
        picked.append((row, cells, rest))
    header_unit = {key: next(iter(u)) for key, u in units.items() if len(u) == 1}
    rows: list[list[list[Segment]]] = []
    left = _Line(writer)
    for row, cells, rest in picked:
        cited = [set(writer.cite(v.get("evidence"))) for v in cells.values()]
        common = set.intersection(*cited) if cited else set()
        everywhere = set().union(*cited) if cited else set()
        common |= set(writer.cite(row.evidence)) - everywhere
        name = names(row.name, row.short)
        written = [[Segment(text=name, citations=sorted(common))]]
        if table.notes:
            written.append([Segment(text=row.note or "–")])
        for key in columns:
            value = cells.get(key)
            if value is None:
                written.append([Segment(text="–")])
                continue
            number, unit = _split_quantity(value)
            text = number if key in header_unit else _quantity(value)
            own = set(writer.cite(value.get("evidence"))) - common
            written.append([Segment(text=text, citations=sorted(own))])
        rows.append(written)
        if rest or row.conditions or row.extra:
            separator = "; " if left.segments else ""
            named = f"{row.short or row.name}{f', {row.note}' if row.note else ''}"
            left.add(f"{separator}{named}:")
            _write_row(
                left,
                _Row(
                    name=row.name,
                    values=[],
                    conditions=row.conditions,
                    extra=row.extra,
                    extra_lead=row.extra_lead,
                ),
                rest,
            )
    headers = [
        f"{name}{f' ({header_unit[key]})' if header_unit.get(key) else ''}"
        for key, name in zip(columns, table.names)
    ]
    blocks.append(
        TableBlock(
            key=group.key,
            label=group.label or None,
            columns=["", *([""] if table.notes else []), *headers],
            rows=rows,
        )
    )
    if left.segments:
        blocks.append(
            TextBlock(
                key=f"{group.key}:also",
                label="Also reported",
                segments=left.add(".").build(),
            )
        )
    return blocks


# ---- Fabrication steps ----


def _implied(value: dict[str, Any]) -> tuple[str, str]:
    """Split "first annealing temperature" in °C into "first annealing" + its kind."""

    name = _compact(str(value.get("name") or ""))
    number, unit = _split_quantity(value)
    if not unit:
        tail = re.search(r"\d\s*([^\d\s]+)$", number)
        unit = tail.group(1) if tail else ""
    words = name.split(" ")
    for units, nouns, kind in IMPLIED:
        if _squashed(unit) in units and words[-1].casefold() in nouns:
            return " ".join(words[:-1]), kind
    return name, ""


def _related(word: str, operation: set[str]) -> bool:
    word = _squashed(word)
    return any(
        word == other or (len(word) > 4 and word[:5] == other[:5])
        for other in operation
    )


def _write_step(line: _Line, step: dict[str, Any], targets: str) -> None:
    operation = _compact(str(step.get("operation") or ""))
    words = {_squashed(word) for word in operation.split(" ")}
    materials = [_compact(str(item)) for item in step.get("materials") or []]
    conditions = step.get("conditions") or []

    parsed = []
    for value in conditions:
        subject, kind = _implied(value)
        if kind in {"speed", "temperature", "duration"}:
            tokens = subject.split(" ") if subject else []
            while tokens and _related(tokens[-1], words):
                tokens.pop()
            subject = " ".join(tokens)
        parsed.append((subject, kind, value))
    # Two values that would read the same keep their full names.
    clashes = Counter((subject.casefold(), kind) for subject, kind, _ in parsed if kind)
    by_material: dict[str, list[dict[str, Any]]] = {}
    clusters: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    named = []
    material_names = {_squashed(item): item for item in materials}
    for subject, kind, value in parsed:
        if not kind or clashes[(subject.casefold(), kind)] > 1:
            named.append(value)
        elif _squashed(subject) and _squashed(subject) in material_names:
            by_material.setdefault(material_names[_squashed(subject)], []).append(value)
        else:
            clusters.setdefault(subject, []).append((kind, value))

    line.add(operation, step.get("evidence"))
    lead = ": "
    for material in materials:
        amounts = by_material.get(material, [])
        # A material the operation already names is not written again.
        if not amounts and _squashed(material) in _squashed(operation):
            continue
        line.add(f"{lead}{material}")
        lead = ", "
        for position, value in enumerate(amounts):
            line.add(
                f"{' (' if position == 0 else ', '}{_quantity(value)}",
                value.get("evidence"),
            )
        if amounts:
            line.add(")")
    if targets:
        line.add(f"{lead}also on {targets}")
        lead = ", "
    if lead == ", ":
        lead = "; "
    for subject, members in clusters.items():
        line.add(lead)
        lead = ", "
        if subject:
            line.add(f"{subject} ")
        previous = ""
        for position, (kind, value) in enumerate(members):
            joint = ""
            if position:
                timed = kind == "duration" and previous in {"speed", "temperature"}
                joint = " for " if timed else ", "
            line.add(f"{joint}{_quantity(value)}", value.get("evidence"))
            previous = kind
    for value in named:
        line.add(
            f"{lead}{_metric(value.get('name'))} {_quantity(value)}",
            value.get("evidence"),
        )
        lead = ", "


def _plain(write: Callable[[_Line], None]) -> str:
    """What ``write`` would show, without numbering any reference."""

    line = _Line(_Writer([]))
    write(line)
    return "".join(segment.text for segment in line.build()).casefold()


def _evidence_of(step: dict[str, Any]) -> list[dict[str, Any]]:
    values = step.get("conditions") or []
    return [
        *(step.get("evidence") or []),
        *(citation for value in values for citation in value.get("evidence") or []),
    ]


_Step = tuple[dict[str, Any], str]


def _write_steps(line: _Line, steps: list[_Step]) -> None:
    for index, (step, targets) in enumerate(steps):
        line.add(" → " if index else "")
        _write_step(line, step, targets)


def _write_field_changes(line: _Line, old: _Step, new: _Step, base: str) -> bool:
    """Write only the changed materials and conditions of one operation.

    Returns False, without writing, when the steps cannot be compared field by field.
    """

    def conditions(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {_column_key(v.get("name")): v for v in step.get("conditions") or []}

    before, after = old[0], new[0]
    if (
        _squashed(before.get("operation")) != _squashed(after.get("operation"))
        or old[1].casefold() != new[1].casefold()
        or len(conditions(before)) != len(before.get("conditions") or [])
        or len(conditions(after)) != len(after.get("conditions") or [])
    ):
        return False
    parts: list[tuple[str, list[dict[str, Any]]]] = []
    materials = [
        [_compact(str(item)) for item in step.get("materials") or []]
        for step in (before, after)
    ]
    folded = [{item.casefold() for item in side} for side in materials]
    parts += [
        (f"with {item}", after.get("evidence") or [])
        for item in materials[1]
        if item.casefold() not in folded[0]
    ]
    parts += [
        (f"without {item}", after.get("evidence") or [])
        for item in materials[0]
        if item.casefold() not in folded[1]
    ]
    old_values, new_values = conditions(before), conditions(after)
    for key, value in new_values.items():
        shown = f"{_metric(value.get('name'))} {_quantity(value)}"
        previous = old_values.get(key)
        if previous is None:
            parts.append((f"with {shown}", value.get("evidence") or []))
        elif _same(previous) != _same(value):
            parts.append(
                (
                    f"{shown} ({base}: {_quantity(previous)})",
                    value.get("evidence") or [],
                )
            )
    parts += [
        (f"without {_metric(value.get('name'))}", after.get("evidence") or [])
        for key, value in old_values.items()
        if key not in new_values
    ]
    if not parts:
        return False
    line.add(f"{after.get('operation')}: ")
    for index, (text, evidence) in enumerate(parts):
        line.add(f"{', ' if index else ''}{text}", evidence)
    return True


def _write_changes(line: _Line, old: list[_Step], new: list[_Step], base: str) -> None:
    """Write how the steps of a row differ from the same row of an earlier family.

    Steps that are the same are not repeated. When no step is the same and the steps
    cannot be compared field by field, the row is written out.
    """

    def text(step: _Step) -> str:
        return _plain(lambda target: _write_step(target, *step))

    def quoted(steps: list[_Step]) -> str:
        return ", ".join(f"“{step.get('operation')}”" for step, _ in steps)

    matcher = SequenceMatcher(
        None, [text(step) for step in old], [text(step) for step in new], autojunk=False
    )
    changes = [code for code in matcher.get_opcodes() if code[0] != "equal"]
    probe = _Line(_Writer([]))
    if len(changes) == len(matcher.get_opcodes()) and not (
        len(old) == len(new)
        and all(_write_field_changes(probe, a, b, base) for a, b in zip(old, new))
    ):
        _write_steps(line, new)
        return
    line.add(f"as {base}, except ")
    for index, (kind, a, b, c, d) in enumerate(changes):
        line.add("; " if index else "")
        removed, added = old[a:b], new[c:d]
        if kind == "delete":
            line.add(f"without {quoted(removed)}")
        elif kind == "insert":
            line.add("with ")
            _write_steps(line, added)
        elif len(removed) == len(added):
            for position, (before, after) in enumerate(zip(removed, added)):
                line.add("; " if position else "")
                if not _write_field_changes(line, before, after, base):
                    line.add(f"{quoted([before])} replaced by ")
                    _write_steps(line, [after])
        else:
            line.add(f"{quoted(removed)} replaced by ")
            _write_steps(line, added)


@dataclass
class _LayerRow:
    """The steps of one layer, or the general steps, of one family."""

    place: str
    label: str
    steps: list[_Step]

    @property
    def key(self) -> str:
        between = self.place.startswith("between-")
        return f"between:{self.label.casefold()}" if between else self.place


def _layer_keys(layers: list[dict[str, Any]]) -> dict[str, str]:
    """Keys that place the same kind of layer side by side in A and B."""

    known = {"substrate", "absorber", "encapsulation", *ROLES} - {"buffer_layer"}
    counts: Counter[str] = Counter()
    keys = {}
    for layer in layers:
        role = str(layer.get("role"))
        place = role if role in known else "between"
        counts[place] += 1
        keys[layer["layer_id"]] = f"{place}-{counts[place]}"
    return keys


def _step_places(family: dict[str, Any]) -> list[tuple[dict[str, Any], str | None]]:
    """Each step with the topmost layer it makes; None for general steps."""

    layers = _sequence_order(family.get("layers") or [])
    order = {layer["layer_id"]: index for index, layer in enumerate(layers)}
    result = []
    for step in _sequence_order(family.get("processing_steps") or []):
        targets = [t for t in step.get("target_layer_ids") or [] if t in order]
        general = not targets or (len(targets) > 2 and 2 * len(targets) > len(layers))
        place = None if general else max(targets, key=lambda target: order[target])
        result.append((step, place))
    return result


class _Candidate:
    """One extraction in display order, with its records grouped but not yet written.

    Families are numbered by their own content, or get the numbers in ``slots``, which
    follow that order.
    """

    def __init__(
        self,
        extraction: StudyExtraction | dict[str, Any],
        blocks: list[EvidenceBlock],
        slots: list[int] | None = None,
    ) -> None:
        self.study = (
            extraction.model_dump(mode="json")
            if isinstance(extraction, StudyExtraction)
            else StudyExtraction.model_validate(extraction).model_dump(mode="json")
        )
        self.writer = _Writer(blocks)
        self.families = sorted(self.study["device_families"], key=self._family_key)
        numbers = slots or range(1, len(self.families) + 1)
        self.numbered = dict(
            sorted(zip(numbers, self.families), key=lambda entry: entry[0])
        )
        self.families = list(self.numbered.values())
        self.number = {f["family_id"]: n for n, f in self.numbered.items()}
        self.devices = sorted(
            self.study["individual_devices"],
            key=lambda device: (
                self._family_rank(device),
                device.get("champion_status") != "yes",
                _natural(device.get("label"), device.get("variant")),
            ),
        )
        self.device = {device["device_id"]: device for device in self.devices}
        self.short = {d["device_id"]: f"D{i}" for i, d in enumerate(self.devices, 1)}
        self.rank = {d["device_id"]: i for i, d in enumerate(self.devices)}
        self.areas = self._shared_properties(area=True)
        self.properties = self._shared_properties(area=False)
        self.test_evidence: dict[str, list[dict[str, Any]]] = {}
        self.bases = self._base_families()
        self.by_key = {group.key: group for group in self._groups()}

    @staticmethod
    def _family_key(family: dict[str, Any]) -> tuple[Any, ...]:
        layers = _sequence_order(family.get("layers") or [])
        formulas = sorted(
            str((absorber.get("formula") or {}).get("raw_value") or "")
            for absorber in family.get("absorbers") or []
        )
        return _natural(
            " | ".join(str(layer.get("material")) for layer in layers),
            " ".join(formulas),
            family.get("polarity"),
            family.get("label"),
            family.get("variant"),
        )

    def _family_rank(self, record: dict[str, Any]) -> int:
        unknown = max(self.numbered, default=0) + 1
        return self.number.get(record.get("family_id"), unknown)

    def _family_name(self, record: dict[str, Any]) -> str:
        number = self.number.get(record.get("family_id"))
        return f"F{number}" if number else ""

    def _shared_properties(self, *, area: bool) -> list[dict[str, Any]]:
        rows = [
            _Row(
                name="",
                values=[],
                conditions=[
                    value
                    for value in device.get("reported_properties") or []
                    if ("area" in _squashed(value.get("name"))) == area
                ],
            )
            for device in self.devices
        ]
        return _shared_conditions(rows)

    def _device_name(self, device: dict[str, Any], *, family: bool = True) -> str:
        details = [self._family_name(device)] if family else []
        if device.get("champion_status") == "yes":
            details.append("champion")
        shown = ", ".join(detail for detail in details if detail)
        number = self.short[device["device_id"]]
        return f"{number} {device.get('label')}{f' ({shown})' if shown else ''}"

    def _treatment(self, subjects: list[dict[str, Any]]) -> tuple[str, list[dict]]:
        values: list[dict[str, Any]] = []
        places = []
        for subject in subjects:
            stage = subject.get("treatment_stage")
            place = " ".join(
                part
                for part in (
                    str(subject.get("treated_material") or ""),
                    str(stage).replace("_", " ") if _reported(stage) else "",
                )
                if part
            )
            if place and place not in places:
                places.append(place)
            values += subject.get("conditions") or []
        return (f"treated {', '.join(places)}: " if places else "treated: "), values

    def _device_groups(self) -> list[_Group]:
        shared = {_same(value) for value in [*self.areas, *self.properties]}
        groups: dict[int, _Group] = {}
        for device in self.devices:
            rank = self._family_rank(device)
            known = rank in self.numbered
            group = groups.setdefault(
                rank,
                _Group(
                    key=f"family-{rank}:devices" if known else "devices:none",
                    label="Devices" if known else "Devices without family",
                ),
            )
            lead, treatment = (
                self._treatment([device["subject_context"]])
                if device.get("subject_context")
                else ("", [])
            )
            variant = _compact(str(device.get("variant") or ""))
            name = self._device_name(device, family=False)
            if variant and _squashed(variant) not in _squashed(device.get("label")):
                name += f" – {variant}"
            group.rows.append(
                _Row(
                    name=name,
                    values=[
                        value
                        for value in device.get("reported_properties") or []
                        if _same(value) not in shared
                    ],
                    evidence=device.get("evidence") or [],
                    extra=treatment,
                    extra_lead=lead,
                )
            )
        return list(groups.values())

    def _groups(self) -> list[_Group]:
        groups = self._device_groups()
        measured: dict[str, _Group] = {
            kind: _Group(key=f"measurement:{kind}", label=label)
            for kind, label in MEASUREMENTS.items()
        }
        curves: dict[tuple[str, ...], list[_Row]] = {}
        qualitative = _Group(key="qualitative", label="Findings without a value")
        observations = sorted(
            self.study["performance_observations"],
            key=lambda item: (
                self.rank.get(item.get("device_id"), len(self.rank)),
                str(item.get("scan_direction")),
                _natural(*(_quantity(v) for v in item.get("metrics") or [])),
            ),
        )
        for item in observations:
            device = self.device.get(item.get("device_id"))
            kind = str(item.get("measurement_type"))
            direction = item.get("scan_direction")
            row = _Row(
                name=self._device_name(device) if device else "Unnamed device",
                short=self.short[device["device_id"]] if device else "",
                values=[],
                note=(
                    str(direction)
                    if _reported(direction) and direction != "not_applicable"
                    else ""
                ),
                conditions=list(item.get("measurement_conditions") or []),
                evidence=item.get("evidence") or [],
            )
            metrics = item.get("metrics") or []
            row.values = [v for v in metrics if re.search(r"\d", _quantity(v))]
            worded = [v for v in metrics if not re.search(r"\d", _quantity(v))]
            core = any(_metric(v.get("name")) in CORE_ORDER for v in row.values)
            if worded:
                qualitative.rows.append(
                    _Row(
                        name=row.name,
                        short=row.short,
                        values=worded,
                        note=row.note,
                        conditions=[] if row.values else list(row.conditions),
                        evidence=row.evidence,
                    )
                )
            if not row.values:
                continue
            if kind in METRIC_TYPES or kind == "eqe_integrated_current" or core:
                measured[kind].rows.append(row)
            else:
                names = tuple(sorted(_column_key(v.get("name")) for v in row.values))
                curves.setdefault(names, []).append(row)
        populations = _Group(key="populations", label="Device populations")
        for item in sorted(
            self.study["population_statistics"],
            key=lambda item: (self._family_rank(item), _natural(item.get("label"))),
        ):
            kind = item.get("statistic_type")
            details = [self._family_name(item)]
            if _reported(kind):
                details.append(str(kind).replace("_", " "))
            if item.get("sample_size"):
                details.append(f"n = {item['sample_size']}")
            if _reported(item.get("error_bar_type")):
                bars = str(item["error_bar_type"]).replace("_", " ")
                details.append(f"error bars: {bars}")
            if _reported(item.get("measurement_type")):
                label = MEASUREMENTS[item["measurement_type"]]
                details.append(label.removesuffix("s"))
            if item.get("scan_direction") in {"forward", "reverse"}:
                details.append(item["scan_direction"])
            details = [detail for detail in details if detail]
            lead, treatment = (
                self._treatment(item["subjects"]) if item.get("subjects") else ("", [])
            )
            row = _Row(
                name=f"{item.get('label')}"
                + (f" ({', '.join(details)})" if details else ""),
                values=[],
                conditions=list(item.get("measurement_conditions") or []),
                evidence=item.get("evidence") or [],
                extra=treatment,
                extra_lead=lead,
            )
            metrics = item.get("metrics") or []
            row.values = [v for v in metrics if re.search(r"\d", _quantity(v))]
            worded = [v for v in metrics if not re.search(r"\d", _quantity(v))]
            if row.values:
                populations.rows.append(row)
            if worded:
                qualitative.rows.append(
                    _Row(
                        name=row.name,
                        values=worded,
                        conditions=[] if row.values else list(row.conditions),
                        evidence=row.evidence,
                        extra=[] if row.values else row.extra,
                        extra_lead=row.extra_lead,
                    )
                )
        for names, rows in sorted(curves.items()):
            groups.append(
                _Group(key=f"curve:{'|'.join(names)}", label="Measurements", rows=rows)
            )
        for group in (*measured.values(), populations, qualitative):
            if group.rows:
                groups.append(group)
        for group in groups:
            group.shared = _shared_conditions(group.rows)
        return [*groups, *self._stability_groups()]

    def _stability_groups(self) -> list[_Group]:
        def temperature(test: dict[str, Any]) -> float:
            return max(
                (
                    float(value["value_number"])
                    for value in test.get("conditions") or []
                    if value.get("value_number") is not None
                    and _squashed(value.get("unit")) in {"c", "k"}
                ),
                default=-1.0,
            )

        def owner(test: dict[str, Any]) -> dict[str, Any]:
            return self.device.get(test.get("device_id")) or test

        tests = sorted(
            self.study["stability_tests"],
            key=lambda test: (
                self._family_rank(owner(test)),
                temperature(test),
                _natural(
                    test.get("specimen_label"),
                    *(_quantity(v) for v in test.get("conditions") or []),
                ),
            ),
        )
        headers = [
            _Row(name="", values=[], conditions=list(test.get("conditions") or []))
            for test in tests
        ]
        shared = _shared_conditions(headers)
        groups = []
        if shared:
            groups.append(_Group(key="tests", label="Tests", shared=shared))
        counts: Counter[str] = Counter()
        for test, header in zip(tests, headers):
            device = self.device.get(test.get("device_id"))
            family = self._family_name(test)
            if device:
                name = self._device_name(device)
            else:
                name = family or f"“{test.get('specimen_label')}”"
            place = self._family_name(owner(test)) or "none"
            counts[place] += 1
            points = sorted(
                test.get("checkpoints") or [],
                key=lambda point: (
                    (point.get("time") or {}).get("value_number") is None,
                    (point.get("time") or {}).get("value_number") or 0,
                    _natural(_quantity(point.get("time") or {})),
                ),
            )
            rows = []
            for point in points:
                time = point.get("time")
                rows.append(
                    _Row(
                        name=f"After {_quantity(time)}" if time else "Unreported time",
                        values=point.get("outcomes") or [],
                        conditions=list(point.get("conditions") or []),
                        evidence=[
                            *((time or {}).get("evidence") or []),
                            *point["evidence"],
                        ],
                    )
                )
            groups.append(
                _Group(
                    key=f"test:{place}-{counts[place]}",
                    label=name,
                    short=self.short[device["device_id"]] if device else "",
                    rows=rows,
                    shared=header.conditions,
                    minimum_columns=1,
                )
            )
            self.test_evidence[groups[-1].key] = test.get("evidence") or []
        return groups

    # ---- Writing the subheads ----

    def _family_head(self, number: int, family: dict[str, Any]) -> str:
        variant = f" ({family['variant']})" if family.get("variant") else ""
        return f"F{number} “{family.get('label')}”{variant}"

    def _base_families(self) -> dict[int, int]:
        """The most similar earlier, fully written family of each family, if any."""

        def content(family: dict[str, Any]) -> set[str]:
            layers = {self._layer(layer) for layer in family.get("layers") or []}
            steps = {
                f"{row.key}: {_plain(lambda line, s=step: _write_step(line, *s))}"
                for row in self._layer_rows(family)[0]
                for step in row.steps
            }
            absorbers = {
                _plain(lambda line, a=item: self._absorber(line, family, a))
                for item in family.get("absorbers") or []
            }
            return {item.casefold() for item in layers | steps | absorbers}

        contents = {n: content(family) for n, family in self.numbered.items()}
        bases: dict[int, int] = {}
        for number, mine in contents.items():
            best, similarity = 0, 0.0
            for earlier, other in contents.items():
                union = mine | other
                if earlier >= number or earlier in bases or not union:
                    continue
                share = len(mine & other) / len(union)
                if share > similarity:
                    best, similarity = earlier, share
            if best and similarity >= MIN_SIMILARITY:
                bases[number] = best
        return bases

    @staticmethod
    def _layer(layer: dict[str, Any]) -> str:
        role = layer.get("role")
        shown = ROLES.get(str(role), str(role)) if _reported(role) else ""
        return f"{layer.get('material')}{f' ({shown})' if shown else ''}"

    @staticmethod
    def _structure(family: dict[str, Any]) -> str:
        polarity = family.get("polarity")
        parts = (polarity if _reported(polarity) else None, family.get("architecture"))
        return "; ".join(str(part) for part in parts if part)

    def _stack(
        self, line: _Line, family: dict[str, Any], base: dict[str, Any] | None, of: str
    ) -> None:
        layers = _sequence_order(family.get("layers") or [])
        names = [self._layer(layer) for layer in layers]
        earlier = [
            self._layer(layer)
            for layer in _sequence_order((base or {}).get("layers") or [])
        ]
        structure = self._structure(family)
        if base is None or not names:
            for index, layer in enumerate(layers):
                line.add(
                    f"{' | ' if index else ''}{names[index]}", layer.get("evidence")
                )
            if not layers:
                line.add("No layers reported")
            line.add(f". {structure}" if structure else "")
            return
        line.add(
            f"as {of}",
            [citation for layer in layers for citation in layer.get("evidence") or []],
        )
        matcher = SequenceMatcher(
            None,
            [name.casefold() for name in earlier],
            [name.casefold() for name in names],
            autojunk=False,
        )
        for kind, a, b, c, d in matcher.get_opcodes():
            old, new = " | ".join(earlier[a:b]), " | ".join(names[c:d])
            if kind == "delete":
                line.add(f", without {old}")
            elif kind == "insert":
                after = f" after {names[c - 1]}" if c else " first"
                line.add(f", with {new}{after}")
            elif kind == "replace":
                line.add(f", with {new} instead of {old}")
        if structure.casefold() != self._structure(base).casefold():
            line.add(f". {structure or 'architecture not reported'}")

    def _absorber(
        self, line: _Line, family: dict[str, Any], absorber: dict[str, Any]
    ) -> None:
        names = {
            layer["layer_id"]: str(layer.get("material"))
            for layer in family.get("layers") or []
        }
        formula = absorber.get("formula")
        if formula:
            line.add(_quantity(formula), formula.get("evidence"))
        label = absorber.get("label")
        place = names.get(absorber.get("layer_id"), "")
        generic = {"", _squashed(place), _squashed(_quantity(formula or {}))}
        if _squashed(label) not in generic or not formula:
            line.add(f"{' ' if formula else ''}“{label}”")
        if place and (not formula or _squashed(place) != _squashed(_quantity(formula))):
            line.add(f" in {place}")
        _write_values(line, absorber.get("properties") or [], "; ")
        line.record(absorber.get("evidence"))

    def _absorbers(self, line: _Line, family: dict[str, Any]) -> None:
        for index, absorber in enumerate(self._sorted_absorbers(family)):
            line.add(". " if index else "")
            self._absorber(line, family, absorber)

    @staticmethod
    def _sorted_absorbers(family: dict[str, Any]) -> list[dict[str, Any]]:
        return sorted(
            family.get("absorbers") or [],
            key=lambda item: _natural(
                (item.get("formula") or {}).get("raw_value"), item.get("label")
            ),
        )

    def _compositions(
        self, family: dict[str, Any]
    ) -> list[tuple[str, int, Callable[[_Line], None]]]:
        """Each detailed material: its name, its number of values, and its writer."""

        result: list[tuple[str, int, Callable[[_Line], None]]] = []
        for absorber in self._sorted_absorbers(family):
            items = absorber.get("constituents") or []
            formula = absorber.get("formula")
            name = _quantity(formula) if formula else str(absorber.get("label"))

            def write_absorber(line: _Line, name=name, items=items) -> None:
                line.add(name)
                self._constituents(line, items, ": ")

            if items:
                result.append((f"absorber {name}", len(items), write_absorber))
        for layer in _sequence_order(family.get("layers") or []):
            items = layer.get("constituents") or []
            values = layer.get("reported_properties") or []
            form = layer.get("material_form_raw")
            count = len(items) + len(values) + bool(form)

            def write_layer(
                line: _Line, layer=layer, items=items, values=values, form=form
            ) -> None:
                line.add(f"{layer.get('material')} layer")
                line.add(f", “{form}”" if form else "")
                self._constituents(line, items, ": ")
                _write_values(line, values, "; ")

            if count:
                result.append((str(layer.get("material")), count, write_layer))
        return result

    def _composition_details(
        self, key: str, family: dict[str, Any], base: dict[str, Any] | None, of: str
    ) -> list[Block]:
        mine = self._compositions(family)
        blocks: list[TextBlock | TableBlock] = []
        count = sum(number for _, number, _ in mine)
        written = family.get("full_stack_raw")
        if written:
            count += 1
            blocks.append(
                TextBlock(
                    key=f"{key}:written",
                    label="Stack in the paper",
                    segments=[Segment(text=f"“{written}”")],
                )
            )
        earlier = {
            name.casefold(): _plain(write)
            for name, _, write in (self._compositions(base) if base else [])
        }
        here = {name.casefold() for name, _, _ in mine}
        materials = {
            str(layer.get("material")).casefold()
            for layer in family.get("layers") or []
        }
        # "Otherwise as F1" must not claim details this family does not report.
        comparable = not any(
            name not in here and (name in materials or name.startswith("absorber "))
            for name in earlier
        )
        line = _Line(self.writer)
        same = []
        for name, _, write in mine:
            if comparable and earlier.get(name.casefold()) == _plain(write):
                same.append((name, write))
                continue
            line.add(". " if line.segments else "")
            write(line)
        if same:
            line.add(". Otherwise as " if line.segments else "as ")
            line.add(f"{of}: ")
            for index, (name, _) in enumerate(same):
                line.add(f"{', ' if index else ''}{name}")
        if line.segments:
            blocks.append(
                TextBlock(
                    key=f"{key}:composition",
                    label="Composition",
                    segments=line.build(),
                )
            )
        if not blocks:
            return []
        return [
            DetailsBlock(
                key=f"{key}:details",
                label="Composition and layer details",
                count=count,
                blocks=blocks,
            )
        ]

    def devices_section(self, tables: dict[str, _Table | None]) -> list[Block]:
        blocks: list[Block] = []
        names = _Names()
        for number, family in self.numbered.items():
            key = f"family-{number}"
            base_number = self.bases.get(number)
            base = self.numbered[base_number] if base_number else None
            of = f"F{base_number}"
            heading = _Line(self.writer)
            heading.add(self._family_head(number, family), family.get("evidence"))
            blocks.append(HeadingBlock(key=key, segments=heading.build()))
            stack = _Line(self.writer)
            self._stack(stack, family, base, of)
            blocks.append(
                TextBlock(key=f"{key}:stack", label="Stack", segments=stack.build())
            )
            absorbers = _Line(self.writer)
            if family.get("absorbers") and (
                base
                and _plain(lambda line: self._absorbers(line, base))
                == _plain(lambda line: self._absorbers(line, family))
            ):
                evidence = [
                    citation
                    for item in family["absorbers"]
                    for citation in item.get("evidence") or []
                ]
                absorbers.add(f"as {of}", evidence)
            else:
                self._absorbers(absorbers, family)
            if absorbers.segments:
                blocks.append(
                    TextBlock(
                        key=f"{key}:absorber",
                        label="Absorber",
                        segments=absorbers.build(),
                    )
                )
            blocks += self._composition_details(key, family, base, of)
            blocks += self._group(f"family-{number}:devices", tables, names)
        blocks += self._group("devices:none", tables, names)
        if self.properties:
            line = _Line(self.writer)
            _write_values(line, self.properties)
            blocks.append(
                TextBlock(key="devices:all", label="All devices", segments=line.build())
            )
        return blocks

    @staticmethod
    def _constituents(
        line: _Line, constituents: list[dict[str, Any]], lead: str
    ) -> None:
        for index, item in enumerate(constituents):
            amount = item.get("amount")
            details = [str(item["role"])] if item.get("role") else []
            details += [_quantity(amount)] if amount else []
            shown = "; ".join(details)
            line.add(
                f"{lead if index == 0 else ', '}{item.get('name')}"
                f"{f' ({shown})' if shown else ''}",
                [
                    *(item.get("evidence") or []),
                    *((amount or {}).get("evidence") or []),
                ],
            )

    def steps_linked(self) -> tuple[int, int]:
        places = [p for family in self.families for _, p in _step_places(family)]
        return sum(place is not None for place in places), len(places)

    def _layer_rows(self, family: dict[str, Any]) -> tuple[list[_LayerRow], bool]:
        """Steps per layer in stack order, and whether that changes their sequence."""

        steps = _step_places(family)
        layers = _sequence_order(family.get("layers") or [])
        names = {layer["layer_id"]: str(layer.get("material")) for layer in layers}
        keys = _layer_keys(layers)

        def others(step: dict[str, Any], place: str | None) -> str:
            if place is None:
                return ""
            return ", ".join(
                names[target]
                for target in step.get("target_layer_ids") or []
                if target in names and target != place
            )

        rows = []
        for layer in layers:
            layer_id = layer["layer_id"]
            made = [(s, others(s, place)) for s, place in steps if place == layer_id]
            covered = any(
                layer_id in (step.get("target_layer_ids") or [])
                for step, place in steps
                if place is not None
            )
            if made or not covered:
                rows.append(_LayerRow(keys[layer_id], names[layer_id], made))
        general = [(step, "") for step, place in steps if place is None]
        if general:
            rows.append(_LayerRow("general", "General", general))
        position = {id(step): index for index, (step, _) in enumerate(steps)}
        reading = [position[id(step)] for row in rows for step, _ in row.steps]
        return rows, reading != sorted(reading)

    def _family_changes(
        self, key: str, rows: list[_LayerRow], base: list[_LayerRow], of: str
    ) -> list[Block]:
        """One family's rows as differences from an earlier family's rows."""

        earlier = {row.key: row for row in base}

        def texts(row: _LayerRow) -> list[str]:
            return [_plain(lambda line, s=s: _write_step(line, *s)) for s in row.steps]

        same, changed = [], []
        for row in rows:
            match = earlier.pop(row.key, None)
            if (
                match
                and match.label.casefold() == row.label.casefold()
                and texts(match) == texts(row)
            ):
                same.append(row)
            else:
                changed.append((row, match))
        blocks: list[Block] = []
        if same:
            line = _Line(self.writer)
            for index, row in enumerate(same):
                evidence = [c for step, _ in row.steps for c in _evidence_of(step)]
                line.add(f"{', ' if index else ''}{row.label}", evidence)
            blocks.append(
                TextBlock(key=f"{key}:same", label=f"As {of}", segments=line.build())
            )
        missing = [row.label for row in earlier.values() if row.steps]
        if missing:
            blocks.append(
                TextBlock(
                    key=f"{key}:without",
                    label="Without",
                    segments=[Segment(text=f"{', '.join(missing)} ({of})")],
                )
            )
        for row, match in changed:
            line = _Line(self.writer)
            if not row.steps:
                line.add("no own steps reported")
            elif match and match.label.casefold() == row.label.casefold():
                _write_changes(line, match.steps, row.steps, of)
            else:
                _write_steps(line, row.steps)
                if match:
                    line.add(f" (instead of {match.label} in {of})")
            blocks.append(
                TextBlock(
                    key=f"{key}:{row.place}", label=row.label, segments=line.build()
                )
            )
        return blocks

    def fabrication_section(self, by_layer: bool) -> list[Block]:
        blocks: list[Block] = []
        for number, family in self.numbered.items():
            key = f"family-{number}"
            blocks.append(
                HeadingBlock(
                    key=key,
                    segments=[Segment(text=self._family_head(number, family))],
                )
            )
            steps = _step_places(family)
            if not steps:
                blocks.append(
                    TextBlock(
                        key=f"{key}:steps",
                        segments=[Segment(text="No fabrication steps reported.")],
                    )
                )
                continue
            if not by_layer:
                names = {
                    layer["layer_id"]: str(layer.get("material"))
                    for layer in family.get("layers") or []
                }
                for position, (step, _) in enumerate(steps, 1):
                    line = _Line(self.writer)
                    _write_step(line, step, "")
                    targets = [
                        names[t]
                        for t in step.get("target_layer_ids") or []
                        if t in names
                    ]
                    if targets:
                        line.add(f" – {', '.join(targets)}")
                    blocks.append(
                        TextBlock(
                            key=f"{key}:step-{position}",
                            label=f"Step {position}",
                            segments=line.build(),
                        )
                    )
                continue
            rows, numbered = self._layer_rows(family)
            base = self.bases.get(number)
            if base:
                base_rows, base_numbered = self._layer_rows(self.numbered[base])
                # Differences leave out sequence numbers, so both must read in order.
                if not numbered and not base_numbered and base_rows:
                    blocks += self._family_changes(key, rows, base_rows, f"F{base}")
                    continue
            positions = {id(step): i for i, (step, _) in enumerate(steps, 1)}
            for row in rows:
                line = _Line(self.writer)
                if not row.steps:
                    line.add("no own steps reported")
                for index, (step, targets) in enumerate(row.steps):
                    line.add(" → " if index else "")
                    if numbered:
                        line.add(f"({positions[id(step)]}) ")
                    _write_step(line, step, targets)
                blocks.append(
                    TextBlock(
                        key=f"{key}:{row.place}", label=row.label, segments=line.build()
                    )
                )
        return blocks

    def _group(
        self, key: str, tables: dict[str, _Table | None], names: _Names
    ) -> list[TextBlock | TableBlock]:
        group = self.by_key.get(key)
        if group is None:
            return []
        return _write_group(self.writer, group, tables.get(key), names)

    @staticmethod
    def _collapse(
        key: str, label: str, count: int, blocks: list[TextBlock | TableBlock]
    ) -> list[Block]:
        if not blocks:
            return []
        return [DetailsBlock(key=key, label=label, count=count, blocks=blocks)]

    def metrics_section(self, tables: dict[str, _Table | None]) -> list[Block]:
        blocks: list[Block] = []
        names = _Names()
        if self.areas:
            line = _Line(self.writer)
            _write_values(line, self.areas)
            blocks.append(
                TextBlock(key="areas", label="All devices", segments=line.build())
            )
        for kind in [*METRIC_TYPES, "other", "not_reported"]:
            key = f"measurement:{kind}"
            written = self._group(key, tables, names)
            blocks += [block for block in written if not block.key.endswith(":also")]
            also = [block for block in written if block.key.endswith(":also")]
            table = tables.get(key)
            if also and table:
                shown = {name.casefold() for name in table.names}
                count = sum(
                    len(row.conditions)
                    + len(row.extra)
                    + sum(
                        _column_key(value.get("name")) not in shown
                        for value in row.values
                    )
                    for row in self.by_key[key].rows
                )
                blocks += self._collapse(
                    f"{key}:details", "Further values", count, also
                )
        return blocks + self._group("populations", tables, names)

    def characterization_section(self, tables: dict[str, _Table | None]) -> list[Block]:
        names = _Names()
        blocks: list[Block] = []
        conditions: list[TextBlock | TableBlock] = []
        count = 0
        curves = sorted(key for key in self.by_key if key.startswith("curve:"))
        for key in ["measurement:eqe_integrated_current", *curves]:
            group = self.by_key.get(key)
            if group is None:
                continue
            # How it was measured is secondary here; what was measured stays visible.
            visible = [replace(row, conditions=[]) for row in group.rows]
            blocks += _write_group(
                self.writer,
                replace(group, rows=visible, shared=[]),
                tables.get(key),
                names,
            )
            details = [
                _Row(name="", values=[], conditions=group.shared),
                *group.rows,
            ]
            line = _Line(self.writer)
            for row in details:
                if not row.conditions:
                    continue
                line.add("; " if line.segments else "")
                _write_values(
                    line,
                    row.conditions,
                    f"{row.short or row.name}: " if row.name else "",
                )
                count += len(row.conditions)
            if line.segments:
                measured = sorted(
                    {_metric(v["name"]) for r in group.rows for v in r.values}
                )
                conditions.append(
                    TextBlock(
                        key=f"{key}:conditions",
                        label=", ".join(measured),
                        segments=line.build(),
                    )
                )
        blocks += self._collapse("methods", "Measurement conditions", count, conditions)
        qualitative = self.by_key.get("qualitative")
        if qualitative:
            blocks += self._collapse(
                "findings",
                "Findings without a value",
                sum(len(row.values) for row in qualitative.rows),
                self._group("qualitative", tables, _Names()),
            )
        return blocks

    def stability_section(self, tables: dict[str, _Table | None]) -> list[Block]:
        names = _Names()
        blocks: list[Block] = [*self._group("tests", tables, names)]
        for key, group in self.by_key.items():
            if not key.startswith("test:"):
                continue
            evidence = self.test_evidence[key]
            line = _Line(self.writer)
            if group.shared:
                _write_values(line, group.shared)
            else:
                line.add("conditions not reported")
            table = tables.get(key)
            if table is None:
                # Few checkpoints: one sentence per test.
                for row in group.rows:
                    line.add("; ").add(f"{row.name[:1].lower()}{row.name[1:]}:")
                    _write_row(line, row, row.values)
            line.record(evidence)
            blocks.append(
                TextBlock(
                    key=f"{key}:conditions",
                    label=names(group.label, group.short),
                    segments=line.build(),
                )
            )
            if table is not None:
                rows = _Group(key=key, label="", rows=group.rows)
                blocks += _write_group(self.writer, rows, table, names)
        return blocks

    def intro(self, paper: PaperInfo) -> str:
        published = ", ".join(
            str(part) for part in (paper.journal, paper.year) if part is not None
        )
        title = f", “{paper.title}”" if paper.title else ""
        title += f" ({published})" if published else ""
        counts = [
            _plural(len(self.families), "device family", "device families"),
            _plural(len(self.devices), "individual device"),
            _plural(len(self.study["performance_observations"]), "measurement"),
            _plural(len(self.study["population_statistics"]), "device population"),
            _plural(len(self.study["stability_tests"]), "stability test"),
        ]
        return f"{authors_phrase(paper.authors)}{title}: {', '.join(counts)}."

    def view(
        self, paper: PaperInfo, tables: dict[str, _Table | None], by_layer: bool
    ) -> StudyView:
        content: dict[ViewKey, list[Block]] = {
            "devices": self.devices_section(tables),
            "fabrication": self.fabrication_section(by_layer),
            "metrics": self.metrics_section(tables),
            "characterization": self.characterization_section(tables),
            "stability": self.stability_section(tables),
        }
        return StudyView(
            intro=self.intro(paper),
            sections=[
                ViewSection(key=key, title=title, blocks=content[key])
                for key, title in SUBHEADS
            ],
            references=self.writer.references,
        )


# A family counts as nearly empty if one side states less than this share of the most
# that both sides state about a family.
NEARLY_EMPTY = 0.5


def _family_size(family: dict[str, Any]) -> int:
    """How much an extraction states about a family."""

    steps = family.get("processing_steps") or []
    return (
        len(family.get("layers") or [])
        + len(family.get("absorbers") or [])
        + sum(
            1 + len(step.get("conditions") or []) + len(step.get("materials") or [])
            for step in steps
        )
    )


def family_slots(first: _Candidate, second: _Candidate) -> tuple[list[int], list[int]]:
    """Numbers for the families of two extractions, so that matching ones share one.

    The first families are written in full and later ones as differences. Families that
    one side hardly describes therefore come last: the full text of one side then stands
    next to the full text of the other. The numbers do not depend on which side is first.
    """

    sides = (first.families, second.families)
    matched = pair_families(*sides)
    sizes = [
        min(_family_size(sides[0][i]), _family_size(sides[1][j])) for i, j in matched
    ]
    most = max(sizes, default=0)

    def order(entry: tuple[tuple[int, int], int]) -> tuple[Any, ...]:
        (i, j), size = entry
        keys = sorted(_Candidate._family_key(f) for f in (sides[0][i], sides[1][j]))
        return size < NEARLY_EMPTY * most, keys

    slots: tuple[dict[int, int], dict[int, int]] = ({}, {})
    ordered = sorted(zip(matched, sizes), key=order)
    for number, (pair, _) in enumerate(ordered, 1):
        for side, position in zip(slots, pair):
            side[position] = number
    alone = [
        (_Candidate._family_key(family), side, position)
        for side, families in enumerate(sides)
        for position, family in enumerate(families)
        if position not in slots[side]
    ]
    for number, (_, side, position) in enumerate(sorted(alone), len(matched) + 1):
        slots[side][position] = number
    return (
        [slots[0][position] for position in range(len(sides[0]))],
        [slots[1][position] for position in range(len(sides[1]))],
    )


def render_pair(
    first: StudyExtraction | dict[str, Any],
    first_blocks: list[EvidenceBlock],
    second: StudyExtraction | dict[str, Any],
    second_blocks: list[EvidenceBlock],
    paper: PaperInfo | None = None,
) -> tuple[StudyView, StudyView]:
    """Render two extractions of one paper with the same layout.

    Citations resolve against each extraction's own blocks. ``paper`` is the
    publication metadata of the comparison. It is deliberately not read from the
    extractions, so both candidates open with the same words.
    """

    paper = paper or PaperInfo()
    sides = (_Candidate(first, first_blocks), _Candidate(second, second_blocks))
    slots = family_slots(*sides)
    sides = (
        _Candidate(first, first_blocks, slots[0]),
        _Candidate(second, second_blocks, slots[1]),
    )
    tables: dict[str, _Table | None] = {}
    for key in {key for side in sides for key in side.by_key}:
        groups = [side.by_key.get(key) for side in sides]
        tables[key] = choose_columns(
            groups[0].rows if groups[0] else [],
            groups[1].rows if groups[1] else [],
            min(group.minimum_columns for group in groups if group),
        )
    linked, steps = (sum(counts) for counts in zip(*(s.steps_linked() for s in sides)))
    by_layer = steps > 0 and 2 * linked >= steps
    views = [side.view(paper, tables, by_layer) for side in sides]
    return views[0], views[1]
