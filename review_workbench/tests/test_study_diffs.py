import copy

import pytest

from perla_extract.study_extraction.models import EvidenceBlock
from review_workbench.study_diffs import (
    Difference,
    Statement,
    _item,
    _same_unit,
    choose_questions,
    compile_differences,
)

BLOCKS = [
    EvidenceBlock(
        block_id="main_p1_text_1",
        source="main",
        page=1,
        kind="text",
        text="Invented text about invented devices.",
    )
]
CITED = [{"block_id": "main_p1_text_1", "quote": "invented devices"}]


def value(name: str, raw: str, unit: str | None = None, number: float | None = None):
    return {
        "name": name,
        "raw_value": raw,
        "value_number": number,
        "unit": unit,
        "evidence": CITED,
    }


def study(prefix: str = "x") -> dict:
    """One family, two devices with a scan each, and a stability test."""

    def device(number: int, label: str, champion: bool) -> dict:
        return {
            "device_id": f"{prefix}-d{number}",
            "family_id": f"{prefix}-f",
            "label": label,
            "variant": None,
            "champion_status": "yes" if champion else "no",
            "selection_basis": "champion" if champion else "other",
            "subject_context": None,
            "reported_properties": [],
            "evidence": CITED,
        }

    def scan(number: int, pce: str, voc: str) -> dict:
        return {
            "observation_id": f"{prefix}-o{number}",
            "device_id": f"{prefix}-d{number}",
            "measurement_type": "jv_scan",
            "scan_direction": "reverse",
            "measurement_conditions": [value("illumination", "AM1.5G")],
            "metrics": [value("PCE", pce, "%"), value("Voc", voc, "V")],
            "evidence": CITED,
        }

    return {
        "paper": {"title": "Invented study", "doi": None},
        "device_families": [
            {
                "family_id": f"{prefix}-f",
                "label": "Main family",
                "variant": None,
                "architecture": None,
                "polarity": "n-i-p",
                "full_stack_raw": None,
                "layers": [
                    {
                        "layer_id": f"{prefix}-l{index}",
                        "sequence": index,
                        "role": role,
                        "material": material,
                        "constituents": [],
                        "reported_properties": [],
                        "evidence": CITED,
                    }
                    for index, (role, material) in enumerate(
                        [("transparent_electrode", "ITO"), ("absorber", "CsPbI3")], 1
                    )
                ],
                "absorbers": [],
                "processing_steps": [
                    {
                        "step_id": f"{prefix}-s",
                        "sequence": 1,
                        "operation": "spin coating",
                        "target_layer_ids": [f"{prefix}-l2"],
                        "materials": ["precursor"],
                        "conditions": [
                            value("spin speed", "4000", "rpm"),
                            value("annealing temperature", "100", "°C"),
                        ],
                        "evidence": CITED,
                    }
                ],
                "evidence": CITED,
            }
        ],
        "individual_devices": [
            device(1, "Best cell", True),
            device(2, "Other cell", False),
        ],
        "performance_observations": [scan(1, "20.1", "1.10"), scan(2, "15.5", "1.02")],
        "population_statistics": [],
        "stability_tests": [
            {
                "test_id": f"{prefix}-t",
                "family_id": f"{prefix}-f",
                "device_id": None,
                "specimen_label": "aged cells",
                "link_status": "explicit_family_link",
                "conditions": [value("temperature", "65", "°C")],
                "checkpoints": [
                    {
                        "checkpoint_id": f"{prefix}-c",
                        "time": value("time", "500", "h", 500),
                        "conditions": [],
                        "outcomes": [value("retention", "90", "%")],
                        "evidence": CITED,
                    }
                ],
                "evidence": CITED,
            }
        ],
        "unresolved_notes": [],
    }


def compare(first: dict, second: dict) -> list[Difference]:
    return compile_differences(first, BLOCKS, second, BLOCKS).differences


def shown(differences: list[Difference]) -> list[tuple]:
    return [
        (d.kind, d.subject, {side: s.text for side, s in d.statements.items()})
        for d in differences
    ]


