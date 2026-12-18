// The picker page. State comes from Python (picker/app.py Bridge) on every call; the page only holds unsaved edits.
// Card files are untrusted, so every text from them goes through textContent, never innerHTML.
"use strict";

let state = null;
const edits = new Map(); // module id -> {enabled?: bool, options?: {key: value}}

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function api() {
  return window.pywebview.api;
}

async function call(name, ...args) {
  const reply = await api()[name](...args);
  state = reply;
  render();
  if (!reply.ok) showMessage(reply.error.message + (reply.error.hint ? " " + reply.error.hint : ""), true);
  return reply;
}

function showMessage(text, isError) {
  const box = $("message");
  box.hidden = !text;
  box.textContent = text || "";
  box.classList.toggle("error", Boolean(isError));
  box.classList.toggle("ok", !isError);
}

// Ready features: modules on the card, plus modules this picker can add to it.
function features() {
  const card = state.card ? state.card.modules : [];
  const rows = card.map((m) => ({ id: m.id, meta: m.metadata, card: m }));
  for (const meta of state.bundled) {
    if (!rows.some((row) => row.id === meta.id)) rows.push({ id: meta.id, meta, card: null });
  }
  return rows.sort((a, b) => (a.id < b.id ? -1 : 1));
}

function catalogEntry(id) {
  return state.catalog.find((entry) => entry.id === id);
}

function describe(meta, entry) {
  const parts = [];
  const method = meta ? meta.method : entry && entry.method;
  if (method !== null && method !== undefined) parts.push("Erlla method " + method);
  if (entry && entry.summary) parts.push(entry.summary);
  if (meta && meta.status === "untested") parts.push("not tested on a camera yet");
  return parts.join(" · ");
}

function isOn(row) {
  const edit = edits.get(row.id);
  if (edit && edit.enabled !== undefined) return edit.enabled;
  return row.card ? row.card.enabled : false;
}

function optionValue(row, key) {
  const edit = edits.get(row.id);
  if (edit && edit.options && key in edit.options) return edit.options[key];
  if (row.card && key in row.card.options) return row.card.options[key];
  return row.meta.options.find((o) => o.key === key).default;
}

function edit(row, change) {
  const current = edits.get(row.id) || {};
  const next = { ...current, ...change, options: { ...current.options, ...change.options } };
  if (next.enabled === (row.card ? row.card.enabled : false)) delete next.enabled;
  for (const [key, value] of Object.entries(next.options)) {
    const saved = row.card ? row.card.options[key] : undefined;
    if (value === saved) delete next.options[key];
  }
  if (next.enabled === undefined && Object.keys(next.options).length === 0) edits.delete(row.id);
  else edits.set(row.id, next);
  render();
}

function badges(row) {
  const out = [];
  const m = row.card;
  if (!m) out.push(["not on card", ""]);
  else if (m.problem) out.push(["broken", "bad", m.problem]);
  else if (m.compatibility === "incompatible") out.push(["needs loader update", "bad"]);
  if (m && m.quarantine === "tripped") out.push(["stopped after a crash", "warn", "The loader skips it until you retry."]);
  if (m && m.quarantine === "retry-pending") out.push(["retry on next start", "warn"]);
  if (m && m.last_result) out.push(["log", "", m.last_result]);
  return out;
}

function optionControl(row, spec) {
  const value = optionValue(row, spec.key);
  let input;
  if (spec.type === "int") {
    input = el("input");
    input.type = "number";
    if (spec.minimum !== null) input.min = spec.minimum;
    if (spec.maximum !== null) input.max = spec.maximum;
    input.value = value;
    input.addEventListener("change", () => edit(row, { options: { [spec.key]: input.value.trim() } }));
  } else {
    input = el("select");
    for (const choice of spec.choices) input.append(el("option", "", choice));
    input.value = value;
    input.addEventListener("change", () => edit(row, { options: { [spec.key]: input.value } }));
  }
  input.title = spec.title;
  if (row.meta.options.length === 1) return input;
  const label = el("label", "", spec.title);
  label.append(input);
  return label;
}

