import json

import pytest

from perla_extract.study_extraction.models import EvidenceBlock
from review_workbench.study_overview import (
    SUBHEADS,
    PaperInfo,
    _Line,
    _write_changes,
    _Writer,
    authors_phrase,
    render_pair,
)

BLOCKS = [
    EvidenceBlock(
        block_id="main_p2_text_1",
        source="main",
        page=2,
        kind="text",
        text="Devices used FTO/SnO2/perovskite/Spiro-OMeTAD/Au.",
    ),
    EvidenceBlock(
        block_id="main_p3_text_4",
        source="main",
        page=3,
        kind="text",
        text="The film was spin-coated at 4000 rpm for 30 s and annealed at 150 °C.",
    ),
    EvidenceBlock(
        block_id="supplement_p1_table_1",
        source="supplement",
        page=1,
        kind="table",
        text="Champion PCE 23.1% under AM1.5G.",
    ),
]


def cite(block_id: str, quote: str) -> list[dict]:
    return [{"block_id": block_id, "quote": quote}]


STACK = cite("main_p2_text_1", "FTO/SnO2/perovskite/Spiro-OMeTAD/Au")
FILM = cite("main_p3_text_4", "spin-coated at 4000 rpm for 30 s")
TABLE = cite("supplement_p1_table_1", "Champion PCE 23.1%")


def value(name: str, raw: str, unit: str | None, evidence: list[dict]) -> dict:
    return {
        "name": name,
        "raw_value": raw,
        "value_number": None,
        "unit": unit,
        "evidence": evidence,
    }


def layer(layer_id: str, sequence: int, role: str, material: str) -> dict:
    return {
        "layer_id": layer_id,
        "sequence": sequence,
        "role": role,
        "material": material,
        "constituents": [],
        "reported_properties": [],
        "evidence": STACK,
    }


def study(prefix: str = "x") -> dict:
    """A small synthetic study; ``prefix`` changes every identifier only."""

    family = f"{prefix}-family"
    device = f"{prefix}-device"
    return {
        "paper": {"title": "Synthetic study", "doi": None},
        "device_families": [
            {
                "family_id": family,
                "label": "Reference cell",
                "variant": None,
                "architecture": "planar",
                "polarity": "n-i-p",
                "full_stack_raw": None,
                "layers": [
                    layer(f"{prefix}-l3", 3, "absorber", "perovskite"),
                    layer(f"{prefix}-l1", 1, "transparent_electrode", "FTO"),
                    layer(f"{prefix}-l2", 2, "electron_transport_layer", "SnO2"),
                ],
                "absorbers": [],
                "processing_steps": [
                    {
                        "step_id": f"{prefix}-s1",
                        "sequence": 1,
                        "operation": "spin coating",
                        "target_layer_ids": [f"{prefix}-l3"],
                        "materials": ["perovskite precursor"],
                        "conditions": [
                            value("spin speed", "4000", "rpm", FILM),
                            value("spin duration", "30", "s", FILM),
                        ],
                        "evidence": FILM,
                    }
                ],
                "evidence": STACK,
            },
            {
                "family_id": f"{prefix}-other",
                "label": "Control cell",
                "variant": "without passivation",
                "architecture": None,
                "polarity": "not_reported",
                "full_stack_raw": None,
                "layers": [layer(f"{prefix}-c1", 1, "transparent_electrode", "ITO")],
                "absorbers": [],
                "processing_steps": [],
                "evidence": STACK,
            },
        ],
        "individual_devices": [
            {
                "device_id": device,
                "family_id": family,
                "label": "Champion",
                "variant": None,
                "champion_status": "yes",
                "selection_basis": "champion",
                "subject_context": None,
                "reported_properties": [],
                "evidence": TABLE,
            }
        ],
        "performance_observations": [
            {
                "observation_id": f"{prefix}-obs",
                "device_id": device,
                "measurement_type": "jv_scan",
                "scan_direction": "reverse",
                "measurement_conditions": [value("spectrum", "AM1.5G", None, TABLE)],
                "metrics": [value("PCE", "23.1", "%", TABLE)],
                "evidence": TABLE,
            }
        ],
        "population_statistics": [],
        "stability_tests": [],
        "unresolved_notes": ["Internal reviewer remark"],
    }


