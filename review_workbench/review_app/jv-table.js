/** Quick entry of J-V and related results: one grid row per performance observation.
 *
 * The grid only fills the existing PerformanceObservation shape. Values are kept as
 * typed (raw_value); a plain number is also stored as value_number. Empty cells are
 * left out, so a row records only what the paper reports.
 */

export const JV_METRICS = [
  { name: "PCE", unit: "%" },
  { name: "Voc", unit: "V" },
  { name: "Jsc", unit: "mA cm-2" },
  { name: "FF", unit: "%" },
  { name: "Rs", unit: "Ω cm2", optional: true },
  { name: "Rsh", unit: "Ω cm2", optional: true },
  { name: "HI", unit: "", optional: true },
];

export const ROW_PRESETS = [
  { label: "+ Reverse scan", measurement_type: "jv_scan", scan_direction: "reverse" },
  { label: "+ Forward scan", measurement_type: "jv_scan", scan_direction: "forward" },
  { label: "+ Stabilized output", measurement_type: "stabilized_power_output", scan_direction: "not_applicable" },
  { label: "+ Certified", measurement_type: "certified_measurement", scan_direction: "not_reported" },
  { label: "+ EQE-integrated Jsc", measurement_type: "eqe_integrated_current", scan_direction: "not_applicable" },
];

const MEASUREMENT_TYPES = ["jv_scan", "stabilized_power_output", "certified_measurement", "eqe_integrated_current", "other", "not_reported"];
const SCAN_DIRECTIONS = ["reverse", "forward", "not_applicable", "not_reported"];

/** The number in a plain numeric cell ("23.5", "−0.8", "1,12", "4,000"); anything else stays
 * raw only. Groups of three digits after a comma are thousands ("4,000" rpm is 4000), unless the
 * number starts with 0 ("0,800" is 0.8); a shorter group is a decimal comma ("1,12" is 1.12).
 */
export function reportedNumber(raw) {
  const text = String(raw ?? "").trim().replace(/[−–]/g, "-");
  if (/^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(text)) return Number(text.replace(/,/g, ""));
  if (!/^[+-]?\d+(?:[.,]\d+)?$/.test(text)) return null;
  return Number(text.replace(",", "."));
}

/** Store a value as the paper prints it with its unit ("1.45M"), when the grounding check
 * found only that spelling. The number stays saved; the unit field is kept.
 */
export function adoptPrintedSpelling(value, printed) {
  if (!printed || printed === value.raw_value) return false;
  if (value.value_number == null) value.value_number = reportedNumber(value.raw_value);
  value.raw_value = printed;
  return true;
}

// Unit spellings the scorer's unit library does not know, mapped to ones it does. The unit
// field is not checked against the quote (the number is), so a standard spelling is safe.
const UNIT_SPELLINGS = new Map([
  ["r.p.m.", "rpm"], ["r.p.m", "rpm"], ["rpm", "rpm"], ["rev/min", "rpm"], ["rev min-1", "rpm"], ["rev min−1", "rpm"],
  ["oc", "°C"], ["ºc", "°C"], ["°c", "°C"], ["torr", "torr"], ["mtorr", "mtorr"],
]);

/** A unit in a spelling the scorer understands; other units are returned as typed. */
export function standardUnit(unit) {
  const text = String(unit ?? "").trim();
  return UNIT_SPELLINGS.get(text.toLowerCase()) ?? text;
}

function freshIdentifier(prefix, used) {
  let suffix = 1;
  while (used.has(`${prefix}-${suffix}`)) suffix += 1;
  used.add(`${prefix}-${suffix}`);
  return `${prefix}-${suffix}`;
}

/** Turn grid rows into PerformanceObservation records; rows without any value are skipped. */
export function observationsFromRows({ rows, deviceId, units, usedIds }) {
  const used = new Set(usedIds);
  return rows
    .map((row) => {
      const metrics = JV_METRICS
        .filter((metric) => String(row.values[metric.name] ?? "").trim())
        .map((metric) => {
          const raw = String(row.values[metric.name]).trim();
          const unit = standardUnit(units[metric.name]);
          return { name: metric.name, raw_value: raw, value_number: reportedNumber(raw), unit: unit || null, evidence: [] };
        });
      return { row, metrics };
    })
    .filter(({ metrics }) => metrics.length)
    .map(({ row, metrics }) => ({
      observation_id: freshIdentifier("observation", used),
      device_id: deviceId,
      measurement_type: row.measurement_type,
      scan_direction: row.scan_direction,
      measurement_conditions: [],
      metrics,
      evidence: [],
    }));
}