function readyRow(row) {
  const node = $("row-template").content.firstElementChild.cloneNode(true);
  const entry = catalogEntry(row.id);
  const on = isOn(row);
  const toggle = node.querySelector(".tg");
  const blocked = row.card && (row.card.problem || row.card.compatibility === "incompatible");
  toggle.classList.toggle("on", on);
  toggle.setAttribute("aria-checked", String(on));
  toggle.disabled = !state.card || (blocked && !on);
  toggle.addEventListener("click", () => edit(row, { enabled: !on }));
  node.querySelector(".name").textContent = row.meta ? row.meta.name : row.id;
  node.querySelector(".d").textContent = row.meta ? describe(row.meta, entry) : row.id + ".so";
  node.classList.toggle("changed", edits.has(row.id));
  for (const [text, kind, title] of badges(row)) {
    const badge = el("span", "b " + kind, text);
    if (title) badge.title = title;
    node.querySelector(".badges").append(badge);
  }
  const controls = node.querySelector(".controls");
  if (row.meta && state.card) for (const spec of row.meta.options) controls.append(optionControl(row, spec));
  if (row.card && row.card.quarantine === "tripped") {
    const retry = el("button", "btn", "Retry");
    retry.title = "Let the loader try this module once more at the next start.";
    retry.addEventListener("click", () => call("retry", row.id));
    controls.append(retry);
  }
  return node;
}

function plannedRow(entry) {
  const node = $("row-template").content.firstElementChild.cloneNode(true);
  node.classList.add("off");
  node.querySelector(".tg").disabled = true;
  node.querySelector(".name").textContent = entry.name;
  node.querySelector(".d").textContent = describe(null, entry);
  node.querySelector(".badges").append(el("span", "b", entry.status));
  return node;
}

function renderCard() {
  const card = state.card;
  $("card-label").textContent = card
    ? "Card: " + card.root + (card.size ? " · " + card.size : "") + (card.disabled ? " · pilot/disable: loads nothing" : "")
    : "No card chosen";
  const loader = card && card.loader;
  $("loader-text").textContent = !card
    ? "no card chosen"
    : loader
      ? "on card: loader " + loader.version + " for Sony " + loader.firmware
      : "no loader has run with this card yet";
  const staged = card && card.staged_update;
  $("loader-sub").textContent = staged
    ? "Update " + staged.version + " is on the card. Camera install: card in slot 1, Menu → Setup → Version."
    : "Camera install: card in slot 1, Menu → Setup → Version.";
  const stage = $("stage");
  stage.disabled = !card || state.releases.length === 0;
  stage.title = state.releases.length ? "" : "This picker build has no loader update.";
}

function render() {
  renderCard();
  const rows = features();
  const ready = $("ready");
  ready.replaceChildren(...rows.map(readyRow));
  $("ready-empty").hidden = rows.length > 0;
  const shown = new Set(rows.map((row) => row.id));
  const planned = state.catalog.filter((entry) => !shown.has(entry.id));
  $("planned").replaceChildren(...planned.map(plannedRow));
  $("planned-heading").hidden = planned.length === 0;
  $("save").disabled = !state.card || edits.size === 0;
}

async function save() {
  showMessage("");
  if (!(await call("prepare")).ok) return;
  for (const row of features()) {
    const change = edits.get(row.id);
    if (!change) continue;
    let reply;
    if (change.enabled !== undefined) {
      reply = row.card ? await call("set_enabled", row.id, change.enabled) : await call("add_module", row.id, change.enabled);
      if (!reply.ok) return;
    }
    if (Object.keys(change.options).length) {
      if (!row.card && change.enabled === undefined) {
        reply = await call("add_module", row.id, false);
        if (!reply.ok) return;
      }
      reply = await call("save_options", row.id, change.options);
      if (!reply.ok) return;
    }
    edits.delete(row.id);
  }
  render();
  showMessage("Saved. Changes take effect at the next camera start.", false);
}

async function stageLoader() {
  showMessage("");
  const release = [...state.releases].sort((a, b) => a.localeCompare(b, "en", { numeric: true })).at(-1); // 0.10 > 0.9
  if (!(await call("prepare")).ok) return;
  let reply = await call("stage_loader", release, false);
  if (!reply.ok && reply.error.code === "UPDATE_EXISTS") {
    if (!confirm("The card already holds a different BODYDATA.DAT. Replace it with loader " + release + "?")) return;
    showMessage("");
    reply = await call("stage_loader", release, true);
  }
  if (reply.ok) showMessage("Loader " + release + " is on the card. Put the card in slot 1, then Menu → Setup → Version.", false);
}

async function chooseCard() {
  showMessage("");
  const reply = await call("choose_card");
  if (reply.chosen) {
    edits.clear(); // unsaved edits belong to the card they were made on, even when a new card has the same path
    render();
  }
}

window.addEventListener("pywebviewready", async () => {
  $("choose").addEventListener("click", chooseCard);
  $("save").addEventListener("click", save);
  $("stage").addEventListener("click", stageLoader);
  await call("state");
});
