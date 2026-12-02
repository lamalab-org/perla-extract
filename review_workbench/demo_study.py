"""Invent a small perovskite study and a flawed extraction of it for the A/B demo.

Everything here is made up: the paper text, the numbers and the mistakes. A seeded
random generator picks plausible values (the J-V metrics stay consistent with each
other) and the mistakes a model typically makes, so every seed gives a different but
reproducible demo. The text is written so every cited quote is an exact sentence.
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from typing import Any

from perla_extract.study_extraction.models import EvidenceBlock, StudyExtraction

TITLE = (
    "One-dimensional benzylammonium capping layers for efficient and stable "
    "n-i-p perovskite solar cells (synthetic demo)"
)
AUTHORS = ["Ada Example", "Grace Sample", "Alan Placeholder", "Rosa Invented"]
JOURNAL = "Journal of Synthetic Examples"

# The families of the invented study: label, concentration of the 1D salt (None for
# the untreated control) and how much the treatment changes the champion cell.
FAMILIES = (
    ("pristine", "Pristine", None, 0.0),
    ("one-d-low", "1D/3D (2 mg/mL)", 2, 1.0),
    ("one-d-high", "1D/3D (5 mg/mL)", 5, 0.6),
)


@dataclass
class _Paper:
    """Collect paragraphs and remember which block holds every sentence."""

    blocks: list[EvidenceBlock] = field(default_factory=list)
    where: dict[str, str] = field(default_factory=dict)

    def paragraph(self, page: int, section: str, *sentences: str) -> None:
        block_id = f"demo-p{page}-{len(self.blocks) + 1}"
        self.blocks.append(
            EvidenceBlock(
                block_id=block_id,
                source="main",
                page=page,
                section_path=[section],
                kind="text",
                text=" ".join(sentences),
            )
        )
        for sentence in sentences:
            self.where[sentence] = block_id

    def cite(self, *sentences: str) -> list[dict[str, str]]:
        return [
            {"block_id": self.where[sentence], "quote": sentence}
            for sentence in sentences
        ]


def _value(
    name: str, raw: str, number: float | None, unit: str | None, cite: list
) -> dict[str, Any]:
    return {
        "name": name,
        "raw_value": raw,
        "value_number": number,
        "unit": unit,
        "evidence": cite,
    }


def invent_study(seed: int) -> tuple[StudyExtraction, list[EvidenceBlock]]:
    """Return the ground truth of an invented paper and the paper's text blocks."""

    rng = random.Random(seed)
    paper = _Paper()

    # Fabrication, shared by all families except the 1D treatment.
    sno2_speed = rng.choice((3000, 4000, 5000))
    sno2_anneal = rng.choice((150, 160, 180))
    pvk_speed = rng.choice((4000, 5000, 6000))
    pvk_anneal = rng.choice((100, 120, 140))
    pvk_minutes = rng.choice((10, 15, 20, 30))
    antisolvent = rng.choice(("chlorobenzene", "anisole", "ethyl acetate"))
    one_d_speed = rng.choice((3000, 4000, 5000))
    one_d_anneal = rng.choice((70, 80, 100))
    gold = rng.choice((70, 80, 100))
    fabrication = {
        "sno2": (
            f"SnO2 nanoparticles were spin-coated on cleaned FTO glass at "
            f"{sno2_speed} rpm for 30 s and annealed at {sno2_anneal} °C for 30 min."
        ),
        "pvk": (
            f"The Cs0.05FA0.95PbI3 precursor was spin-coated at {pvk_speed} rpm, "
            f"{antisolvent} was dripped 10 s before the end, and the film was "
            f"annealed at {pvk_anneal} °C for {pvk_minutes} min."
        ),
        "one_d": (
            f"For the 1D/3D films, benzylammonium iodide (BzAI) in isopropanol "
            f"(2 mg/mL or 5 mg/mL) was spin-coated on the perovskite at {one_d_speed} rpm "
            f"and annealed at {one_d_anneal} °C for 5 min."
        ),
        "htl": "Spiro-OMeTAD was spin-coated at 4000 rpm for 30 s.",
        "gold": f"Finally, {gold} nm of Au was thermally evaporated.",
    }
    paper.paragraph(
        1,
        "Abstract",
        "This invented study is a demo and reports no real experiment.",
        "A thin one-dimensional (1D) benzylammonium lead iodide phase on top of a "
        "three-dimensional (3D) perovskite passivates surface defects.",
    )
    paper.paragraph(
        1,
        "Experimental",
        "Devices use the n-i-p stack FTO/SnO2/perovskite/Spiro-OMeTAD/Au.",
        *fabrication.values(),
    )

    # Champion cells: J-V metrics consistent with PCE = Voc * Jsc * FF.
    base_voc = rng.uniform(1.05, 1.10)
    base_jsc = rng.uniform(23.6, 24.8)
    base_ff = rng.uniform(74.0, 78.0)
    scan_rate = rng.choice((50, 100, 200))
    conditions = (
        f"J-V curves were measured under AM1.5G at 100 mW/cm2 with a scan rate of "
        f"{scan_rate} mV/s."
    )
    results: list[str] = [conditions]
    champions: dict[str, dict[str, Any]] = {}
    for family_id, label, _, gain in FAMILIES:
        reverse = {
            "Voc": base_voc + gain * rng.uniform(0.03, 0.05),
            "Jsc": base_jsc + gain * rng.uniform(0.1, 0.4),
            "FF": base_ff + gain * rng.uniform(2.0, 4.0),
        }
        loss = rng.uniform(0.92, 0.97) + gain * 0.03
        forward = {
            "Voc": reverse["Voc"] - rng.uniform(0.01, 0.03),
            "Jsc": reverse["Jsc"] - rng.uniform(0.0, 0.2),
            "FF": reverse["FF"] * loss,
        }
        sentences = {}
        for direction, metrics in (("reverse", reverse), ("forward", forward)):
            metrics["PCE"] = metrics["Voc"] * metrics["Jsc"] * metrics["FF"] / 100
            sentences[direction] = (
                f"In the {direction} scan, the champion {label} cell reached a Voc of "
                f"{metrics['Voc']:.3f} V, a Jsc of {metrics['Jsc']:.2f} mA/cm2, "
                f"an FF of {metrics['FF']:.1f}% and a PCE of {metrics['PCE']:.2f}%."
            )
        results.extend(sentences.values())
        champions[family_id] = {
            "label": label,
            "metrics": {"reverse": reverse, "forward": forward},
            "sentences": sentences,
        }
    paper.paragraph(2, "Photovoltaic performance", *results)

    statistics: dict[str, tuple[int, float, float, str]] = {}
    lines = []
    for family_id, label, _, _ in FAMILIES:
        best = champions[family_id]["metrics"]["reverse"]["PCE"]
        size = rng.choice((12, 16, 20, 24))
        mean = best - rng.uniform(0.6, 1.4)
        spread = rng.uniform(0.3, 0.7)
        line = (
            f"Over {size} {label} devices, the PCE averaged "
            f"{mean:.1f} ± {spread:.1f}% (standard deviation)."
        )
        statistics[family_id] = (size, mean, spread, line)
        lines.append(line)
    paper.paragraph(2, "Reproducibility", *lines)

    eqe = {
        family_id: champions[family_id]["metrics"]["reverse"]["Jsc"]
        - rng.uniform(0.3, 0.8)
        for family_id, *_ in FAMILIES
    }
    lifetime = {
        family_id: rng.uniform(250, 450) * (1 + 1.5 * gain)
        for family_id, _, _, gain in FAMILIES
    }
    eqe_sentence = (
        "Integrated from the EQE spectra, the Jsc values were "
        + ", ".join(
            f"{eqe[family_id]:.2f} mA/cm2 ({label})"
            for family_id, label, *_ in FAMILIES
        )
        + "."
    )
    lifetime_sentence = (
        "Excited at 405 nm, the average PL lifetime was "
        + ", ".join(
            f"{lifetime[family_id]:.0f} ns for {label}"
            for family_id, label, *_ in FAMILIES
        )
        + "."
    )
    xrd = "XRD of the treated films showed a new low-angle reflection of the 1D phase."
    paper.paragraph(2, "Characterization", eqe_sentence, lifetime_sentence, xrd)

    # Stability: maximum power point tracking and storage in humid air.
    mpp_hours = rng.choice((500, 800, 1000))
    mpp_temperature = rng.choice((45, 55, 65))
    retained = {
        "pristine": rng.uniform(60, 75),
        "one-d-low": rng.uniform(85, 95),
    }
    humidity = rng.choice((40, 50, 60))
    storage_days = rng.choice((30, 45, 60))
    stored = {
        "pristine": rng.uniform(55, 70),
        "one-d-low": rng.uniform(88, 97),
    }
    mpp = (
        f"Champion cells without encapsulation were tracked at the maximum power point under "
        f"1 sun in N2 at {mpp_temperature} °C for {mpp_hours} h."
    )
    mpp_results = (
        f"After {mpp_hours} h, the Pristine cell kept {retained['pristine']:.0f}% and "
        f"the 1D/3D (2 mg/mL) cell {retained['one-d-low']:.0f}% of its initial PCE."
    )
    storage = (
        f"Further unencapsulated devices were stored in the dark in air at "
        f"{humidity}% relative humidity."
    )
    storage_results = (
        f"After {storage_days} days, Pristine devices retained "
        f"{stored['pristine']:.0f}% and 1D/3D (2 mg/mL) devices "
        f"{stored['one-d-low']:.0f}% of their initial PCE."
    )
    paper.paragraph(3, "Stability", mpp, mpp_results, storage, storage_results)

    cite = paper.cite
    stack = paper.where[
        "Devices use the n-i-p stack FTO/SnO2/perovskite/Spiro-OMeTAD/Au."
    ]
    stack_cite = [
        {
            "block_id": stack,
            "quote": "Devices use the n-i-p stack FTO/SnO2/perovskite/Spiro-OMeTAD/Au.",
        }
    ]

    def layers(treated: bool) -> list[dict[str, Any]]:
        rows = [
            ("fto", "transparent_electrode", "FTO glass", stack_cite, []),
            ("sno2", "electron_transport_layer", "SnO2", cite(fabrication["sno2"]), []),
            (
                "perovskite",
                "absorber",
                "Cs0.05FA0.95PbI3",
                cite(fabrication["pvk"]),
                [],
            ),
        ]
        if treated:
            rows.append(
                (
                    "one-d",
                    "interlayer",
                    "1D benzylammonium lead iodide",
                    cite(fabrication["one_d"]),
                    [],
                )
            )
        rows += [
            (
                "spiro",
                "hole_transport_layer",
                "Spiro-OMeTAD",
                cite(fabrication["htl"]),
                [],
            ),
            (
                "au",
                "back_electrode",
                "Au",
                cite(fabrication["gold"]),
                [
                    _value(
                        "thickness", f"{gold} nm", gold, "nm", cite(fabrication["gold"])
                    )
                ],
            ),
        ]
        return [
            {
                "layer_id": layer_id,
                "sequence": index,
                "role": role,
                "material": material,
                "constituents": [],
                "reported_properties": properties,
                "evidence": evidence,
            }
            for index, (layer_id, role, material, evidence, properties) in enumerate(
                rows, start=1
            )
        ]

    def steps(family_id: str, concentration: int | None) -> list[dict[str, Any]]:
        sno2, pvk, one_d = (cite(fabrication[key]) for key in ("sno2", "pvk", "one_d"))
        rows = [
            ("spin coating", ["sno2"], ["SnO2 nanoparticles"], sno2,
             [("spin speed", f"{sno2_speed} rpm", sno2_speed, "rpm"),
              ("duration", "30 s", 30, "s")]),
            ("annealing", ["sno2"], [], sno2,
             [("temperature", f"{sno2_anneal} °C", sno2_anneal, "°C"),
              ("duration", "30 min", 30, "min")]),
            ("spin coating", ["perovskite"], ["Cs0.05FA0.95PbI3 precursor"], pvk,
             [("spin speed", f"{pvk_speed} rpm", pvk_speed, "rpm")]),
            ("antisolvent dripping", ["perovskite"], [antisolvent], pvk,
             [("time before end", "10 s", 10, "s")]),
            ("annealing", ["perovskite"], [], pvk,
             [("temperature", f"{pvk_anneal} °C", pvk_anneal, "°C"),
              ("duration", f"{pvk_minutes} min", pvk_minutes, "min")]),
        ]  # fmt: skip
        if concentration is not None:
            rows += [
                ("spin coating", ["one-d"], ["BzAI", "isopropanol"], one_d,
                 [("concentration", f"{concentration} mg/mL", concentration, "mg/mL"),
                  ("spin speed", f"{one_d_speed} rpm", one_d_speed, "rpm")]),
                ("annealing", ["one-d"], [], one_d,
                 [("temperature", f"{one_d_anneal} °C", one_d_anneal, "°C"),
                  ("duration", "5 min", 5, "min")]),
            ]  # fmt: skip
        rows += [
            ("spin coating", ["spiro"], ["Spiro-OMeTAD"], cite(fabrication["htl"]),
             [("spin speed", "4000 rpm", 4000, "rpm")]),
            ("thermal evaporation", ["au"], ["Au"], cite(fabrication["gold"]),
             [("thickness", f"{gold} nm", gold, "nm")]),
        ]  # fmt: skip
        return [
            {
                "step_id": f"{family_id}-step-{index}",
                "sequence": index,
                "operation": operation,
                "target_layer_ids": targets,
                "materials": materials,
                "conditions": [
                    _value(name, raw, number, unit, evidence)
                    for name, raw, number, unit in values
                ],
                "evidence": evidence,
            }
            for index, (operation, targets, materials, evidence, values) in enumerate(
                rows, start=1
            )
        ]

    families = [
        {
            "family_id": family_id,
            "label": label,
            "variant": None
            if concentration is None
            else f"BzAI treatment at {concentration} mg/mL",
            "architecture": "planar",
            "polarity": "n-i-p",
            "full_stack_raw": "FTO/SnO2/perovskite/Spiro-OMeTAD/Au",
            "layers": layers(concentration is not None),
            "absorbers": [],
            "processing_steps": steps(family_id, concentration),
            "evidence": stack_cite
            + ([] if concentration is None else cite(fabrication["one_d"])),
        }
        for family_id, label, concentration, _ in FAMILIES
    ]
    devices, observations = [], []
    for family_id, champion in champions.items():
        device_id = f"{family_id}-champion"
        devices.append(
            {
                "device_id": device_id,
                "family_id": family_id,
                "label": f"Champion {champion['label']} cell",
                "variant": None,
                "champion_status": "yes",
                "selection_basis": "champion",
                "reported_properties": [],
                "evidence": cite(champion["sentences"]["reverse"]),
            }
        )
        for direction, metrics in champion["metrics"].items():
            evidence = cite(champion["sentences"][direction])
            observations.append(
                {
                    "observation_id": f"{device_id}-{direction}",
                    "device_id": device_id,
                    "measurement_type": "jv_scan",
                    "scan_direction": direction,
                    "measurement_conditions": [
                        _value("spectrum", "AM1.5G", None, None, cite(conditions)),
                        _value(
                            "irradiance", "100 mW/cm2", 100, "mW/cm2", cite(conditions)
                        ),
                        _value(
                            "scan rate",
                            f"{scan_rate} mV/s",
                            scan_rate,
                            "mV/s",
                            cite(conditions),
                        ),
                    ],  # fmt: skip
                    "metrics": [
                        _value(
                            "Voc",
                            f"{metrics['Voc']:.3f} V",
                            round(metrics["Voc"], 3),
                            "V",
                            evidence,
                        ),
                        _value(
                            "Jsc",
                            f"{metrics['Jsc']:.2f} mA/cm2",
                            round(metrics["Jsc"], 2),
                            "mA/cm2",
                            evidence,
                        ),
                        _value(
                            "FF",
                            f"{metrics['FF']:.1f}%",
                            round(metrics["FF"], 1),
                            "%",
                            evidence,
                        ),
                        _value(
                            "PCE",
                            f"{metrics['PCE']:.2f}%",
                            round(metrics["PCE"], 2),
                            "%",
                            evidence,
                        ),
                    ],  # fmt: skip
                    "evidence": evidence,
                }
            )
    for family_id, label, concentration, _ in FAMILIES:
        device_id = f"{family_id}-champion"
        observations.append(
            {
                "observation_id": f"{device_id}-eqe",
                "device_id": device_id,
                "measurement_type": "eqe_integrated_current",
                "scan_direction": "not_applicable",
                "measurement_conditions": [],
                "metrics": [
                    _value(
                        "integrated Jsc",
                        f"{eqe[family_id]:.2f} mA/cm2",
                        round(eqe[family_id], 2),
                        "mA/cm2",
                        cite(eqe_sentence),
                    )
                ],
                "evidence": cite(eqe_sentence),
            }
        )
        metrics = [
            _value(
                "average PL lifetime",
                f"{lifetime[family_id]:.0f} ns",
                round(lifetime[family_id]),
                "ns",
                cite(lifetime_sentence),
            )
        ]
        if concentration is not None:
            metrics.append(
                _value(
                    "XRD",
                    "new low-angle reflection of the 1D phase",
                    None,
                    None,
                    cite(xrd),
                )
            )
        observations.append(
            {
                "observation_id": f"{device_id}-films",
                "device_id": device_id,
                "measurement_type": "other",
                "scan_direction": "not_applicable",
                "measurement_conditions": [
                    _value(
                        "excitation wavelength",
                        "405 nm",
                        405,
                        "nm",
                        cite(lifetime_sentence),
                    )
                ],
                "metrics": metrics,
                "evidence": cite(lifetime_sentence)
                + ([] if concentration is None else cite(xrd)),
            }
        )
    populations = [
        {
            "population_id": f"{family_id}-pce",
            "family_id": family_id,
            "label": f"{label} devices",
            "statistic_type": "mean",
            "sample_size": size,
            "subjects": [],
            "error_bar_type": "standard_deviation",
            "metrics": [
                _value(
                    "PCE",
                    f"{mean:.1f} ± {spread:.1f}%",
                    round(mean, 1),
                    "%",
                    cite(line),
                )
            ],
            "evidence": cite(line),
        }
        for (family_id, label, _, _), (size, mean, spread, line) in zip(
            FAMILIES, statistics.values()
        )
    ]

    def stability(test_id, family_id, device_id, conditions, checkpoint) -> dict:
        time, outcome, evidence = checkpoint
        return {
            "test_id": test_id,
            "family_id": family_id,
            "device_id": device_id,
            "specimen_label": f"{family_id} {test_id}",
            "link_status": "explicit_device_link"
            if device_id
            else "explicit_family_link",
            "conditions": conditions,
            "checkpoints": [
                {
                    "checkpoint_id": f"{test_id}-end",
                    "time": time,
                    "conditions": [],
                    "outcomes": [outcome],
                    "evidence": evidence,
                }
            ],
            "evidence": evidence,
        }

    tests = []
    for family_id, label in (
        ("pristine", "Pristine"),
        ("one-d-low", "1D/3D (2 mg/mL)"),
    ):
        tests.append(
            stability(
                f"mpp-{family_id}",
                family_id,
                f"{family_id}-champion",
                [
                    _value("illumination", "1 sun", 1, "sun", cite(mpp)),
                    _value("atmosphere", "N2", None, None, cite(mpp)),
                    _value(
                        "temperature",
                        f"{mpp_temperature} °C",
                        mpp_temperature,
                        "°C",
                        cite(mpp),
                    ),
                ],  # fmt: skip
                (
                    _value("time", f"{mpp_hours} h", mpp_hours, "h", cite(mpp_results)),
                    _value(
                        "retained PCE",
                        f"{retained[family_id]:.0f}%",
                        round(retained[family_id]),
                        "%",
                        cite(mpp_results),
                    ),
                    cite(mpp, mpp_results),
                ),
            )
        )
        tests.append(
            stability(
                f"storage-{family_id}",
                family_id,
                None,
                [
                    _value(
                        "relative humidity",
                        f"{humidity}%",
                        humidity,
                        "%",
                        cite(storage),
                    ),
                    _value("illumination", "dark", None, None, cite(storage)),
                    _value("atmosphere", "air", None, None, cite(storage)),
                ],  # fmt: skip
                (
                    _value(
                        "time",
                        f"{storage_days} days",
                        storage_days,
                        "days",
                        cite(storage_results),
                    ),
                    _value(
                        "retained PCE",
                        f"{stored[family_id]:.0f}%",
                        round(stored[family_id]),
                        "%",
                        cite(storage_results),
                    ),
                    cite(storage, storage_results),
                ),
            )
        )
    study = StudyExtraction.model_validate(
        {
            "paper": {"title": TITLE, "doi": None},
            "device_families": families,
            "individual_devices": devices,
            "performance_observations": observations,
            "population_statistics": populations,
            "stability_tests": tests,
            "unresolved_notes": [],
        }
    )
    return study, paper.blocks