/** What the device is in the paper; the schema's two champion fields must agree. */
export const DEVICE_KINDS = [
  { value: "champion", label: "Champion", champion_status: "yes", selection_basis: "champion" },
  { value: "representative", label: "Representative device", champion_status: "not_reported", selection_basis: "representative" },
  { value: "other", label: "Other selected device", champion_status: "not_reported", selection_basis: "other" },
  { value: "not_reported", label: "Not reported", champion_status: "not_reported", selection_basis: "not_reported" },
];
const AREA_NAMES = ["active area", "aperture area", "masked active area", "device area"];
const NEW_DEVICE = "\u0000new";
const NO_FAMILY = "\u0000none";
export const emptyDevice = () => ({ label: "", family: "", kind: "", areaName: AREA_NAMES[0], area: "", areaUnit: "cm2", areaCitation: null });

/** The IndividualDevice record for the new-device fields, and what is missing in them.
 * Without a sentence of its own, the area is cited with the quote of the rows.
 */
export function deviceFromFields(fields, citation, usedIds) {
  const problems = [];
  const kind = DEVICE_KINDS.find(item => item.value === fields.kind);
  const area = String(fields.area ?? "").trim();
  if (!fields.label.trim()) problems.push("Name the new device.");
  if (!fields.family) problems.push("Choose the device's family.");
  if (!kind) problems.push("Choose what kind of device it is.");
  const areaCitation = fields.areaCitation || citation;
  if (area && areaCitation.quote && !comparable(areaCitation.quote).includes(comparable(area))) {
    problems.push(`The area "${area}" is not in ${fields.areaCitation ? "its" : "the"} quote. Select the sentence with the area and click "Use selected evidence for the area".`);
  }
  const device = {
    device_id: freshIdentifier("device", new Set(usedIds)),
    family_id: fields.family === NO_FAMILY ? null : fields.family,
    label: fields.label.trim(),
    variant: null,
    champion_status: kind?.champion_status,
    selection_basis: kind?.selection_basis,
    reported_properties: area ? [{
      name: fields.areaName, raw_value: area, value_number: reportedNumber(area),
      unit: standardUnit(fields.areaUnit) || null, evidence: fields.areaCitation ? [{ ...fields.areaCitation }] : [],
    }] : [],
    evidence: [],
  };
  return { device, problems };
}

const comparable = text => String(text ?? "").normalize("NFKC").replace(/[−–—]/g, "-").replace(/\s+/g, "").toLowerCase();

/** Values that do not occur in the quote; the server would reject those rows. */
export function valuesMissingFromQuote(observations, quote) {
  const source = comparable(quote);
  return observations.flatMap((observation, index) => observation.metrics
    .filter((metric) => !source.includes(comparable(metric.raw_value)))
    .map((metric) => `row ${index + 1} ${metric.name} "${metric.raw_value}"`));
}

