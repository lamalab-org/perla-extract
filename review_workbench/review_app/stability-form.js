/** The stability-test form: which device was aged, how, and what was found at each time.
 *
 * The form edits the test in place and stores only the existing StabilityTest shape. The
 * type of test is never stored: it only chooses which condition fields are shown. Field
 * names are fixed so that every annotator names the same quantity alike; names the scorer
 * or the NOMAD export recognize (temperature, relative humidity, illumination intensity,
 * PCE retention, PCE, Voc, Jsc, FF) are used where they exist. Values stay as printed.
 */
import { findCondition, setCondition, setConditionUnit } from "./process-templates.js";
import { adoptPrintedSpelling, reportedNumber, standardUnit } from "./jv-table.js";

const field = (name, unit = "", placeholder = "", suggestions = []) => ({ name, unit, placeholder, suggestions });

const TEMPERATURE = field("temperature", "°C", "85", ["room temperature"]);
const HUMIDITY = field("relative humidity", "%", "30");
const ATMOSPHERE = field("atmosphere", "", "e.g. ambient air", [
  "ambient air", "ambient conditions", "ambient atmosphere", "air", "N2 atmosphere", "N2-filled glovebox", "nitrogen atmosphere", "dry air",
]);
const ILLUMINATION = field("illumination", "", "e.g. in the dark", ["in the dark", "dark", "1 sun", "continuous 1-sun illumination", "continuous illumination"]);
const ENCAPSULATION = field("encapsulation", "", "e.g. without encapsulation", ["unencapsulated", "without encapsulation", "encapsulated"]);
const COUNT = field("number of devices", "", "8");
const PROTOCOL = field("protocol", "", "only if the paper names one", [
  ...["D", "L", "O", "T", "LC", "LT", "V"].flatMap(letter => [1, 2, 3].map(level => `ISOS-${letter}-${level}`)), "IEC 61215",
]);
const LIGHT = [
  field("light source", "", "e.g. white LED", ["white LED", "LED", "xenon lamp", "metal halide lamp", "sulfur plasma lamp"]),
  field("illumination intensity", "mW cm-2", "100"),
  field("illumination spectrum", "", "e.g. AM 1.5G", ["AM 1.5G"]),
];
const OPERATING_POINT = field("operating point", "", "e.g. open circuit", [
  "maximum power point tracking", "maximum power point", "MPP tracking", "open circuit", "open-circuit condition", "short circuit",
]);
const BASE = [TEMPERATURE, HUMIDITY, ATMOSPHERE, ILLUMINATION, ENCAPSULATION, COUNT, PROTOCOL];

/** Types of test; `suffix` ends the suggested specimen label. */
export const STABILITY_TYPES = [
  { id: "storage", label: "Storage / shelf life", suffix: "storage", fields: BASE,
    help: "Devices kept without light or bias and measured now and then (like ISOS-D-1)." },
  { id: "heat", label: "Heat", suffix: "heat", fields: BASE,
    help: "Devices kept at raised temperature, usually in the dark (like ISOS-D-2)." },
  { id: "damp-heat", label: "Damp heat", suffix: "damp heat", fields: BASE,
    help: "Raised temperature and high humidity, e.g. 85 °C and 85% RH (like ISOS-D-3)." },
  { id: "light", label: "Light soaking", suffix: "light soaking", fields: [...LIGHT, OPERATING_POINT, ...BASE],
    help: "Continuous light without power-point tracking, e.g. at open circuit (like ISOS-L)." },
  { id: "mpp", label: "Operation / MPP tracking", suffix: "MPP tracking", fields: [OPERATING_POINT, ...LIGHT, ...BASE],
    help: "Continuous operation for hours. A short steady-state output (seconds to minutes) is a performance observation: use the J–V table." },
  { id: "cycling", label: "Temperature or light cycling", suffix: "cycling",
    fields: [field("temperature range", "°C", "-40 to 85"), field("number of cycles", "", "200"), field("cycle", "", "e.g. 12 h light / 12 h dark"),
      ...LIGHT, OPERATING_POINT, ...BASE.filter(item => item !== TEMPERATURE)],
    help: "Repeated temperature or day/night cycles (like ISOS-T, ISOS-LC). Outdoor tests also fit here." },
];