def written(segments) -> str:
    return "".join(
        segment.text
        + (f"[{','.join(map(str, segment.citations))}]" if segment.citations else "")
        for segment in segments
    )


def render(payload: dict, other: dict | None = None):
    """The view of ``payload`` next to ``other`` (or next to itself)."""

    return render_pair(payload, BLOCKS, other or payload, BLOCKS, PAPER)[0]


def block(view, section: str, key: str):
    blocks = next(item.blocks for item in view.sections if item.key == section)
    return next(item for item in blocks if item.key == key)


def text(view, section: str, key: str) -> str:
    return written(block(view, section, key).segments)


def keys(view, section: str) -> list[str]:
    return next(
        [item.key for item in part.blocks]
        for part in view.sections
        if part.key == section
    )


PAPER = PaperInfo(
    title="A synthetic perovskite study",
    authors=["Ada Lovelace", "Hopper, Grace", "Alan Turing"],
    journal="Synthetic Letters",
    year=2026,
)


def population(population_id: str, family_id: str, label: str, raw: str) -> dict:
    return {
        "population_id": population_id,
        "family_id": family_id,
        "label": label,
        "statistic_type": "median",
        "sample_size": 20,
        "subjects": [],
        "error_bar_type": "not_reported",
        "measurement_type": "jv_scan",
        "scan_direction": "reverse",
        "measurement_conditions": [],
        "metrics": [value("PCE", raw, "%", TABLE)],
        "evidence": TABLE,
    }


def stability_test() -> dict:
    return {
        "test_id": "x-test",
        "family_id": None,
        "device_id": "x-device",
        "specimen_label": "champion",
        "link_status": "explicit_device_link",
        "conditions": [value("temperature", "85", "°C", TABLE)],
        "checkpoints": [
            {
                "checkpoint_id": "x-checkpoint",
                "time": value("time", "1000", "h", TABLE),
                "conditions": [],
                "outcomes": [value("retained PCE", "90", "%", TABLE)],
                "evidence": FILM,
            }
        ],
        "evidence": TABLE,
    }


def step(sequence: int, operation: str, layers: list[str], **changes) -> dict:
    return {
        "step_id": f"step-{sequence}",
        "sequence": sequence,
        "operation": operation,
        "target_layer_ids": layers,
        "materials": [],
        "conditions": [],
        "evidence": FILM,
        **changes,
    }


def with_devices(payload: dict, *values: str) -> dict:
    """Add further devices, each with one scan of two metrics."""

    for index, raw in enumerate(values):
        device = f"extra-{index}"
        payload["individual_devices"].append(
            {
                **payload["individual_devices"][0],
                "device_id": device,
                "label": f"Cell {index + 9}",
                "champion_status": "no",
                "selection_basis": "other",
            }
        )
        payload["performance_observations"].append(
            {
                **payload["performance_observations"][0],
                "observation_id": f"extra-observation-{index}",
                "device_id": device,
                "metrics": [
                    value("PCE", raw, "%", TABLE),
                    value("Voc", "1.1", "V", FILM),
                ],
            }
        )
    return payload


def test_every_subhead_is_present_in_a_fixed_order(empty_study):
    view = render(empty_study)

    assert [(part.key, part.title) for part in view.sections] == SUBHEADS
    assert all(part.blocks == [] for part in view.sections)
    assert view.references == []
    assert view.intro == (
        "Lovelace et al., “A synthetic perovskite study” (Synthetic Letters, 2026): "
        "0 device families, 0 individual devices, 0 measurements, 0 device "
        "populations, 0 stability tests."
    )


def test_authors_are_named_as_in_a_scientific_citation():
    assert authors_phrase([]) == "The authors"
    assert authors_phrase(["Ada Lovelace"]) == "Lovelace"
    assert authors_phrase(["Ada Lovelace", "Hopper, Grace"]) == "Lovelace and Hopper"
    assert authors_phrase(PAPER.authors) == "Lovelace et al."