/** The grid UI. Evidence selection and saving stay with the caller (app.js). */
export function createJvTable({ document, element, context, humanLabel }) {
  const $ = id => document.getElementById(id);
  let rows = [];
  let units = {};
  let shown = new Set();
  let focusRow = null;
  let newDevice = emptyDevice();

  function devices() {
    const identifier = context().bundle?.summary?.record_identifiers?.individual_devices || "device_id";
    return (context().bundle?.ground_truth?.individual_devices || [])
      .map(device => ({ value: device[identifier], label: device.label || device[identifier] }));
  }

  function select(choices, value, onChange, label) {
    const node = element("select", { attributes: { "aria-label": label } }, choices.map(choice => element("option", {
      text: humanLabel(choice), properties: { value: choice, selected: choice === value },
    })));
    node.addEventListener("change", () => onChange(node.value));
    return node;
  }

  const selectedEvidence = () => ({ block_id: $("jv-citation-block").value.trim(), quote: $("jv-citation-quote").value.trim() });

  function renderDevices(selected) {
    const choices = devices();
    $("jv-device").replaceChildren(
      element("option", { text: "Choose the measured device", properties: { value: "", disabled: true } }),
      ...choices.map(choice => element("option", { text: `${choice.label} · ${choice.value}`, properties: { value: choice.value } })),
      element("option", { text: "+ New device…", properties: { value: NEW_DEVICE } }),
    );
    $("jv-device").value = selected;
    renderNewDevice();
  }

  /** Family, kind and area of a device that is not saved yet; it is saved with the rows. */
  function renderNewDevice() {
    const panel = $("jv-new-device");
    panel.hidden = $("jv-device").value !== NEW_DEVICE;
    if (panel.hidden) return panel.replaceChildren();
    const identifier = context().bundle?.summary?.record_identifiers?.device_families || "family_id";
    const families = context().bundle?.ground_truth?.device_families || [];
    if (!newDevice.family && families.length === 1) newDevice.family = families[0][identifier];
    const field = (label, node) => element("label", {}, [element("span", { text: label }), node]);
    const input = (key, label, placeholder = "") => {
      const node = element("input", { properties: { value: newDevice[key], placeholder }, attributes: { "aria-label": label } });
      node.id = `jv-new-${key}`;
      node.addEventListener("input", () => { newDevice[key] = node.value; });
      return node;
    };
    const choose = (key, label, options) => {
      const node = element("select", { attributes: { "aria-label": label } }, options.map(([value, text]) => element("option", { text, properties: { value, selected: value === newDevice[key] } })));
      node.id = `jv-new-${key}`;
      node.value = newDevice[key];
      node.addEventListener("change", () => { newDevice[key] = node.value; });
      return node;
    };
    const cited = element("span", { className: "muted" });
    const showCited = () => {
      cited.textContent = newDevice.areaCitation
        ? `Area cited: "${newDevice.areaCitation.quote.slice(0, 80)}${newDevice.areaCitation.quote.length > 80 ? "…" : ""}"`
        : "The area is cited with the quote of the rows, unless you select its own sentence.";
    };
    showCited();
    panel.replaceChildren(
      field("Device name", input("label", "New device name", "As in the paper, e.g. Champion")),
      field("Family", choose("family", "New device family", [["", "Choose the family"],
        ...families.map(family => [family[identifier], family.label && family.label !== family[identifier] ? `${family.label} · ${family[identifier]}` : family[identifier]]),
        [NO_FAMILY, "Not reported"]])),
      field("Kind of device", choose("kind", "Kind of device", [["", "Choose"], ...DEVICE_KINDS.map(item => [item.value, item.label])])),
      element("div", { className: "jv-area" }, [
        choose("areaName", "Area name", AREA_NAMES.map(name => [name, humanLabel(name)])),
        input("area", "Area value", "area (optional)"), input("areaUnit", "Area unit", "unit"),
      ]),
      element("button", { text: "Use selected evidence for the area", properties: { type: "button" }, events: { click: () => {
        const citation = selectedEvidence();
        if (!citation.block_id || !citation.quote) { $("jv-status").textContent = "Select the sentence with the area in the paper first."; return; }
        newDevice.areaCitation = citation;
        $("jv-status").textContent = "";
        showCited();
      } } }),
      cited,
    );
  }

  function columns() {
    return JV_METRICS.filter(metric => !metric.optional || shown.has(metric.name));
  }

  function renderColumns() {
    const toggles = JV_METRICS.filter(metric => metric.optional).map((metric) => {
      const box = element("input", { properties: { type: "checkbox", checked: shown.has(metric.name), value: metric.name } });
      box.addEventListener("change", () => {
        if (box.checked) shown.add(metric.name); else shown.delete(metric.name);
        render();
      });
      return element("label", { className: "layer-target" }, [box, element("span", { text: `Show ${metric.name}` })]);
    });
    $("jv-columns").replaceChildren(...toggles);
  }

  function renderRows() {
    const visible = columns();
    const layout = { style: `--jv-columns:${visible.length}` };
    const head = element("div", { className: "jv-row jv-head", attributes: layout }, [
      element("span", { text: "Measurement" }),
      element("span", { text: "Scan" }),
      ...visible.map((metric) => {
        const unit = element("input", {
          properties: { value: units[metric.name] ?? "", placeholder: "unit" },
          attributes: { "aria-label": `${metric.name} unit` },
        });
        unit.id = `jv-unit-${metric.name}`;
        unit.addEventListener("input", () => { units[metric.name] = unit.value; });
        return element("label", { className: "jv-metric-head" }, [element("strong", { text: metric.name }), unit]);
      }),
      element("span", {}),
    ]);
    const body = rows.map((row, index) => element("div", { className: "jv-row", attributes: layout }, [
      select(MEASUREMENT_TYPES, row.measurement_type, (value) => { row.measurement_type = value; }, `Row ${index + 1} measurement`),
      select(SCAN_DIRECTIONS, row.scan_direction, (value) => { row.scan_direction = value; }, `Row ${index + 1} scan direction`),
      ...visible.map((metric) => {
        const cell = element("input", {
          properties: { value: row.values[metric.name] ?? "", placeholder: metric.name },
          attributes: { "aria-label": `Row ${index + 1} ${metric.name}` },
        });
        cell.id = `jv-cell-${index}-${metric.name}`;
        cell.addEventListener("input", () => { row.values[metric.name] = cell.value; });
        return cell;
      }),
      element("button", {
        text: "×", className: "danger-link", properties: { type: "button" },
        attributes: { "aria-label": `Remove row ${index + 1}` },
        events: { click: () => { rows.splice(index, 1); render(); } },
      }),
    ]));
    $("jv-table").replaceChildren(head, ...(body.length ? body : [element("p", { className: "muted", text: "Add a row with the buttons below." })]));
  }

  function renderPresets() {
    $("jv-presets").replaceChildren(...ROW_PRESETS.map(preset => element("button", {
      text: preset.label, properties: { type: "button" },
      events: { click: () => addRow(preset) },
    })));
  }

  function render() {
    renderColumns();
    renderRows();
    if (focusRow != null) {
      $(`jv-cell-${focusRow}-PCE`)?.focus();
      focusRow = null;
    }
  }

  function addRow(preset) {
    rows.push({ measurement_type: preset.measurement_type, scan_direction: preset.scan_direction, values: {} });
    focusRow = rows.length - 1;
    render();
  }

  /** `familyId` preselects the family of a new device. */
  function open({ familyId = "" } = {}) {
    rows = [];
    units = Object.fromEntries(JV_METRICS.map(metric => [metric.name, metric.unit]));
    shown = new Set();
    newDevice = emptyDevice();
    if (familyId) newDevice.family = familyId;
    renderDevices(devices().length && !familyId ? "" : NEW_DEVICE);
    $("jv-device").addEventListener("change", changeDevice);
    $("jv-citation-block").value = "";
    $("jv-citation-quote").value = "";
    $("jv-evidence-results").replaceChildren();
    $("jv-status").textContent = "";
    renderPresets();
    addRow(ROW_PRESETS[0]);
    const dialog = $("jv-dialog");
    if (!dialog.open) dialog.show();
  }

  const changeDevice = () => renderNewDevice();

  /** The records to save, or the reason they cannot be saved yet. */
  function collect() {
    const problems = [];
    const citation = selectedEvidence();
    let deviceId = $("jv-device").value;
    let device = null;
    if (deviceId === NEW_DEVICE) {
      const created = deviceFromFields(newDevice, citation, devices().map(item => item.value));
      device = created.device;
      deviceId = device.device_id;
      problems.push(...created.problems);
    } else if (!deviceId) problems.push('Choose the measured device at the top, or "+ New device…".');
    const identifiers = context().bundle?.summary?.record_identifiers?.performance_observations || "observation_id";
    const usedIds = (context().bundle?.ground_truth?.performance_observations || []).map(item => item[identifiers]);
    const observations = observationsFromRows({ rows, deviceId, units, usedIds });
    if (!observations.length) problems.push("Enter at least one value.");
    if (!citation.block_id || !citation.quote) problems.push("Choose an evidence block and provide the exact quote.");
    else {
      const missing = valuesMissingFromQuote(observations, citation.quote);
      if (missing.length) problems.push(`Not found in the quote: ${missing.join(", ")}. Quote the table or sentence that contains them.`);
    }
    return { device, observations, citation, problems };
  }

  return {
    open,
    collect,
    /** The new device was saved: the rows now belong to it, also after an error in a row. */
    deviceSaved(device) {
      newDevice = emptyDevice();
      renderDevices(device.device_id);
    },
    /** Drop rows that were saved, so a retry after an error does not add them twice. */
    removeSaved(count) {
      let left = count;
      rows = rows.filter((row) => {
        const hasValue = JV_METRICS.some(metric => String(row.values[metric.name] ?? "").trim());
        if (hasValue && left > 0) { left -= 1; return false; }
        return true;
      });
      render();
    },
    get changed() {
      if ($("jv-device").value === NEW_DEVICE && (newDevice.label.trim() || String(newDevice.area).trim())) return true;
      return rows.some(row => Object.values(row.values).some(value => String(value ?? "").trim()));
    },
  };
}
