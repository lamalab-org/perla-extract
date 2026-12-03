"""Bridge reduced Perovskite DB records and rich extractions into Simon's sectioned-table viewer.

Both ``historical_database`` (``PerovskiteSolarCells``) and ``new_extractor``
(``StudyExtraction``) candidates are projected into the exact same 5-section
aligned-table ``StudyView`` format produced by ``review_workbench.study_overview.render_pair``:

- When comparing **two LLM pipelines** (both ``StudyExtraction``), both sides render
  their full rich extractions with clickable PDF citations.
- When comparing **historical Perovskite DB vs. an LLM pipeline**, both sides render
  from their blinded common ``PerovskiteSolarCells`` representation via
  ``reduced_cells_to_study_dict`` so neither side leaks origin via citation presence
  or schema-only fields while still benefiting from aligned sectioned tables.
"""

from __future__ import annotations

from typing import Any, Literal

from perla_extract.study_extraction.models import (
    AbsorberComponent,
    DeviceFamily,
    EvidenceBlock,
    EvidenceCitation,
    IndividualDevice,
    Layer,
    PaperMetadata,
    PerformanceObservation,
    PopulationStatistic,
    ProcessingStep,
    ReportedValue,
    StabilityCheckpoint,
    StabilityTest,
    StudyExtraction,
)
from review_workbench.study_overview import PaperInfo, render_pair

LayerRole = Literal[
    "substrate",
    "transparent_electrode",
    "hole_transport_layer",
    "electron_transport_layer",
    "absorber",
    "interlayer",
    "recombination_layer",
    "buffer_layer",
    "back_electrode",
    "encapsulation",
    "other",
    "not_reported",
]

Polarity = Literal["n-i-p", "p-i-n", "tandem", "other", "not_reported"]

_FUNCTIONALITY_MAP: dict[str, LayerRole] = {
    "substrate": "substrate",
    "hole-transport": "hole_transport_layer",
    "hole_transport": "hole_transport_layer",
    "hole_transport_layer": "hole_transport_layer",
    "electron-transport": "electron_transport_layer",
    "electron_transport": "electron_transport_layer",
    "electron_transport_layer": "electron_transport_layer",
    "absorber": "absorber",
    "contact": "back_electrode",
    "back_contact": "back_electrode",
    "back_electrode": "back_electrode",
    "other": "other",
}

_POLARITY_MAP: dict[str, Polarity] = {
    "nip": "n-i-p",
    "n-i-p": "n-i-p",
    "pin": "p-i-n",
    "p-i-n": "p-i-n",
    "mesoporous": "n-i-p",
    "tandem": "tandem",
    "other": "other",
}

# A single space satisfies EvidenceCitation's min_length=1 constraint while
# study_overview._Writer.cite compacts it to "" and emits zero references.
_SILENT_EVIDENCE = [EvidenceCitation(block_id="common-projection", quote=" ")]


def _rv(
    name: str,
    value: Any,
    unit: str | None = None,
    *,
    raw: str | None = None,
) -> ReportedValue | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    val_num: float | None = None
    if isinstance(value, (int, float)):
        val_num = float(value)
        raw_str = raw or (f"{value:g} {unit}".strip() if unit else f"{value:g}")
    else:
        val_text = str(value).strip()
        if not val_text:
            return None
        raw_str = raw or (f"{val_text} {unit}".strip() if unit else val_text)
    clean_unit = str(unit).strip()[:120] if unit else None
    return ReportedValue(
        name=name[:500],
        raw_value=raw_str[:800],
        value_number=val_num,
        unit=clean_unit or None,
        evidence=_SILENT_EVIDENCE,
    )


def _extract_value_unit(
    node: Any, name: str, default_unit: str | None = None
) -> ReportedValue | None:
    if isinstance(node, dict):
        val = node.get("value")
        unit = node.get("unit") or default_unit
        if val is None:
            return None
        return _rv(name, val, str(unit) if unit else None)
    return _rv(name, node, default_unit)