def test_devices_show_the_stack_in_order_and_cite_it_once():
    view = render(study())

    assert text(view, "devices", "family-1") == "F1 “Reference cell”[1]"
    assert text(view, "devices", "family-1:stack") == (
        "FTO (transparent electrode) | SnO2 (ETL) | perovskite (absorber)[1]. "
        "n-i-p; planar"
    )
    assert text(view, "devices", "family-1:devices") == "D1 Champion (champion)[2]."
    assert text(view, "devices", "family-2") == (
        "F2 “Control cell” (without passivation)[1]"
    )


def test_fabrication_has_one_row_per_layer_and_implied_names_are_left_out():
    payload = study()
    family = payload["device_families"][0]
    family["processing_steps"] = [
        step(
            1,
            "spin coating",
            ["x-l3"],
            materials=["perovskite precursor", "DMSO"],
            conditions=[
                value("spin speed", "4000", "rpm", FILM),
                value("spin duration", "30", "s", FILM),
                value("DMSO volume", "50", "µL", FILM),
                value("solvent ratio", "4:1", None, FILM),
            ],
        ),
        step(
            2,
            "annealing",
            ["x-l3"],
            conditions=[
                value("annealing temperature", "150", "°C", FILM),
                value("annealing duration", "10", "min", FILM),
            ],
        ),
        step(3, "cleaning", ["x-l1", "x-l2", "x-l3"]),
    ]
    view = render(payload)

    assert keys(view, "fabrication")[:5] == [
        "family-1",
        "family-1:transparent_electrode-1",
        "family-1:electron_transport_layer-1",
        "family-1:absorber-1",
        "family-1:general",
    ]
    assert block(view, "fabrication", "family-1:absorber-1").label == "perovskite"
    assert text(view, "fabrication", "family-1:absorber-1") == (
        "spin coating: perovskite precursor, DMSO (50 µL); 4000 rpm for 30 s, "
        "solvent ratio 4:1 → annealing: 150 °C for 10 min[3]"
    )
    assert text(view, "fabrication", "family-1:electron_transport_layer-1") == (
        "no own steps reported"
    )
    assert text(view, "fabrication", "family-1:general") == "cleaning[3]"
    assert text(view, "fabrication", "family-2:steps") == (
        "No fabrication steps reported."
    )


def test_steps_are_numbered_only_when_the_layer_order_changes_their_sequence():
    payload = study()
    payload["device_families"][0]["processing_steps"] = [
        step(1, "coating", ["x-l3"]),
        step(2, "sputtering", ["x-l1"]),
    ]

    view = render(payload)

    assert text(view, "fabrication", "family-1:absorber-1") == "(1) coating[3]"
    assert (
        text(view, "fabrication", "family-1:transparent_electrode-1")
        == "(2) sputtering[3]"
    )


def test_steps_without_layers_are_listed_in_order():
    payload = study()
    payload["device_families"][0]["processing_steps"] = [
        step(1, "cleaning", []),
        step(2, "coating", []),
    ]

    view = render(payload)

    assert keys(view, "fabrication")[:3] == [
        "family-1",
        "family-1:step-1",
        "family-1:step-2",
    ]


def test_values_that_would_read_the_same_keep_their_names():
    payload = study()
    payload["device_families"][0]["processing_steps"] = [
        step(
            1,
            "spin coating",
            ["x-l3"],
            conditions=[
                value("duration", "30", "s", FILM),
                value("spin time", "40", "s", FILM),
            ],
        )
    ]

    assert text(render(payload), "fabrication", "family-1:absorber-1") == (
        "spin coating: duration 30 s, spin time 40 s[3]"
    )


def test_units_are_written_once_and_unreadable_characters_stay_visible():
    payload = study()
    payload["performance_observations"][0]["metrics"] = [
        value("Jsc", "21.5 mA cm 2", "mA cm−2", TABLE),
        value("area", "0.1 cm 2", "cm2", TABLE),
        value("Voc", "1.1V", "V", TABLE),
        value("rate", "20 mVs\ufffd 1", "mV s−1", TABLE),
    ]

    assert "Jsc 21.5 mA cm−2, area 0.1 cm2, Voc 1.1 V, rate 20 mVs\ufffd 1 (" in text(
        render(payload), "metrics", "measurement:jv_scan"
    )