def test_equal_extractions_have_no_differences_whatever_their_identifiers():
    second = study("model")
    second["individual_devices"].reverse()
    second["performance_observations"].reverse()

    result = compile_differences(study(), BLOCKS, second, BLOCKS)

    assert result.differences == []
    assert result.agreed["metrics"] == 6  # two metrics and a condition per scan
    assert result.agreed["fabrication"] == 3  # two conditions and the operation
    assert result.agreed["stability"] == 3  # condition, time and outcome


def test_a_different_value_of_the_same_thing_is_a_value_difference():
    second = study("y")
    second["performance_observations"][0]["metrics"][0] = value("PCE", "21.0", "%")

    (difference,) = compare(study(), second)

    assert (difference.kind, difference.subhead) == ("value", "metrics")
    assert difference.subject == "J–V scan (reverse) of device “Best cell”: PCE"
    assert {k: s.text for k, s in difference.statements.items()} == {
        "first": "20.1%",
        "second": "21.0%",
    }
    assert difference.statements["first"].references[0].quote == "invented devices"


@pytest.mark.parametrize(
    "raw, unit, number",
    [
        ("20.10", "%", None),
        ("20.1 %", "%", None),
        ("20.1", "%", 20.1),
    ],
)
def test_the_same_number_written_differently_agrees(raw, unit, number):
    second = study("y")
    second["performance_observations"][0]["metrics"][0] = value(
        "power conversion efficiency", raw, unit, number
    )

    assert compare(study(), second) == []


@pytest.mark.parametrize(
    "first, second, same",
    [
        ("V", "mV", False),
        ("mA cm-2", "A cm-2", False),
        ("rpm", "rpm s-1", False),
        ("nm", "m", False),
        ("mV s-1", "mV", False),
        ("% RH", "wt%", False),
        ("mA cm-2", "mA/cm²", True),
        ("mg mL-1", "mg/mL", True),
        ("min", "minutes", True),
        ("h", "hours", True),
        ("°C", "o C", True),
        ("% RH", "%", True),
        ("% RH", "RH%", True),
        ("devices", "devices per type", True),
        ("V", None, True),
    ],
)
def test_a_unit_inside_another_unit_is_another_unit(first, second, same):
    one, two = (_item(value("quantity", "1.5", unit, 1.5)) for unit in (first, second))

    assert _same_unit(one, two) is same
    assert _same_unit(two, one) is same


def test_the_same_number_in_another_unit_is_a_different_value():
    first, second = study(), study("y")
    for each, unit in ((first, "V"), (second, "mV")):
        each["performance_observations"][0]["metrics"] = [
            value("PCE", "20.1", "%", 20.1),
            value("Voc", "1.10", unit, 1.1),
        ]

    (different,) = results(first, second)["value"]

    assert (different.first, different.second) == ("1.10 V", "1.10 mV")
    assert "different units" in different.reason


def test_numbers_with_thousands_separators_agree():
    second = study("y")
    step = second["device_families"][0]["processing_steps"][0]
    step["conditions"][0] = value("rotation speed", "4,000", "rpm")

    assert compare(study(), second) == []


def test_a_lost_uncertainty_or_a_bound_is_a_wording_difference():
    second = study("y")
    test = second["stability_tests"][0]
    test["conditions"][0] = value("storage temperature", "65�5", "°C")
    test["checkpoints"][0]["time"] = value("time", "over 500", "h")

    assert {
        (kind, *texts.values()) for kind, _, texts in shown(compare(study(), second))
    } == {
        ("wording", "temperature 65 °C", "storage temperature 65�5 °C"),
        ("wording", "500 h", "over 500 h"),
    }


def test_a_value_only_one_extraction_states_is_missing_in_the_other():
    second = study("y")
    step = second["device_families"][0]["processing_steps"][0]
    step["conditions"].append(value("annealing duration", "10", "min"))

    assert shown(compare(study(), second)) == [
        (
            "missing",
            "Fabrication of CsPbI3 in “Main family”",
            {"second": "spin coating: annealing duration 10 min"},
        )
    ]


def test_a_whole_record_is_one_missing_difference():
    second = study("y")
    second["individual_devices"].pop()
    second["performance_observations"].pop()

    assert shown(compare(study(), second)) == [
        (
            "missing",
            "J–V scan (reverse) of device “Other cell”",
            {"first": "PCE 15.5%, Voc 1.02 V"},
        )
    ]