/** Outcomes offered at a time point, as groups. */
export const OUTCOME_GROUPS = [
  { id: "retention", label: "Retained PCE", help: "Relative to the start, e.g. 90% of the initial PCE. Never converted to a PCE.",
    fields: [field("PCE retention", "%", "90")] },
  { id: "jv", label: "PCE, Voc, Jsc, FF", help: "Absolute values measured at this time.",
    fields: [field("PCE", "%", "18.5"), field("Voc", "V", "1.12"), field("Jsc", "mA cm-2", "22.5"), field("FF", "%", "78")] },
  { id: "lifetime", label: "Lifetime (T80, T90…)", help: "A printed lifetime; leave the time above empty.",
    fields: [field("T95", "h"), field("T90", "h"), field("T80", "h", "1000"), field("T50", "h")] },
];

const key = text => String(text ?? "").normalize("NFKC").toLowerCase().replace(/[\s_-]+/g, "");
const slug = text => String(text).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
const raw = (test, name) => String(findCondition(test, name)?.raw_value ?? "");

const chosenTypes = new Map();
const shownGroups = new WeakMap();
const problems = new WeakMap();

export function resetStabilityState() { chosenTypes.clear(); }

export const typeById = id => STABILITY_TYPES.find(type => type.id === id) || null;

/** The type of test recognized from its conditions; null when they do not tell. */
export function stabilityTypeOf(test) {
  const conditions = (test.conditions || []).filter(condition => String(condition.raw_value ?? "").trim());
  if (!conditions.length) return null;
  const named = pattern => conditions.filter(condition => pattern.test(condition.name || ""));
  const light = named(/illumination|light/i).filter(condition => !/\bdark\b/i.test(condition.raw_value));
  const temperature = Number.parseFloat(raw(test, "temperature").match(/\d+(\.\d+)?/)?.[0] ?? "NaN");
  const humidity = Number.parseFloat(raw(test, "relative humidity").match(/\d+(\.\d+)?/)?.[0] ?? "NaN");
  if (named(/cycle|temperature range/i).length) return typeById("cycling");
  if (named(/operating point|circuit condition|operation mode|tracking/i).some(condition => /mpp|maximum power/i.test(condition.raw_value))) return typeById("mpp");
  if (light.length) return typeById("light");
  if (temperature >= 60) return typeById(humidity >= 75 ? "damp-heat" : "heat");
  return typeById("storage");
}

const typeInUse = test => (chosenTypes.has(test.test_id) ? typeById(chosenTypes.get(test.test_id)) : stabilityTypeOf(test));

export const suggestedLabel = (subject, type) => [subject, type?.suffix].filter(Boolean).join(", ");

/** A label is replaced by a new suggestion only when it is empty or a suggestion itself. */
export function isSuggestedLabel(label, subject) {
  const text = String(label ?? "").trim();
  return !text || (Boolean(subject) && [null, ...STABILITY_TYPES].some(type => suggestedLabel(subject, type) === text));
}

/** Who was aged, as one choice that keeps the links and the link status consistent. */
export function subjectOf(test) {
  if (test.device_id) return `device:${test.device_id}`;
  if (test.family_id) return `family:${test.family_id}`;
  return test.link_status === "stability_specimen_only" ? "specimen" : "not_reported";
}

export function setSubject(test, choice, devices = []) {
  const split = choice.indexOf(":");
  const kind = split < 0 ? choice : choice.slice(0, split);
  const id = split < 0 ? null : choice.slice(split + 1);
  test.device_id = kind === "device" ? id : null;
  test.family_id = kind === "family" ? id : kind === "device" ? devices.find(device => device.device_id === id)?.family_id ?? null : null;
  test.link_status = kind === "device" ? "explicit_device_link" : kind === "family" ? "explicit_family_link"
    : kind === "specimen" ? "stability_specimen_only" : "not_reported";
}

const emptyValue = value => !String(value?.name ?? "").trim() && !String(value?.raw_value ?? "").trim();