def _layer_list(
    cell: dict[str, Any], family_idx: int
) -> tuple[list[Layer], list[ProcessingStep]]:
    """Convert flat reduced-schema layers into StudyExtraction Layer & ProcessingStep lists."""

    layers: list[Layer] = []
    steps: list[ProcessingStep] = []
    seq = 1
    step_seq = 1

    def _add_layer(raw_layer: Any, default_role: LayerRole) -> str | None:
        nonlocal seq, step_seq
        if isinstance(raw_layer, str):
            material = raw_layer.strip()
            thickness_val = None
            depositions: list[Any] = []
            role: LayerRole = default_role
            treatment = None
        elif isinstance(raw_layer, dict):
            material = str(raw_layer.get("name") or "").strip()
            thickness_val = raw_layer.get("thickness")
            depositions = list(raw_layer.get("deposition") or [])
            func_raw = str(raw_layer.get("functionality") or "").strip().casefold()
            role = _FUNCTIONALITY_MAP.get(func_raw, default_role)
            treatment = raw_layer.get("additional_treatment")
        else:
            return None
        if not material:
            return None
        layer_id = f"f{family_idx}-l{seq}"
        props: list[ReportedValue] = []
        thick = _extract_value_unit(thickness_val, "thickness", "nm")
        if thick is not None:
            props.append(thick)
        if isinstance(treatment, str) and treatment.strip():
            tr_rv = _rv("treatment", treatment.strip())
            if tr_rv is not None:
                props.append(tr_rv)
        layers.append(
            Layer(
                layer_id=layer_id,
                sequence=seq,
                role=role,
                material=material[:500],
                reported_properties=props[:40],
                evidence=_SILENT_EVIDENCE,
            )
        )
        seq += 1

        for dep in depositions:
            if not isinstance(dep, dict):
                continue
            method = str(dep.get("method") or "deposition").strip()[:500]
            conditions: list[ReportedValue] = []
            for key, label, unit in (
                ("temperature", "temperature", "°C"),
                ("duration", "duration", "min"),
            ):
                item = _extract_value_unit(dep.get(key), label, unit)
                if item is not None:
                    conditions.append(item)
            atm = dep.get("atmosphere")
            if isinstance(atm, str) and atm.strip():
                atm_rv = _rv("atmosphere", atm.strip())
                if atm_rv is not None:
                    conditions.append(atm_rv)
            materials_used: list[str] = []
            antisolvent = dep.get("antisolvent")
            if isinstance(antisolvent, str) and antisolvent.strip():
                materials_used.append(antisolvent.strip()[:500])
            solution = dep.get("solution")
            if isinstance(solution, dict):
                for key in ("solvents", "solutes"):
                    for item in solution.get(key) or []:
                        if isinstance(item, dict) and item.get("name"):
                            materials_used.append(str(item["name"]).strip()[:500])
                        elif isinstance(item, str) and item.strip():
                            materials_used.append(item.strip()[:500])
                vol = _extract_value_unit(solution.get("volume"), "volume", "µL")
                if vol is not None:
                    conditions.append(vol)
            steps.append(
                ProcessingStep(
                    step_id=f"f{family_idx}-s{step_seq}",
                    sequence=step_seq,
                    operation=method,
                    target_layer_ids=[layer_id],
                    materials=materials_used[:30],
                    conditions=conditions[:50],
                    evidence=_SILENT_EVIDENCE,
                )
            )
            step_seq += 1
        return layer_id

    # Canonical PerovskiteSolarCell.layers list
    if isinstance(cell.get("layers"), list) and cell["layers"]:
        for item in cell["layers"]:
            _add_layer(item, "other")
    else:
        # Fallback for older split-by-role reduced dicts
        for item in cell.get("substrate") or []:
            _add_layer(item, "substrate")
        arch = str(cell.get("device_architecture") or "").casefold()
        is_pin = "pin" in arch or "p-i-n" in arch or "inverted" in arch
        first_pair: tuple[str, LayerRole] = (
            ("hole_transport_layer", "hole_transport_layer")
            if is_pin
            else ("electron_transport_layer", "electron_transport_layer")
        )
        second_pair: tuple[str, LayerRole] = (
            ("electron_transport_layer", "electron_transport_layer")
            if is_pin
            else ("hole_transport_layer", "hole_transport_layer")
        )
        for item in cell.get(first_pair[0]) or []:
            _add_layer(item, first_pair[1])
        comp = cell.get("perovskite_composition") or {}
        formula = (
            str(comp.get("formula") or "").strip() if isinstance(comp, dict) else ""
        )
        if formula:
            abs_dep = cell.get("perovskite_deposition") or []
            _add_layer(
                {
                    "name": formula,
                    "thickness": cell.get("perovskite_thickness"),
                    "deposition": abs_dep if isinstance(abs_dep, list) else [],
                },
                "absorber",
            )
        for item in cell.get(second_pair[0]) or []:
            _add_layer(item, second_pair[1])
        for item in cell.get("back_contact") or []:
            _add_layer(item, "back_electrode")

    return layers[:60], steps[:150]