def results(first: dict, second: dict) -> dict[str, list]:
    found: dict[str, list] = {}
    for pair in compile_differences(first, BLOCKS, second, BLOCKS).pairs:
        found.setdefault(pair.result, []).append(pair)
    return found


def test_every_tested_pair_is_recorded_with_its_reason():
    second = study("y")
    step = second["device_families"][0]["processing_steps"][0]
    step["conditions"][0] = value("rotation speed", "4,000", "rpm")
    step["conditions"].append(value("final annealing temperature", "100", "°C"))
    step["conditions"].append(value("delay", "5", "s"))
    second["performance_observations"][0]["metrics"] = [
        value("PCE", "21.0", "%"),
        value("Voc", "1.1", "V"),
    ]
    second["individual_devices"][1]["label"] = "Some device"
    second["stability_tests"][0]["conditions"][0] = value("temperature", "65±5", "°C")

    found = results(study(), second)

    equal = {(pair.first, pair.second): pair.reason for pair in found["equal"]}
    assert equal["spin speed 4000 rpm", "rotation speed 4,000 rpm"] == (
        "The same number, written differently, and the same unit. It is called "
        "“spin speed” and “rotation speed”; names may differ."
    )
    assert equal["Voc 1.10 V", "Voc 1.1 V"] == (
        "The same number, written differently, and the same unit."
    )
    (repeated,) = found["repeated"]
    assert repeated.second == "final annealing temperature 100 °C"
    assert repeated.weight == 0 and "already counted as equal" in repeated.reason
    (different,) = found["value"]
    assert (different.first, different.second) == ("20.1%", "21.0%")
    assert different.reason == "Both state this property, but with different numbers."
    (only,) = found["second"]
    assert only.second == "spin coating: delay 5 s" and only.first is None
    assert only.reason.startswith("{first} has the matching record, but no value")
    assert {pair.reason.split(",")[0] for pair in found["wording"]} == {
        "Labels and free descriptions are chosen by each extractor",
        "The same main value; one also gives an uncertainty",
    }
    assert all(pair.reason for pairs in found.values() for pair in pairs)


def test_a_missing_family_counts_with_its_layers_and_conditions():
    second = study("y")
    second["device_families"] = []
    second["individual_devices"] = []
    second["performance_observations"] = []
    second["stability_tests"] = []

    found = results(study(), second)

    assert set(found) == {"first"}
    weights = {pair.subject: pair.weight for pair in found["first"]}
    assert weights["device family"] == 2
    assert weights["fabrication of device family “Main family”"] == 2
    assert weights["stability test of “aged cells”"] == 3


def test_the_tally_counts_every_value_of_a_missing_record():
    second = study("y")
    second["individual_devices"].pop()
    second["performance_observations"].pop()

    tally = compile_differences(study(), BLOCKS, second, BLOCKS).tallies["metrics"]

    # Two metrics and one condition agree for one scan and are missing for the other.
    assert tally.model_dump() == {
        "agreed": 3,
        "wording": 0,
        "value": 0,
        "first": 3,
        "second": 0,
    }


def test_the_same_difference_of_several_records_is_asked_once():
    second = study("y")
    for item in second["performance_observations"]:
        item["measurement_conditions"].append(value("mask", "yes"))

    (difference,) = compare(study(), second)
    tally = compile_differences(study(), BLOCKS, second, BLOCKS).tallies["metrics"]

    assert difference.records == 2
    assert tally.second == 2
    assert difference.subject.endswith("(and 1 more)")


def test_different_words_are_a_wording_difference():
    second = study("y")
    family = second["device_families"][0]
    family["layers"][0]["material"] = "Indium tin oxide (ITO)"
    family["processing_steps"][0]["operation"] = "two-step spin coating"
    second["individual_devices"][0]["label"] = "Champion device"

    kinds = {(kind, subject) for kind, subject, _ in shown(compare(study(), second))}

    assert kinds == {
        ("wording", "Layer stack of device family “Main family”: layer material"),
        ("wording", "Fabrication of CsPbI3 in “Main family”: steps"),
        ("wording", "Device: label"),
    }


