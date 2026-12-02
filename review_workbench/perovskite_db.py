"""Fetch human-curated records from the NOMAD Perovskite Solar Cells Database.

Maps records from the historical Perovskite Database (Jacobsson et al.,
``10.1038/s41560-021-00941-3``, hosted on NOMAD) into the ``PerovskiteSolarCells``
reduced JSON schema consumed by ``review_workbench.expert_comparison`` and
``review_workbench.prepare_ab_study``.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import cyclopts

from perla_extract.pydantic_model_reduced import PerovskiteSolarCells
from perla_extract.study_extraction.configuration import tomllib

NOMAD_ENTRIES_API = "https://nomad-lab.eu/prod/v1/api/v1/entries"

_UNKNOWN_VALUES = {"", "unknown", "nan", "none", "n/a", "-", "null"}
_ARCH_MAP = {
    "nip": "nip",
    "n-i-p": "nip",
    "pin": "pin",
    "p-i-n": "pin",
    "back contacted": "Back contacted",
    "front contacted": "Front contacted",
    "other": "Other",
}
_ATMOSPHERE_MAP = {
    "ambient air": "Ambient air",
    "dry air": "Dry air",
    "air": "Air",
    "n2": "N2",
    "nitrogen": "N2",
    "ar": "Ar",
    "argon": "Ar",
    "he": "He",
    "h2": "H2",
    "vacuum": "Vacuum",
}
_BIAS_MAP = {
    "open circuit": "Open circuit",
    "mppt": "MPPT",
    "max power point": "MPPT",
    "constant potential": "Constant potential",
    "constant current": "Constant current",
    "constant resistance": "Constant resistance",
}
_LIGHT_TYPE_MAP = {
    "am 1.5": "AM 1.5G",
    "am 1.5g": "AM 1.5G",
    "am 1.5d": "AM 1.5D",
    "am 0": "AM 0",
    "monochromatic": "Monochromatic",
    "white led": "White LED",
    "outdoor": "Outdoor",
}


def doi_slug(doi: str) -> str:
    """Convert a DOI string to the repo's filename-safe slug."""

    cleaned = (
        doi.strip()
        .removeprefix("https://doi.org/")
        .removeprefix("http://dx.doi.org/")
        .removeprefix("doi:")
    )
    return cleaned.replace("/", "--")


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text.casefold() in _UNKNOWN_VALUES:
        return None
    return text


def _clean_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    text = _clean_str(value)
    if text is None:
        return None
    # Handle semicolon-separated range like "25.0; 25.0" or single numbers
    parts = [p.strip() for p in re.split(r"[;|]", text) if p.strip()]
    nums: list[float] = []
    for part in parts:
        try:
            num = float(part)
            if math.isfinite(num):
                nums.append(num)
        except ValueError:
            continue
    if not nums:
        return None
    return round(sum(nums) / len(nums), 4)


def _split_pipe(value: Any) -> list[str | None]:
    text = _clean_str(value)
    if text is None:
        return []
    return [_clean_str(part) for part in text.split("|")]


def _map_atmosphere(value: Any) -> str | None:
    text = _clean_str(value)
    if text is None:
        return None
    mapped = _ATMOSPHERE_MAP.get(text.casefold())
    return mapped or "Other"