/** A new test without the blank placeholder values of the schema draft. */
export function prepareStabilityDraft(test) {
  test.conditions = (test.conditions || []).filter(value => !emptyValue(value));
  test.checkpoints = (test.checkpoints || []).map((checkpoint, index) => ({
    ...checkpoint,
    checkpoint_id: checkpoint.checkpoint_id || `checkpoint-${index + 1}`,
    conditions: (checkpoint.conditions || []).filter(value => !emptyValue(value)),
    outcomes: (checkpoint.outcomes || []).filter(value => !emptyValue(value)),
  }));
  if (!test.checkpoints.length) test.checkpoints.push(newCheckpoint(test));
  return test;
}

export function newCheckpoint(test) {
  const used = new Set((test.checkpoints || []).map(checkpoint => checkpoint.checkpoint_id));
  let number = 1;
  while (used.has(`checkpoint-${number}`)) number += 1;
  return { checkpoint_id: `checkpoint-${number}`, time: null, conditions: [], outcomes: [], evidence: [] };
}

export function setTime(checkpoint, text, unit) {
  const value = String(text ?? "").trim();
  if (!value) { checkpoint.time = null; return; }
  if (!checkpoint.time) checkpoint.time = { name: "time", raw_value: "", value_number: null, unit: null, evidence: [] };
  if (checkpoint.time.raw_value !== value) checkpoint.time.evidence = [];
  Object.assign(checkpoint.time, { raw_value: value, value_number: reportedNumber(value), unit: standardUnit(unit) || null });
}

/** What the schema would reject, in words the reviewer can act on. */
export function stabilityProblems(test) {
  const found = [];
  if (!String(test.specimen_label ?? "").trim()) found.push("Enter a specimen label.");
  const unnamed = (values, where) => {
    for (const value of values || []) {
      if (!String(value.name ?? "").trim()) found.push(`${where}: a value has no name.`);
      else if (!String(value.raw_value ?? "").trim()) found.push(`${where}: "${value.name}" has no value.`);
    }
  };
  unnamed(test.conditions, "Conditions");
  (test.checkpoints || []).forEach((checkpoint, index) => {
    const where = `Time point ${index + 1}`;
    if (!(checkpoint.outcomes || []).length) found.push(`${where}: enter at least one result, or remove the time point.`);
    unnamed(checkpoint.conditions, where);
    unnamed(checkpoint.outcomes, where);
  });
  return found;
}

/** Replace JSON paths in a save error by the form's own names. */
export function readableStabilityError(message, test) {
  return String(message).replace(/\$\.stability_tests\[\d+\]\.([a-z_.[\]\d]+?)(?::\s*raw_value not found in cited evidence)(?=$|[^a-z_])/g, (match, path) => {
    const value = path.replace(/\[(\d+)\]/g, ".$1").split(".").reduce((node, part) => node?.[part], test);
    const point = path.match(/^checkpoints\[(\d+)\]/);
    if (!value?.name) return match;
    return `${point ? `time point ${Number(point[1]) + 1}` : "conditions"}: ${value.name} "${value.raw_value}" is not in its quote "${value.evidence?.[0]?.quote ?? "(none)"}"`;
  });
}

const sameCitation = (a, b) => a.block_id === b.block_id && a.quote === b.quote;

/** Cite the values that still need it with the selected sentence, if they occur there. */
export async function citeValues(values, citation, check) {
  const open = values.filter(value => String(value.raw_value ?? "").trim() && (!value.evidence?.length || problems.has(value)));
  const results = open.length ? await check(open.map(({ raw_value, unit }) => ({ raw_value, unit, evidence: [citation] }))) : [];
  const cited = [];
  const failed = [];
  open.forEach((value, index) => {
    const result = results[index];
    if (result?.ok) {
      adoptPrintedSpelling(value, result.raw_value);
      value.evidence = [structuredClone(citation)];
      problems.delete(value);
      cited.push(value.name);
    } else {
      value.evidence = [];
      const problem = `${result?.reason || "Not found."} ${result?.hint || ""}`.trim();
      problems.set(value, problem);
      failed.push(`${value.name}: ${problem}`);
    }
  });
  return { cited, failed };
}