@pytest.mark.parametrize(
    "name, shown",
    [
        ("Fill factor FF", "FF"),
        ("Reverse-scan open-circuit voltage Voc", "Voc"),
        ("Power conversion efficiency (PCE)", "PCE"),
        ("Forward-scan PCE (Table 2)", "PCE"),
        ("PCE retention", "PCE retention"),
        ("stabilized PCE", "stabilized PCE"),
        ("PCE and FF", "PCE and FF"),
        ("off-current", "off-current"),
    ],
)
def test_core_metrics_are_recognized_with_their_symbol_and_scan(name, shown):
    payload = study()
    payload["performance_observations"][0]["metrics"] = [value(name, "20", None, TABLE)]

    assert f": {shown} 20 (" in text(render(payload), "metrics", "measurement:jv_scan")


def test_few_measurements_are_text_and_many_are_a_table_with_shared_conditions():
    few = render(study())
    assert text(few, "metrics", "measurement:jv_scan") == (
        "D1 Champion (F1, champion), reverse: PCE 23.1% (spectrum AM1.5G[2])."
    )

    payload = with_devices(study(), "20.5", "19.5", "18.5")
    many = render(payload)
    table = block(many, "metrics", "measurement:jv_scan")

    assert text(many, "metrics", "measurement:jv_scan:shared") == "spectrum AM1.5G[2]"
    assert table.columns == ["", "", "PCE (%)", "Voc (V)"]
    assert [[written(cell) for cell in row] for row in table.rows[:2]] == [
        ["D1 Champion (F1, champion)[2]", "reverse", "23.1", "–"],
        ["D2 Cell 9 (F1)", "reverse", "20.5[2]", "1.1[3]"],
    ]


def test_both_candidates_get_the_same_format_whichever_comes_first():
    few = study()
    many = with_devices(study(), "20.5", "19.5", "18.5")

    a, b = render_pair(few, BLOCKS, many, BLOCKS, PAPER)
    swapped_b, swapped_a = render_pair(many, BLOCKS, few, BLOCKS, PAPER)

    assert (a, b) == (swapped_a, swapped_b)
    tables = [block(view, "metrics", "measurement:jv_scan") for view in (a, b)]
    assert [table.kind for table in tables] == ["table", "table"]
    assert tables[0].columns == ["", "", "PCE (%)", "Voc"]


def test_measurements_with_different_values_stay_text():
    payload = study()
    for index, name in enumerate(("Rs", "lifetime", "band gap")):
        with_devices(payload, "20")
        payload["individual_devices"][-1]["device_id"] = f"d-{index}"
        payload["performance_observations"][-1].update(
            observation_id=f"o-{index}",
            device_id=f"d-{index}",
            measurement_type="jv_scan",
            metrics=[value(name, "5", None, TABLE)],
        )

    assert block(render(payload), "metrics", "measurement:jv_scan").kind == "text"


def details(view, section: str, key: str):
    return {
        item.key: written(item.segments) for item in block(view, section, key).blocks
    }


def test_findings_without_a_value_are_collapsed():
    payload = study()
    payload["performance_observations"][0]["metrics"].append(
        value("hysteresis", "negligible", None, TABLE)
    )

    view = render(payload)

    assert "hysteresis" not in text(view, "metrics", "measurement:jv_scan")
    assert block(view, "characterization", "findings").count == 1
    assert details(view, "characterization", "findings") == {
        "qualitative": "D1 Champion (F1, champion), reverse: hysteresis negligible[2]."
    }


def test_measurement_conditions_of_other_characterization_are_collapsed():
    payload = study()
    payload["performance_observations"][0].update(
        measurement_type="other",
        scan_direction="not_applicable",
        measurement_conditions=[value("bias", "1.1", "V", TABLE)],
        metrics=[value("Rs", "38", "Ω", TABLE)],
    )

    view = render(payload)

    assert text(view, "characterization", "curve:rs") == (
        "D1 Champion (F1, champion): Rs 38 Ω[2]."
    )
    assert block(view, "characterization", "methods").count == 1
    assert details(view, "characterization", "methods") == {
        "curve:rs:conditions": "D1: bias 1.1 V[2]"
    }