def _pick_first_float(mapping: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        val = _clean_float(mapping.get(key))
        if val is not None:
            return val
    return None


def _build_layers_from_section(
    section: dict[str, Any],
    functionality: str,
    *,
    thickness_key: str = "thickness",
) -> list[dict[str, Any]]:
    names = _split_pipe(section.get("stack_sequence"))
    if not names:
        return []
    thicknesses = _split_pipe(section.get(thickness_key))
    procedures = _split_pipe(section.get("deposition_procedure"))
    additives = _split_pipe(section.get("additives_compounds"))
    anneal_temps = _split_pipe(section.get("deposition_thermal_annealing_temperature"))
    anneal_times = _split_pipe(section.get("deposition_thermal_annealing_time"))
    atmospheres = _split_pipe(section.get("deposition_synthesis_atmosphere"))
    solvents_raw = _split_pipe(section.get("deposition_solvents"))

    layers: list[dict[str, Any]] = []
    for idx, name in enumerate(names):
        if not name:
            continue
        layer: dict[str, Any] = {
            "name": name,
            "functionality": functionality,
        }
        thick = _clean_float(thicknesses[idx]) if idx < len(thicknesses) else None
        if thick is not None and thick > 0:
            layer["thickness"] = {"value": thick, "unit": "nm"}
        add = additives[idx] if idx < len(additives) else None
        if add:
            layer["additional_treatment"] = f"Additives: {add}"

        proc = procedures[idx] if idx < len(procedures) else None
        temp = _clean_float(anneal_temps[idx]) if idx < len(anneal_temps) else None
        dur = _clean_float(anneal_times[idx]) if idx < len(anneal_times) else None
        atm = _map_atmosphere(atmospheres[idx]) if idx < len(atmospheres) else None
        solv_text = solvents_raw[idx] if idx < len(solvents_raw) else None
        if any(x is not None for x in (proc, temp, dur, atm, solv_text)):
            step: dict[str, Any] = {
                "method": proc,
                "atmosphere": atm,
            }
            if temp is not None:
                step["temperature"] = {"value": temp, "unit": "°C"}
            if dur is not None and dur > 0:
                step["duration"] = {"value": dur, "unit": "min"}
            if solv_text:
                solv_names = [_clean_str(s) for s in re.split(r"[;,]", solv_text)]
                solvents = [{"name": s} for s in solv_names if s]
                if solvents:
                    step["solution"] = {"solvents": solvents}
            layer["deposition"] = [step]
        layers.append(layer)
    return layers


def _build_absorber_layer(
    perovskite: dict[str, Any], deposition: dict[str, Any]
) -> dict[str, Any]:
    formula = _clean_str(perovskite.get("composition_long_form")) or _clean_str(
        perovskite.get("composition_short_form")
    )
    layer: dict[str, Any] = {
        "name": formula or "Perovskite",
        "functionality": "Absorber",
    }
    thick = _clean_float(perovskite.get("thickness"))
    if thick is not None and thick > 0:
        layer["thickness"] = {"value": thick, "unit": "nm"}

    treatments: list[str] = []
    add = _clean_str(perovskite.get("additives_compounds"))
    if add:
        treatments.append(f"Additives: {add}")
    excess = _clean_str(perovskite.get("composition_compounds_in_excess"))
    if excess:
        treatments.append(f"Excess: {excess}")
    if treatments:
        layer["additional_treatment"] = "; ".join(treatments)

    proc = _clean_str(deposition.get("procedure"))
    atm = _map_atmosphere(deposition.get("synthesis_atmosphere"))
    antisolvent = _clean_str(deposition.get("quenching_media"))
    anneal_temp = _clean_float(deposition.get("thermal_annealing_temperature"))
    anneal_time = _clean_float(deposition.get("thermal_annealing_time"))
    solv_raw = _clean_str(deposition.get("solvents"))
    ratios_raw = _clean_str(deposition.get("solvents_mixing_ratios"))

    solvents: list[dict[str, Any]] = []
    if solv_raw:
        names = [s.strip() for s in re.split(r"[;|,]", solv_raw) if _clean_str(s)]
        ratio_vals: list[float | None] = []
        if ratios_raw:
            ratio_vals = [_clean_float(r) for r in re.split(r"[;|:,]", ratios_raw)]
        total_ratio = sum(r for r in ratio_vals if r is not None and r > 0)
        for idx, sname in enumerate(names):
            entry: dict[str, Any] = {"name": sname}
            if idx < len(ratio_vals) and ratio_vals[idx] is not None and total_ratio > 0:
                entry["volume_fraction"] = round(ratio_vals[idx] / total_ratio, 4)
            solvents.append(entry)

    if any(x is not None for x in (proc, atm, antisolvent, anneal_temp, anneal_time)) or solvents:
        step: dict[str, Any] = {
            "method": proc,
            "atmosphere": atm,
        }
        if antisolvent:
            step["antisolvent"] = antisolvent
        if anneal_temp is not None:
            step["temperature"] = {"value": anneal_temp, "unit": "°C"}
        if anneal_time is not None and anneal_time > 0:
            step["duration"] = {"value": anneal_time, "unit": "min"}
        if solvents:
            step["solution"] = {"solvents": solvents}
        layer["deposition"] = [step]

    return layer


def _build_composition(perovskite: dict[str, Any]) -> dict[str, Any] | None:
    formula = _clean_str(perovskite.get("composition_long_form")) or _clean_str(
        perovskite.get("composition_short_form")
    )
    comp: dict[str, Any] = {}
    if formula:
        comp["formula"] = formula

    if perovskite.get("single_crystal") is True:
        comp["sample_type"] = "Single crystal"
    elif formula:
        comp["sample_type"] = "Polycrystalline film"

    if perovskite.get("dimension_2D3D_mixture") or perovskite.get("dimension_3D_with_2D_capping_layer"):
        comp["dimensionality"] = "2D/3D"
    elif perovskite.get("dimension_2D"):
        comp["dimensionality"] = "2D"
    elif perovskite.get("dimension_0D"):
        comp["dimensionality"] = "0D"
    elif perovskite.get("dimension_3D"):
        comp["dimensionality"] = "3D"

    bg = _clean_float(perovskite.get("band_gap"))
    if bg is not None and 0.5 <= bg <= 4.0:
        comp["bandgap"] = {"value": bg, "unit": "eV"}

    a_ions: list[dict[str, Any]] = []
    b_ions: list[dict[str, Any]] = []
    x_ions: list[dict[str, Any]] = []
    for ion in perovskite.get("ions") or []:
        if not isinstance(ion, dict):
            continue
        abbr = _clean_str(ion.get("name"))
        if not abbr:
            continue
        mapped_ion: dict[str, Any] = {"abbreviation": abbr}
        common = _clean_str(ion.get("iupac_name"))
        if common:
            mapped_ion["common_name"] = common
        mf = _clean_str(ion.get("molecular_formula"))
        if mf:
            mapped_ion["molecular_formula"] = mf
        coeff = ion.get("coefficients")
        if coeff is not None and str(coeff).strip():
            mapped_ion["coefficient"] = str(coeff).strip()
        site = str(ion.get("ion_type") or "").upper()
        if site == "A":
            a_ions.append(mapped_ion)
        elif site == "B":
            b_ions.append(mapped_ion)
        elif site in {"C", "X"}:
            x_ions.append(mapped_ion)
    if a_ions:
        comp["a_ions"] = a_ions
    if b_ions:
        comp["b_ions"] = b_ions
    if x_ions:
        comp["x_ions"] = x_ions

    add = _clean_str(perovskite.get("additives_compounds"))
    if add:
        comp["additives"] = {"abbreviation": add}

    return comp or None


def _build_stability(stability: dict[str, Any]) -> dict[str, Any] | None:
    if not stability.get("measured"):
        return None
    out: dict[str, Any] = {
        "PCE_at_the_start_of_the_experiment": None,
        "PCE_after_1000_hours": None,
        "PCE_at_the_end_of_experiment": None,
    }
    exposure = _clean_float(stability.get("time_total_exposure"))
    if exposure is not None and exposure > 0:
        out["time"] = {"value": exposure, "unit": "h"}
    t80 = _clean_float(stability.get("PCE_T80"))
    if t80 is not None and t80 > 0:
        out["PCE_T80"] = {"value": t80, "unit": "h"}
    pce_init = _clean_float(stability.get("PCE_initial_value"))
    if pce_init is not None and 0 <= pce_init <= 40:
        out["PCE_at_the_start_of_the_experiment"] = {"value": pce_init, "unit": "%"}

    # In the historic Perovskite DB, PCE_end_of_experiment and PCE_after_1000_hours
    # are stored as percentage of initial PCE (0-100). Convert to absolute PCE when
    # initial PCE is present so values satisfy PerovskiteSolarCell.PCE (<= 40%).
    pce_end_pct = _clean_float(stability.get("PCE_end_of_experiment"))
    if pce_end_pct is not None and pce_end_pct >= 0:
        if pce_init is not None and 0 < pce_init <= 40:
            abs_end = round(pce_init * pce_end_pct / 100.0, 2)
            if 0 <= abs_end <= 40:
                out["PCE_at_the_end_of_experiment"] = {"value": abs_end, "unit": "%"}
        elif pce_end_pct <= 40:
            out["PCE_at_the_end_of_experiment"] = {"value": pce_end_pct, "unit": "%"}

    pce_1000_pct = _clean_float(stability.get("PCE_after_1000_hours"))
    if pce_1000_pct is not None and pce_1000_pct >= 0:
        if pce_init is not None and 0 < pce_init <= 40:
            abs_1000 = round(pce_init * pce_1000_pct / 100.0, 2)
            if 0 <= abs_1000 <= 40:
                out["PCE_after_1000_hours"] = {"value": abs_1000, "unit": "%"}
        elif pce_1000_pct <= 40:
            out["PCE_after_1000_hours"] = {"value": pce_1000_pct, "unit": "%"}

    light_int = _clean_float(stability.get("light_intensity"))
    if light_int is not None and light_int >= 0:
        out["light_intensity"] = {"value": light_int, "unit": "mW cm^-2"}
    rh = _clean_float(stability.get("relative_humidity_average_value"))
    if rh is None:
        rh = _clean_float(stability.get("relative_humidity_range"))
    if rh is not None and 0 <= rh <= 100:
        out["humidity"] = {"value": rh, "unit": "%"}
    temp = _clean_float(stability.get("temperature_range"))
    if temp is not None:
        out["temperature"] = {"value": temp, "unit": "°C"}
    bias = _clean_str(stability.get("potential_bias_load_condition"))
    if bias:
        mapped_bias = _BIAS_MAP.get(bias.casefold())
        if mapped_bias:
            out["potential_bias"] = mapped_bias

    has_any = any(v is not None for v in out.values())
    return out if has_any else None


def nomad_archive_to_cell(archive_data: dict[str, Any]) -> dict[str, Any]:
    """Convert one NOMAD PerovskiteSolarCell archive ``data`` dict into a reduced cell."""

    cell_sec = archive_data.get("cell") or {}
    jv = archive_data.get("jv") or {}
    perov = archive_data.get("perovskite") or {}
    perov_dep = archive_data.get("perovskite_deposition") or {}
    enc = archive_data.get("encapsulation") or {}
    stab = archive_data.get("stability") or {}
    substrate = archive_data.get("substrate") or {}
    etl = archive_data.get("etl") or {}
    htl = archive_data.get("htl") or {}
    backcontact = archive_data.get("backcontact") or {}

    raw_arch = _clean_str(cell_sec.get("architecture"))
    arch = _ARCH_MAP.get(raw_arch.casefold()) if raw_arch else None

    row: dict[str, Any] = {}
    comp = _build_composition(perov)
    if comp:
        row["perovskite_composition"] = comp
    if arch:
        row["device_architecture"] = arch

    pce = _pick_first_float(jv, "default_PCE", "reverse_scan_PCE", "forward_scan_PCE")
    if pce is not None and 0 <= pce <= 40:
        row["pce"] = {"value": round(pce, 3), "unit": "%"}

    jsc = _pick_first_float(jv, "default_Jsc", "reverse_scan_Jsc", "forward_scan_Jsc")
    if jsc is not None and jsc >= 0:
        row["jsc"] = {"value": round(jsc, 3), "unit": "mA cm^-2"}

    voc = _pick_first_float(jv, "default_Voc", "reverse_scan_Voc", "forward_scan_Voc")
    if voc is not None and 0 <= voc <= 1.5:
        row["voc"] = {"value": round(voc, 4), "unit": "V"}

    ff = _pick_first_float(jv, "default_FF", "reverse_scan_FF", "forward_scan_FF")
    if ff is not None and ff >= 0:
        ff_pct = ff * 100.0 if ff <= 1.0 else ff
        if 0 <= ff_pct <= 100:
            row["ff"] = {"value": round(ff_pct, 2)}

    avg_n = jv.get("average_over_n_number_of_cells")
    if isinstance(avg_n, int) and avg_n > 1:
        row["number_devices"] = avg_n
        row["averaged_quantities"] = True
        row["performance_aggregation"] = "mean"
    elif str(jv.get("default_PCE_scan_direction") or "").casefold() == "stabilised":
        row["performance_aggregation"] = "stabilized"

    area = _clean_float(cell_sec.get("area_measured"))
    if area is not None and area > 0:
        row["active_area"] = {"value": area, "unit": "cm^2"}

    light_spec = _clean_str(jv.get("light_spectra"))
    light_int = _clean_float(jv.get("light_intensity"))
    if light_spec or light_int is not None:
        ls: dict[str, Any] = {}
        if light_spec:
            ls["type"] = _LIGHT_TYPE_MAP.get(light_spec.casefold(), "Other")
        if light_int is not None and light_int >= 0:
            ls["light_intensity"] = {"value": light_int, "unit": "mW cm^-2"}
        row["light_source"] = ls

    if isinstance(enc.get("Encapsulation"), bool):
        row["encapsulated"] = enc["Encapsulation"]

    mapped_stab = _build_stability(stab)
    if mapped_stab:
        row["stability"] = mapped_stab

    # Assemble stack layers in physical order according to architecture
    sub_layers = _build_layers_from_section(substrate, "Substrate")
    etl_layers = _build_layers_from_section(etl, "Electron-transport", thickness_key="thickness")
    htl_layers = _build_layers_from_section(htl, "Hole-transport", thickness_key="thickness_list")
    abs_layer = _build_absorber_layer(perov, perov_dep)
    bc_layers = _build_layers_from_section(backcontact, "Contact", thickness_key="thickness_list")
    if arch == "pin":
        layers = [*sub_layers, *htl_layers, abs_layer, *etl_layers, *bc_layers]
    else:
        layers = [*sub_layers, *etl_layers, abs_layer, *htl_layers, *bc_layers]
    if layers:
        row["layers"] = layers

    return row


_ARCHIVE_DATA_REQUIRED: dict[str, str] = {
    "ref": "*",
    "cell": "*",
    "jv": "*",
    "perovskite": "*",
    "perovskite_deposition": "*",
    "encapsulation": "*",
    "stability": "*",
    "substrate": "*",
    "etl": "*",
    "htl": "*",
    "backcontact": "*",
}


def _post_json(url: str, payload: dict[str, Any], *, retries: int = 3) -> dict[str, Any]:
    last_exc: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "perla-extract/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in {429, 500, 502, 503, 504} and attempt + 1 < retries:
                time.sleep(6.0 * (attempt + 1))
                last_exc = RuntimeError(f"NOMAD API HTTP {exc.code}: {body[:400]}")
                continue
            raise RuntimeError(f"NOMAD API HTTP {exc.code}: {body[:400]}") from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(3.0 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _clean_doi(doi: str) -> str:
    return (
        doi.strip()
        .removeprefix("https://doi.org/")
        .removeprefix("http://dx.doi.org/")
        .removeprefix("doi:")
    )


def fetch_dois_from_nomad(
    dois: list[str],
) -> dict[str, tuple[PerovskiteSolarCells, dict[str, Any]]]:
    """Fetch Perovskite Database cells for multiple DOIs in batched NOMAD queries."""

    cleaned = [_clean_doi(d) for d in dois]
    wanted_lower = {d.casefold(): d for d in cleaned}
    variants: list[str] = []
    for d in cleaned:
        variants.extend([d, f"https://doi.org/{d}", f"http://dx.doi.org/{d}"])

    grouped: dict[str, list[dict[str, Any]]] = {d: [] for d in cleaned}
    page_after: str | None = None
    while True:
        pagination: dict[str, Any] = {"page_size": 200, "order_by": "entry_id"}
        if page_after:
            pagination["page_after_value"] = page_after
        archive_resp = _post_json(
            f"{NOMAD_ENTRIES_API}/archive/query",
            {
                "query": {
                    "quantities": ["data.perovskite", "data.jv"],
                    "references:any": variants,
                },
                "pagination": pagination,
                "required": {"data": _ARCHIVE_DATA_REQUIRED},
            },
        )
        rows = archive_resp.get("data", [])
        if not rows:
            break
        for row in rows:
            archive_data = (row.get("archive") or {}).get("data") or {}
            ref = archive_data.get("ref") or {}
            raw_doi = _clean_str(ref.get("DOI_number"))
            if raw_doi is None:
                continue
            canonical = wanted_lower.get(_clean_doi(raw_doi).casefold())
            if canonical:
                grouped[canonical].append(row)
        page_after = archive_resp.get("pagination", {}).get("next_page_after_value")
        if not page_after or len(rows) < 200:
            break
        time.sleep(5.5)

    results: dict[str, tuple[PerovskiteSolarCells, dict[str, Any]]] = {}
    for canonical, rows in grouped.items():
        if not rows:
            raise ValueError(
                f"No Perovskite Database entries found in NOMAD for DOI {canonical}"
            )
        entry_ids: list[str] = []
        cells: list[dict[str, Any]] = []
        curators: set[str] = set()
        journal: str | None = None
        lead_author: str | None = None
        pub_date: str | None = None
        for row in rows:
            entry_ids.append(str(row.get("entry_id") or ""))
            archive_data = (row.get("archive") or {}).get("data") or {}
            ref = archive_data.get("ref") or {}
            if curator := _clean_str(ref.get("name_of_person_entering_the_data")):
                curators.add(curator)
            journal = journal or _clean_str(ref.get("journal"))
            lead_author = lead_author or _clean_str(ref.get("lead_author"))
            pub_date = pub_date or _clean_str(ref.get("publication_date"))
            cells.append(nomad_archive_to_cell(archive_data))
        validated = PerovskiteSolarCells.model_validate({"cells": cells})
        meta = {
            "doi": canonical,
            "nomad_entry_count": len(entry_ids),
            "nomad_entry_ids": entry_ids,
            "journal": journal,
            "lead_author": lead_author,
            "publication_date": pub_date,
            "curators": sorted(curators),
        }
        results[canonical] = (validated, meta)
    return results


def fetch_doi_from_nomad(doi: str) -> tuple[PerovskiteSolarCells, dict[str, Any]]:
    """Fetch all Perovskite Database cells for one DOI from NOMAD and validate them."""

    clean = _clean_doi(doi)
    return fetch_dois_from_nomad([clean])[clean]


cli = cyclopts.App(
    name="fetch-perovskite-db",
    help="Fetch human-extracted Perovskite Database records from NOMAD for A/B seeding.",
)


@cli.command
def doi(doi_value: str, output: Path) -> None:
    """Fetch one DOI from NOMAD and write a validated PerovskiteSolarCells JSON file."""

    cells, meta = fetch_doi_from_nomad(doi_value)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(cells.model_dump(mode="json", exclude_unset=True), indent=2, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"output": str(output), **meta}, indent=2))


@cli.command
def shortlist(manifest: Path, out_dir: Path | None = None) -> None:
    """Fetch every DOI listed in a shortlist TOML into ``<out_dir>/<slug>.json``."""

    manifest = manifest.resolve()
    cfg = tomllib.loads(manifest.read_text(encoding="utf-8"))
    target_dir = (out_dir or (manifest.parent / "historical")).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    papers = cfg.get("papers", [])
    fetched = fetch_dois_from_nomad([item["doi"] for item in papers])
    results = []
    for item in papers:
        doi_value = _clean_doi(item["doi"])
        slug = doi_slug(doi_value)
        cells, meta = fetched[doi_value]
        dest = target_dir / f"{slug}.json"
        dest.write_text(
            json.dumps(
                cells.model_dump(mode="json", exclude_unset=True),
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        results.append({"slug": slug, "cells": len(cells.cells or []), **meta})
        print(f"Fetched {doi_value:32s} -> {dest.name} ({len(cells.cells or [])} cells)")

    summary_path = target_dir / "fetch_summary.json"
    summary_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Done: {len(results)} papers saved in {target_dir}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    cli()