/** The form. `onChange(rerender)` reports edits; evidence and messages belong to the editor. */
export function createStabilityForm({ element, test, families, devices, adding, onChange, selectedCitation, checkGrounding, say, warn }) {
  const button = (text, click, extra = {}) => element("button", { text, properties: { type: "button" }, events: { click }, ...extra });
  const labelled = (text, node, className = "") => element("label", { className }, [element("span", { text }), node]);
  const type = typeInUse(test);

  // Who was aged.
  const subjects = [
    ...families.map(family => ({ value: `family:${family.id}`, name: family.label, text: `Devices of family: ${family.label}${family.label === family.id ? "" : ` · ${family.id}`}` })),
    ...devices.map(device => ({ value: `device:${device.device_id}`, name: device.label, text: `Exactly this device: ${device.label} · ${device.device_id}` })),
    { value: "specimen", name: "", text: "A separate specimen of no listed family" },
    { value: "not_reported", name: "", text: "Not reported" },
  ];
  const current = subjectOf(test);
  if (!subjects.some(item => item.value === current)) subjects.push({ value: current, name: "", text: `Unavailable record (${current})` });
  const nameOf = value => subjects.find(item => item.value === value)?.name || "";
  const label = element("input", { properties: { value: test.specimen_label || "", placeholder: "e.g. Control devices, storage", required: true } });
  label.id = "stability-label";
  label.addEventListener("input", () => { test.specimen_label = label.value; onChange(false); });
  const relabel = (subjectBefore, change) => {
    const suggested = isSuggestedLabel(test.specimen_label, subjectBefore);
    change();
    if (suggested) test.specimen_label = suggestedLabel(nameOf(subjectOf(test)), typeInUse(test));
    onChange(true);
  };
  const subject = element("select", {}, subjects.map(item => element("option", { text: item.text, properties: { value: item.value, selected: item.value === current } })));
  subject.id = "stability-subject";
  subject.value = current;
  subject.addEventListener("change", () => relabel(nameOf(current), () => setSubject(test, subject.value, devices)));
  const typeSelect = element("select", {}, [
    element("option", { text: "Choose…", properties: { value: "", selected: !type } }),
    ...STABILITY_TYPES.map(item => element("option", { text: item.label, properties: { value: item.id, selected: item.id === type?.id } })),
  ]);
  typeSelect.id = "stability-type";
  typeSelect.value = type?.id || "";
  typeSelect.addEventListener("change", () => relabel(nameOf(current), () => chosenTypes.set(test.test_id, typeSelect.value)));

  const mark = (value) => {
    const node = element("span", { className: "stability-cited" });
    const show = () => {
      const found = value();
      const problem = found && problems.get(found);
      node.textContent = !found ? "" : problem ? "✕" : found.evidence?.length ? "✓" : "●";
      node.dataset.state = !found ? "" : problem ? "error" : found.evidence?.length ? "done" : "pending";
      node.title = !found ? "" : problem || (found.evidence?.length ? `Cited: ${found.evidence[0].quote}` : "No evidence yet: select its sentence and click the button below, or the quote used for saving is taken.");
    };
    show();
    return { node, show };
  };

  /** One fixed value: name, printed value, unit, evidence mark. `list` is the array it lives in. */
  const valueRow = (list, item, idPrefix) => {
    const owner = { conditions: list };
    const existing = findCondition(owner, item.name);
    const id = `${idPrefix}-${slug(item.name)}`;
    const value = element("input", { properties: { value: existing?.raw_value ?? "", placeholder: item.placeholder }, attributes: { "aria-label": item.name } });
    value.id = id;
    const unit = element("input", { className: "process-unit", properties: { value: existing ? existing.unit ?? "" : item.unit, placeholder: "unit" }, attributes: { "aria-label": `${item.name} unit` } });
    unit.id = `${id}-unit`;
    const state = mark(() => findCondition(owner, item.name));
    const children = [element("span", { text: item.name }), value, unit, state.node];
    if (item.suggestions.length) {
      const options = element("datalist", {}, item.suggestions.map(text => element("option", { properties: { value: text } })));
      options.id = `${id}-list`;
      value.setAttribute("list", options.id);
      children.push(options);
    }
    value.addEventListener("input", () => {
      const before = findCondition(owner, item.name);
      if (before) problems.delete(before);
      setCondition(owner, item.name, value.value, unit.value);
      state.show();
      onChange(false);
    });
    unit.addEventListener("input", () => { setConditionUnit(owner, item.name, unit.value); onChange(false); });
    return element("label", { className: "process-parameter stability-value" }, children);
  };

  /** Values outside the fixed fields stay visible and editable. */
  const otherRows = (list, fields, idPrefix) => {
    const owned = new Set(fields.map(item => findCondition({ conditions: list }, item.name)));
    return list.filter(value => !owned.has(value)).map((value, index) => {
      const state = mark(() => value);
      const input = (name, placeholder) => {
        const node = element("input", { properties: { value: value[name] ?? "", placeholder }, attributes: { "aria-label": `Other value ${index + 1} ${placeholder}` } });
        node.id = `${idPrefix}-other-${index}-${name}`;
        node.addEventListener("input", () => {
          if (name === "raw_value") {
            problems.delete(value);
            Object.assign(value, { raw_value: node.value, value_number: reportedNumber(node.value), evidence: [] });
          } else value[name] = name === "unit" ? standardUnit(node.value) || null : node.value;
          state.show();
          onChange(false);
        });
        return node;
      };
      return element("div", { className: "process-parameter stability-other" }, [
        input("name", "name"), input("raw_value", "value as printed"), input("unit", "unit"), state.node,
        button("×", () => { list.splice(list.indexOf(value), 1); onChange(true); }, { className: "danger-link", attributes: { "aria-label": `Remove other value ${index + 1}` } }),
      ]);
    });
  };
  const addOther = list => () => { list.push({ name: "", raw_value: "", value_number: null, unit: null, evidence: [] }); onChange(true); };

  /** Cite a section's open values; its own evidence follows. Returns nothing, reports by message. */
  const cite = async (node, name, values, owner) => {
    const citation = selectedCitation();
    if (!citation) return warn("Select the sentence in the paper first; it fills the evidence block and quote below.");
    if (!checkGrounding) return;
    node.disabled = true;
    try {
      const { cited, failed } = await citeValues(values, citation, checkGrounding);
      if (cited.length) {
        const evidence = adding ? [] : (owner.evidence || []).filter(item => !sameCitation(item, citation));
        owner.evidence = [structuredClone(citation), ...evidence].slice(0, 12);
      }
      const done = cited.length ? `${name}: cited ${cited.join(", ")}.` : "";
      if (failed.length) warn(`${done} Not found in the selected sentence: ${failed.join("; ")} Correct the value, or select the sentence that contains it and click again.`.trim());
      else say(done || `${name}: no value needs evidence.`, cited.length ? "success" : "info");
      onChange(true);
    } catch (error) { warn(`Could not check the evidence: ${error.message}`); }
    finally { node.disabled = false; }
  };
  const citeButton = (name, values, owner) => {
    const node = button("Use selected evidence", () => cite(node, name, values(), owner), { className: "primary" });
    return node;
  };

  const fields = type?.fields || BASE;
  const conditionOthers = otherRows(test.conditions, fields, "stability-condition");
  const conditions = element("section", { className: "stability-section" }, [
    element("h3", { text: "2. Conditions of the whole test" }),
    element("p", { className: "muted", text: "Type the paper's words or numbers exactly as printed; leave everything the paper does not state empty. Suggestions are common wordings." }),
    ...fields.map(item => valueRow(test.conditions, item, "stability-condition")),
    ...conditionOthers,
    element("div", { className: "process-presets" }, [
      citeButton("Conditions", () => test.conditions, test),
      button("+ Other condition", addOther(test.conditions)),
    ]),
  ]);

  const points = test.checkpoints.map((checkpoint, index) => {
    const prefix = `stability-point-${index}`;
    checkpoint.conditions = checkpoint.conditions || [];
    const shown = shownGroups.get(checkpoint) || new Set();
    for (const group of OUTCOME_GROUPS) {
      if (group.fields.some(item => findCondition({ conditions: checkpoint.outcomes }, item.name))) shown.add(group.id);
    }
    if (!shown.size && !checkpoint.outcomes.length) shown.add("retention");
    shownGroups.set(checkpoint, shown);
    const time = element("input", { properties: { value: checkpoint.time?.raw_value ?? "", placeholder: "e.g. 500 or more than 100 h" }, attributes: { "aria-label": `Time of time point ${index + 1}` } });
    time.id = `${prefix}-time`;
    const unit = element("input", { className: "process-unit", properties: { value: checkpoint.time ? checkpoint.time.unit ?? "" : "h", placeholder: "unit" }, attributes: { "aria-label": `Time unit of time point ${index + 1}` } });
    unit.id = `${prefix}-time-unit`;
    const state = mark(() => checkpoint.time);
    time.addEventListener("input", () => {
      if (checkpoint.time) problems.delete(checkpoint.time);
      setTime(checkpoint, time.value, unit.value);
      state.show();
      onChange(false);
    });
    unit.addEventListener("input", () => { if (checkpoint.time) checkpoint.time.unit = standardUnit(unit.value) || null; onChange(false); });
    const groups = OUTCOME_GROUPS.filter(group => shown.has(group.id));
    const outcomeFields = groups.flatMap(group => group.fields);
    const values = () => [...(checkpoint.time ? [checkpoint.time] : []), ...checkpoint.conditions, ...checkpoint.outcomes];
    const stages = otherRows(checkpoint.conditions, [], `${prefix}-condition`);
    return element("article", { className: "stability-point" }, [
      element("div", { className: "process-quenching-heading" }, [
        element("strong", { text: `Time point ${index + 1}` }),
        button("Remove", () => { test.checkpoints.splice(index, 1); onChange(true); },
          { className: "danger-link", properties: { type: "button", disabled: test.checkpoints.length < 2 }, attributes: { "aria-label": `Remove time point ${index + 1}` } }),
      ]),
      element("label", { className: "process-parameter stability-value" }, [element("span", { text: "time" }), time, unit, state.node]),
      ...groups.flatMap(group => [
        element("span", { className: "muted", text: `${group.label}: ${group.help}` }),
        ...group.fields.map(item => valueRow(checkpoint.outcomes, item, prefix)),
      ]),
      ...otherRows(checkpoint.outcomes, outcomeFields, prefix),
      element("div", { className: "process-presets" }, [
        ...OUTCOME_GROUPS.filter(group => !shown.has(group.id)).map(group => button(`+ ${group.label}`, () => { shown.add(group.id); onChange(true); })),
        button("+ Other result", addOther(checkpoint.outcomes)),
      ]),
      element("details", { className: "process-others", properties: { open: stages.length > 0 } }, [
        element("summary", { text: `Conditions that differ only at this time point (${stages.length})` }),
        ...stages,
        button("+ Condition", addOther(checkpoint.conditions)),
      ]),
      citeButton(`Time point ${index + 1}`, values, checkpoint),
    ]);
  });
  const addPoint = (group, first = false) => () => {
    const checkpoint = newCheckpoint(test);
    shownGroups.set(checkpoint, new Set([group]));
    if (first) test.checkpoints.unshift(checkpoint); else test.checkpoints.push(checkpoint);
    onChange(true);
  };

  return element("div", { className: "stability-form" }, [
    element("section", { className: "stability-section" }, [
      element("h3", { text: "1. What was aged, and how" }),
      element("p", { className: "muted", text: "One test per device group and stress. Storage and heat are two tests; pristine and treated devices are two tests." }),
      labelled("Aged devices", subject),
      element("p", { className: "muted", text: "Choose an individual device only if the paper says that this very cell was aged." }),
      labelled("Type of test (chooses the fields below; not saved)", typeSelect),
      type ? element("p", { className: "muted", text: type.help }) : null,
      labelled("Specimen label", label),
    ].filter(Boolean)),
    conditions,
    element("section", { className: "stability-section" }, [
      element("h3", { text: "3. Results at each time point" }),
      element("p", { className: "muted", text: "Only printed values; never read points off a curve." }),
      ...points,
      element("div", { className: "process-presets" }, [
        button("+ Time point: retained PCE", addPoint("retention")),
        button("+ Time point: PCE, Voc, Jsc, FF", addPoint("jv")),
        button("+ Initial values", addPoint("jv", true)),
        button("+ Time point: lifetime (T80, T90…)", addPoint("lifetime")),
      ]),
    ]),
  ]);
}