def reduced_cells_to_study_dict(
    payload: dict[str, Any], *, title: str | None = None
) -> dict[str, Any]:
    """Convert a blinded ``PerovskiteSolarCells`` dict into validated ``StudyExtraction`` shape.

    Preserves composition, stack layers, deposition steps, J–V performance metrics,
    active area, aggregation type, and stability metrics while keeping all IDs neutral
    and rendered citations empty so historical and reduced LLM payloads render identically.
    """

    cells = [c for c in (payload.get("cells") or []) if isinstance(c, dict)]
    families: list[DeviceFamily] = []
    devices: list[IndividualDevice] = []
    observations: list[PerformanceObservation] = []
    populations: list[PopulationStatistic] = []
    stability_tests: list[StabilityTest] = []

    for idx, cell in enumerate(cells, 1):
        comp = cell.get("perovskite_composition") or {}
        formula = (
            str(comp.get("formula") or "").strip()
            if isinstance(comp, dict)
            else ""
        )
        label = (formula or f"Device {idx}")[:500]
        arch_raw = str(cell.get("device_architecture") or "").strip()
        polarity: Polarity = _POLARITY_MAP.get(arch_raw.casefold(), "not_reported")
        layers, steps = _layer_list(cell, idx)
        stack_str = (
            " / ".join(layer.material for layer in layers)[:1600] if layers else None
        )

        absorber_props: list[ReportedValue] = []
        if isinstance(comp, dict):
            bg = _extract_value_unit(comp.get("bandgap"), "bandgap", "eV")
            if bg is not None:
                absorber_props.append(bg)
            for key, prop_name in (
                ("dimensionality", "dimensionality"),
                ("sample_type", "sample type"),
            ):
                val = comp.get(key)
                if isinstance(val, str) and val.strip():
                    item = _rv(prop_name, val.strip())
                    if item is not None:
                        absorber_props.append(item)

        absorber_layer = next(
            (layer for layer in layers if layer.role == "absorber"), None
        )
        absorbers: list[AbsorberComponent] = []
        if formula or absorber_props:
            absorbers.append(
                AbsorberComponent(
                    absorber_id=f"fam-{idx}-abs-1",
                    layer_id=absorber_layer.layer_id if absorber_layer else None,
                    label=label,
                    formula=_rv("formula", formula) if formula else None,
                    properties=absorber_props[:60],
                    constituents=[],
                    evidence=_SILENT_EVIDENCE,
                )
            )

        family_id = f"fam-{idx}"
        device_id = f"dev-{idx}"
        families.append(
            DeviceFamily(
                family_id=family_id,
                label=label,
                variant=arch_raw[:500] or None,
                architecture=arch_raw[:800] or None,
                polarity=polarity,
                full_stack_raw=stack_str,
                layers=layers,
                absorbers=absorbers,
                processing_steps=steps,
                evidence=_SILENT_EVIDENCE,
            )
        )

        dev_props: list[ReportedValue] = []
        area = _extract_value_unit(cell.get("active_area"), "active area", "cm^2")
        if area is not None:
            dev_props.append(area)
        if cell.get("encapsulated") is True:
            enc_rv = _rv("encapsulation", "encapsulated")
            if enc_rv is not None:
                dev_props.append(enc_rv)
        elif cell.get("encapsulated") is False:
            enc_rv = _rv("encapsulation", "unencapsulated")
            if enc_rv is not None:
                dev_props.append(enc_rv)

        agg = str(cell.get("performance_aggregation") or "").strip().casefold()
        is_champion = agg == "champion"
        devices.append(
            IndividualDevice(
                device_id=device_id,
                family_id=family_id,
                label=label,
                variant=None,
                champion_status="yes" if is_champion else "not_reported",
                selection_basis="champion" if is_champion else "not_reported",
                reported_properties=dev_props[:60],
                evidence=_SILENT_EVIDENCE,
            )
        )

        metrics: list[ReportedValue] = []
        for field_key, metric_name, default_unit in (
            ("pce", "PCE", "%"),
            ("voc", "Voc", "V"),
            ("jsc", "Jsc", "mA cm^-2"),
            ("ff", "FF", "%"),
        ):
            m = _extract_value_unit(cell.get(field_key), metric_name, default_unit)
            if m is not None:
                metrics.append(m)

        meas_conditions: list[ReportedValue] = []
        light_src = cell.get("light_source")
        if isinstance(light_src, dict):
            irrad = _extract_value_unit(
                light_src.get("light_intensity"), "irradiance", "mW cm^-2"
            )
            if irrad is not None:
                meas_conditions.append(irrad)
            ls_type = light_src.get("type")
            if isinstance(ls_type, str) and ls_type.strip():
                ls_rv = _rv("light source", ls_type.strip())
                if ls_rv is not None:
                    meas_conditions.append(ls_rv)
        else:
            irrad = _extract_value_unit(
                cell.get("light_intensity"), "irradiance", "mW cm^-2"
            )
            if irrad is not None:
                meas_conditions.append(irrad)

        if metrics:
            if agg in {"mean", "median", "distribution"} or (
                not agg and cell.get("averaged_quantities") is True
            ):
                stat_type: Literal[
                    "mean", "median", "distribution", "not_reported"
                ] = (
                    "median"
                    if agg == "median"
                    else "distribution"
                    if agg == "distribution"
                    else "mean"
                )
                n_dev = cell.get("number_devices")
                sample_size = (
                    int(n_dev) if isinstance(n_dev, int) and n_dev >= 1 else None
                )
                populations.append(
                    PopulationStatistic(
                        population_id=f"pop-{idx}",
                        family_id=family_id,
                        label=label,
                        statistic_type=stat_type,
                        sample_size=sample_size,
                        measurement_type="jv_scan",
                        scan_direction="not_reported",
                        measurement_conditions=meas_conditions[:40],
                        metrics=metrics[:40],
                        evidence=_SILENT_EVIDENCE,
                    )
                )
            else:
                meas_type: Literal["jv_scan", "stabilized_power_output"] = (
                    "stabilized_power_output" if agg == "stabilized" else "jv_scan"
                )
                observations.append(
                    PerformanceObservation(
                        observation_id=f"obs-{idx}",
                        device_id=device_id,
                        measurement_type=meas_type,
                        scan_direction="not_reported",
                        measurement_conditions=meas_conditions[:40],
                        metrics=metrics[:40],
                        evidence=_SILENT_EVIDENCE,
                    )
                )

        stab = cell.get("stability")
        if isinstance(stab, dict) and any(v is not None for v in stab.values()):
            s_conds: list[ReportedValue] = []
            s_outcomes: list[ReportedValue] = []
            for key, cond_label, unit in (
                ("temperature", "temperature", "°C"),
                ("humidity", "relative humidity", "%"),
                ("relative_humidity", "relative humidity", "%"),
                ("light_intensity", "irradiance", "mW cm^-2"),
            ):
                c = _extract_value_unit(stab.get(key), cond_label, unit)
                if c is not None:
                    s_conds.append(c)
            bias = stab.get("potential_bias")
            if isinstance(bias, str) and bias.strip():
                b_rv = _rv("bias", bias.strip())
                if b_rv is not None:
                    s_conds.append(b_rv)

            duration_rv = _extract_value_unit(stab.get("time"), "duration", "h")
            for key, out_label, unit in (
                ("PCE_T80", "T80", "h"),
                ("PCE_at_the_start_of_the_experiment", "initial PCE", "%"),
                ("PCE_after_1000_hours", "PCE after 1000 h", "%"),
                ("PCE_after_1000_h", "PCE after 1000 h", "%"),
                ("PCE_at_the_end_of_experiment", "final PCE", "%"),
                ("PCE_end_of_experiment", "final PCE", "%"),
                ("PCE_retention", "PCE retention", "%"),
            ):
                o = _extract_value_unit(stab.get(key), out_label, unit)
                if o is not None:
                    s_outcomes.append(o)

            if not s_outcomes and duration_rv is not None:
                s_outcomes.append(duration_rv)
                duration_rv = None

            if s_outcomes:
                stability_tests.append(
                    StabilityTest(
                        test_id=f"stab-{idx}",
                        family_id=family_id,
                        device_id=device_id,
                        specimen_label=label,
                        link_status="explicit_device_link",
                        conditions=s_conds[:60],
                        checkpoints=[
                            StabilityCheckpoint(
                                checkpoint_id=f"stab-{idx}-cp-1",
                                time=duration_rv,
                                conditions=[],
                                outcomes=s_outcomes[:40],
                                evidence=_SILENT_EVIDENCE,
                            )
                        ],
                        evidence=_SILENT_EVIDENCE,
                    )
                )

    study = StudyExtraction(
        paper=PaperMetadata(title=title, doi=None),
        device_families=families,
        individual_devices=devices,
        performance_observations=observations,
        population_statistics=populations,
        stability_tests=stability_tests,
        unresolved_notes=[],
    )
    return study.model_dump(mode="json")