def test_devices_are_named_in_full_once_per_subhead():
    payload = study()
    again = {
        **payload["performance_observations"][0],
        "observation_id": "x-forward",
        "scan_direction": "forward",
        "metrics": [value("PCE", "22.5", "%", TABLE)],
    }
    payload["performance_observations"].append(again)
    payload["performance_observations"].append(
        {
            **again,
            "observation_id": "x-stable",
            "measurement_type": "stabilized_power_output",
            "scan_direction": "not_applicable",
        }
    )
    payload["stability_tests"] = [stability_test()]

    view = render(payload)

    assert text(view, "metrics", "measurement:jv_scan").startswith(
        "D1 Champion (F1, champion), forward: PCE 22.5%"
    )
    assert text(view, "metrics", "measurement:stabilized_power_output").startswith(
        "D1: PCE 22.5%"
    )
    assert block(view, "stability", "test:F1-1:conditions").label == (
        "D1 Champion (F1, champion)"
    )


def similar_families(**changes) -> dict:
    """A full family and one without its passivation layer, else the same steps."""

    payload = study()
    first = payload["device_families"][0]
    first["layers"].append(layer("x-l4", 4, "back_electrode", "Au"))
    first["processing_steps"] = [
        step(1, "cleaning", ["x-l1"], materials=["acetone"]),
        step(2, "sputtering", ["x-l2"]),
        step(
            3,
            "spin coating",
            ["x-l3"],
            materials=["precursor"],
            conditions=[value("spin speed", "4000", "rpm", FILM)],
        ),
        step(4, "evaporation", ["x-l4"]),
    ]
    second = json.loads(json.dumps(first).replace('"x-', '"y-'))
    second.update(family_id="y-family", label="Second cell")
    payload["device_families"][1] = second
    second["processing_steps"][2].update(changes)
    return payload


def test_a_similar_family_is_written_as_differences():
    payload = similar_families(
        conditions=[
            value("spin speed", "5000", "rpm", FILM),
            value("spin duration", "20", "s", FILM),
        ],
        materials=["precursor", "additive"],
    )
    second = payload["device_families"][1]
    second["layers"] = second["layers"][:3]
    second["processing_steps"] = second["processing_steps"][:3]
    # Families are ordered by their stack, so the shorter one is the base here.
    payload["device_families"].reverse()
    view = render(payload)

    assert text(view, "devices", "family-2:stack") == (
        "as F1[1], with Au (back electrode) after perovskite (absorber)"
    )
    assert keys(view, "fabrication")[-4:] == [
        "family-2",
        "family-2:same",
        "family-2:absorber-1",
        "family-2:back_electrode-1",
    ]
    assert block(view, "fabrication", "family-2:same").label == "As F1"
    assert text(view, "fabrication", "family-2:same") == "FTO, SnO2[3]"
    assert text(view, "fabrication", "family-2:absorber-1") == (
        "as F1, except spin coating: without additive, spin speed 4000 rpm "
        "(F1: 5000 rpm), without spin duration[3]"
    )


def test_a_missing_layer_is_named_and_a_replaced_step_is_written():
    payload = similar_families(operation="blade coating")
    first, second = payload["device_families"]
    first["label"], second["label"] = "A cell", "B cell"
    second["layers"][-1]["material"] = "Cu"
    view = render(payload)

    assert text(view, "devices", "family-2:stack").endswith(
        "with Cu (back electrode) instead of Au (back electrode)"
    )
    assert text(view, "fabrication", "family-2:absorber-1").startswith(
        "blade coating: precursor; spin 4000 rpm"
    )
    assert text(view, "fabrication", "family-2:back_electrode-1") == (
        "evaporation[3] (instead of Au in F1)"
    )