@pytest.mark.parametrize(
    "first, second, result",
    [
        ("planar", "planar structure", "wording"),
        ("FTO", "Fluorine-doped tin oxide (FTO)", "wording"),
        ("annealed film", "annealing of the film", "wording"),
        ("without sealing", "no sealing", "wording"),
        # One changed digit is another material.
        ("Cs0.05FA0.95PbI3", "Cs0.15FA0.85PbI3", "value"),
        ("MAPbI3", "FAPbI3", "value"),
        ("2D PEA2PbI4 layer", "2D BA2PbI4 layer", "value"),
        # A shared word does not make two texts the same.
        ("p-type doped oxide", "undoped metal oxide stack", "value"),
        ("with sealing", "without sealing", "value"),
        ("methylammonium salt", "methylimidazolium salt", "value"),
    ],
)
def test_what_counts_as_the_same_text_in_other_words(first, second, result):
    payload, other = study(), study("y")
    for content, material in ((payload, first), (other, second)):
        content["device_families"][0]["layers"][1]["material"] = material

    pairs = compile_differences(payload, BLOCKS, other, BLOCKS).pairs

    found = [pair for pair in pairs if pair.first == first]
    if result == "value":
        assert all(
            pair.result in {"value", "first"}
            for pair in pairs
            if pair.first and first in pair.first
        )
    else:
        assert [pair.result for pair in found] == ["wording"]


def test_polarity_must_be_equal():
    other = study("y")
    other["device_families"][0]["polarity"] = "p-i-n"

    (different,) = results(study(), other)["value"]

    assert (different.first, different.second) == ("n-i-p", "p-i-n")
    assert different.reason == "The polarity has fixed values, and these differ."


def test_treatments_and_constituent_amounts_are_compared():
    first, second = study(), study("y")
    for payload, raw in ((first, "1"), (second, "2")):
        payload["individual_devices"][0]["subject_context"] = {
            "treatment_stage": "before_device_completion",
            "treated_material": "absorber film",
            "conditions": [value("salt concentration", raw, "mg/mL")],
        }
        payload["device_families"][0]["layers"][1]["constituents"] = [
            {
                "name": "additive",
                "role": None,
                "amount": value("content", raw, "mol%"),
                "evidence": CITED,
            }
        ]

    found = {pair.first: pair.second for pair in results(first, second)["value"]}

    assert found == {"1 mg/mL": "2 mg/mL", "1 mol%": "2 mol%"}


def test_split_steps_and_repeated_values_are_not_missing():
    second = study("y")
    family = second["device_families"][0]
    step = family["processing_steps"][0]
    speed, annealing = step["conditions"]
    family["processing_steps"] = [
        {**step, "conditions": [speed]},
        {
            **step,
            "step_id": "y-s2",
            "sequence": 2,
            "operation": "annealing",
            "conditions": [
                annealing,
                {**annealing, "name": "final annealing temperature"},
            ],
        },
    ]

    assert [d.kind for d in compare(study(), second)] == ["wording"]


def test_devices_are_matched_by_their_numbers_whatever_the_names():
    second = study("y")
    for item in second["performance_observations"]:
        item["metrics"][0]["name"] = "Reverse-scan power conversion efficiency PCE"
        item["metrics"][1]["name"] = "voltage without load"
    for device, label in zip(second["individual_devices"], ("Cell P", "Cell Q")):
        device.update(label=label, champion_status="no", selection_basis="other")

    found = results(study(), second)

    assert sum(pair.subject.startswith("J–V scan") for pair in found["equal"]) == 4
    assert "first" not in found and "second" not in found


def test_a_measurement_of_another_device_is_an_assignment_difference():
    first, second = study(), study("y")
    for payload, owner in ((first, "x-d1"), (second, "y-d2")):
        payload["performance_observations"].append(
            {
                **payload["performance_observations"][0],
                "observation_id": f"{owner}-eqe",
                "device_id": owner,
                "measurement_type": "eqe_integrated_current",
                "scan_direction": "not_applicable",
                "measurement_conditions": [],
                "metrics": [value("Jsc", "21.4", "mA cm-2")],
            }
        )

    assert shown(compare(first, second)) == [
        (
            "value",
            "EQE-integrated current: Jsc 21.4 mA cm-2: measured device",
            {
                "first": "measured on “Best cell”",
                "second": "measured on “Other cell”",
            },
        )
    ]


