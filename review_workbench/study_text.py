"""Text helpers shared by the prose and the differences: normalizing and matching."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

# Words that name a kind of quantity rather than what it belongs to.
GENERIC = set(
    "temperature duration time speed volume thickness concentration value amount of "
    "the a an and or for to in on at by as with from per during".split()
)
QUALIFIER = (
    r"(?:over|about|approximately|around|nearly|almost|up to|at least|more than|"
    r"less than|below|above|ca\.?|[~≈<>≤≥±(]|\s)*"
)
T = TypeVar("T")


def _compact(text: str) -> str:
    normalized = unicodedata.normalize("NFC", text)
    return re.sub(r"\s+", " ", normalized).strip()


def _squashed(text: object) -> str:
    """Letters, digits and % only, for comparing typographic variants of units."""

    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"[^\w%]|_", "", folded)


def _split_quantity(value: dict[str, Any]) -> tuple[str, str]:
    """The reported value and its unit, without writing the unit twice.

    The raw text is the source wording, so it is kept exactly unless its end is the
    unit in other typography ("0.09 cm 2" with unit "cm2"). Characters a parser
    could not read are shown, because they are part of the extraction.
    """

    raw = _compact(str(value.get("raw_value") or ""))
    unit = _compact(str(value.get("unit") or ""))
    if not unit:
        return raw, ""
    if raw.endswith(unit) and not raw[: -len(unit)][-1:].isalpha():
        number = raw[: -len(unit)].rstrip()
        return (raw, "") if unit in number else (number, unit)
    if any(character.isalpha() for character in unit) and unit in raw:
        return raw, ""
    number = re.match(r"[\d\s.,:×x±~≈<>≤≥()+–−-]*\d", raw)
    rest = raw[number.end() :] if number else ""
    if rest and "�" not in raw and _squashed(rest) == _squashed(unit):
        return raw[: number.end()], unit
    if _squashed(unit) and _squashed(raw).endswith(_squashed(unit)) and rest:
        return raw, ""
    return raw, unit


def _numbers(value: dict[str, Any]) -> tuple[float, ...]:
    """The numbers of a value; none when its wording does not start with a number."""

    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _split_quantity(value)[0])
    if not re.match(QUALIFIER + r"[-−–]?\d", text, re.IGNORECASE):
        return ()
    if value.get("value_number") is not None:
        return (float(value["value_number"]),)
    found = re.findall(r"(?:(?<!\d)[-−–]\s*)?\d+(?:\.\d+)?(?:[eE][-+−–]?\d+)?", text)
    return tuple(float(re.sub(r"[−–]\s*", "-", number)) for number in found)


def _stem(word: str) -> str:
    """Without a common ending, so "annealing" and "annealed" are the same word."""

    if not word.isalpha() or len(word) < 6:
        return word
    return re.sub(r"(?:ations?|ing|ed|es|s)$", "", word)


def _words(text: object, *, generic: bool = False) -> set[str]:
    """Word stems; a formula such as Cs0.05FA0.95PbI3 stays one word."""

    found = re.findall(r"[^\W_]+(?:\.\d[^\W_]*)*", _compact(str(text or "")).casefold())
    return {_stem(word) for word in found if generic or word not in GENERIC}


def _overlap(a: set[str], b: set[str]) -> float:
    """Shared words relative to the shorter text."""

    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _likeness(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _greedy(
    first: Sequence[T], second: Sequence[T], score: Callable[[T, T], float]
) -> list[tuple[int, int]]:
    """Pair the most similar items first; ties do not depend on the order of sides."""

    scored = [
        (-value, i + j, abs(i - j), min(i, j), i, j)
        for i, a in enumerate(first)
        for j, b in enumerate(second)
        if (value := score(a, b)) > 0
    ]
    used: tuple[set[int], set[int]] = (set(), set())
    pairs = []
    for *_, i, j in sorted(scored):
        if i not in used[0] and j not in used[1]:
            used[0].add(i)
            used[1].add(j)
            pairs.append((i, j))
    return sorted(pairs)


def pair_families(
    first: Sequence[dict[str, Any]], second: Sequence[dict[str, Any]]
) -> list[tuple[int, int]]:
    """Positions of the device families of two extractions that correspond.

    Families are known by their layers, label and fabrication values.
    """

    def described(family: dict[str, Any]) -> tuple[Any, ...]:
        layers = [
            _words(layer.get("material"), generic=True)
            for layer in family.get("layers") or []
        ]
        label = _words(
            f"{family.get('label')} {family.get('variant') or ''}", generic=True
        )
        values = {
            number
            for step in family.get("processing_steps") or []
            for value in step.get("conditions") or []
            for number in _numbers(value)
        }
        return layers, label, values

    def score(a: tuple[Any, ...], b: tuple[Any, ...]) -> float:
        layers = _greedy(a[0], b[0], _overlap)
        count = max(len(a[0]), len(b[0]))
        shared = len(layers) / count if count else 0
        return 0.01 + 3 * shared + 1.5 * _likeness(a[1], b[1]) + _likeness(a[2], b[2])

    return _greedy([described(f) for f in first], [described(f) for f in second], score)