def _mix_up_champions(study: dict, rng: random.Random) -> str:
    """Link the treated champion to the pristine family, as a model may do."""

    devices = study["individual_devices"]
    devices[1]["family_id"] = devices[0]["family_id"]
    return "linked a 1D/3D champion to the Pristine family"


def _scans(study: dict) -> list[dict]:
    return [
        o
        for o in study["performance_observations"]
        if o["measurement_type"] == "jv_scan"
    ]


def _misread_pce(study: dict, rng: random.Random) -> str:
    observation = rng.choice(_scans(study))
    pce = observation["metrics"][3]
    pce["value_number"] = round(pce["value_number"] + rng.choice((-0.4, 0.3, 0.5)), 2)
    pce["raw_value"] = f"{pce['value_number']:.2f}%"
    return f"misread the PCE of {observation['observation_id']}"


def _voc_in_millivolts(study: dict, rng: random.Random) -> str:
    observation = rng.choice(_scans(study))
    voc = observation["metrics"][0]
    voc["unit"] = "mV"
    voc["raw_value"] = f"{voc['value_number']:.3f} mV"
    return f"gave the Voc of {observation['observation_id']} in mV"


def _swap_scans(study: dict, rng: random.Random) -> str:
    observations = _scans(study)
    index = 2 * rng.randrange(len(observations) // 2)
    first, second = observations[index], observations[index + 1]
    first["metrics"], second["metrics"] = second["metrics"], first["metrics"]
    return f"swapped forward and reverse scan of {first['device_id']}"


def _drop_treatment_anneal(study: dict, rng: random.Random) -> str:
    family = rng.choice(study["device_families"][1:])
    family["processing_steps"] = [
        step
        for step in family["processing_steps"]
        if not (
            step["operation"] == "annealing" and step["target_layer_ids"] == ["one-d"]
        )
    ]
    return f"left out the 1D annealing step of {family['family_id']}"


def _wrong_anneal_temperature(study: dict, rng: random.Random) -> str:
    for family in study["device_families"]:
        step = family["processing_steps"][4]
        temperature = step["conditions"][0]
        temperature["value_number"] = temperature["value_number"] + 50
        temperature["raw_value"] = f"{temperature['value_number']:.0f} °C"
    return "took the perovskite annealing temperature 50 °C too high"


def _drop_population(study: dict, rng: random.Random) -> str:
    populations = study["population_statistics"]
    removed = populations.pop(rng.randrange(len(populations)))
    return f"missed the statistics of {removed['label']}"


def _wrong_sample_size(study: dict, rng: random.Random) -> str:
    population = rng.choice(study["population_statistics"])
    population["sample_size"] = population["sample_size"] + rng.choice((-4, 4, 8))
    return f"miscounted the devices of {population['label']}"


def _drop_storage_test(study: dict, rng: random.Random) -> str:
    tests = study["stability_tests"]
    removed = rng.choice(
        [test for test in tests if test["test_id"].startswith("storage")]
    )
    tests.remove(removed)
    return f"missed the storage test of {removed['family_id']}"


def _stability_on_wrong_family(study: dict, rng: random.Random) -> str:
    test = next(t for t in study["stability_tests"] if t["test_id"] == "mpp-one-d-low")
    test["family_id"] = "one-d-high"
    test["device_id"] = "one-d-high-champion"
    return "attributed the 1D/3D MPP tracking to the 5 mg/mL family"


def _lifetime_in_microseconds(study: dict, rng: random.Random) -> str:
    observation = rng.choice(
        [
            o
            for o in study["performance_observations"]
            if o["measurement_type"] == "other"
        ]
    )
    lifetime = observation["metrics"][0]
    lifetime["unit"] = "µs"
    lifetime["raw_value"] = f"{lifetime['value_number']:.0f} µs"
    return f"gave the PL lifetime of {observation['device_id']} in µs"


def _drop_xrd(study: dict, rng: random.Random) -> str:
    for observation in study["performance_observations"]:
        observation["metrics"] = [
            m for m in observation["metrics"] if m["name"] != "XRD"
        ]
    return "missed the XRD finding"


def _invent_condition(study: dict, rng: random.Random) -> str:
    test = rng.choice(study["stability_tests"])
    evidence = test["evidence"]
    test["conditions"].append(_value("temperature", "25 °C", 25, "°C", evidence))
    return f"added a temperature the paper never states to {test['test_id']}"


MISTAKES = (
    _mix_up_champions,
    _misread_pce,
    _voc_in_millivolts,
    _swap_scans,
    _drop_treatment_anneal,
    _wrong_anneal_temperature,
    _drop_population,
    _wrong_sample_size,
    _drop_storage_test,
    _stability_on_wrong_family,
    _invent_condition,
    _lifetime_in_microseconds,
    _drop_xrd,
)


def flawed_extraction(
    study: StudyExtraction, seed: int, mistakes: int = 6
) -> tuple[StudyExtraction, list[str]]:
    """Copy the truth with a seeded choice of typical extraction mistakes."""

    rng = random.Random(f"mistakes {seed}")
    data = copy.deepcopy(study.model_dump(mode="json"))
    made = [mistake(data, rng) for mistake in rng.sample(MISTAKES, mistakes)]
    return StudyExtraction.model_validate(data), made
