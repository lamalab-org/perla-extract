"""Extract and plot relational photovoltaic science uniquely enabled by PERLA v2.

Operates directly on any directory of validated ``StudyExtraction`` JSON records
(``extraction.json`` or ``ground_truth.json``) and exports Source Data CSVs for
Main Fig. 5 and Scientific Extended Data Figs. 7-9:

Main Fig. 5 tables:
- ``paired_intervention_gains.csv``: same-study, same-polarity treated vs. control
  delta-PCE / delta-Voc.
- ``measurement_integrity_gaps.csv``: same-cell multi-protocol discrepancies
  (JV rev-fwd hysteresis, JV-SPO steady-state drop, Lab-Certified gap, Jsc JV-EQE).
- ``champion_vs_batch.csv``: family-matched champion PCE vs. champion-corresponding
  batch mean PCE (``PopulationStatistic``) by polarity (never falls back across families).
- ``stability_attribution.csv``: operational stability duration / T80 (>= 1 h) vs.
  PCE stratified by ``StabilityTest.link_status``.

Extended Data Figs. 7-9 tables:
- ``pv_bandgap_voc_ff.csv``, ``tandem_subcell_pairs.csv``, ``active_area_scaling.csv``,
  ``annealing_corridors.csv`` (absorber-scoped only), ``isos_stability_regimes.csv``.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import cyclopts

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _common import (  # noqa: E402
    AMBER,
    BLUE,
    INK,
    LINE,
    MUTED,
    PLUM,
    RED,
    SUB,
    TEAL,
    area_cm2_from_value,
    clean_spines,
    extract_pv_metrics,
    hours_from_value,
    init_style,
    minutes_from_value,
    norm_key,
    save_figure_all,
    sq_voc_deficit,
    temp_c_from_value,
    to_float,
)

CONTROL_KEYWORDS = (
    "control",
    "reference",
    "pristine",
    "unmodified",
    "untreated",
    "baseline",
)
NON_ABSORBER_SINTER_KEYWORDS = (
    "tio2",
    "sno2",
    "nio",
    "zno",
    "mesoporous",
    "compact",
    "blocking",
    "electrode",
    "fto",
    "ito",
    "substrate",
    "calcine",
    "sinter",
)


def _classify_intervention(text: str) -> str:
    low = text.casefold()
    if re.search(r"\bsam\b", low) or any(k in low for k in ("pacz", "buried", "self-assembled", "self assembled")):
        return "SAM / buried interface"
    if any(k in low for k in ("passiv", "2d/3d", "peai", "oai", "bai", "babr", "surface", "interlayer")):
        return "2D/3D surface passivation"
    if any(k in low for k in ("additive", "dop", "macl", "bulk", "excess", "alloy")):
        return "Bulk / additive eng."
    if any(k in low for k in ("anneal", "antisolvent", "solvent", "thermal", "aging", "spin")):
        return "Process / anneal"
    if any(k in low for k in ("htl", "etl", "transport layer", "spiro", "ptaa")):
        return "Transport layer swap"
    return "Other modification"


_NON_CONTROL_WITHOUT_RE = re.compile(
    r"\b(?:without|w/o)\s+(?:any\s+)?"
    r"(?:air|ambient|moisture|humidity|oxygen|water|light|illumination|uv|"
    r"encapsulat\w*|sealing|packaging|cover|glass|mask|aperture|"
    r"aging|stress|bias|load|heating|cooling|hysteresis|degradation|exposure)\b"
)
_ELEVATED_TEMP_RE = re.compile(
    r"(?<!\d)(?:[5-9]\d|1\d\d)(?:\.\d+)?\s*(?:°\s*c|℃|deg\s*c|c\b)"
)
_HEAT_85_RE = re.compile(
    r"(?<!\d)85\s*(?:°\s*c|℃|deg\s*c|c\b|/85)"
)
_UNENCAPSULATED_RE = re.compile(
    r"\b(?:unencap\w*|non[\s-]*encap\w*|(?:without|w/o|no|not)\s+(?:any\s+)?encap\w*)\b"
)


def _is_control_label(text: str) -> bool:
    low = text.casefold()
    if any(re.search(rf"\b{re.escape(tok)}\b", low) for tok in CONTROL_KEYWORDS):
        return True
    # Match "without X" / "w/o X" only when X is not a test environment or encapsulation phrase.
    stripped = _NON_CONTROL_WITHOUT_RE.sub(" ", low)
    return bool(re.search(r"\b(?:without|w/o)\b", stripped))


def _is_encapsulated(text: str) -> bool:
    low = text.casefold()
    if _UNENCAPSULATED_RE.search(low):
        return False
    return bool(re.search(r"\bencap\w*\b", low))


def _extract_year(paper_id: str, metadata_years: dict[str, int]) -> int | None:
    if paper_id in metadata_years:
        return metadata_years[paper_id]
    # Strict DOI publication-year patterns only (avoids matching arbitrary article digits)
    for pattern in (
        r"\.(20[12]\d)\.",
        r"\.(20[12]\d)\d{4,6}$",
        r"-0(1\d|2\d)-\d{4,6}",
    ):
        m = re.search(pattern, paper_id)
        if m:
            grp = m.group(1)
            return int(f"20{grp}") if len(grp) == 2 else int(grp)
    return None


def _classify_isos(text: str) -> str:
    low = text.casefold().strip()
    if not low:
        return "Unreported protocol"
    has_elevated_temp = bool(_ELEVATED_TEMP_RE.search(low)) or "elevated" in low
    if (
        "isos-d-2" in low
        or "isos-d-3" in low
        or "damp heat" in low
        or "damp-heat" in low
        or (
            bool(_HEAT_85_RE.search(low))
            and ("rh" in low or "humidity" in low or "damp" in low or "85/85" in low)
        )
    ):
        return "ISOS-D-2/3 (heat/RH)"
    if (
        "isos-l-2" in low
        or "isos-l-3" in low
        or (
            ("mpp" in low or "illumination" in low or "sun" in low)
            and has_elevated_temp
        )
    ):
        return "ISOS-L-2/3 (light+heat)"
    if "isos-l-1" in low or "mpp" in low or "1 sun" in low or "1-sun" in low or "illumination" in low or "light" in low:
        return "ISOS-L-1 (1-sun MPP)"
    if "isos-d-1" in low or "dark" in low or "shelf" in low or "ambient" in low or "storage" in low or "n2" in low or "nitrogen" in low:
        return "ISOS-D-1 (dark/shelf)"
    return "Unreported protocol"


def discover_study_jsons(root: Path) -> list[tuple[str, Path]]:
    """Find StudyExtraction JSONs (prefers extraction.json over ground_truth.json; unique by paper_id)."""

    candidates = sorted(root.rglob("extraction.json"))
    if not candidates:
        candidates = sorted(root.rglob("ground_truth.json"))
    seen_ids: set[str] = set()
    unique: list[tuple[str, Path]] = []
    for path in candidates:
        pid = path.parent.name
        if pid not in seen_ids:
            seen_ids.add(pid)
            unique.append((pid, path))
    return unique


def _write_csv(output_dir: Path, name: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with (output_dir / f"{name}.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def extract_pv_insights(studies_dir: Path, output_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Compute all four relational PV insight datasets for Main Fig. 5."""

    output_dir.mkdir(parents=True, exist_ok=True)
    paired_rows: list[dict[str, Any]] = []
    integrity_rows: list[dict[str, Any]] = []
    repro_rows: list[dict[str, Any]] = []
    stability_rows: list[dict[str, Any]] = []

    for paper_id, path in discover_study_jsons(studies_dir):
        try:
            study = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(study, dict) or "performance_observations" not in study:
            continue

        families = {str(f.get("family_id")): f for f in (study.get("device_families") or []) if isinstance(f, dict)}
        devices = {str(d.get("device_id")): d for d in (study.get("individual_devices") or []) if isinstance(d, dict)}
        obs_by_device: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for obs in study.get("performance_observations") or []:
            if isinstance(obs, dict) and obs.get("device_id"):
                obs_by_device[str(obs["device_id"])].append(obs)

        dev_best_pce: dict[str, float] = {}
        dev_best_voc: dict[str, float] = {}
        fam_best_pce: dict[str, float] = {}
        study_best_pce: float | None = None

        for dev_id, obs_list in obs_by_device.items():
            rev_pce = fwd_pce = lab_jv_pce = spo_pce = cert_pce = jv_jsc = eqe_jsc = None
            for obs in obs_list:
                mtype = str(obs.get("measurement_type") or "")
                sdir = str(obs.get("scan_direction") or "")
                metrics = extract_pv_metrics(obs.get("metrics") or [])
                pce, voc, jsc = metrics.get("PCE"), metrics.get("Voc"), metrics.get("Jsc")

                if pce is not None:
                    dev_best_pce[dev_id] = max(dev_best_pce.get(dev_id, -1.0), pce)
                    if study_best_pce is None or pce > study_best_pce:
                        study_best_pce = pce
                if voc is not None:
                    dev_best_voc[dev_id] = max(dev_best_voc.get(dev_id, -1.0), voc)

                if mtype == "jv_scan":
                    if pce is not None:
                        lab_jv_pce = max(lab_jv_pce or -1.0, pce)
                        if sdir == "reverse":
                            rev_pce = max(rev_pce or -1.0, pce)
                        elif sdir == "forward":
                            fwd_pce = max(fwd_pce or -1.0, pce)
                    if jsc is not None:
                        jv_jsc = max(jv_jsc or -1.0, jsc)
                elif mtype == "stabilized_power_output" and pce is not None:
                    spo_pce = max(spo_pce or -1.0, pce)
                elif mtype == "certified_measurement" and pce is not None:
                    cert_pce = max(cert_pce or -1.0, pce)
                elif mtype == "eqe_integrated_current" and jsc is not None:
                    eqe_jsc = max(eqe_jsc or -1.0, jsc)

            for gkey, va, vb, unit in (
                ("jv_rev_minus_fwd", rev_pce, fwd_pce, "pp"),
                ("jv_minus_spo", lab_jv_pce, spo_pce, "pp"),
                ("lab_minus_certified", lab_jv_pce, cert_pce, "pp"),
                ("jsc_jv_minus_eqe", jv_jsc, eqe_jsc, "mA cm^-2"),
            ):
                if va is not None and vb is not None:
                    integrity_rows.append(
                        {
                            "paper_id": paper_id,
                            "device_id": dev_id,
                            "gap_type": gkey,
                            "delta": round(va - vb, 4),
                            "val_a": round(va, 4),
                            "val_b": round(vb, 4),
                            "unit": unit,
                        }
                    )

            fam_id = str(devices.get(dev_id, {}).get("family_id") or "")
            if fam_id and dev_id in dev_best_pce:
                fam_best_pce[fam_id] = max(fam_best_pce.get(fam_id, -1.0), dev_best_pce[dev_id])

        # 1. Within-paper, same-polarity paired control vs. treated intervention gains
        control_devs: list[tuple[str, float, float | None, str]] = []
        treated_devs: list[tuple[str, float, float | None, str, str]] = []
        for dev_id, pce in dev_best_pce.items():
            dev = devices.get(dev_id, {})
            fam = families.get(str(dev.get("family_id") or ""), {})
            pol = str(fam.get("polarity") or "not_reported")
            desc = " ".join(
                str(x or "")
                for x in (dev.get("label"), dev.get("variant"), fam.get("label"), fam.get("variant"))
            )
            voc = dev_best_voc.get(dev_id)
            if _is_control_label(desc):
                control_devs.append((dev_id, pce, voc, pol))
            else:
                treated_devs.append((dev_id, pce, voc, pol, desc))

        if control_devs and treated_devs:
            tr_id, tr_pce, tr_voc, tr_pol, tr_desc = max(treated_devs, key=lambda x: x[1])
            same_pol_controls = [
                c
                for c in control_devs
                if tr_pol == "not_reported" or c[3] == "not_reported" or c[3] == tr_pol
            ]
            if same_pol_controls:
                ctrl_id, ctrl_pce, ctrl_voc, _ = max(same_pol_controls, key=lambda x: x[1])
                paired_rows.append(
                    {
                        "paper_id": paper_id,
                        "control_device_id": ctrl_id,
                        "treated_device_id": tr_id,
                        "intervention_category": _classify_intervention(tr_desc),
                        "control_pce": round(ctrl_pce, 4),
                        "treated_pce": round(tr_pce, 4),
                        "delta_pce": round(tr_pce - ctrl_pce, 4),
                        "delta_voc_mv": (
                            round((tr_voc - ctrl_voc) * 1000.0, 2)
                            if (tr_voc is not None and ctrl_voc is not None)
                            else ""
                        ),
                    }
                )

        # 3. Champion vs. batch reproducibility gap (strictly same family_id; champion-corresponding batch only)
        pops_by_family: dict[str, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
        for pop in study.get("population_statistics") or []:
            if not isinstance(pop, dict):
                continue
            if str(pop.get("statistic_type") or "") not in {"mean", "median"}:
                continue
            fam_id = str(pop.get("family_id") or "")
            if not fam_id or fam_id not in fam_best_pce:
                continue  # Never pair unlinked populations against unrelated family champions
            batch_pce = extract_pv_metrics(pop.get("metrics") or []).get("PCE")
            if batch_pce is not None:
                pops_by_family[fam_id].append((batch_pce, pop))

        for fam_id, candidates in pops_by_family.items():
            champ_pce = fam_best_pce[fam_id]
            # Select the champion-corresponding batch (highest batch mean <= champion + tolerance)
            eligible = [(bp, p) for bp, p in candidates if bp <= champ_pce + 0.5]
            if not eligible:
                continue
            batch_pce, pop = max(eligible, key=lambda item: item[0])
            pol = str(families.get(fam_id, {}).get("polarity") or "not_reported")
            repro_rows.append(
                {
                    "paper_id": paper_id,
                    "family_id": fam_id,
                    "polarity": pol,
                    "statistic_type": str(pop.get("statistic_type") or ""),
                    "sample_size": pop.get("sample_size") or "",
                    "batch_pce": round(batch_pce, 4),
                    "champion_pce": round(champ_pce, 4),
                    "champion_gap_pp": round(champ_pce - batch_pce, 4),
                }
            )

        # 4. Stability attribution (StabilityTest.link_status + operational duration >= 1 h)
        for st in study.get("stability_tests") or []:
            if not isinstance(st, dict):
                continue
            link_status = str(st.get("link_status") or "not_reported")
            dev_id = str(st.get("device_id") or "")
            fam_id = str(st.get("family_id") or "")
            linked_pce = (
                dev_best_pce.get(dev_id)
                if dev_id
                else fam_best_pce.get(fam_id)
                if fam_id
                else None
            )
            explicit_t80_hours: float | None = None
            max_checkpoint_hours: float | None = None
            for ck in st.get("checkpoints") or []:
                if not isinstance(ck, dict):
                    continue
                t_hr = hours_from_value(ck.get("time"))
                if t_hr is not None:
                    max_checkpoint_hours = max(max_checkpoint_hours or 0.0, t_hr)
                for out_v in ck.get("outcomes") or []:
                    if not isinstance(out_v, dict):
                        continue
                    oname = norm_key(str(out_v.get("name") or ""))
                    if "t80" in oname:
                        cand = hours_from_value(out_v)
                        if cand is not None:
                            explicit_t80_hours = max(explicit_t80_hours or 0.0, cand)
            reported_hours = (
                explicit_t80_hours
                if explicit_t80_hours is not None
                else max_checkpoint_hours
            )
            # Keep every stability test with >= 1 h duration regardless of whether a
            # direct JV efficiency exists, so attribution tier shares are unbiased.
            # Store study_best_pce consistently across all tiers alongside linked_pce
            # so tiers never compare dev_best <= fam_best <= study_best mechanically.
            if reported_hours is not None and reported_hours >= 1.0:
                stability_rows.append(
                    {
                        "paper_id": paper_id,
                        "test_id": str(st.get("test_id") or ""),
                        "link_status": link_status,
                        "study_best_pce": round(study_best_pce, 4) if study_best_pce is not None else "",
                        "linked_pce": round(linked_pce, 4) if linked_pce is not None else "",
                        "duration_hours": round(reported_hours, 2),
                        "is_explicit_t80": int(explicit_t80_hours is not None),
                    }
                )

    datasets = {
        "paired_intervention_gains": paired_rows,
        "measurement_integrity_gaps": integrity_rows,
        "champion_vs_batch": repro_rows,
        "stability_attribution": stability_rows,
    }
    for name, rows in datasets.items():
        _write_csv(output_dir, name, rows)
    return datasets


def extract_scientific_extended_datasets(
    studies_dir: Path,
    output_dir: Path,
    *,
    metadata_csv: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Extract corpus-level PV physics datasets powering Extended Data Figs. 7-9."""

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata_years: dict[str, int] = {}
    if metadata_csv is not None and metadata_csv.is_file():
        with metadata_csv.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                doi = str(row.get("doi") or "").replace("https://doi.org/", "").replace("/", "--").strip()
                yr = to_float(row.get("publication_year") or row.get("year"))
                if doi and yr is not None:
                    metadata_years[doi] = int(yr)

    pv_phys_rows: list[dict[str, Any]] = []
    tandem_rows: list[dict[str, Any]] = []
    area_rows: list[dict[str, Any]] = []
    anneal_rows: list[dict[str, Any]] = []
    isos_rows: list[dict[str, Any]] = []

    for paper_id, path in discover_study_jsons(studies_dir):
        try:
            study = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(study, dict):
            continue

        year = _extract_year(paper_id, metadata_years)
        families = {str(f.get("family_id")): f for f in (study.get("device_families") or []) if isinstance(f, dict)}
        devices = {str(d.get("device_id")): d for d in (study.get("individual_devices") or []) if isinstance(d, dict)}

        dev_metrics: dict[str, dict[str, float]] = defaultdict(dict)
        dev_certified_pce: dict[str, float] = {}
        dev_certified_area: dict[str, float] = {}
        dev_area: dict[str, float] = {}
        fam_best_pce: dict[str, float] = {}

        for obs in study.get("performance_observations") or []:
            if not isinstance(obs, dict) or not obs.get("device_id"):
                continue
            did = str(obs["device_id"])
            is_cert_obs = str(obs.get("measurement_type") or "") == "certified_measurement"
            obs_metrics = extract_pv_metrics(obs.get("metrics") or [])
            for k, v in obs_metrics.items():
                dev_metrics[did][k] = max(dev_metrics[did].get(k, -1.0), v)
            if is_cert_obs and "PCE" in obs_metrics:
                dev_certified_pce[did] = max(
                    dev_certified_pce.get(did, -1.0), obs_metrics["PCE"]
                )
            for cond in obs.get("measurement_conditions") or []:
                ar = area_cm2_from_value(cond)
                if ar is not None:
                    if is_cert_obs and did not in dev_certified_area:
                        dev_certified_area[did] = ar
                    if did not in dev_area:
                        dev_area[did] = ar

        for did, d in devices.items():
            for prop in d.get("reported_properties") or []:
                ar = area_cm2_from_value(prop)
                if ar is not None and did not in dev_area:
                    dev_area[did] = ar
            fid = str(d.get("family_id") or "")
            pce = dev_metrics[did].get("PCE")
            if fid and pce is not None:
                fam_best_pce[fid] = max(fam_best_pce.get(fid, -1.0), pce)
            has_cert = did in dev_certified_pce
            plot_pce = dev_certified_pce[did] if has_cert else pce
            plot_area = dev_certified_area.get(did, dev_area.get(did))
            if plot_area is not None and plot_pce is not None:
                area_rows.append(
                    {
                        "paper_id": paper_id,
                        "device_id": did,
                        "active_area_cm2": round(plot_area, 4),
                        "champion_pce": round(plot_pce, 4),
                        "is_certified": int(has_cert),
                    }
                )

        for fid, fam in families.items():
            layers = [ly for ly in (fam.get("layers") or []) if isinstance(ly, dict)]
            absorber_layer_ids = {
                str(ly.get("layer_id")) for ly in layers if ly.get("role") == "absorber" and ly.get("layer_id")
            }
            layer_text = " ".join(
                str(ly.get("material") or "") + " " + str(ly.get("material_form") or "")
                for ly in layers
            ).casefold()
            has_sam = int(
                bool(re.search(r"\bsam\b", layer_text))
                or "self_assembled_monolayer" in layer_text
                or "pacz" in layer_text
            )

            formulas: list[str] = []
            per_absorber_egs: list[float] = []
            for ab in fam.get("absorbers") or []:
                if not isinstance(ab, dict):
                    continue
                if isinstance(ab.get("formula"), dict):
                    formulas.append(str(ab["formula"].get("raw_value") or ""))
                ab_eg: float | None = None
                for prop in ab.get("properties") or []:
                    if not isinstance(prop, dict):
                        continue
                    pname = norm_key(str(prop.get("name") or ""))
                    if "bandgap" in pname or pname == "eg":
                        raw_eg = prop.get("value_number") if prop.get("value_number") is not None else prop.get("raw_value")
                        eg_v = to_float(raw_eg)
                        if eg_v is not None and 0.8 <= eg_v <= 3.0 and ab_eg is None:
                            ab_eg = eg_v
                if ab_eg is not None:
                    per_absorber_egs.append(ab_eg)

            f_txt = " ".join(formulas)
            f_has_fa = bool(re.search(r"\bfa\b|fa[0-9]|formamidin", f_txt, re.I))
            f_has_ma = bool(re.search(r"(?<![a-z])ma(?=[0-9\b]|pb|sn)|methylammon", f_txt, re.I))
            f_has_cs = bool(re.search(r"(?<![a-z])cs(?=[0-9\b]|pb|sn)|cesium|caesium", f_txt, re.I))
            is_fa = int(f_has_fa)
            chem_cls = (
                "Inorganic Cs"
                if (f_has_cs and not f_has_fa and not f_has_ma)
                else ("FA-rich" if f_has_fa else "MAPbI3 / other")
            )

            # Layer-scoped tandem pair ONLY when >=2 distinct AbsorberComponents or polarity=="tandem"
            unique_subcell_egs = sorted({round(e, 3) for e in per_absorber_egs})
            is_tandem = str(fam.get("polarity") or "") == "tandem" or len(per_absorber_egs) >= 2
            if is_tandem and len(unique_subcell_egs) >= 2 and fid in fam_best_pce:
                tandem_rows.append(
                    {
                        "paper_id": paper_id,
                        "family_id": fid,
                        "eg_bottom_ev": unique_subcell_egs[0],
                        "eg_top_ev": unique_subcell_egs[-1],
                        "champion_pce": round(fam_best_pce[fid], 4),
                    }
                )

            # Absorber-scoped annealing corridors ONLY (excludes TiO2/SnO2 high-T sintering)
            for step in fam.get("processing_steps") or []:
                if not isinstance(step, dict):
                    continue
                op = str(step.get("operation") or "").casefold()
                if not any(k in op for k in ("anneal", "heat", "bake")):
                    continue
                targets = {str(t) for t in (step.get("target_layer_ids") or [])}
                step_blob = (op + " " + " ".join(str(m) for m in (step.get("materials") or []))).casefold()
                if targets:
                    if absorber_layer_ids and not (targets & absorber_layer_ids):
                        continue
                else:
                    if any(bad in step_blob for bad in NON_ABSORBER_SINTER_KEYWORDS):
                        continue
                temp_v: float | None = None
                dur_v: float | None = None
                for cond in step.get("conditions") or []:
                    if temp_v is None:
                        temp_v = temp_c_from_value(cond)
                    if dur_v is None:
                        dur_v = minutes_from_value(cond)
                if temp_v is not None and temp_v <= 400.0 and dur_v is not None:
                    anneal_rows.append(
                        {
                            "paper_id": paper_id,
                            "family_id": fid,
                            "chemistry_class": chem_cls,
                            "temp_c": round(temp_v, 1),
                            "duration_min": round(dur_v, 2),
                            "champion_pce": round(fam_best_pce[fid], 4) if fid in fam_best_pce else "",
                        }
                    )

            # Exclude tandem devices from single-junction Eg/q - Voc voltage-deficit calculation
            fam_eg = unique_subcell_egs[0] if (not is_tandem and len(unique_subcell_egs) == 1) else None
            for did, d in devices.items():
                if str(d.get("family_id") or "") != fid or not dev_metrics[did]:
                    continue
                m = dev_metrics[did]
                voc = m.get("Voc")
                pv_phys_rows.append(
                    {
                        "paper_id": paper_id,
                        "year": year or "",
                        "polarity": str(fam.get("polarity") or "not_reported"),
                        "has_sam": has_sam,
                        "is_fa_rich": is_fa,
                        "bandgap_ev": fam_eg if fam_eg is not None else "",
                        "voc_v": round(voc, 4) if voc is not None else "",
                        "voc_deficit_v": round(fam_eg - voc, 4) if (fam_eg is not None and voc is not None) else "",
                        "ff_pct": round(m["FF"], 2) if "FF" in m else "",
                        "pce_pct": round(m["PCE"], 2) if "PCE" in m else "",
                    }
                )

        for st in study.get("stability_tests") or []:
            if not isinstance(st, dict):
                continue
            cond_parts = [
                str(c.get("name") or "") + " " + str(c.get("raw_value") or "")
                for c in (st.get("conditions") or [])
                if isinstance(c, dict)
            ]
            best_t: float | None = None
            for ck in st.get("checkpoints") or []:
                if not isinstance(ck, dict):
                    continue
                for c in ck.get("conditions") or []:
                    if isinstance(c, dict):
                        cond_parts.append(str(c.get("name") or "") + " " + str(c.get("raw_value") or ""))
                t_hr = hours_from_value(ck.get("time"))
                if t_hr is not None:
                    best_t = max(best_t or 0.0, t_hr)
            cond_txt = " ".join(cond_parts).strip()
            if best_t is not None and best_t >= 1.0:
                fid = str(st.get("family_id") or "")
                isos_rows.append(
                    {
                        "paper_id": paper_id,
                        "test_id": str(st.get("test_id") or ""),
                        "isos_regime": _classify_isos(cond_txt),
                        "encapsulated": int(_is_encapsulated(cond_txt)),
                        "duration_hours": round(best_t, 2),
                        "champion_pce": round(fam_best_pce[fid], 4) if fid in fam_best_pce else "",
                    }
                )

    ext_datasets = {
        "pv_bandgap_voc_ff": pv_phys_rows,
        "tandem_subcell_pairs": tandem_rows,
        "active_area_scaling": area_rows,
        "annealing_corridors": anneal_rows,
        "isos_stability_regimes": isos_rows,
    }
    for name, rows in ext_datasets.items():
        _write_csv(output_dir, name, rows)
    return ext_datasets


def plot_fig5_pv_insights(
    datasets: dict[str, list[dict[str, Any]]],
    output_dir: Path,
) -> list[Path]:
    """Render 4-panel Main Fig. 5 directly from extracted relational PV datasets."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    init_style("main")
    fig, axes = plt.subplots(2, 2, figsize=(9.4, 6.2))
    fig.subplots_adjust(hspace=0.46, wspace=0.40, top=0.90, bottom=0.09, left=0.16, right=0.97)
    ax_a, ax_b, ax_c, ax_d = axes[0, 0], axes[0, 1], axes[1, 0], axes[1, 1]
    rng = np.random.default_rng(13)

    # Panel a: Within-paper paired intervention gains
    paired = datasets.get("paired_intervention_gains") or []
    by_cat: dict[str, list[float]] = defaultdict(list)
    for row in paired:
        by_cat[str(row["intervention_category"])].append(float(row["delta_pce"]))
    cats = sorted(by_cat.items(), key=lambda kv: float(np.median(kv[1])), reverse=True)
    ax_a.axvline(0.0, color=SUB, ls="--", lw=0.85)
    cat_cols = [BLUE, BLUE, TEAL, SUB, MUTED, MUTED]
    if cats:
        all_vals = [v for _, vs in cats for v in vs]
        x_lo = min(-0.5, min(all_vals) - 0.5)
        x_data_hi = max(3.0, max(all_vals) + 0.5)
        x_span = max(x_data_hi - x_lo, 2.5)
        x_rail = x_data_hi + 0.38 * x_span
        for i, (_cat, vals) in enumerate(cats):
            col = cat_cols[min(i, len(cat_cols) - 1)]
            arr = np.asarray(vals, dtype=float)
            ax_a.scatter(arr, i + rng.uniform(-0.14, 0.14, size=len(arr)), s=12, color=col, alpha=0.42, zorder=3)
            q25, med, q75 = np.percentile(arr, [25, 50, 75])
            ax_a.hlines(i, q25, q75, color=col, lw=2.0, zorder=4)
            ax_a.scatter(med, i, s=36, color=col, zorder=5)
            ax_a.text(x_rail, i, f"{med:+.1f}% (n={len(arr)})", va="center", ha="right", fontsize=6.8, color=col, fontweight="bold" if i < 2 else "normal")
        ax_a.set_yticks(np.arange(len(cats)))
        ax_a.set_yticklabels([c[0] for c in cats], fontsize=7.4, color=INK)
        ax_a.set_ylim(len(cats) - 0.45, -0.55)
        ax_a.set_xlim(x_lo, x_rail + 0.04 * x_span)
    else:
        ax_a.text(0.5, 0.5, "No paired control/treated arms", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.5, color=MUTED)
    ax_a.set_xlabel(r"Within-paper $\Delta$PCE (treated $-$ control, pp)", fontsize=7.4, color=SUB)
    ax_a.set_title("De-confounded within-lab gains", loc="left", fontsize=8.3, color=INK, pad=6)
    clean_spines(ax_a, left=False)
    ax_a.tick_params(axis="y", length=0)
    ax_a.text(-0.42, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel b: Same-cell measurement-integrity discrepancies
    integrity = datasets.get("measurement_integrity_gaps") or []
    gap_spec = [
        ("jv_rev_minus_fwd", r"JV reverse $-$ forward" + "\n(hysteresis)", BLUE),
        ("jv_minus_spo", r"JV $-$ Stabilized (SPO)" + "\n(steady-state drop)", TEAL),
        ("lab_minus_certified", r"Lab JV $-$ Certified" + "\n(certification gap)", AMBER),
        ("jsc_jv_minus_eqe", r"$J_{\mathrm{sc}}$ (JV) $-$ $J_{\mathrm{sc}}$ (EQE)" + "\n" + r"(mA cm$^{-2}$)", RED),
    ]
    by_gap: dict[str, list[float]] = defaultdict(list)
    for row in integrity:
        by_gap[str(row["gap_type"])].append(float(row["delta"]))
    ax_b.axvline(0.0, color=SUB, ls="--", lw=0.85)
    gap_vals_all = [v for vs in by_gap.values() for v in vs]
    gx_lo = min(-0.6, min(gap_vals_all) - 0.5) if gap_vals_all else -0.8
    gx_data_hi = max(2.2, max(gap_vals_all) + 0.5) if gap_vals_all else 2.5
    gx_span = max(gx_data_hi - gx_lo, 2.5)
    gx_rail = gx_data_hi + 0.42 * gx_span
    for i, (gkey, _glbl, col) in enumerate(gap_spec):
        vals = by_gap.get(gkey) or []
        if vals:
            arr = np.asarray(vals, dtype=float)
            ax_b.scatter(arr, i + rng.uniform(-0.14, 0.14, size=len(arr)), s=12, color=col, alpha=0.42, zorder=3)
            q25, med, q75 = np.percentile(arr, [25, 50, 75])
            ax_b.hlines(i, q25, q75, color=col, lw=2.1, zorder=4)
            ax_b.scatter(med, i, s=36, color=col, zorder=5)
            ax_b.text(gx_rail, i, f"med {med:+.2f} (n={len(arr)})", va="center", ha="right", fontsize=6.7, color=col, fontweight="bold")
        else:
            ax_b.text(0.15, i, "n=0 in corpus", va="center", fontsize=6.6, color=MUTED)
    ax_b.set_yticks(np.arange(len(gap_spec)))
    ax_b.set_yticklabels([g[1] for g in gap_spec], fontsize=7.1, color=INK)
    ax_b.set_ylim(len(gap_spec) - 0.45, -0.55)
    ax_b.set_xlim(gx_lo, gx_rail + 0.04 * gx_span)
    ax_b.set_xlabel(r"Same-cell measurement discrepancy (pp or mA cm$^{-2}$)", fontsize=7.3, color=SUB)
    ax_b.set_title("Measurement-integrity gaps (same cell)", loc="left", fontsize=8.3, color=INK, pad=6)
    clean_spines(ax_b, left=False)
    ax_b.tick_params(axis="y", length=0)
    ax_b.text(-0.42, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel c: Champion vs. batch mean reproducibility gap (strictly same family_id)
    repro = datasets.get("champion_vs_batch") or []
    if repro:
        all_p = [float(r["batch_pce"]) for r in repro] + [float(r["champion_pce"]) for r in repro]
        lo, hi = max(0.0, min(all_p) - 1.0), max(all_p) + 1.2
        ax_c.plot([lo, hi], [lo, hi], color=LINE, ls="--", lw=0.9)
        for pol, col in (("n-i-p", MUTED), ("p-i-n", PLUM), ("other", TEAL)):
            sub_rows = [
                r
                for r in repro
                if (r["polarity"] == pol if pol != "other" else r["polarity"] not in {"n-i-p", "p-i-n"})
            ]
            if not sub_rows:
                continue
            bx = [float(r["batch_pce"]) for r in sub_rows]
            cy = [float(r["champion_pce"]) for r in sub_rows]
            med_gap = float(np.median([c - b for b, c in zip(bx, cy, strict=True)]))
            ax_c.scatter(bx, cy, s=22, color=col, alpha=0.78, label=f"{pol} (med {med_gap:+.1f} pp, n={len(sub_rows)})")
        ax_c.set_xlim(lo, hi)
        ax_c.set_ylim(lo, hi)
        ax_c.legend(loc="lower right", frameon=False, fontsize=6.5)
    else:
        ax_c.text(0.5, 0.5, "No family-linked PopulationStatistic pairs", transform=ax_c.transAxes, ha="center", va="center", fontsize=7.4, color=MUTED)
    ax_c.set_xlabel("Batch average efficiency (%)", fontsize=7.4, color=SUB)
    ax_c.set_ylabel("Best single-cell efficiency (%)", fontsize=7.4, color=SUB)
    ax_c.set_title("Champion inflation & reproducibility", loc="left", fontsize=8.3, color=INK, pad=6)
    clean_spines(ax_c)
    ax_c.text(-0.18, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    # Panel d: Stability duration & efficiency stratified by specimen linking provenance
    from matplotlib.ticker import FixedLocator, FuncFormatter, NullFormatter

    stab = datasets.get("stability_attribution") or []
    tier_spec = [
        ("explicit_device_link", "Same individual cell", BLUE),
        ("explicit_family_link", "Same recipe family", TEAL),
        ("stability_specimen_only", "Unlinked specimen", AMBER),
        ("not_reported", "Unattributed", MUTED),
    ]
    present_tiers = [
        (key, lbl, col, [r for r in stab if r["link_status"] == key])
        for key, lbl, col in tier_spec
    ]
    present_tiers = [t for t in present_tiers if t[3]]
    if present_tiers:
        total_stab = sum(len(t[3]) for t in present_tiers)
        all_h = [max(1.0, float(r["duration_hours"])) for t in present_tiers for r in t[3]]
        ax_d.axvline(1000.0, color=LINE, ls="--", lw=0.85, zorder=1)
        ax_d.text(
            1000.0,
            -0.50,
            "1,000 h",
            ha="center",
            va="bottom",
            fontsize=6.3,
            color=MUTED,
        )
        max_h = max(max(all_h), 3000.0)
        log_lo = float(np.floor(np.log10(max(1.0, min(all_h))))) - 0.15
        log_data_hi = float(np.log10(max_h)) + 0.22
        log_rail_start = log_data_hi + 0.10
        log_xlim_hi = log_rail_start + 2.45
        for i, (_key, _lbl, col, sub_s) in enumerate(present_tiers):
            hrs = np.asarray([max(1.0, float(r["duration_hours"])) for r in sub_s], dtype=float)
            ax_d.scatter(
                hrs,
                i + rng.uniform(-0.14, 0.14, size=len(hrs)),
                s=13,
                color=col,
                alpha=0.40,
                zorder=3,
            )
            q25, med_h, q75 = np.percentile(hrs, [25, 50, 75])
            ax_d.hlines(i, q25, q75, color=col, lw=2.1, zorder=4)
            ax_d.scatter(med_h, i, s=38, color=col, zorder=5)
            pct_1000 = 100.0 * float(np.mean(hrs >= 1000.0))
            ax_d.text(
                10.0**log_rail_start,
                i,
                f"med {med_h:,.0f} h ({pct_1000:.0f}% >=1k h)",
                va="center",
                ha="left",
                fontsize=6.4,
                color=col,
                fontweight="bold" if i in (0, len(present_tiers) - 1) else "normal",
            )
        ax_d.set_xscale("log")
        ax_d.set_xlim(10.0**log_lo, 10.0**log_xlim_hi)
        ax_d.xaxis.set_major_locator(FixedLocator([10, 100, 1000, 10000]))
        ax_d.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x):,}"))
        ax_d.xaxis.set_minor_formatter(NullFormatter())
        ax_d.set_yticks(np.arange(len(present_tiers)))
        ax_d.set_yticklabels(
            [
                f"{lbl}\n({100.0 * len(sub_s) / total_stab:.0f}%, n={len(sub_s)})"
                for _k, lbl, _c, sub_s in present_tiers
            ],
            fontsize=7.0,
            color=INK,
        )
        ax_d.set_ylim(len(present_tiers) - 0.45, -0.62)
    else:
        ax_d.text(0.5, 0.5, "No stability tracks >= 1 h", transform=ax_d.transAxes, ha="center", va="center", fontsize=7.5, color=MUTED)
    ax_d.set_xlabel("Aging test duration (hours, log scale)", fontsize=7.4, color=SUB)
    ax_d.set_title("Durability tests by specimen link", loc="left", fontsize=8.3, color=INK, pad=6)
    clean_spines(ax_d, left=False)
    ax_d.tick_params(axis="y", length=0)
    ax_d.text(-0.42, 1.08, "d", transform=ax_d.transAxes, fontsize=10.5, fontweight="bold", color=INK)

    return save_figure_all(fig, output_dir, "fig5_pv_insights")


def plot_scientific_ed_figs(
    ext_datasets: dict[str, list[dict[str, Any]]],
    output_dir: Path,
) -> list[Path]:
    """Render scientific Extended Data Figs. 7, 8, and 9 from extracted v2 tables."""

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    init_style("main")
    written: list[Path] = []
    rng = np.random.default_rng(29)

    # ED Fig. 7: Architecture/SAM evolution, Voltage deficit vs Eg, and FF headroom
    phys = ext_datasets.get("pv_bandgap_voc_ff") or []
    if phys:
        fig, (ax_a, ax_b, ax_c) = plt.subplots(1, 3, figsize=(10.0, 3.4))
        fig.subplots_adjust(wspace=0.40, top=0.84, bottom=0.19, left=0.06, right=0.98)

        by_yr: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for r in phys:
            if r["year"] != "":
                by_yr[int(r["year"])].append(r)
        yrs = sorted(by_yr)
        if len(yrs) >= 2:
            pin_s = [100.0 * sum(1 for r in by_yr[y] if r["polarity"] == "p-i-n") / len(by_yr[y]) for y in yrs]
            sam_s = [100.0 * sum(int(r["has_sam"]) for r in by_yr[y]) / len(by_yr[y]) for y in yrs]
            fa_s = [100.0 * sum(int(r["is_fa_rich"]) for r in by_yr[y]) / len(by_yr[y]) for y in yrs]
            ax_a.plot(yrs, fa_s, color=TEAL, lw=1.6, marker="o", ms=3.5, label="FA-rich")
            ax_a.plot(yrs, pin_s, color=BLUE, lw=1.6, marker="o", ms=3.5, label="p-i-n")
            ax_a.plot(yrs, sam_s, color=AMBER, lw=1.6, marker="D", ms=3.5, label="SAM HTL")
            ax_a.legend(loc="upper left", frameon=False, fontsize=6.4)
        else:
            ax_a.text(0.5, 0.5, "Needs >=2 publication years", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_a.set_xlabel("Publication year", fontsize=7.3, color=SUB)
        ax_a.set_ylabel("Share of devices (%)", fontsize=7.3, color=SUB)
        ax_a.set_title("Architecture & SAM shift", loc="left", fontsize=8.1, color=INK, pad=6)
        clean_spines(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=INK)

        def_rows = [r for r in phys if r["bandgap_ev"] != "" and r["voc_deficit_v"] != ""]
        if def_rows:
            eg_g = np.linspace(1.15, 1.90, 60)
            ax_b.plot(eg_g, [sq_voc_deficit(float(e)) for e in eg_g], color=INK, ls="--", lw=0.9, label="SQ radiative floor")
            for pol, col in (("p-i-n", BLUE), ("n-i-p", MUTED)):
                sub_r = [r for r in def_rows if r["polarity"] == pol]
                if sub_r:
                    ax_b.scatter([float(r["bandgap_ev"]) for r in sub_r], [float(r["voc_deficit_v"]) for r in sub_r], s=18, color=col, alpha=0.75, label=pol)
            ax_b.legend(loc="upper left", frameon=False, fontsize=6.4)
        else:
            ax_b.text(0.5, 0.5, "No bandgap+Voc pairs", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_b.set_xlabel(r"Bandgap $E_{\mathrm{g}}$ (eV)", fontsize=7.3, color=SUB)
        ax_b.set_ylabel(r"$E_{\mathrm{g}}/q - V_{\mathrm{oc}}$ (V)", fontsize=7.3, color=SUB)
        ax_b.set_title("Voltage-deficit convergence", loc="left", fontsize=8.1, color=INK, pad=6)
        clean_spines(ax_b)
        ax_b.text(-0.18, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)

        ff_groups = [
            ("p-i-n", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] == "p-i-n"], BLUE),
            ("n-i-p", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] == "n-i-p"], MUTED),
            ("Other", [float(r["ff_pct"]) for r in phys if r["ff_pct"] != "" and r["polarity"] not in {"p-i-n", "n-i-p"}], PLUM),
        ]
        present_ff = [(lbl, vs, col) for lbl, vs, col in ff_groups if vs]
        if present_ff:
            for i, (_lbl, vs, col) in enumerate(present_ff):
                arr = np.asarray(vs, dtype=float)
                ax_c.scatter(arr, i + rng.uniform(-0.14, 0.14, len(arr)), s=12, color=col, alpha=0.45)
                q25, med, q75 = np.percentile(arr, [25, 50, 75])
                ax_c.hlines(i, q25, q75, color=col, lw=2.0)
                ax_c.scatter(med, i, s=34, color=col)
            ax_c.set_yticks(np.arange(len(present_ff)))
            ax_c.set_yticklabels([x[0] for x in present_ff], fontsize=7.2, color=INK)
            ax_c.set_ylim(len(present_ff) - 0.45, -0.55)
        ax_c.set_xlabel("Fill factor FF (%)", fontsize=7.3, color=SUB)
        ax_c.set_title("FF headroom by polarity", loc="left", fontsize=8.1, color=INK, pad=6)
        clean_spines(ax_c, left=False)
        ax_c.tick_params(axis="y", length=0)
        ax_c.text(-0.28, 1.08, "c", transform=ax_c.transAxes, fontsize=10.5, fontweight="bold", color=INK)
        written.extend(save_figure_all(fig, output_dir, "ed_fig7_pv_physics"))

    # ED Fig. 8: Layer-scoped tandems & Active-area scaling
    tandems = ext_datasets.get("tandem_subcell_pairs") or []
    areas = ext_datasets.get("active_area_scaling") or []
    if tandems or areas:
        fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(8.8, 3.5))
        fig.subplots_adjust(wspace=0.38, top=0.84, bottom=0.19, left=0.08, right=0.97)
        if tandems:
            ax_a.scatter([float(r["eg_bottom_ev"]) for r in tandems], [float(r["eg_top_ev"]) for r in tandems], s=26, color=BLUE, alpha=0.82)
        else:
            ax_a.text(0.5, 0.5, "No multi-absorber tandems in slice", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_a.set_xlabel(r"Bottom-subcell $E_{\mathrm{g}}$ (eV)", fontsize=7.4, color=SUB)
        ax_a.set_ylabel(r"Top-subcell $E_{\mathrm{g}}$ (eV)", fontsize=7.4, color=SUB)
        ax_a.set_title("Scoped tandem subcell pairs", loc="left", fontsize=8.2, color=INK, pad=6)
        clean_spines(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=INK)

        if areas:
            lab_a = [r for r in areas if not int(r["is_certified"])]
            cert_a = [r for r in areas if int(r["is_certified"])]
            if lab_a:
                ax_b.scatter([float(r["active_area_cm2"]) for r in lab_a], [float(r["champion_pce"]) for r in lab_a], s=18, color=MUTED, alpha=0.58, label="Lab JV")
            if cert_a:
                ax_b.scatter([float(r["active_area_cm2"]) for r in cert_a], [float(r["champion_pce"]) for r in cert_a], s=30, marker="D", color=BLUE, label="Certified")
            ax_b.set_xscale("log")
            ax_b.legend(loc="upper right", frameon=False, fontsize=6.5)
        else:
            ax_b.text(0.5, 0.5, "No active-area records", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_b.set_xlabel(r"Active area (cm$^2$, log scale)", fontsize=7.4, color=SUB)
        ax_b.set_ylabel("Champion PCE (%)", fontsize=7.4, color=SUB)
        ax_b.set_title("Active-area scaling penalty", loc="left", fontsize=8.2, color=INK, pad=6)
        clean_spines(ax_b)
        ax_b.text(-0.18, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)
        written.extend(save_figure_all(fig, output_dir, "ed_fig8_tandems_and_area"))

    # ED Fig. 9: Absorber-scoped annealing corridors & ISOS stability stratification
    anneals = ext_datasets.get("annealing_corridors") or []
    isos = ext_datasets.get("isos_stability_regimes") or []
    if anneals or isos:
        fig, (ax_a, ax_b) = plt.subplots(1, 2, figsize=(9.0, 3.5))
        fig.subplots_adjust(wspace=0.48, top=0.84, bottom=0.19, left=0.08, right=0.97)
        if anneals:
            for cls, col in (("FA-rich", BLUE), ("MAPbI3 / other", MUTED), ("Inorganic Cs", AMBER)):
                sub_a = [r for r in anneals if r["chemistry_class"] == cls]
                if sub_a:
                    ax_a.scatter([float(r["duration_min"]) for r in sub_a], [float(r["temp_c"]) for r in sub_a], s=20, color=col, alpha=0.75, label=cls)
            ax_a.set_xscale("log")
            ax_a.legend(loc="upper right", frameon=False, fontsize=6.4)
        else:
            ax_a.text(0.5, 0.5, "No absorber annealing steps", transform=ax_a.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_a.set_xlabel("Annealing duration (min, log)", fontsize=7.4, color=SUB)
        ax_a.set_ylabel(r"Annealing temperature ($^{\circ}$C)", fontsize=7.4, color=SUB)
        ax_a.set_title("Absorber annealing corridors", loc="left", fontsize=8.2, color=INK, pad=6)
        clean_spines(ax_a)
        ax_a.text(-0.18, 1.08, "a", transform=ax_a.transAxes, fontsize=10.5, fontweight="bold", color=INK)

        if isos:
            regimes = [
                "ISOS-D-1 (dark/shelf)",
                "ISOS-L-1 (1-sun MPP)",
                "ISOS-L-2/3 (light+heat)",
                "ISOS-D-2/3 (heat/RH)",
                "Unreported protocol",
            ]
            rcols = [MUTED, BLUE, TEAL, AMBER, LINE]
            present_r = [
                (r, c, [float(x["duration_hours"]) for x in isos if x["isos_regime"] == r])
                for r, c in zip(regimes, rcols, strict=True)
            ]
            present_r = [x for x in present_r if x[2]]
            for i, (_r, col, vals) in enumerate(present_r):
                arr = np.asarray(vals, dtype=float)
                ax_b.scatter(arr, i + rng.uniform(-0.14, 0.14, len(arr)), s=13, color=col, alpha=0.45)
                q25, med, q75 = np.percentile(arr, [25, 50, 75])
                ax_b.hlines(i, q25, q75, color=col, lw=2.1)
                ax_b.scatter(med, i, s=36, color=col)
            ax_b.set_xscale("log")
            ax_b.set_yticks(np.arange(len(present_r)))
            ax_b.set_yticklabels([x[0] for x in present_r], fontsize=6.8, color=INK)
            ax_b.set_ylim(len(present_r) - 0.45, -0.55)
        else:
            ax_b.text(0.5, 0.5, "No ISOS stability tracks >= 1 h", transform=ax_b.transAxes, ha="center", va="center", fontsize=7.0, color=MUTED)
        ax_b.set_xlabel("Longest checkpoint duration (h, log)", fontsize=7.4, color=SUB)
        ax_b.set_title("ISOS stress-regime stratification", loc="left", fontsize=8.2, color=INK, pad=6)
        clean_spines(ax_b, left=False)
        ax_b.tick_params(axis="y", length=0)
        ax_b.text(-0.40, 1.08, "b", transform=ax_b.transAxes, fontsize=10.5, fontweight="bold", color=INK)
        written.extend(save_figure_all(fig, output_dir, "ed_fig9_process_and_isos"))

    return written


app = cyclopts.App(
    name="perla-pv-insights",
    help="Extract relational PV insights and render Fig. 5 + scientific ED Figs. 7-9 from v2 JSONs.",
)


@app.default
def main(
    studies_dir: Path = Path("data/study_extraction/ground_truth/v2/dev"),
    output_dir: Path = Path("experiments/benchmark/pv_insights"),
    *,
    metadata_csv: Path | None = None,
    render_figure: bool = True,
) -> None:
    datasets = extract_pv_insights(studies_dir, output_dir)
    ext_datasets = extract_scientific_extended_datasets(
        studies_dir, output_dir, metadata_csv=metadata_csv
    )
    summary = {
        **{k: len(v) for k, v in datasets.items()},
        **{k: len(v) for k, v in ext_datasets.items()},
    }
    print(json.dumps(summary, indent=2))
    if render_figure:
        written = plot_fig5_pv_insights(datasets, output_dir)
        written.extend(plot_scientific_ed_figs(ext_datasets, output_dir))
        for p in written:
            print(f"  - {p}")


if __name__ == "__main__":
    app()