def render_comparison_overview(
    *,
    left_origin: str,
    left_common: dict[str, Any],
    left_native: dict[str, Any],
    right_origin: str,
    right_common: dict[str, Any],
    right_native: dict[str, Any],
    blocks: list[EvidenceBlock] | None = None,
    title: str | None = None,
    doi: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Render two blinded A/B candidates jointly into Simon's 5-section aligned-table views.

    When both candidates are rich ``StudyExtraction`` outputs (model-vs-model), both
    render with full richness and clickable PDF citations. When one side is a historical
    ``PerovskiteSolarCells`` database record, both sides render from their blinded common
    representation so citation presence or schema-only fields never leak origin.
    """

    both_rich = left_origin == "new_extractor" and right_origin == "new_extractor"
    if both_rich:
        first_study: dict[str, Any] = left_native
        second_study: dict[str, Any] = right_native
        ev_blocks = list(blocks or [])
    else:
        first_study = reduced_cells_to_study_dict(left_common)
        second_study = reduced_cells_to_study_dict(right_common)
        ev_blocks = []

    paper_info = PaperInfo(title=title, doi=doi)
    view_a, view_b = render_pair(
        first_study,
        ev_blocks,
        second_study,
        ev_blocks,
        paper=paper_info,
    )
    return view_a.model_dump(mode="json"), view_b.model_dump(mode="json")