def test_swapping_the_extractions_only_swaps_the_statements():
    second = study("y")
    second["performance_observations"][0]["metrics"][0] = value("PCE", "21.0", "%")
    second["individual_devices"][1]["label"] = "Some device"
    second["stability_tests"] = []
    step = second["device_families"][0]["processing_steps"][0]
    step["conditions"].append(value("annealing duration", "10", "min"))
    other = {"first": "second", "second": "first"}

    forward = shown(compare(study(), second))
    backward = shown(compare(second, study()))

    assert len(forward) == 4
    assert sorted(forward, key=str) == sorted(
        (
            (
                kind,
                subject,
                {side: texts[other[side]] for side in other if other[side] in texts},
            )
            for kind, subject, texts in backward
        ),
        key=str,
    )


def test_compiling_changes_neither_extraction():
    first, second = study(), study("y")
    before = copy.deepcopy((first, second))

    compare(first, second)

    assert (first, second) == before


def difference(index: int, kind: str, subhead: str = "metrics", *sides: str):
    return Difference(
        id=f"{kind}-{subhead}-{'-'.join(sides)}-{index}",
        kind=kind,
        subhead=subhead,
        subject="something",
        statements={s: Statement(text="text") for s in sides or ("first", "second")},
    )


def many(count: int, kind: str, *details: str) -> list[Difference]:
    return [difference(index, kind, *details) for index in range(count)]


def kinds(chosen: list[Difference]) -> dict[str, int]:
    return {
        kind: sum(d.kind == kind for d in chosen)
        for kind in ("value", "missing", "wording")
    }


def test_questions_favour_values_and_missing_statements_over_wording():
    pool = [
        *many(50, "value"),
        *many(50, "missing", "metrics", "first"),
        *many(50, "wording"),
    ]

    chosen = choose_questions(pool, 20, "seed")

    assert kinds(chosen) == {"value": 9, "missing": 8, "wording": 3}
    assert choose_questions(list(reversed(pool)), 20, "seed") == chosen
    assert choose_questions(pool, 20, "another seed") != chosen


def test_unused_places_go_to_the_other_kinds():
    pool = [difference(0, "value"), *many(3, "missing", "metrics", "first")]
    pool += many(30, "wording")

    assert kinds(choose_questions(pool, 10, "s")) == {
        "value": 1,
        "missing": 3,
        "wording": 6,
    }
    assert len(choose_questions(pool, 100, "s")) == len(pool)
    assert choose_questions(pool, 0, "s") == []


def test_missing_questions_alternate_between_subheads_and_extractions():
    pool = [
        *many(100, "missing", "fabrication", "second"),
        *many(3, "missing", "fabrication", "first"),
        *many(3, "missing", "stability", "second"),
    ]

    chosen = choose_questions(pool, 9, "seed")

    groups = [(d.subhead, *d.statements) for d in chosen]
    assert sorted(map(groups.count, set(groups))) == [3, 3, 3]


def _at(payload, path):
    for part in path.strip("/").split("/"):
        payload = payload[int(part)] if isinstance(payload, list) else payload[part]
    return payload


def test_every_pair_knows_where_its_statements_are():
    second = study("y")
    second["individual_devices"].reverse()
    second["device_families"][0]["polarity"] = "p-i-n"
    second["device_families"][0]["processing_steps"][0]["materials"] = ["something"]
    second["performance_observations"].pop()
    second["stability_tests"] = []
    sides = {"first": study(), "second": second}

    pairs = compile_differences(sides["first"], BLOCKS, sides["second"], BLOCKS).pairs

    for pair in pairs:
        for side, payload in sides.items():
            assert bool(getattr(pair, side)) == bool(pair.paths.get(side)), pair
            for path in pair.paths.get(side, []):
                assert _at(payload, path) is not None
    places = {
        pair.first: [_at(sides["first"], path) for path in pair.paths["first"]]
        for pair in pairs
        if pair.first
    }
    assert places["Voc 1.10 V"][0]["raw_value"] == "1.10"


def test_places_are_not_stored_with_a_pair():
    pair = compile_differences(study(), BLOCKS, study("y"), BLOCKS).pairs[0]

    assert pair.paths and "paths" not in pair.model_dump()