def test_a_dissimilar_family_is_written_in_full():
    payload = study()
    payload["device_families"][1]["processing_steps"] = [step(1, "printing", ["x-c1"])]

    view = render(payload)

    assert text(view, "devices", "family-2:stack") == "ITO (transparent electrode)[1]"
    assert text(view, "fabrication", "family-2:transparent_electrode-1") == (
        "printing[3]"
    )


def two_families(sparse: str, prefix: str, stack: list[str]) -> dict:
    """Two families with three steps; the one labelled ``sparse`` is nearly empty."""

    payload = similar_families()
    for family, label in zip(payload["device_families"], ("Reference", "Treated")):
        family["label"] = label
        family["layers"][-1]["material"] = "Au" if label == "Reference" else "Cu"
        if label == sparse:
            family["layers"] = [
                {**family["layers"][0], "material": m, "role": "absorber"}
                for m in stack
            ]
            family["processing_steps"] = []
    payload["device_families"].reverse()
    return payload


@pytest.mark.parametrize("stack", [["2D film"], ["Zr film"], []])
def test_matching_families_share_a_number_and_sparse_ones_come_last(stack):
    """Otherwise a full text stands next to an empty one, and the reverse below it."""

    full, sparse = similar_families(), two_families("Reference", "y", stack)
    for family, label in zip(full["device_families"], ("Reference", "Treated")):
        family["label"] = label
        family["layers"][-1]["material"] = "Au" if label == "Reference" else "Cu"

    for swapped in (False, True):
        pair = (sparse, full) if swapped else (full, sparse)
        views = render_pair(pair[0], BLOCKS, pair[1], BLOCKS)
        for view in views:
            heads = [
                written(item.segments)
                for item in view.sections[1].blocks
                if item.kind == "heading"
            ]
            assert [head.split("“")[1].split("”")[0] for head in heads] == [
                "Treated",
                "Reference",
            ]
        rich, poor = reversed(views) if swapped else views
        # Both write the first family in full; the second is a difference or empty.
        assert "family-1:absorber-1" in keys(rich, "fabrication")
        assert "family-1:absorber-1" in keys(poor, "fabrication")
        assert "family-2:same" in keys(rich, "fabrication")


def test_families_only_one_extraction_has_get_numbers_of_their_own():
    first, second = similar_families(), similar_families()
    second["device_families"].pop()
    second["individual_devices"] = []

    one, other = render_pair(first, BLOCKS, second, BLOCKS)

    def numbers(view):
        blocks = view.sections[1].blocks
        return [item.key for item in blocks if item.kind == "heading"]

    assert numbers(one) == ["family-1", "family-2"]
    assert numbers(other) == ["family-1"]


def test_no_family_is_lost_when_identifiers_repeat():
    payload = similar_families()
    payload["device_families"][1]["family_id"] = payload["device_families"][0][
        "family_id"
    ]
    payload["individual_devices"] = []

    view = render(payload)

    assert "family-2" in keys(view, "devices")


def test_changed_steps_show_only_what_changed():
    old = step(
        1,
        "annealing",
        [],
        materials=["nitrogen"],
        conditions=[
            value("temperature", "100", "°C", FILM),
            value("duration", "10", "min", FILM),
        ],
    )
    new = step(
        1,
        "annealing",
        [],
        materials=["air"],
        conditions=[
            value("temperature", "150", "°C", FILM),
            value("humidity", "30", "%", FILM),
        ],
    )
    kept = step(2, "cooling", [])

    def changes(before: list[dict], after: list[dict]) -> str:
        line = _Line(_Writer(BLOCKS))
        _write_changes(line, [(s, "") for s in before], [(s, "") for s in after], "F1")
        return "".join(segment.text for segment in line.build())

    assert changes([old, kept], [new, kept]) == (
        "as F1, except annealing: with air, without nitrogen, temperature 150 °C "
        "(F1: 100 °C), with humidity 30%, without duration"
    )
    assert changes([old, kept], [old]) == "as F1, except without “cooling”"
    assert changes([old], [old, kept]) == "as F1, except with cooling"
    assert changes([old, kept], [old, step(2, "storage", [])]) == (
        "as F1, except “cooling” replaced by storage"
    )
    assert changes([kept], [step(2, "storage", [])]) == "storage"


def test_populations_name_their_family_statistic_and_sample():
    payload = study()
    payload["population_statistics"] = [
        population("x-p2", "x-other", "Control batch", "19.2"),
        population("x-p1", "x-family", "Reference batch", "21.8"),
    ]

    assert text(render(payload), "metrics", "populations") == (
        "Reference batch (F1, median, n = 20, J–V scan, reverse): PCE 21.8%. "
        "Control batch (F2, median, n = 20, J–V scan, reverse): PCE 19.2%[2]."
    )


def test_stability_is_a_sentence_per_test_or_a_table_of_checkpoints():
    payload = study()
    payload["stability_tests"] = [stability_test()]
    view = render(payload)

    assert block(view, "stability", "test:F1-1:conditions").label == (
        "D1 Champion (F1, champion)"
    )
    assert text(view, "stability", "test:F1-1:conditions") == (
        "temperature 85 °C[2]; after 1000 h: retained PCE 90%[2,3]"
    )

    point = payload["stability_tests"][0]["checkpoints"][0]
    payload["stability_tests"][0]["checkpoints"] = [
        {
            **point,
            "checkpoint_id": f"point-{hours}",
            "time": {**value("time", str(hours), "h", TABLE), "value_number": hours},
        }
        for hours in (1000, 24, 500)
    ]
    table = block(render(payload), "stability", "test:F1-1")

    assert table.columns == ["", "retained PCE (%)"]
    assert [row[0][0].text for row in table.rows] == [
        "After 24 h",
        "After 500 h",
        "After 1000 h",
    ]


def test_absorbers_show_formula_constituents_and_properties():
    payload = study()
    payload["device_families"][0]["absorbers"] = [
        {
            "absorber_id": "x-absorber",
            "layer_id": "x-l3",
            "label": "main absorber",
            "formula": value("formula", "Cs0.05FA0.95PbI3", None, STACK),
            "properties": [value("band gap", "1.53", "eV", TABLE)],
            "constituents": [
                {
                    "name": "PbI2",
                    "role": "precursor",
                    "amount": value("concentration", "1.5", "M", FILM),
                    "evidence": FILM,
                }
            ],
            "evidence": STACK,
        }
    ]

    assert text(render(payload), "devices", "family-1:absorber") == (
        "Cs0.05FA0.95PbI3[1] “main absorber” in perovskite; band gap 1.53 eV[2]"
    )
    collapsed = block(render(payload), "devices", "family-1:details")
    assert (collapsed.label, collapsed.count) == ("Composition and layer details", 1)
    assert details(render(payload), "devices", "family-1:details") == {
        "family-1:composition": "Cs0.05FA0.95PbI3: PbI2 (precursor; 1.5 M)[3]"
    }


def test_rendering_is_blind_to_identifiers_order_notes_and_candidate_metadata():
    first = study("ground")
    second = study("model")
    second["device_families"].reverse()
    second["device_families"][1]["layers"].reverse()
    second["paper"] = {"title": None, "doi": None}
    for payload in (first, second):
        payload["stability_tests"] = [stability_test()]
        payload["stability_tests"][0]["device_id"] = payload["individual_devices"][0][
            "device_id"
        ]

    a, b = render_pair(first, BLOCKS, second, BLOCKS, PAPER)

    assert a == b
    rendered = json.dumps(a.model_dump(mode="json"))
    for hidden in (
        "ground",
        "family_id",
        "main_p2_text_1",
        "Internal reviewer remark",
        "Synthetic study",
    ):
        assert hidden not in rendered


def test_references_are_numbered_by_first_use_and_merged_by_page_and_quote():
    payload = study()
    payload["device_families"][1]["evidence"] = cite(
        "main_p2_text_1", "FTO/SnO2/perovskite/Spiro-OMeTAD/Au "
    )
    payload["individual_devices"][0]["evidence"] = cite("missing_block", "a lost quote")

    document = render(payload)

    assert [(r.number, r.source, r.page) for r in document.references] == [
        (1, "main", 2),
        (2, None, None),
        (3, "main", 3),
        (4, "supplement", 1),
    ]
    assert document.references[1].quote == "a lost quote"
