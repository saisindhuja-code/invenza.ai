// Invenza.ai front end: plain JavaScript, no build step.
// The server decides what each role may see; this file only shows the screens a role can use.
const $ = (id) => document.getElementById(id);
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const S = { me: null, st: null, week: 9, maxWeek: 9, weekday: "Fri", lang: "en", history: [], timers: [] };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const rupees = (n) => "₹" + Math.round(n).toLocaleString("en-IN");
const num = (n) => (n === null || n === undefined ? '<span class="na">—</span>' : esc(Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 })));
const fmt = (text) => esc(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>"); // escape first, then **bold**
const badge = (s, label) => `<span class="badge b-${esc(s)}">${esc(label || s.replace("_", " "))}</span>`;
const has = (p) => {
  const perms = S.me?.permissions || [];
  return perms.includes(p) || (p === "prices" && perms.includes("money")) || (p === "stock.low" && perms.includes("stock"));
};

async function api(path, opts = {}) {
  if (opts.json) {
    opts = { ...opts, method: opts.method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(opts.json) };
  }
  const res = await fetch(path, opts);
  if (res.status === 401) { location.href = "/login"; throw new Error("Please log in"); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.detail ? (typeof body.detail === "string" ? body.detail : "Check the form") : `Error ${res.status}`);
  return body;
}
const post = (path, json = {}) => api(path, { json });
const wk = () => `week=${S.week}`;

function evidenceHtml(list, n = 3) {
  return (list || []).slice(0, n).map((e) =>
    `<div class="quote">“${esc(e.note)}”<span class="meta">${esc(e.author)} · ${esc(e.day_label)}${e.time ? " " + esc(e.time) : ""}</span></div>`
  ).join("");
}
function alertsHtml(alerts) {
  if (!alerts.length) return `<div class="alert good">Nothing is running low right now.</div>`;
  return `<div class="alerts">${alerts.map((a) => `<div class="alert ${esc(a.level)}">${esc(a.text)}</div>`).join("")}</div>`;
}
function feedHtml(mems, actions = false) {
  return mems.length
    ? `<ul class="feed">${mems.slice().reverse().map((e) => {
        const tools = actions && (e.can_edit || e.can_delete);
        return `<li${tools ? ` class="has-tools"` : ""}>“${esc(e.note)}”<span class="meta">${esc(e.author)} · ${esc(e.day_label)} ${esc(e.time)} → ${esc(e.summary)}${e.edited_by ? ` · edited by ${esc(e.edited_by)}` : ""}</span>${tools ? memActions(e) : ""}</li>`;
      }).join("")}</ul>`
    : `<p class="empty">Nothing remembered yet.</p>`;
}
function flash(el, text, ok = true) {
  el.className = "msg-line " + (ok ? "ok" : "err");
  el.textContent = text;
}

// -- checking, fixing and deleting memories -----------------------------------------------
// One small form for every kind of note, built from the server's list of what each kind holds.
const DELETE_ASK = "Delete this memory? It will stop counting in orders and lessons. This can't be undone.";
const memUrl = (id) => `/api/memories/${encodeURIComponent(id)}`;
// Paper notes that drop into a savings jar one after another and pile up. The more the plan could
// save, the more notes go in (min up to max); none when there is no saving, so the jar stays honest.
const NOTE_SPOTS = [[-26, 4, -8], [24, 8, 6], [-4, 18, 12], [28, 24, -5], [-30, 32, 4], [6, 40, -14], [-14, 50, 7], [22, 58, -3], [0, 68, 10]];
function jarNotes(amount, max = 9, min = 6, step = 250) {
  const n = amount > 0 ? Math.min(max, Math.max(min, Math.ceil(amount / step))) : 0;
  return NOTE_SPOTS.slice(0, n).map(([x, y, r], i) =>
    `<b class="jar-note" style="--x:${x}px;--y:${y}px;--r:${r}deg;--x0:${i % 2 ? 7 : -7}px;--d:${(0.3 + i * 0.32).toFixed(2)}s"></b>`).join("");
}
// Line icons, drawn in the text colour so they follow the light and dark themes.
const glyph = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const GLYPH = {
  check: glyph(`<path d="M5 12.5l4.5 4.5L19 7.5"/>`),
  edit: glyph(`<path d="M4 20l1-4L16 5a2.1 2.1 0 0 1 3 3L8 19l-4 1Z"/><path d="M14 7l3 3"/>`),
  trash: glyph(`<path d="M4 7h16M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5M10 11v5M14 11v5"/>`),
  close: glyph(`<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>`),
  undo: glyph(`<path d="M9 14L4 9l5-5"/><path d="M4 9h10a5.5 5.5 0 0 1 0 11h-3"/>`),
  today: glyph(`<path d="M5 6l8 6-8 6V6Z"/><path d="M18 6v12"/>`),
  receive: glyph(`<path d="M12 3v9"/><path d="M8.5 8.5L12 12l3.5-3.5"/><path d="M4 13v5.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V13"/><path d="M4 13h4.5l1 2h5l1-2H20"/>`),
  copy: glyph(`<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6A1.5 1.5 0 0 0 14 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>`),
  send: glyph(`<path d="M20.5 3.5L10 14"/><path d="M20.5 3.5l-6.5 17-4-6.5-6.5-4 17-6.5Z"/>`),
  flame: glyph(`<path d="M12 21c-3.9 0-6.5-2.7-6.5-6.3 0-3 2-5.2 3.6-7 .4 1.7 1.4 2.9 2.6 3.3C11.4 8 12.6 5 15 3c.4 3.1 4 5.6 4 10.7 0 4.2-3.1 7.3-7 7.3Z"/>`),
  bell: glyph(`<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15l1.5-2Z"/><path d="M10 21a2 2 0 0 0 4 0"/>`),
  served: glyph(`<path d="M3 12.5l4 4L15.5 8"/><path d="M11.5 15.5l1 1L21 8"/>`),
  cancel: glyph(`<circle cx="12" cy="12" r="8.5"/><path d="M9 9l6 6M15 9l-6 6"/>`),
  seat: glyph(`<circle cx="9" cy="8" r="3.5"/><path d="M3 20c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5"/><path d="M15.5 11l2 2 4-4"/>`),
  noshow: glyph(`<circle cx="9" cy="8" r="3.5"/><path d="M3 20c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5"/><path d="M16.5 8.5l4 4M20.5 8.5l-4 4"/>`),
  bulb: glyph(`<path d="M9.5 18h5M10.5 21h3"/><path d="M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3Z"/>`),
  key: glyph(`<circle cx="8" cy="15.5" r="4"/><path d="M11 12.5l8.5-8.5M16.5 7l2.5 2.5M14 9.5l2 2"/>`),
  power: glyph(`<path d="M12 3v8"/><path d="M6.7 6.7a7.5 7.5 0 1 0 10.6 0"/>`),
};
// An icon-only button: the label is its tooltip and what a screen reader says.
const ibtn = (icon, label, attrs = "", cls = "") => `<button type="button" class="ibtn ${cls}" title="${esc(label)}" aria-label="${esc(label)}" ${attrs}>${GLYPH[icon]}</button>`;
const memActions = (e) => `<span class="row-tools">${e.can_edit ? ibtn("edit", "Edit", `data-mem-edit="${esc(e.event_id)}"`) : ""}${e.can_delete ? ibtn("trash", "Delete", `data-mem-del="${esc(e.event_id)}"`, "danger") : ""}</span>`;

async function noteSpec() {
  if (!S.noteSpec) S.noteSpec = await api("/api/notes/fields");
  return S.noteSpec;
}
function noteFormHtml(spec, kind, data, kindLabel) {
  const kinds = spec.kinds.some(([k]) => k === kind) ? spec.kinds : [[kind, kindLabel || kind], ...spec.kinds];
  const sel = (key, list, value, blank) => `<select data-key="${esc(key)}">${blank ? `<option value="">—</option>` : ""}${list.map(([v, l]) => `<option value="${esc(v)}"${String(value ?? "") === String(v) ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  const unitOf = (ing) => (spec.options.ingredient.find((x) => x[0] === ing) || [])[2] || "kg";
  const field = (f) => {
    const v = data[f.key] ?? "";
    let input;
    if (f.type === "ingredient") input = sel(f.key, (kind === "rule" ? [["any", "Anything"]] : []).concat(spec.options.ingredient), kind === "rule" ? (v || "any") : v, kind !== "rule");
    else if (f.type === "supplier") input = sel(f.key, spec.options.supplier, v, true);
    else if (f.type === "weekday") input = sel(f.key, spec.options.weekday, v || "any", false);
    else if (f.type === "event") input = sel(f.key, spec.options.event, v, false);
    else if (f.type === "time") input = `<input type="time" data-key="${esc(f.key)}" value="${esc(v)}">`;
    else input = `<input type="number" data-key="${esc(f.key)}" min="0" step="${f.type === "count" ? 1 : 0.1}" value="${esc(v)}">`;
    const unit = f.type === "number" && !/price/.test(f.key) ? ` (${esc(unitOf(data.ingredient))})` : "";
    return `<label>${esc(f.label)}${unit}${input}</label>`;
  };
  return `<div class="note-fields"><label>Kind of note${sel("__kind", kinds, kind, false)}</label>${(spec.fields[kind] || []).map(field).join("")}</div>`;
}
function readNoteForm(box) {
  const kind = box.querySelector('[data-key="__kind"]').value;
  const data = {};
  box.querySelectorAll("[data-key]").forEach((i) => { if (i.dataset.key !== "__kind" && i.value !== "") data[i.dataset.key] = i.value; });
  return { kind, data };
}
function mountNoteForm(box, spec, kind, data, kindLabel) {
  const render = (k, d) => {
    box.innerHTML = noteFormHtml(spec, k, d, kindLabel);
    // A new kind keeps the details it shares with the old one (supplier, item…).
    box.querySelector('[data-key="__kind"]').addEventListener("change", () => { const cur = readNoteForm(box); render(cur.kind, cur.data); });
    box.querySelector('[data-key="ingredient"]')?.addEventListener("change", () => { const cur = readNoteForm(box); render(cur.kind, cur.data); });
  };
  render(kind, data || {});
}

// The Fix dialog: change a memory's details, or delete it. onDone(item) after a save, onDone(null) after a delete.
async function openMemoryEditor(item, onDone) {
  const spec = item.can_edit ? await noteSpec() : null;
  const dlg = $("mem-dialog");
  dlg.innerHTML = `<div class="mem-edit">
      <div class="mem-edit-head"><h2>Fix this memory</h2>${ibtn("close", "Close", `data-act="cancel"`)}</div>
      <p class="small muted">“${esc(item.note)}”<br>${esc(item.author)} · ${esc(item.day_label)} ${esc(item.time)}</p>
      <div id="mem-fields"></div>
      <div class="mem-edit-foot">${item.can_delete ? ibtn("trash", "Delete this memory", `data-act="delete"`, "danger") : "<span></span>"}${item.can_edit ? ibtn("check", "Save changes", `data-act="save"`, "primary") : ""}</div>
      <div class="msg-line" id="mem-msg"></div></div>`;
  const box = dlg.querySelector("#mem-fields");
  if (item.can_edit) mountNoteForm(box, spec, item.kind, item.data, item.kind_label);
  else box.innerHTML = `<p class="small">${esc(item.summary)}</p><p class="small muted">Made by the app from a bill or the POS, so it can't be edited.</p>`;
  dlg.querySelector('[data-act="cancel"]').addEventListener("click", () => dlg.close());
  dlg.querySelector('[data-act="save"]')?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      const r = await api(memUrl(item.event_id), { method: "PUT", json: readNoteForm(box) });
      dlg.close();
      if (onDone) await onDone(r.item);
    } catch (err) { flash($("mem-msg"), err.message, false); btn.disabled = false; }
  });
  dlg.querySelector('[data-act="delete"]')?.addEventListener("click", async () => {
    if (!confirm(DELETE_ASK)) return;
    try {
      await api(memUrl(item.event_id), { method: "DELETE" });
      dlg.close();
      if (onDone) await onDone(null);
    } catch (err) { flash($("mem-msg"), err.message, false); }
  });
  dlg.showModal();
  box.querySelector("select, input")?.focus(); // start on the first detail, not on the close icon
}
function wireMemActions(root, mems, reload) {
  const byId = Object.fromEntries(mems.map((m) => [m.event_id, m]));
  root.querySelectorAll("[data-mem-edit]").forEach((b) => b.addEventListener("click", () => openMemoryEditor(byId[b.dataset.memEdit], reload)));
  root.querySelectorAll("[data-mem-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm(DELETE_ASK)) return;
    b.disabled = true;
    try { await api(memUrl(b.dataset.memDel), { method: "DELETE" }); await reload(); } catch (err) { b.disabled = false; alert(err.message); }
  }));
}
// "✓ Saved to memory: …  [Fix] [Undo]", right after a note is saved (quick forms and the chat).
function savedLine(el, item, after) {
  const draw = (it, fixed) => {
    el.innerHTML = `✓ ${fixed ? "Fixed" : "Saved to memory"}: ${esc(it.summary)} <span class="row-tools">${ibtn("edit", "Fix", "data-fix")}${ibtn("undo", "Undo", "data-undo")}</span>`;
    el.querySelector("[data-fix]").addEventListener("click", async () => {
      try {
        const cur = await api(memUrl(it.event_id));
        openMemoryEditor(cur, async (upd) => { if (upd) draw(upd, true); else el.textContent = "Removed from memory."; if (after) await after(); });
      } catch (err) { el.append(" " + err.message); }
    });
    el.querySelector("[data-undo]").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      try { await api(memUrl(it.event_id), { method: "DELETE" }); el.textContent = "Removed from memory."; if (after) await after(); }
      catch (err) { btn.disabled = false; el.append(" " + err.message); }
    });
  };
  draw(item, false);
}

// -- icons --------------------------------------------------------------------------
const navSvg = (inner) => `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">${inner}</svg>`;
const ICONS = {
  overview: navSvg(`
    <path d="M3 10.5L12 3l9 7.5V20a1.5 1.5 0 0 1-1.5 1.5H14.5v-5.5h-5v5.5H4.5A1.5 1.5 0 0 1 3 20v-9.5Z" fill="#22c55e"/>
    <path d="M12 3l9 7.5-1.5 1.7L12 6 4.5 12.2 3 10.5 12 3Z" fill="#86efac"/>
    <rect x="9.5" y="15.5" width="5" height="6" rx="0.8" fill="#14532d"/>
  `),
  savings: navSvg(`
    <path d="M12 20V11" stroke="#34d399" stroke-width="2" stroke-linecap="round"/>
    <path d="M12 13C12 8.5 8 5.5 3.5 6C3.5 10.5 6.8 13.5 12 13Z" fill="#4ade80"/>
    <path d="M12 11C12 6.8 15.8 4 20.5 4.5C20.5 9 17.2 11.8 12 11Z" fill="#22c55e"/>
    <ellipse cx="12" cy="20.5" rx="6" ry="1.6" fill="#15803d"/>
  `),
  kitchen: navSvg(`
    <path d="M7 10a4 4 0 0 1 .4-7.9A5 5 0 0 1 16.6 2.1 4 4 0 0 1 17 10H7Z" fill="#86efac"/>
    <rect x="7" y="11" width="10" height="4" rx="1" fill="#22c55e"/>
    <path d="M4 17h16v1.5a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 18.5V17Z" fill="#16a34a"/>
  `),
  planner: navSvg(`
    <rect x="5" y="4" width="14" height="17" rx="2" fill="#22c55e"/>
    <rect x="8.5" y="2" width="7" height="3.5" rx="1" fill="#86efac"/>
    <path d="M8.5 10.5l1.5 1.5 3-3M8.5 15.5l1.5 1.5 3-3" stroke="#052e16" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M14.5 10.5h2.5M14.5 15.5h2.5" stroke="#052e16" stroke-width="1.8" stroke-linecap="round"/>
  `),
  deliveries: navSvg(`
    <path d="M2 7h3.5M1 10.5h4.5M2.5 14h3" stroke="#86efac" stroke-width="1.6" stroke-linecap="round"/>
    <rect x="6" y="6" width="9.5" height="9.5" rx="1.2" fill="#22c55e"/>
    <path d="M15.5 9h3.8l2.7 3.2v3.3h-6.5V9Z" fill="#4ade80"/>
    <circle cx="9.5" cy="17.5" r="2" fill="#86efac"/>
    <circle cx="18.5" cy="17.5" r="2" fill="#86efac"/>
  `),
  bills: navSvg(`
    <path d="M4 7.5A2.5 2.5 0 0 1 6.5 5h10A1.5 1.5 0 0 1 18 6.5V8H6.5A2.5 2.5 0 0 1 4 7.5Z" fill="#86efac"/>
    <rect x="3.5" y="7.5" width="16.5" height="12" rx="2.5" fill="#22c55e"/>
    <rect x="14.5" y="11.5" width="6" height="4" rx="1.2" fill="#15803d"/>
    <circle cx="17" cy="13.5" r="1" fill="#86efac"/>
  `),
  buy: navSvg(`
    <path d="M2.5 4h2.8l2.2 10.2a1.5 1.5 0 0 0 1.5 1.2h8.8a1.5 1.5 0 0 0 1.4-1.1L21 7.5H6.2" stroke="#4ade80" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="M7 8.5h13l-1.3 5.5H8.2L7 8.5Z" fill="#22c55e"/>
    <circle cx="9.5" cy="19" r="1.7" fill="#86efac"/>
    <circle cx="17.5" cy="19" r="1.7" fill="#86efac"/>
  `),
  stock: navSvg(`
    <path d="M12 2.5L20.5 7v10L12 21.5 3.5 17V7L12 2.5Z" fill="#22c55e"/>
    <path d="M12 2.5L20.5 7 12 11.5 3.5 7 12 2.5Z" fill="#86efac"/>
    <path d="M12 11.5l8.5-4.5v10L12 21.5v-10Z" fill="#16a34a"/>
  `),
  orders: navSvg(`
    <path d="M6 3h8.5L19 7.5V19.5A1.5 1.5 0 0 1 17.5 21h-11A1.5 1.5 0 0 1 5 19.5v-15A1.5 1.5 0 0 1 6.5 3Z" fill="#22c55e"/>
    <path d="M14.5 3v4.5H19L14.5 3Z" fill="#86efac"/>
    <path d="M8.5 11h7M8.5 14.5h7M8.5 18h4.5" stroke="#052e16" stroke-width="1.8" stroke-linecap="round"/>
  `),
  reservations: navSvg(`
    <rect x="3.5" y="5" width="17" height="15.5" rx="2.2" fill="#22c55e"/>
    <path d="M3.5 9.5h17V7.2A2.2 2.2 0 0 0 18.3 5H5.7a2.2 2.2 0 0 0-2.2 2.2v2.3Z" fill="#86efac"/>
    <path d="M8 3.2v3M16 3.2v3" stroke="#86efac" stroke-width="2" stroke-linecap="round"/>
    <rect x="7" y="12" width="2.2" height="2.2" rx="0.5" fill="#052e16"/>
    <rect x="11" y="12" width="2.2" height="2.2" rx="0.5" fill="#052e16"/>
    <rect x="15" y="12" width="2.2" height="2.2" rx="0.5" fill="#052e16"/>
    <rect x="7" y="15.8" width="2.2" height="2.2" rx="0.5" fill="#052e16"/>
    <rect x="11" y="15.8" width="2.2" height="2.2" rx="0.5" fill="#052e16"/>
  `),
  sales: navSvg(`
    <rect x="4" y="14" width="3.5" height="6.5" rx="0.8" fill="#16a34a"/>
    <rect x="10.2" y="11" width="3.5" height="9.5" rx="0.8" fill="#22c55e"/>
    <rect x="16.5" y="7.5" width="3.5" height="13" rx="0.8" fill="#4ade80"/>
    <path d="M4.5 10.5L10.5 6.5l3.5 2L19.5 3.5M16.2 3.5h3.3v3.3" stroke="#86efac" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
  `),
  suppliers: navSvg(`
    <path d="M3 12.5l4-4 4.5 3 4.5-3 5 4-3.5 4.5-4-2.5-2 2-2-2-4 2.5L3 12.5Z" fill="#22c55e"/>
    <path d="M7 8.5l4.5 3L16 8.5l3 2.5-4 4-3.5-2.5L8 15l-3.5-3.5L7 8.5Z" fill="#86efac"/>
  `),
  memory: navSvg(`
    <path d="M9.5 4a3 3 0 0 0-3 3v.5a2.8 2.8 0 0 0-2 2.7 2.8 2.8 0 0 0 1 2.1A2.8 2.8 0 0 0 5 14a3 3 0 0 0 3 3h1.5V4Z" fill="#4ade80"/>
    <path d="M14.5 4a3 3 0 0 1 3 3v.5a2.8 2.8 0 0 1 2 2.7 2.8 2.8 0 0 1-1 2.1A2.8 2.8 0 0 1 19 14a3 3 0 0 1-3 3h-1.5V4Z" fill="#22c55e"/>
    <path d="M12 4v14" stroke="#052e16" stroke-width="1.5"/>
    <path d="M7.5 9.5h2M7.5 13h2M14.5 9.5h2M14.5 13h2" stroke="#052e16" stroke-width="1.4" stroke-linecap="round"/>
  `),
  log: navSvg(`
    <path d="M15.5 4.5l4 4L9 19H5v-4L15.5 4.5Z" fill="#22c55e"/>
    <path d="M14 6l4 4 1.5-1.5-4-4L14 6Z" fill="#86efac"/>
    <path d="M4 20.5h16" stroke="#4ade80" stroke-width="1.8" stroke-linecap="round"/>
  `),
  team: navSvg(`
    <circle cx="9" cy="8.5" r="3" fill="#4ade80"/>
    <path d="M3.5 18.5c0-3 2.5-5 5.5-5s5.5 2 5.5 5v1H3.5v-1Z" fill="#22c55e"/>
    <circle cx="16.5" cy="9.5" r="2.3" fill="#86efac"/>
    <path d="M14.5 18.5c.4-2.2 2-3.7 4-3.7 1.7 0 3 1.2 3 3.7v1h-7v-1Z" fill="#16a34a"/>
  `),
};

// -- screens ------------------------------------------------------------------------
// Each screen: who can open it (a permission), its title, and how to draw it.
const VIEWS = {
  overview: { perm: "money", icon: ICONS.overview, title: "Dashboard", sub: "Your restaurant at a glance", draw: drawOverview },
  savings: { perm: "money", icon: ICONS.savings, title: "Waste to Wealth", sub: "What you could save by not over-ordering", draw: drawSavings },
  kitchen: { perm: "prep", icon: ICONS.kitchen, title: "Kitchen today", sub: "What to prep and what memory says about today", draw: drawKitchen, owner: false },
  planner: { perm: "plan", icon: ICONS.planner, title: "Order planner", sub: "What to order, and why: from sales and the kitchen's memory", draw: drawPlanner },
  deliveries: { perm: "deliveries", icon: ICONS.deliveries, title: "Today's deliveries", sub: "Weigh, check and receive what suppliers bring", draw: drawDeliveries },
  bills: { perm: "bills", icon: ICONS.bills, title: "Bills & spend", sub: "Scan a bill: the AI reads the store, items and total; code checks the maths; price rises go to memory", draw: drawBills },
  buy: { perm: "buy", icon: ICONS.buy, title: "Buy list", sub: "Tomorrow's restock order, worked out from stock, sales and memory", draw: drawBuy },
  stock: { perm: "stock.low", icon: ICONS.stock, title: "Stock", sub: "What's in the kitchen now and what will run out today", draw: drawStock },
  orders: { perm: "orders.kitchen", icon: ICONS.orders, title: "Orders", sub: "Customer orders today", draw: drawOrders },
  reservations: { perm: "reservations.view", icon: ICONS.reservations, title: "Table bookings", sub: "The next 7 days", draw: drawReservations },
  sales: { perm: "sales", icon: ICONS.sales, title: "Sales & rush hours", sub: "When you're busy and what sells", draw: drawSales },
  suppliers: { perm: "suppliers", icon: ICONS.suppliers, title: "Suppliers & ideas", sub: "Who to trust, and dishes worth adding", draw: drawSuppliers },
  memory: { perm: "memory", icon: ICONS.memory, title: "Memory", sub: "What Invenza.ai has learned from the kitchen", draw: drawMemory },
  log: { perm: "notes", icon: ICONS.log, title: "Log something", sub: "Tell the memory what happened. It will use it next time.", draw: drawLog, owner: false },
  team: { perm: "team", icon: ICONS.team, title: "Team & logins", sub: "Who can log in, and what they see", draw: drawTeam },
};
const ORDER = {
  owner: ["overview", "savings", "planner", "stock", "deliveries", "bills", "buy", "orders", "reservations", "sales", "suppliers", "memory", "team"],
  chef: ["kitchen", "orders", "stock", "reservations", "sales", "log"],
  worker: ["deliveries", "bills", "buy", "stock", "log"],
};
const visibleViews = () => (ORDER[S.me.role] || []).filter((v) => has(VIEWS[v].perm));

function buildNav() {
  $("nav").innerHTML = visibleViews().map((v) =>
    `<a href="#${v}" data-v="${v}" title="${esc(VIEWS[v].title)}"><span class="ico">${VIEWS[v].icon}</span><span class="lbl">${esc(VIEWS[v].title)}</span></a>`).join("");
}

async function route() {
  S.timers.forEach(clearInterval);
  S.timers = [];
  if (window.stopBriefSpeech) window.stopBriefSpeech(); // stop Monday message audio when you leave the screen
  const allowed = visibleViews();
  let v = location.hash.slice(1);
  if (!allowed.includes(v)) { v = allowed.includes(S.me.home) ? S.me.home : allowed[0]; history.replaceState(null, "", "#" + v); }
  document.querySelectorAll("#nav a").forEach((a) => {
    if (a.dataset.v === v) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const view = VIEWS[v];
  $("page-title").textContent = view.title;
  $("page-sub").textContent = view.sub;
  document.title = `${view.title} · Invenza.ai`;
  // A fresh box per visit: if an older screen finishes loading late, it fills a box no longer on the page.
  const el = document.createElement("div");
  el.className = "view-inner";
  el.innerHTML = `<p class="empty">Loading…</p>`;
  $("view").replaceChildren(el);
  try {
    await view.draw(el);
  } catch (e) {
    el.innerHTML = `<div class="alert bad">Couldn't load this screen: ${esc(e.message)}</div>`;
  }
}

function replayBanner() {
  if (S.week >= S.maxWeek || !has("replay")) return "";
  return `<div class="replay-banner"><span>Replay mode: memory only up to ${esc(S.st.as_of_label)}. Money and plans on this screen use that.</span>
    ${ibtn("today", "Back to today", "data-back-today")}</div>`;
}
function wireBanner(el) {
  el.querySelector("[data-back-today]")?.addEventListener("click", async () => { S.week = S.maxWeek; await loadState(); route(); });
}

// -- owner: today ---------------------------------------------------------------------
async function drawOverview(el) {
  const [orders, res, stock, lessons, mems, del, plan, pop, savings] = await Promise.all([
    api("/api/orders"), api("/api/reservations?days=1"), api("/api/stock"), api(`/api/lessons?${wk()}`),
    api(`/api/memories?${wk()}&limit=6`), api("/api/deliveries"), api(`/api/plan?${wk()}&weekday=Fri`), api(`/api/popular?${wk()}`),
    api(`/api/savings?${wk()}`).catch(() => ({ estimated_amount: 0, lines: [] })),
  ]);
  const covers = res.covers_by_day[S.st.today] || 0;
  const pending = del.rows.filter((r) => r.status === "pending");
  const live = orders.counts.new + orders.counts.cooking + orders.counts.ready;
  const change = pop.prev_revenue ? Math.round((pop.revenue - pop.prev_revenue) / pop.prev_revenue * 100) : null;
  const alerts = (stock.alerts || []).slice(0, 2);
  const savingsAmount = Number(savings.estimated_amount || 0);
  // The plan does not tag a reason per rupee, so split the estimate by the usual cause mix.
  const contributionShares = [
    ["Waste reduction", 8, `<path d="M3 5h8M6 5V3.5h2V5M4.2 5l.5 7.5h4.6L9.8 5"/>`],
    ["Better buying", 10, `<path d="M2 3h1.6l1 6.2h6.1L12 5H4.4"/><circle cx="5.4" cy="11.4" r="1"/><circle cx="10.4" cy="11.4" r="1"/>`],
    ["Better inventory planning", 4, `<path d="M2.5 5.5 7 3l4.5 2.5v5L7 13 2.5 10.5z"/><path d="M2.5 5.5 7 8l4.5-2.5M7 8v5"/>`],
  ];
  const shareSum = contributionShares.reduce((a, s) => a + s[1], 0);
  const contributions = contributionShares.map(([label, share, path]) =>
    `<li><span class="gs-ico" aria-hidden="true"><svg viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">${path}</svg></span><span class="gs-name">${label}</span><span class="gs-amt">~ ${rupees(Math.round(savingsAmount * share / shareSum))}</span></li>`).join("");
  const alertMarkup = alerts.length
    ? alerts.map((a) => `<div class="attention-row"><span class="attention-dot ${esc(a.level || "warn")}"></span><div>${esc(a.text)}</div><a href="#stock" class="small">View</a></div>`).join("")
    : `<p class="empty">No stock problems right now.</p>`;
  el.innerHTML = `${replayBanner()}
    <section class="welcome-line"><div><p class="welcome-eyebrow">YOUR RESTAURANT AT A GLANCE</p><h2>${greeting()}</h2><p>Here’s what’s happening in your kitchen today.</p></div><span class="today-stamp">${esc(S.st.today_label || "Today")}</span></section>
    <div class="tiles dashboard-metrics">
      <a class="tile metric-saved" href="#savings"><div class="metric-icon">₹</div><div><div class="label">Possible saving, next order</div><div class="value">${rupees(savingsAmount)}</div><div class="sub">By buying only what you need · <span>View details →</span></div></div></a>
      <a class="tile" href="#orders"><div class="metric-icon">▣</div><div><div class="label">Orders today</div><div class="value">${orders.orders.length - orders.counts.cancelled}</div><div class="sub">${live} currently in the kitchen</div></div></a>
      <a class="tile" href="#deliveries"><div class="metric-icon">□</div><div><div class="label">Deliveries pending</div><div class="value">${pending.length}</div><div class="sub">${pending.length ? "Waiting to be checked in" : "All caught up"}</div></div></a>
    </div>
    <div class="dashboard-middle">
      <section class="card garden-summary">
        <div class="card-head"><h2>Savings garden</h2><a href="#savings" class="small">View details →</a></div>
        <div class="garden-summary-body"><div class="mini-jar" aria-hidden="true"><span>₹</span><span>₹</span><span>₹</span>${jarNotes(savingsAmount, 6, 4)}</div><div><p class="label">TOTAL ESTIMATED SAVINGS</p><div class="garden-total">${rupees(savingsAmount)}</div><p class="muted">${savings.lines?.length ? `${savings.lines.length} ingredient${savings.lines.length === 1 ? "" : "s"} contributing to this estimate.` : "Nothing to save on this order yet."}</p></div><div class="garden-side"><h3>This month’s contribution</h3><ul>${contributions}</ul></div></div>
      </section>
      <section class="card attention-card"><div class="card-head"><h2>Needs your attention</h2><a href="#stock" class="small">Stock →</a></div>${alertMarkup}<div class="attention-foot">${pending.length ? `${pending.length} ${pending.length === 1 ? "delivery" : "deliveries"} still expected today.` : "Deliveries are up to date."}</div></section>
    </div>
    <section class="card quick-actions-card"><div class="card-head"><h2>Quick actions</h2><span class="muted">The things you do most.</span></div><div class="quick-actions">
      <a href="#stock"><span>▣</span><b>Check stock</b><small>See what’s running low</small></a>
      <a href="#planner"><span>✳</span><b>Plan the next order</b><small>What to buy, and from whom</small></a>
      <a href="#sales"><span>▥</span><b>View reports</b><small>Sales and rush hours</small></a>
    </div></section>
    <div class="dashboard-lower"><section class="card"><div class="card-head"><div><h2>Friday’s order</h2><p class="muted">For ${esc(plan.target_label)}</p></div><a href="#planner" class="small">Open planner →</a></div><div class="headline">${plan.event ? `<span class="event-tag">${esc(plan.event.label)}</span>` : ""}${esc(plan.headline)}</div>${plan.lines.filter((l) => l.reasons.length).slice(0, 2).map((l) => `<div class="why"><div class="why-text">${esc(l.name)}: ${esc(l.reasons[0].text)}</div>${l.reasons[0].money ? `<div class="why-money">${esc(l.reasons[0].money)}</div>` : ""}${evidenceHtml(l.reasons[0].evidence, 1)}</div>`).join("")}</section>
      <section class="card"><div class="card-head"><h2>What the kitchen learned</h2><a href="#memory" class="small">See all →</a></div>${lessons.lessons.length ? `<ol class="lessons">${lessons.lessons.slice(0, 3).map((x) => `<li>${esc(x.text)}</li>`).join("")}</ol>` : `<p class="empty">Nothing learned yet.</p>`}</section></div>`;
  wireBanner(el);
}

// -- owner: order planner (the replay demo) ---------------------------------------------
function replayCard() {
  const labels = ["Day 1"];
  for (let w = 1; w < S.maxWeek; w++) labels.push(`Wk ${w}`);
  labels.push("Today");
  const sub = S.week === 0 ? "Day 1: Invenza.ai has just been switched on and remembers nothing."
    : S.week >= S.maxWeek ? `Today. Remembers every kitchen message up to ${S.st.today_label}.`
      : `Replaying: remembers ${S.week} week${S.week > 1 ? "s" : ""}, up to ${S.st.as_of_label}.`;
  return `<section class="card replay" aria-label="Memory replay">
      <div class="replay-head"><div><div class="replay-title">Memory replay</div><div class="replay-sub">${esc(sub)}</div></div>
      <div class="replay-count"><span>${S.st.memory_count}</span> kitchen events remembered</div></div>
      <input type="range" id="week" min="0" max="${S.maxWeek}" step="1" value="${S.week}" aria-label="Weeks of memory">
      <div class="replay-ticks">${labels.map((l) => `<span>${esc(l)}</span>`).join("")}</div>
    </section>`;
}
function wireReplay(el, redraw) {
  let t = null;
  el.querySelector("#week").addEventListener("input", (e) => {
    S.week = Number(e.target.value);
    clearTimeout(t);
    t = setTimeout(async () => { await loadState(); redraw(); }, 150);
  });
}

async function drawSavings(el) {
  const data = await api(`/api/savings?${wk()}`);
  const hasSavings = Number(data.estimated_amount) > 0;
  const causes = data.lines.length
    ? data.lines.map((line) => `
      <article class="card" style="margin:0">
        <div class="card-head">
          <div><h3 style="margin:0">${esc(line.name)}</h3>
            <p class="muted small">We plan to buy ${num(line.reduced_qty)} ${esc(line.unit)} less than the sales-only estimate.</p></div>
          <strong class="value" style="white-space:nowrap">${rupees(line.estimated_amount)}</strong>
        </div>
        <p class="small muted" style="margin:8px 0 0">Sales-only plan: ${num(line.sales_only)} ${esc(line.unit)} · Invenza.ai plan: ${num(line.recommended)} ${esc(line.unit)}</p>
      </article>`).join("")
    : `<div class="alert">No order reduction has been identified for this plan yet. A saving shows up here only when the plan really buys less.</div>`;

  el.innerHTML = `
    <section class="card savings-garden">
      <div class="savings-copy">
        <p class="label">SAVINGS GARDEN</p>
        <p class="savings-kicker">POSSIBLE SAVING, NEXT ORDER</p>
        <div class="savings-total">${rupees(data.estimated_amount)}</div>
        <h2>${hasSavings ? "This is money you don't have to spend." : "Nothing to save on this order yet."}</h2>
        <p class="muted">${hasSavings ? "The plan buys less than sales alone would suggest. The difference is below." : "When the plan buys less than sales alone would suggest, the difference shows up here."}</p>
        <div class="savings-memory">${badge(data.memory_used ? "good" : "warn", data.memory_used ? "Kitchen memory used" : "Memory not used for this plan")}</div>
      </div>
      <div class="savings-jar-wrap" role="img" aria-label="${hasSavings ? "A glass savings jar filling up with rupee notes, on top of golden coins, with a growing green sprout" : "A glass savings jar with golden rupee coins and a growing green sprout"}">
        <div class="garden-glow"></div>
        <div class="garden-sprout"><span class="sprout-stem"></span><span class="sprout-leaf left"></span><span class="sprout-leaf right"></span></div>
        <div class="savings-jar"><div class="jar-neck"></div><div class="jar-coins"><i>₹</i><i>₹</i><i>₹</i><i>₹</i><i>₹</i></div>${jarNotes(Number(data.estimated_amount))}<div class="jar-shine"></div></div>
        <span class="garden-caption">A little saved on every order.</span>
      </div>
    </section>
    <section class="card">
      <div class="card-head"><div><h2>Where could this money be saved?</h2>
        <p class="muted">Each item below shows what changed and its estimated value.</p></div>
        <strong>${data.lines.length} ${data.lines.length === 1 ? "cause" : "causes"}</strong></div>
      <div class="cards" style="grid-template-columns:repeat(auto-fit,minmax(260px,1fr))">${causes}</div>
    </section>
    <section class="card">
      <h2>How Invenza.ai helps</h2>
      <p>A sales report counts a match night like any other day, so it can tell you to buy too much. Invenza.ai remembers which nights were unusual and plans for a normal one. The gap between the two orders is what you see here.</p>
      <p class="small muted">How we calculate this: (sales-only quantity − Invenza.ai quantity) × latest supplier price. ${esc(data.disclaimer)}</p>
    </section>
    <section class="card" style="background:var(--accent-soft)">
      <h2>Good food belongs on plates, not in the bin.</h2>
      <p style="margin-bottom:0">If something gets thrown away tonight, log it, so everyone can see when it keeps happening.</p>
    </section>`;
}

async function drawPlanner(el) {
  el.innerHTML = `${replayCard()}
    <div class="grid2">
      <section class="card">
        <div class="card-head"><div><h2>What to order</h2><p class="muted" id="order-sub">…</p></div>
          <div class="days" role="tablist" aria-label="Day to order for">${WEEKDAYS.map((d) => `<button type="button" role="tab" data-day="${d}" aria-selected="${d === S.weekday}">${d}</button>`).join("")}</div></div>
        <div class="headline" id="headline">…</div>
        <div class="table-wrap"><table class="t order">
          <thead><tr><th>Item</th><th class="num" title="What was ordered last time on this day">Usual</th>
            <th class="num" title="A forecast from POS sales only, like billing software would make">Sales-only</th>
            <th class="num kr">Invenza.ai</th><th>Supplier</th><th class="num">Cost</th></tr></thead>
          <tbody id="order-rows"></tbody></table></div>
        <p class="footnote">Code does the maths. Memory gives the reasons. Click a row to see the kitchen messages behind it.</p>
      </section>
      <section class="card">
        <div class="card-head"><div><h2>Monday message</h2><p class="muted" id="brief-sub">Last week in plain words</p></div>
          <div class="toolbar">
            <select id="lang" aria-label="Language">
              ${[["en", "English"], ["hinglish", "Hinglish"], ["hi", "हिन्दी"], ["kn", "ಕನ್ನಡ"]].map(([v, l]) => `<option value="${v}" ${v === S.lang ? "selected" : ""}>${l}</option>`).join("")}
            </select>
            <button class="btn ghost" id="speak" type="button">Read aloud</button>
          </div></div>
        <div class="bubble" id="brief-text">…</div>
        <p class="footnote" id="brief-note"></p>
      </section>
    </div>`;
  wireReplay(el, () => drawPlanner(el));
  el.querySelectorAll(".days button").forEach((b) => b.addEventListener("click", () => {
    S.weekday = b.dataset.day;
    el.querySelectorAll(".days button").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    loadPlan();
  }));
  el.querySelector("#lang").addEventListener("change", (e) => { S.lang = e.target.value; loadBrief(); });
  // Read aloud button: one click starts, a second click stops.
  const speakBtn = el.querySelector("#speak");
  let reading = false;
  const setSpeakLabel = (on) => {
    speakBtn.textContent = on ? "Stop reading" : "Read aloud";
    speakBtn.setAttribute("aria-pressed", String(on));
  };
  const stopSpeech = () => {
    reading = false;
    if ("speechSynthesis" in window) {
      speechSynthesis.cancel();
      // Some browsers keep a cancelled utterance paused. Resume clears it.
      if (speechSynthesis.paused) speechSynthesis.resume();
    }
    setSpeakLabel(false);
  };
  window.stopBriefSpeech = stopSpeech;
  setSpeakLabel(false);
  speakBtn.addEventListener("click", () => {
    if (!("speechSynthesis" in window)) return alert("This browser cannot read aloud.");
    if (reading) return stopSpeech();
    stopSpeech();
    const u = new SpeechSynthesisUtterance($("brief-text").textContent.replace(/₹/g, "rupees "));
    u.lang = { en: "en-IN", hinglish: "en-IN", hi: "hi-IN", kn: "kn-IN" }[S.lang] || "en-IN";
    u.rate = 0.95;
    u.onend = stopSpeech;
    u.onerror = stopSpeech;
    reading = true;
    setSpeakLabel(true);
    speechSynthesis.speak(u);
  });
  await Promise.all([loadPlan(), loadBrief()]);
}

async function loadPlan() {
  const p = await api(`/api/plan?${wk()}&weekday=${S.weekday}`);
  $("order-sub").innerHTML = `For <b>${esc(p.target_label)}</b>` + (p.memory_used ? ` · using ${p.memory_events} remembered kitchen events` : " · no memory yet");
  $("headline").innerHTML = (p.event ? `<span class="event-tag">${esc(p.event.label)}</span>` : "") + esc(p.headline);
  const rows = p.lines.map((l, i) => {
    const why = l.reasons.length + l.warnings.length;
    const changed = l.usual !== null && l.recommended !== l.usual && l.reasons.length;
    const supChanged = l.usual_supplier && l.usual_supplier !== l.supplier.code;
    const whyHtml = l.reasons.map((r) => `<div class="why"><div class="why-text">${esc(r.text)}</div>${r.money ? `<div class="why-money">${esc(r.money)}</div>` : ""}${evidenceHtml(r.evidence, 4)}</div>`).join("") +
      l.warnings.map((w) => `<div class="why"><div class="why-text warn">${esc(w.text)}</div>${evidenceHtml(w.evidence, 4)}</div>`).join("");
    return `<tr class="row ${changed ? "changed" : ""}" data-i="${i}">
        <td><span class="${why ? "has-why" : ""}">${esc(l.name)}</span></td>
        <td class="num">${num(l.usual)}${l.usual !== null ? " " + esc(l.unit) : ""}</td>
        <td class="num">${num(l.sales_only)} ${esc(l.unit)}</td>
        <td class="num kr">${num(l.recommended)} ${esc(l.unit)}</td>
        <td class="${supChanged ? "sup-changed" : ""}">${esc(l.supplier.name)}<div class="muted">₹${esc(l.supplier.price)}/${esc(l.unit)}</div></td>
        <td class="num">${rupees(l.cost)}</td>
      </tr>` + (why ? `<tr class="why-row" data-for="${i}" hidden><td colspan="6">${whyHtml}</td></tr>` : "");
  }).join("");
  $("order-rows").innerHTML = rows + `<tr><td colspan="5" class="num"><b>Total</b></td><td class="num"><b>${rupees(p.total_cost)}</b></td></tr>`;
  $("order-rows").querySelectorAll("tr.row").forEach((tr) => tr.addEventListener("click", () => {
    const detail = $("order-rows").querySelector(`tr.why-row[data-for="${tr.dataset.i}"]`);
    if (!detail) return;
    detail.hidden = !detail.hidden;
    tr.classList.toggle("open", !detail.hidden);
  }));
  const first = $("order-rows").querySelector("tr.row.changed") || $("order-rows").querySelector("tr.row .has-why")?.closest("tr");
  if (first) first.click();
}

async function loadBrief() {
  $("brief-text").textContent = "Writing…";
  const b = await api(`/api/brief?${wk()}&lang=${S.lang}`);
  $("brief-text").textContent = b.text;
  $("brief-sub").textContent = b.facts ? `Week of ${b.facts.label}` : "Last week in plain words";
  const notes = [];
  if (b.written_by === "llm") notes.push("Worded by AI. Every number was checked against the facts.");
  if (b.note) notes.push(b.note);
  $("brief-note").textContent = notes.join(" ");
}

// -- stock ------------------------------------------------------------------------------
async function drawStock(el) {
  const full = has("stock");
  const [s, usage] = await Promise.all([api("/api/stock"), full && has("usage") ? api(`/api/usage?${wk()}`) : null]);
  const statusLabel = { ok: "OK", tight: "Tight", short: "Will run out", waiting: "Waiting for delivery" };
  const rows = s.rows.map((r) => full
    ? `<tr><td>${esc(r.name)}</td><td class="num">${num(r.opening)}</td><td class="num">${num(r.received)}</td><td class="num">${r.pending ? num(r.pending) : "—"}</td>
        <td class="num">${num(r.used)}</td><td class="num">${r.wasted ? num(r.wasted) : "—"}</td><td class="num"><b>${num(r.left)}</b> ${esc(r.unit)}</td>
        <td class="num">${num(r.need_rest_of_day)}</td><td>${badge(r.status, statusLabel[r.status])}${r.runout ? `<div class="small muted">runs out ~${esc(r.runout)}</div>` : ""}${r.days_cover !== null ? `<div class="small muted">${r.days_cover} days left</div>` : ""}</td></tr>`
    : `<tr><td>${esc(r.name)}</td><td class="num"><b>${num(r.left)}</b> ${esc(r.unit)}</td><td class="num">${r.pending ? num(r.pending) : "—"}</td>
        <td>${badge(r.status, statusLabel[r.status])}${r.runout ? `<div class="small muted">runs out ~${esc(r.runout)}</div>` : ""}${r.days_cover !== null ? `<div class="small muted">${r.days_cover} days left</div>` : ""}</td></tr>`).join("");
  el.innerHTML = `
    <section class="card"><div class="card-head"><div><h2>Alerts</h2><p class="muted">At ${esc(s.now)} · about ${s.rest_of_day_pct}% of today's sales are still to come</p></div></div>${alertsHtml(s.alerts)}</section>
    <section class="card">
      <div class="card-head"><div><h2>${full ? "Stock right now" : "Low or waiting"}</h2><p class="muted">${full ? "Opening count + received − used by today's orders − thrown away" : "Only items that need buying or checking"}</p></div></div>
      ${s.rows.length ? `<div class="table-wrap"><table class="t"><thead><tr>${full
        ? `<th>Item</th><th class="num">Opening</th><th class="num">Received</th><th class="num">To arrive</th><th class="num">Used</th><th class="num">Thrown</th><th class="num">Left</th><th class="num">Rest of today needs</th><th>Status</th>`
        : `<th>Item</th><th class="num">Left</th><th class="num">To arrive</th><th>Status</th>`}</tr></thead><tbody>${rows}</tbody></table></div>`
        : `<p class="empty">Nothing is low right now.</p>`}
    </section>
    ${usage ? usageCard(usage) : ""}`;
}

function usageCard(u) {
  const rows = u.ingredients.map((r) => {
    const max = Math.max(...r.by_weekday, 0.01);
    const top = r.by_weekday.indexOf(Math.max(...r.by_weekday));
    return `<tr><td>${esc(r.name)}${r.note ? `<div class="small muted" style="max-width:340px">${esc(r.note)}</div>` : ""}</td>
      <td class="num">${num(r.per_day)} ${esc(r.unit)}</td><td class="num">${r.demand_per_day > r.per_day ? num(r.demand_per_day) : "—"}</td>
      <td class="num">${r.wasted ? num(r.wasted) : "—"}</td><td class="num">${r.lunch_pct}% / ${100 - r.lunch_pct}%</td>
      <td style="min-width:150px"><div class="wbars" title="Average use by weekday">${r.by_weekday.map((v, i) => `<span class="${i === top ? "top" : ""}" style="height:${Math.max(4, v / max * 100)}%" title="${WEEKDAYS[i]}: ${v} ${esc(r.unit)}"></span>`).join("")}</div>
        <div class="wlabels">${WEEKDAYS.map((d) => `<span>${d[0]}</span>`).join("")}</div></td>
      <td style="min-width:110px"><div class="wbars" title="Use per week since March">${r.weekly.map((v, i, a) => `<span class="${i === a.length - 1 ? "top" : ""}" style="height:${Math.max(4, v / Math.max(...a) * 100)}%" title="Week ${i + 1}: ${v} ${esc(r.unit)}"></span>`).join("")}</div></td></tr>`;
  }).join("");
  return `<section class="card"><div class="card-head"><div><h2>How much you use, and when</h2><p class="muted">${esc(u.label)} · from sales, recipes and memory</p></div></div>
    <div class="table-wrap"><table class="t"><thead><tr><th>Item</th><th class="num">Used a day</th><th class="num" title="Counting orders turned away when it ran out">Real demand</th><th class="num">Thrown away</th><th class="num">Lunch / dinner</th><th>By weekday</th><th>Weekly trend</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="footnote">"Real demand" adds the orders the kitchen had to turn away. The POS never sees those; memory does.</p></section>`;
}

// -- deliveries and receiving ------------------------------------------------------------
async function drawDeliveries(el) {
  const d = await api("/api/deliveries");
  const money = has("prices");
  const pending = d.rows.filter((r) => r.status === "pending");
  const bySup = {};
  d.rows.forEach((r) => { (bySup[r.supplier_name] ||= []).push(r); });
  el.innerHTML = `
    ${pending.length ? `<div class="alert warn">${pending.length} item${pending.length > 1 ? "s" : ""} not received yet: ${pending.map((r) => `${esc(r.ingredient_name)} from ${esc(r.supplier_name)} (due ${esc(r.due)})`).join(", ")}.</div>` : `<div class="alert good">Everything for today has been received.</div>`}
    ${Object.entries(bySup).map(([sup, rows]) => `
      <section class="card"><div class="card-head"><div><h2>${esc(sup)}</h2><p class="muted">Due ${esc(rows[0].due)}</p></div></div>
        <div class="table-wrap"><table class="t"><thead><tr><th>Item</th><th class="num">Ordered</th>${money ? `<th class="num">Rate</th>` : ""}<th>Status</th><th>Check</th><th></th></tr></thead><tbody>
        ${rows.map((r) => `<tr>
          <td>${esc(r.ingredient_name)}</td><td class="num">${num(r.qty)} ${esc(r.unit)}</td>${money ? `<td class="num">₹${num(r.price)}</td>` : ""}
          <td>${r.status === "received"
            ? `${badge("received")} <div class="small muted">at ${esc(r.arrived)} · weighed ${num(r.received_qty)} of ${num(r.billed_qty)} ${esc(r.unit)}${r.quality && r.quality !== "good" ? ` · quality ${esc(r.quality)}` : ""}</div>`
            : badge("pending")}</td>
          <td class="small">${r.checks.map((c) => `⚠ ${esc(c)}`).join("<br>") || "—"}</td>
          <td>${r.status === "pending" ? ibtn("receive", "Receive", `data-recv="${r.id}"`, "accent") : ""}</td></tr>`).join("")}
        </tbody></table></div></section>`).join("")}
    <p class="footnote">Short, late or bad deliveries are saved to memory automatically, so the next order and supplier choice take them into account.</p>`;
  el.querySelectorAll("[data-recv]").forEach((b) => b.addEventListener("click", () => openReceive(d.rows.find((r) => r.id === Number(b.dataset.recv)), () => drawDeliveries(el))));
}

function openReceive(r, done) {
  const dlg = $("recv-dialog");
  $("recv-title").textContent = `Receive ${r.ingredient_name} from ${r.supplier_name}`;
  $("recv-checks").innerHTML = r.checks.map((c) => `⚠ ${esc(c)}`).join("<br>") || `Ordered ${esc(r.qty)} ${esc(r.unit)}, due ${esc(r.due)}.`;
  $("recv-billed").value = r.qty;
  $("recv-received").value = r.qty;
  $("recv-arrived").value = S.st.clock;
  $("recv-quality").value = "good";
  $("recv-note").value = "";
  $("recv-msg").textContent = "";
  dlg.onclose = null;
  $("recv-form").onsubmit = async (e) => {
    if (e.submitter?.value === "cancel") return;
    e.preventDefault();
    try {
      const out = await post(`/api/deliveries/${r.id}/receive`, {
        billed_qty: Number($("recv-billed").value), received_qty: Number($("recv-received").value),
        arrived: $("recv-arrived").value, quality: $("recv-quality").value, note: $("recv-note").value,
      });
      dlg.close();
      await done();
      const remembered = out.remembered.map((m) => m.summary);
      if (remembered.length) toast("Saved to memory: " + remembered.join(" "));
      else toast("Received. Nothing wrong, nothing to remember.");
    } catch (err) {
      flash($("recv-msg"), err.message, false);
    }
  };
  dlg.showModal();
}

function toast(text) {
  const t = document.createElement("div");
  t.className = "alert good";
  t.style.cssText = "position:fixed;left:50%;transform:translateX(-50%);bottom:24px;z-index:60;max-width:560px;box-shadow:0 6px 20px rgba(0,0,0,.15)";
  t.textContent = text;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 5000);
}

// -- bills: scan, check, save, spend (owner + stores) ---------------------------------------------
// The AI reads the bill. The server decides the store and the cost and checks the maths; the person
// checks the reading in a dialog before anything is saved. Saving teaches memory the purchase and
// any price rise.
const SAMPLE_BILLS = {
  dairy: "Sai Krishna Dairy\nBill No: SK-2291   Date: 18/05/2026\nPaneer 2 kg @ 430 860\nCurd 5 kg @ 60 300\nCream 1 L @ 220 220\nSub total 1380\nCGST 2.5% 34.50\nSGST 2.5% 34.50\nGrand Total 1449\nPaid by UPI",
  shop: "Shree Ganesh Provision Stores\nInvoice No: 4471\nDate: 18-05-2026\nGaram masala 500 g 260\nSunflower oil 5 L 790\nOnion 10 kg @ 34 340\nParcel boxes 2 pack 180\nTotal 1570",
};
const PAY_LABEL = { cash: "Cash", upi: "UPI", card: "Card", credit: "Credit (pay later)" };
const isoDay = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return `${WEEKDAYS[(dt.getUTCDay() + 6) % 7]} ${d} ${dt.toLocaleString("en", { month: "short", timeZone: "UTC" })}`;
};
const money2 = (n) => "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 2 });

async function drawBills(el) {
  const data = await api("/api/bills");
  const expired = data.rows.filter((r) => r.status === "expired");
  const expiring = data.rows.filter((r) => r.status === "expiring");
  const atRisk = [...expired, ...expiring].sort((a, b) => a.days_left - b.days_left);
  const riskTotal = atRisk.reduce((s, r) => s + (r.amount || r.unit_price || 0), 0);
  const stBadge = { fresh: ["good", "Fresh"], expiring: ["Watch", "Expiring soon"], expired: ["bad", "Expired"] };
  const spend = data.spend;
  const topStore = spend.by_store[0]?.total || 1;
  const topCat = spend.by_category[0]?.total || 1;
  const spoilAction = (r) => r.status === "expired" ? "Discard — do not use"
    : r.days_left <= 0 ? "Use today"
    : r.days_left <= 2 ? "Use first in today's prep"
    : `Use within ${r.days_left} days`;
  el.innerHTML = `
    <div class="tiles">
      <div class="tile accent"><div class="label">Spent (scanned bills)</div><div class="value">${rupees(spend.total)}</div><div class="sub">${spend.bills} bill${spend.bills === 1 ? "" : "s"} · ${spend.by_store.length} store${spend.by_store.length === 1 ? "" : "s"}</div></div>
      <div class="tile"><div class="label">Expiring soon</div><div class="value">${expiring.length}</div><div class="sub">within 2 days</div></div>
      <div class="tile"><div class="label">Expired</div><div class="value">${expired.length}</div><div class="sub">past their date</div></div>
      <div class="tile"><div class="label">Value at risk</div><div class="value">${rupees(riskTotal)}</div><div class="sub">expiring or expired items</div></div>
    </div>
    ${expired.length ? `<div class="alert bad">${expired.length} item${expired.length > 1 ? "s" : ""} past expiry: ${expired.map((r) => esc(r.item_name)).join(", ")}.</div>` : ""}
    ${expiring.length ? `<div class="alert warn">${expiring.length} item${expiring.length > 1 ? "s" : ""} expiring within 2 days: ${expiring.map((r) => `${esc(r.item_name)} (${r.days_left}d)`).join(", ")}.</div>` : ""}
    <div class="bills-layout">
      <div class="col">
        <section class="card">
          <div class="card-head"><div><h2>Bills</h2><p class="muted">Every saved bill: the store, what it cost, and whether the lines added up</p></div><span class="muted">${data.bills.length} bill${data.bills.length === 1 ? "" : "s"}</span></div>
          ${data.bills.length ? `<div class="table-wrap"><table class="t"><thead><tr><th>Scanned</th><th>Store</th><th>Bill</th><th class="num">Items</th><th class="num">Total</th><th>Check</th><th>By</th></tr></thead><tbody>
          ${data.bills.map((b) => `<tr>
            <td>${esc(isoDay(b.day))}<div class="small muted">${esc(b.time)}</div></td>
            <td>${esc(b.store || "Unknown store")} ${b.supplier ? "" : badge("New", "new store")}${b.payment ? `<div class="small muted">${esc(PAY_LABEL[b.payment] || b.payment)}</div>` : ""}</td>
            <td class="small">${b.bill_no ? "No. " + esc(b.bill_no) : "—"}${b.bill_date ? `<div class="muted">${esc(isoDay(b.bill_date))}</div>` : ""}</td>
            <td class="num">${b.lines.length}</td>
            <td class="num"><b>${b.total ? money2(b.total) : "—"}</b>${b.total_source === "added up" ? `<div class="small muted">added up</div>` : ""}</td>
            <td>${b.check_ok ? badge("good", "Adds up") : badge("Watch", "Check")}${b.check_ok ? "" : `<div class="small muted" style="max-width:260px">${esc(b.check_text)}</div>`}</td>
            <td class="small">${esc(b.created_by || "")}<div class="muted">${b.read_by === "AI" ? "read by AI" : "read by rules"}</div></td></tr>`).join("")}
          </tbody></table></div>` : `<p class="empty">No bills saved yet. Scan one on the right, or try a sample bill.</p>`}
        </section>
        <section class="card">
          <div class="card-head"><div><h2>Use these first</h2><p class="muted">What to do with scanned items before they go off</p></div>${riskTotal > 0 ? `<span class="muted">${rupees(riskTotal)} at risk</span>` : ""}</div>
          ${atRisk.length ? `<div class="table-wrap"><table class="t"><thead><tr><th>Item</th><th>Supplier</th><th>Expiry</th><th>Days left</th><th>Price</th><th>Action</th></tr></thead><tbody>
          ${atRisk.map((r) => `<tr class="${r.status === "expired" ? "dim" : ""}">
            <td>${esc(r.item_name)}</td><td>${esc(r.supplier || "—")}</td><td>${r.expiry ? esc(isoDay(r.expiry)) : "—"}</td>
            <td>${r.days_left < 0 ? `${-r.days_left}d overdue` : r.days_left === 0 ? "Today" : `${r.days_left}d`}</td>
            <td class="num">${r.amount !== null && r.amount !== undefined ? rupees(r.amount) : r.unit_price !== null && r.unit_price !== undefined ? rupees(r.unit_price) : "—"}</td>
            <td>${badge(r.status === "expired" ? "bad" : "Watch", spoilAction(r))}</td></tr>`).join("")}
          </tbody></table></div>` : `<p class="empty">Nothing at risk — every scanned item is still fresh.</p>`}
          <p class="footnote">Scan bills as soon as deliveries arrive: expiry dates are tracked from day one, and items close to expiry are flagged here so they get used first.</p>
        </section>
        <section class="card">
          <div class="card-head"><div><h2>Expiry log</h2><p class="muted">Every tracked ingredient from a scanned bill, with its date, time, price and expiry</p></div><span class="muted">${data.rows.length} entr${data.rows.length === 1 ? "y" : "ies"}</span></div>
          ${data.rows.length ? `<div class="table-wrap"><table class="t"><thead><tr><th>Date</th><th>Time</th><th>Supplier</th><th>Item</th><th class="num">Qty</th><th class="num">Price</th><th>Expiry</th><th>Status</th><th>By</th></tr></thead><tbody>
          ${data.rows.map((r) => { const [cls, label] = stBadge[r.status] || ["", r.status]; return `<tr class="${r.status === "expired" ? "dim" : ""}">
            <td>${esc(isoDay(r.day))}</td><td>${esc(r.time)}</td><td>${esc(r.supplier || "—")}</td><td>${esc(r.item_name)}</td>
            <td class="num">${r.qty !== null && r.qty !== undefined ? num(r.qty) + " " + esc(r.unit || "") : "—"}</td>
            <td class="num">${r.amount !== null && r.amount !== undefined ? rupees(r.amount) : r.unit_price !== null && r.unit_price !== undefined ? rupees(r.unit_price) + "/" + esc(r.unit || "unit") : "—"}</td>
            <td>${r.expiry ? esc(isoDay(r.expiry)) : "—"}${r.expiry_source === "shelf life" ? `<div class="small muted">est. from shelf life</div>` : ""}</td>
            <td>${badge(cls, `${label}${r.days_left !== null && r.days_left !== undefined ? ` · ${r.days_left}d` : ""}`)}</td>
            <td class="small">${esc(r.created_by || "")}</td></tr>`; }).join("")}
          </tbody></table></div>` : `<p class="empty">No bills scanned yet.</p>`}
        </section>
      </div>
      <aside class="bills-side">
        <section class="card">
          <div class="card-head"><div><h2>Scan a bill</h2><p class="muted">Photo, camera or pasted text. The AI reads the store, the items and the total; you check it before it's saved.</p></div></div>
          <div class="form">
            <label>Bill photo (JPG / PNG)<input type="file" id="bill-file" accept="image/jpeg,image/png,image/webp,image/gif"></label>
            <label>Take a photo with the camera<input type="file" id="bill-camera" accept="image/*" capture="environment"></label>
            <label>…or paste the bill text<textarea id="bill-text" rows="5" maxlength="4000" placeholder="Sai Krishna Dairy&#10;Paneer 2 kg @ 400&#10;Curd 3 kg @ 60"></textarea></label>
            <div class="toolbar small">Try: <button class="link-btn" type="button" data-sample="dairy">dairy bill (price rise)</button> · <button class="link-btn" type="button" data-sample="shop">local shop</button></div>
            <button class="btn accent" id="bill-scan" type="button">Read bill</button>
            <span class="msg-line" id="bill-msg"></span>
          </div>
          <p class="footnote">Photos need the AI key (GROQ_API_KEY); pasted text works offline too. Expiry comes from the bill when it prints one, otherwise from how long the item keeps.</p>
        </section>
        ${spend.by_store.length ? `<section class="card">
          <div class="card-head"><div><h2>Spend by store</h2><p class="muted">From saved bills</p></div></div>
          ${spend.by_store.map((s) => `<div class="spend-row"><div><b>${esc(s.store)}</b> ${s.regular ? "" : badge("New", "new")}<div class="small muted">${s.bills} bill${s.bills === 1 ? "" : "s"}</div></div><div class="num">${money2(s.total)}</div></div>
            <div class="bar"><span style="width:${Math.max(4, Math.round((s.total / topStore) * 100))}%"></span></div>`).join("")}
          ${spend.by_category.length ? `<h3 class="spend-h">By kind of item</h3>${spend.by_category.map((c) => `<div class="spend-row small"><span>${esc(c.category)}</span><span class="num">${money2(c.total)}</span></div>
            <div class="bar thin"><span style="width:${Math.max(4, Math.round((c.total / topCat) * 100))}%"></span></div>`).join("")}` : ""}
        </section>` : ""}
      </aside>
    </div>`;
  el.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", () => {
    $("bill-text").value = SAMPLE_BILLS[b.dataset.sample];
    $("bill-file").value = ""; $("bill-camera").value = "";
  }));
  el.querySelector("#bill-scan").addEventListener("click", async () => {
    const file = $("bill-file").files[0] || $("bill-camera").files[0];
    const text = $("bill-text").value.trim();
    if (!file && !text) return flash($("bill-msg"), "Choose a bill photo or paste the bill text.", false);
    const fd = new FormData();
    if (file) fd.append("file", file);
    if (text) fd.append("text", text);
    const btn = el.querySelector("#bill-scan");
    btn.disabled = true;
    flash($("bill-msg"), file ? "Reading the photo…" : "Reading the bill…");
    try {
      const draft = await api("/api/bills/read", { method: "POST", body: fd });
      flash($("bill-msg"), "");
      openBillReview(draft, data.suppliers || [], async (saved) => {
        const rise = saved.remembered.some((e) => e.kind === "price_change");
        toast(`Saved: ${saved.store} · ${saved.total ? money2(saved.total) : "no total"} · ${saved.lines.length} item${saved.lines.length === 1 ? "" : "s"}${rise ? " · price rise saved to memory" : " · saved to memory"}`);
        await drawBills(el);
      });
    } catch (e) {
      flash($("bill-msg"), e.message, false);
    } finally {
      btn.disabled = false;
    }
  });
}

// The review dialog: what was read, what code decided, and every number editable before saving.
function openBillReview(first, suppliers, onSaved) {
  const dlg = $("bill-dialog");
  const body = $("bill-body");
  let cur = first;
  const val = (name) => body.querySelector(`[name="${name}"]`).value.trim();
  const numOrNull = (v) => (v === "" || v === null || v === undefined ? null : Number(v));
  const gather = () => ({
    store: val("store"), bill_no: val("bill_no") || null, bill_date: val("bill_date") || null,
    payment: val("payment") || null, tax: numOrNull(val("tax")), discount: numOrNull(val("discount")),
    total: numOrNull(val("total")), subtotal: cur.subtotal, how: cur.how,
    lines: [...body.querySelectorAll("tr[data-line]")].map((tr) => {
      const orig = cur.lines[Number(tr.dataset.line)];
      const f = (n) => tr.querySelector(`[name="${n}"]`).value.trim();
      return { name: f("name"), ingredient: orig.ingredient, unit: f("unit") || orig.unit, category: orig.category,
               expiry: orig.expiry, qty: numOrNull(f("qty")), unit_price: numOrNull(f("unit_price")), amount: numOrNull(f("amount")) };
    }),
  });
  const storeHint = (b) => b.store_kind === "regular" ? `${badge("good", "Regular supplier")} Rates are checked against what they usually charge.`
    : b.store_kind === "new" ? `${badge("New", "New store")} Not one of your regular suppliers. Rates are compared with theirs.`
    : `${badge("bad", "Store not found")} Type the store's name.`;
  const render = () => {
    const b = cur;
    const opt = (v, label, sel) => `<option value="${esc(v)}"${sel ? " selected" : ""}>${esc(label)}</option>`;
    body.innerHTML = `
      <div class="card-head"><div><h2>Check the bill</h2><p class="muted">Correct anything the reading got wrong, then save.</p></div>
        ${badge(b.how === "AI" ? "New" : "pending", b.how === "AI" ? "Read by AI" : "Read by rules")}</div>
      ${b.duplicate ? `<div class="alert warn">This bill looks already saved (${esc(isoDay(b.duplicate.day))} ${esc(b.duplicate.time)}, ${b.duplicate.total ? money2(b.duplicate.total) : "no total"}). Save it again only if it is a different bill.</div>` : ""}
      <div class="form bill-meta">
        <label>Store<input type="text" name="store" maxlength="80" list="bill-stores" value="${esc(b.store || "")}" placeholder="Which shop or supplier?"></label>
        <label>Bill no.<input type="text" name="bill_no" maxlength="40" value="${esc(b.bill_no || "")}"></label>
        <label>Bill date<input type="date" name="bill_date" value="${esc(b.bill_date || "")}"></label>
        <label>Paid by<select name="payment">${opt("", "—", !b.payment)}${Object.entries(PAY_LABEL).map(([k, v]) => opt(k, v, b.payment === k)).join("")}</select></label>
      </div>
      <datalist id="bill-stores">${suppliers.map((s) => `<option value="${esc(s)}"></option>`).join("")}</datalist>
      <p class="small store-hint">${storeHint(b)}</p>
      <div class="table-wrap"><table class="t bill-lines"><thead><tr><th>Item</th><th class="num">Qty</th><th>Unit</th><th class="num">Rate ₹</th><th class="num">Amount ₹</th><th></th></tr></thead><tbody>
        ${b.lines.map((l, i) => `<tr data-line="${i}">
          <td><input type="text" name="name" maxlength="60" value="${esc(l.name)}"><div class="small muted">${l.ingredient ? `Tracked · use by ${esc(isoDay(l.use_by))}${l.expiry_source === "shelf life" ? " (est.)" : ""}` : esc(l.category)}</div></td>
          <td class="num"><input type="number" name="qty" step="any" min="0" value="${l.qty ?? ""}"></td>
          <td><input type="text" name="unit" maxlength="10" class="unit" value="${esc(l.unit || "")}"></td>
          <td class="num"><input type="number" name="unit_price" step="any" min="0" value="${l.unit_price ?? ""}"></td>
          <td class="num"><input type="number" name="amount" step="any" min="0" value="${l.amount ?? ""}"></td>
          <td><button type="button" class="ibtn danger" data-drop="${i}" title="Remove this line" aria-label="Remove ${esc(l.name)}">${GLYPH.close}</button></td></tr>`).join("")}
      </tbody></table></div>
      <div class="form bill-money">
        <label>Lines<input type="text" value="${money2(b.lines_total)}" disabled></label>
        <label>Tax ₹<input type="number" name="tax" step="any" min="0" value="${b.tax ?? ""}"></label>
        <label>Discount ₹<input type="number" name="discount" step="any" min="0" value="${b.discount ?? ""}"></label>
        <label>Total paid ₹<input type="number" name="total" step="any" min="0" value="${b.total_printed ?? ""}" placeholder="${b.total ? "added up: " + b.total : "type the total"}"></label>
      </div>
      <div class="alerts">
        <div class="alert ${b.check.ok ? "good" : "warn"}">${b.check.ok ? "✓" : "⚠"} ${esc(b.check.text)}</div>
        ${b.warnings.map((w) => `<div class="alert warn">⚠ ${esc(w)}</div>`).join("")}
        ${b.prices.map((p) => `<div class="alert ${p.rise ? "bad" : "info"}">${esc(p.text)}</div>`).join("")}
      </div>
      <p class="footnote">The AI only reads the bill. Code adds up the lines, checks the total and compares each rate with what the supplier usually charges. When you save, the purchase${b.prices.some((p) => p.rise) ? " and the price rise go" : " goes"} to Hindsight memory, so the order planner and the supplier scorecard know about it.</p>
      <div class="toolbar">
        <button class="btn accent" id="bill-save" type="button">Save bill${b.total ? " · " + money2(b.total) : ""}</button>
        <button class="btn ghost" id="bill-recheck" type="button">Check again</button>
        <button class="btn ghost" id="bill-cancel" type="button">Cancel</button>
        <span class="msg-line" id="bill-dlg-msg"></span>
      </div>`;
    body.querySelectorAll("[data-drop]").forEach((btn) => btn.addEventListener("click", () => btn.closest("tr").remove()));
    body.querySelector("#bill-cancel").addEventListener("click", () => dlg.close());
    body.querySelector("#bill-recheck").addEventListener("click", async () => {
      try {
        cur = await post("/api/bills/check", gather());
        render();
      } catch (e) { flash($("bill-dlg-msg"), e.message, false); }
    });
    body.querySelector("#bill-save").addEventListener("click", async (ev) => {
      // A repeat is refused by the server unless the person says it really is a different bill.
      const again = !!cur.duplicate;
      if (again && !confirm("This bill looks already saved. Save it again only if it is a different bill.\n\nSave anyway?")) return;
      ev.target.disabled = true;
      try {
        const saved = await post("/api/bills/save", { ...gather(), allow_duplicate: again });
        dlg.close();
        await onSaved(saved);
      } catch (e) {
        flash($("bill-dlg-msg"), e.message, false);
        ev.target.disabled = false;
      }
    });
  };
  render();
  dlg.showModal();
}

// -- tomorrow's buy list -----------------------------------------------------------------
async function drawBuy(el) {
  const b = await api("/api/buy-list");
  const lines = b.lines.filter((l) => l.qty > 0);
  el.innerHTML = `
    <section class="card">
      <div class="card-head"><div><h2>Buy for ${esc(b.target_label)}${b.event ? ` · ${esc(b.event)}` : ""}</h2>
        <p class="muted">Tomorrow's need, minus what will still be in stock tonight (for things that keep)</p></div>
        <div class="toolbar">${b.placed ? badge("received", "Order sent") : `<button class="btn accent" id="place" type="button">Mark as ordered</button>`}</div></div>
      <div class="table-wrap"><table class="t"><thead><tr><th>Item</th><th class="num">Needed</th><th class="num">In stock</th><th class="num">Buy</th><th>From</th><th class="num">Rate</th><th class="num">Cost</th></tr></thead><tbody>
        ${b.lines.map((l) => `<tr class="${l.qty > 0 ? "" : "dim"}"><td>${esc(l.name)}${l.why.map((w) => `<div class="small muted" style="max-width:380px">${esc(w)}</div>`).join("")}${l.checks.map((c) => `<div class="small" style="color:var(--warn);max-width:380px">⚠ ${esc(c)}</div>`).join("")}</td>
          <td class="num">${num(l.need)} ${esc(l.unit)}</td><td class="num">${l.in_stock ? num(l.in_stock) : "—"}</td><td class="num"><b>${l.qty > 0 ? `${num(l.qty)} ${esc(l.unit)}` : "none"}</b></td>
          <td>${esc(l.supplier_name)}</td><td class="num">₹${num(l.price)}</td><td class="num">${l.qty > 0 ? rupees(l.cost) : "—"}</td></tr>`).join("")}
        <tr><td colspan="6" class="num"><b>Total</b></td><td class="num"><b>${rupees(b.total)}</b></td></tr>
      </tbody></table></div>
      <div class="msg-line" id="place-msg"></div>
    </section>
    <section class="card"><div class="card-head"><div><h2>Messages for suppliers</h2><p class="muted">Copy, or open in WhatsApp</p></div></div>
      <div class="cards">${b.messages.map((m, i) => `<div class="wa"><b>${esc(m.supplier_name)}</b><span>${esc(m.text)}</span>
        <div class="toolbar">${ibtn("copy", "Copy message", `data-copy="${i}"`)}
        <a class="ibtn" href="https://wa.me/?text=${encodeURIComponent(m.text)}" target="_blank" rel="noopener noreferrer" title="Open in WhatsApp" aria-label="Open in WhatsApp">${GLYPH.send}</a></div></div>`).join("") || `<p class="empty">Nothing to order.</p>`}</div>
    </section>`;
  el.querySelectorAll("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.messages[Number(btn.dataset.copy)].text); } catch { toast("Couldn't copy: select the message and copy it instead."); return; }
    btn.innerHTML = GLYPH.check;  // a tick for a moment, then the copy icon again
    btn.classList.add("go");
    btn.title = "Copied";
    btn.setAttribute("aria-label", "Copied");
    setTimeout(() => { btn.innerHTML = GLYPH.copy; btn.classList.remove("go"); btn.title = "Copy message"; btn.setAttribute("aria-label", "Copy message"); }, 1600);
  }));
  el.querySelector("#place")?.addEventListener("click", async () => {
    try {
      const out = await post("/api/buy-list/place");
      toast(`${out.placed} items marked as ordered for ${b.target_label}.`);
      drawBuy(el);
    } catch (e) { flash($("place-msg"), e.message, false); }
  });
  if (!lines.length) el.querySelector(".card").insertAdjacentHTML("beforeend", `<p class="empty">Nothing needs buying for tomorrow.</p>`);
}

// -- orders ------------------------------------------------------------------------------
async function drawOrders(el) {
  const o = await api("/api/orders");
  const canTake = has("orders.take");
  const money = has("money");
  const next = { new: ["cooking", "Start cooking", "flame"], cooking: ["ready", "Ready", "bell"], ready: canTake ? ["served", "Served", "served"] : null };
  const ticket = (x) => `<div class="ticket"><div class="top"><span>#${x.id} · ${esc(x.time)}</span><span>${esc(x.channel)}${x.table_no ? " · " + esc(x.table_no) : ""}</span></div>
    <ul>${x.lines.map((l) => `<li>${l.qty} × ${esc(l.name)}</li>`).join("")}</ul>${x.note ? `<div class="small muted">${esc(x.note)}</div>` : ""}
    <div class="toolbar">${next[x.status] ? ibtn(next[x.status][2], next[x.status][1], `data-st="${next[x.status][0]}" data-id="${x.id}"`, "strong") : ""}
    ${canTake && ["new", "cooking"].includes(x.status) ? ibtn("cancel", "Cancel order", `data-st="cancelled" data-id="${x.id}"`, "danger") : ""}
    ${money ? `<span class="small muted">${rupees(x.total)}</span>` : ""}</div></div>`;
  const lane = (st, title) => {
    const xs = o.orders.filter((x) => x.status === st).reverse();
    return `<div class="lane"><h3>${esc(title)} <span class="muted">${xs.length}</span></h3>${xs.map(ticket).join("") || `<p class="empty small">None</p>`}</div>`;
  };
  const done = o.orders.filter((x) => ["served", "cancelled"].includes(x.status));
  el.innerHTML = `
    ${canTake ? `<section class="card"><div class="card-head"><div><h2>New order</h2><p class="muted">Counts as a sale straight away, and uses up stock</p></div></div>
      <div class="form" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr));margin-bottom:10px">
        <label>Channel<select id="o-channel"><option value="dine-in">Dine-in</option><option value="takeaway">Takeaway</option><option value="swiggy">Swiggy</option><option value="zomato">Zomato</option></select></label>
        <label>Table<input type="text" id="o-table" maxlength="10" placeholder="T4"></label>
        <label class="wide">Note<input type="text" id="o-note" maxlength="200" placeholder="Less spicy"></label></div>
      <div class="menu-grid">${o.menu.map((m) => `<div class="menu-item"><span>${esc(m.name)}${money ? `<div class="small muted">${rupees(m.price)}</div>` : ""}</span>
        <span class="stepper"><button type="button" data-dec="${m.dish}" aria-label="One less">−</button><span id="q-${m.dish}">0</span><button type="button" data-inc="${m.dish}" aria-label="One more">+</button></span></div>`).join("")}</div>
      <div class="toolbar" style="margin-top:10px"><button class="btn accent" id="o-send" type="button">Send to kitchen</button><span id="o-total" class="muted"></span></div>
      <div class="msg-line" id="o-msg"></div></section>` : ""}
    <div class="board">${lane("new", "New")}${lane("cooking", "Cooking")}${lane("ready", "Ready")}</div>
    <section class="card"><div class="card-head"><h2>Served & cancelled today <span class="muted">${done.length}</span></h2>${money ? `<span class="muted">Sales today: <b>${rupees(o.sales_today)}</b></span>` : ""}</div>
      <details><summary class="muted">Show</summary><div class="table-wrap"><table class="t"><tbody>${done.map((x) => `<tr class="${x.status === "cancelled" ? "dim" : ""}"><td>#${x.id}</td><td>${esc(x.time)}</td><td>${esc(x.channel)} ${esc(x.table_no)}</td><td>${x.lines.map((l) => `${l.qty} × ${esc(l.name)}`).join(", ")}</td><td>${badge(x.status)}</td>${money ? `<td class="num">${rupees(x.total)}</td>` : ""}</tr>`).join("")}</tbody></table></div></details></section>`;
  el.querySelectorAll("[data-st]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await post(`/api/orders/${b.dataset.id}/status`, { status: b.dataset.st }); drawOrders(el); } catch (e) { toast(e.message); b.disabled = false; }
  }));
  if (canTake) {
    const cart = {};
    const price = Object.fromEntries(o.menu.map((m) => [m.dish, m.price || 0]));
    const upd = () => {
      o.menu.forEach((m) => { $(`q-${m.dish}`).textContent = cart[m.dish] || 0; });
      const total = Object.entries(cart).reduce((s, [d, q]) => s + price[d] * q, 0);
      $("o-total").textContent = total ? `Total ${rupees(total)}` : "";
    };
    el.querySelectorAll("[data-inc]").forEach((b) => b.addEventListener("click", () => { cart[b.dataset.inc] = Math.min(50, (cart[b.dataset.inc] || 0) + 1); upd(); }));
    el.querySelectorAll("[data-dec]").forEach((b) => b.addEventListener("click", () => { cart[b.dataset.dec] = Math.max(0, (cart[b.dataset.dec] || 0) - 1); upd(); }));
    $("o-send").addEventListener("click", async () => {
      try {
        await post("/api/orders", { channel: $("o-channel").value, table_no: $("o-table").value, items: cart, note: $("o-note").value });
        toast("Order sent to the kitchen.");
        drawOrders(el);
      } catch (e) { flash($("o-msg"), e.message, false); }
    });
  }
  S.timers.push(setInterval(() => { if (!document.querySelector("dialog[open]") && !canTake) drawOrders(el); }, 20000));
}

// -- reservations --------------------------------------------------------------------------
async function drawReservations(el) {
  const r = await api("/api/reservations?days=7");
  const edit = has("reservations.edit");
  const days = {};
  r.rows.forEach((x) => { (days[x.day] ||= []).push(x); });
  const label = (iso) => new Date(iso + "T00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
  const actions = { booked: [["seated", "Seat", "seat"], ["no_show", "No-show", "noshow"], ["cancelled", "Cancel booking", "cancel"]], seated: [["done", "Done", "check"]] };
  el.innerHTML = `
    ${edit ? `<section class="card"><div class="card-head"><h2>New booking</h2></div>
      <form class="form" id="res-form">
        <label>Date<input type="date" id="r-day" min="${S.st.today}" value="${S.st.today}" required></label>
        <label>Time<input type="time" id="r-time" min="11:00" max="23:00" value="20:00" required></label>
        <label>Name<input type="text" id="r-name" maxlength="60" required></label>
        <label>Phone<input type="tel" id="r-phone" maxlength="20"></label>
        <label>People<input type="number" id="r-party" min="1" max="${r.seats}" value="2" required></label>
        <label>Table<input type="text" id="r-table" maxlength="20" placeholder="T3"></label>
        <label class="wide">Notes<input type="text" id="r-notes" maxlength="200" placeholder="Birthday, window seat…"></label>
        <div class="toolbar wide"><button class="btn accent">Add booking</button><span class="msg-line" id="r-msg"></span></div>
      </form></section>` : `<div class="alert info">Bookings feed your prep: covers below are on top of walk-ins.</div>`}
    ${Object.keys(days).length ? Object.entries(days).map(([day, xs]) => `
      <section class="card"><div class="card-head"><h2>${esc(label(day))}${day === S.st.today ? " · today" : ""}</h2><span class="muted">${r.covers_by_day[day] || 0} covers booked of ${r.seats} seats</span></div>
        <div class="table-wrap"><table class="t"><thead><tr><th>Time</th><th>Name</th>${edit ? "<th>Phone</th>" : ""}<th class="num">People</th><th>Table</th><th>Notes</th><th>Status</th>${edit ? "<th></th>" : ""}</tr></thead><tbody>
        ${xs.map((x) => `<tr class="${["cancelled", "no_show"].includes(x.status) ? "dim" : ""}"><td>${esc(x.time)}</td><td>${esc(x.name)}</td>${edit ? `<td>${esc(x.phone || "")}</td>` : ""}
          <td class="num">${x.party}</td><td>${esc(x.table_no)}</td><td>${esc(x.notes)}</td><td>${badge(x.status)}</td>
          ${edit ? `<td class="toolbar">${(actions[x.status] || []).map(([s, l, icon]) => ibtn(icon, l, `data-res="${x.id}" data-st="${s}"`, s === "cancelled" || s === "no_show" ? "danger" : "")).join("")}</td>` : ""}</tr>`).join("")}
        </tbody></table></div></section>`).join("") : `<p class="empty">No bookings this week.</p>`}`;
  el.querySelectorAll("[data-res]").forEach((b) => b.addEventListener("click", async () => {
    await post(`/api/reservations/${b.dataset.res}/status`, { status: b.dataset.st });
    drawReservations(el);
  }));
  el.querySelector("#res-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await post("/api/reservations", { day: $("r-day").value, time: $("r-time").value, name: $("r-name").value, phone: $("r-phone").value,
        party: Number($("r-party").value), table_no: $("r-table").value, notes: $("r-notes").value });
      toast("Booking added.");
      drawReservations(el);
    } catch (err) { flash($("r-msg"), err.message, false); }
  });
}

// -- sales & rush hours ---------------------------------------------------------------------
async function drawSales(el) {
  const [rush, pop] = await Promise.all([api(`/api/rush?${wk()}`), api(`/api/popular?${wk()}`)]);
  const money = has("money");
  const cols = rush.hours.length;
  const heat = `<div class="heat" style="grid-template-columns:44px repeat(${cols},minmax(26px,1fr))">
    <span></span>${rush.hour_labels.map((h) => `<span class="h">${esc(h)}</span>`).join("")}
    ${rush.grid.map((row, d) => `<span class="d">${esc(rush.days[d])}</span>${row.map((v, i) => {
      const a = rush.max ? v / rush.max : 0;
      return `<span class="c ${a > 0.55 ? "hot" : ""}" style="background:rgba(194,65,12,${(0.06 + a * 0.94).toFixed(2)})" title="${esc(rush.days[d])} ${esc(rush.hour_labels[i])}: ${v} plates on average">${v >= 1 ? Math.round(v) : ""}</span>`;
    }).join("")}`).join("")}
    <span class="d">Today</span>${rush.today.map((v) => `<span class="c" style="background:#eef2ff">${v || ""}</span>`).join("")}
  </div>`;
  const maxShare = Math.max(...pop.dishes.map((d) => d.share_pct), 1);
  el.innerHTML = `${replayBanner()}
    <div class="tiles">
      <div class="tile accent"><div class="label">Busiest hour</div><div class="value">${esc(rush.dinner_peak.label)}</div><div class="sub">about ${rush.dinner_peak.plates} plates in that hour</div></div>
      <div class="tile"><div class="label">Lunch peak</div><div class="value">${esc(rush.lunch_peak.label)}</div><div class="sub">about ${rush.lunch_peak.plates} plates</div></div>
      <div class="tile"><div class="label">Top dish last week</div><div class="value" style="font-size:18px">${esc(pop.dishes[0].name)}</div><div class="sub">${pop.dishes[0].plates} plates · ${pop.dishes[0].share_pct}% of all plates</div></div>
      ${money ? `<div class="tile"><div class="label">Last week's sales</div><div class="value">${rupees(pop.revenue)}</div><div class="sub">week before: ${rupees(pop.prev_revenue)}</div></div>` : ""}
    </div>
    <section class="card"><div class="card-head"><div><h2>Rush hours</h2><p class="muted">${esc(rush.label)}. Darker = busier.</p></div></div>
      <div class="table-wrap">${heat}</div>
      <p class="footnote">Plan staff and prep for the dark cells. Top 5: ${rush.peaks.map((p) => `${esc(p.label)} (${p.plates})`).join(", ")}.</p></section>
    <div class="grid2 even">
      <section class="card"><div class="card-head"><div><h2>Popular dishes</h2><p class="muted">${esc(pop.week)}, against the week before</p></div></div>
        <table class="t"><thead><tr><th>Dish</th><th class="num">Plates</th><th class="num">Change</th><th>Share</th>${money ? `<th class="num">Sales</th>` : ""}<th>Best day</th></tr></thead><tbody>
        ${pop.dishes.map((d) => `<tr><td>${esc(d.name)}</td><td class="num">${d.plates}</td><td class="num">${d.change_pct === null ? "—" : `${d.change_pct > 0 ? "+" : ""}${d.change_pct}%`}</td>
          <td style="min-width:90px"><div class="bar"><span style="width:${d.share_pct / maxShare * 100}%"></span></div></td>${money ? `<td class="num">${rupees(d.revenue)}</td>` : ""}<td>${esc(d.best_day)}</td></tr>`).join("")}
        </tbody></table></section>
      <section class="card"><div class="card-head"><div><h2>Ingredients used</h2><p class="muted">Same week, from recipes × plates</p></div></div>
        <table class="t"><thead><tr><th>Ingredient</th><th class="num">Used</th><th class="num">Week before</th><th class="num">Change</th></tr></thead><tbody>
        ${pop.ingredients.map((i) => `<tr><td>${esc(i.name)}</td><td class="num">${num(i.used)} ${esc(i.unit)}</td><td class="num">${num(i.prev)}</td><td class="num">${i.change_pct === null ? "—" : `${i.change_pct > 0 ? "+" : ""}${i.change_pct}%`}</td></tr>`).join("")}
        </tbody></table></section>
    </div>`;
  wireBanner(el);
}

// -- suppliers & dish ideas -------------------------------------------------------------------
async function drawSuppliers(el) {
  const [sc, ideas] = await Promise.all([api(`/api/suppliers?${wk()}`), api(`/api/ideas?${wk()}`)]);
  el.innerHTML = `${replayBanner()}
    <section class="card"><div class="card-head"><div><h2>Advice</h2><p class="muted">Worked out from bills and what the kitchen reported</p></div></div>
      ${sc.advice.length ? sc.advice.map((a) => `<div class="why" style="margin-bottom:12px"><div class="why-text">${esc(a.title)}</div><div>${esc(a.text)}</div>${evidenceHtml(a.evidence, 2)}</div>`).join("") : `<p class="empty">No advice yet.</p>`}
    </section>
    <section class="card"><div class="card-head"><div><h2>Supplier scorecard</h2><p class="muted">On time, full weight, good quality, steady price</p></div></div>
      <div class="cards">${sc.suppliers.map((s) => `<div class="card sup-card" style="box-shadow:none">
        <div class="card-head" style="margin-bottom:6px"><div><h3>${esc(s.name)}</h3><div class="small muted">${esc(s.supplies.join(", "))}</div></div>${badge(s.verdict)}</div>
        ${s.score === null ? `<p class="empty">${esc(s.summary)}</p>` : `<div class="score">${s.score}<span class="muted small"> / 100</span></div>
        <table class="t small"><tbody>
          <tr><td>On time</td><td class="num">${s.on_time_pct}%</td></tr>
          <tr><td>Short deliveries</td><td class="num">${s.short} (${s.short_pct}%)</td></tr>
          <tr><td>Quality complaints</td><td class="num">${s.quality}</td></tr>
          <tr><td>Price rises</td><td class="num">${s.price_changes}</td></tr>
          ${s.lost_to_short_rs ? `<tr><td>Paid for but not delivered</td><td class="num">${rupees(s.lost_to_short_rs)}</td></tr>` : ""}
        </tbody></table>
        <details><summary class="muted small">${s.evidence.length} kitchen messages</summary>${evidenceHtml(s.evidence, 6)}</details>`}
      </div>`).join("")}</div></section>
    <section class="card"><div class="card-head"><div><h2>Dishes worth adding</h2><p class="muted">Regional dishes ranked by what they'd do for this kitchen</p></div></div>
      <div class="cards">${ideas.ideas.map((i, n) => `<div class="card" style="box-shadow:none">
        <div class="card-head" style="margin-bottom:6px"><div><h3>${esc(i.name)}</h3><div class="small muted">${esc(i.region)}</div></div><b>${rupees(i.price)}</b></div>
        <div class="small">Food cost about ${rupees(i.food_cost)} a plate (${i.food_cost_pct}%)</div>
        ${i.reasons.map((r) => `<div class="small" style="margin-top:6px">✓ ${esc(r.text)}</div>${evidenceHtml(r.evidence, 1)}`).join("")}
        ${i.cautions.map((c) => `<div class="small" style="margin-top:6px;color:var(--warn)">⚠ ${esc(c)}</div>`).join("")}
        ${i.new_items.length ? `<div class="small muted" style="margin-top:6px">New to buy: ${esc(i.new_items.join(", "))}</div>` : ""}
      </div>`).join("")}</div>
      <p class="footnote">${esc(ideas.note)}</p></section>`;
  wireBanner(el);
}

// -- memory --------------------------------------------------------------------------------
async function drawMemory(el) {
  const [l, m] = await Promise.all([api(`/api/lessons?${wk()}`), api(`/api/memories?${wk()}&limit=20`)]);
  const hindsight = S.st.memory?.mode === "hindsight";
  el.innerHTML = `${replayCard()}
    <div class="grid2">
      <section class="card"><div class="card-head"><h2>What I've learned</h2>${hindsight ? ibtn("bulb", "Ask Hindsight to reflect", `id="reflect"`) : ""}</div>
        <div class="reflection" id="reflection" hidden></div>
        ${l.lessons.length ? `<ol class="lessons">${l.lessons.map((x) => `<li>${esc(x.text)}<details><summary>${x.evidence.length} kitchen message${x.evidence.length > 1 ? "s" : ""}</summary>${evidenceHtml(x.evidence, 6)}</details></li>`).join("")}</ol>`
          : `<p class="empty">Nothing learned yet. Move the replay slider, or tell me what happened today.</p>`}
      </section>
      <section class="card"><div class="card-head"><h2>Latest kitchen messages</h2></div><div id="mem-feed">${feedHtml(m.memories, S.week >= S.maxWeek)}</div></section>
    </div>`;
  wireReplay(el, () => drawMemory(el));
  wireMemActions($("mem-feed"), m.memories, () => drawMemory(el));
  el.querySelector("#reflect")?.addEventListener("click", async () => {
    const box = $("reflection");
    box.hidden = false;
    box.innerHTML = `<span class="label">HINDSIGHT REFLECT</span>Thinking over everything it remembers…`;
    try {
      const r = await api(`/api/lessons?${wk()}&reflect=true`);
      box.innerHTML = `<span class="label">HINDSIGHT REFLECT</span>${esc(r.reflection || "No reflection came back.")}`;
    } catch (e) { box.innerHTML = `<span class="label">HINDSIGHT REFLECT</span>${esc(e.message)}`; }
  });
}

// -- kitchen (chef home) ------------------------------------------------------------------------
async function drawKitchen(el) {
  const [p, mems] = await Promise.all([api("/api/prep"), api("/api/memories?limit=6")]);
  el.innerHTML = `
    ${p.event ? `<div class="alert info"><b>${esc(p.event)}</b>: expect more orders than usual.</div>` : ""}
    <div class="tiles">
      <div class="tile accent"><div class="label">Plates expected today</div><div class="value">${p.total_expected}</div><div class="sub">${p.dishes.reduce((s, d) => s + d.sold, 0)} sold so far</div></div>
      <div class="tile"><div class="label">Busiest hour</div><div class="value">${esc(p.peak)}</div><div class="sub">from the last 4 ${esc(p.label.split(" ")[0])}days</div></div>
      <div class="tile"><div class="label">Booked covers</div><div class="value">${p.covers.lunch + p.covers.dinner}</div><div class="sub">${p.covers.lunch} lunch · ${p.covers.dinner} dinner</div></div>
    </div>
    <div class="grid2">
      <div class="col">
        <section class="card"><div class="card-head"><div><h2>Prep plan</h2><p class="muted">${esc(p.label)} · expected plates from past ${esc(p.label.split(" ")[0])}days, counting orders turned away</p></div></div>
          <table class="t"><thead><tr><th>Dish</th><th class="num">Lunch</th><th class="num">Dinner</th><th class="num">Total</th><th>Sold so far</th></tr></thead><tbody>
          ${p.dishes.map((d) => `<tr><td>${esc(d.name)}</td><td class="num">${d.lunch}</td><td class="num">${d.dinner}</td><td class="num"><b>${d.expected}</b></td>
            <td style="min-width:120px"><div class="bar good"><span style="width:${Math.min(100, d.expected ? d.sold / d.expected * 100 : 0)}%"></span></div><span class="small muted">${d.sold} of ${d.expected}</span></td></tr>`).join("")}
          </tbody></table>
          <h3 style="margin-top:14px">Raw material for the day</h3>
          <p class="small">${p.prep.map((x) => `${esc(x.name)} ${esc(x.need)} ${esc(x.unit)}`).join(" · ")}</p></section>
        <section class="card"><div class="card-head"><h2>Stock alerts</h2><a class="small" href="#stock">All stock →</a></div>${alertsHtml(p.stock.alerts)}</section>
      </div>
      <div class="col">
        <section class="card"><div class="card-head"><h2>Bookings today</h2></div>
          ${p.bookings.length ? `<table class="t"><tbody>${p.bookings.map((b) => `<tr><td>${esc(b.time)}</td><td class="num">${b.party} people</td><td>${esc(b.table)}</td><td class="small">${esc(b.notes)}</td><td>${badge(b.status)}</td></tr>`).join("")}</tbody></table>` : `<p class="empty">No bookings.</p>`}</section>
        <section class="card"><div class="card-head"><h2>Memory says</h2></div>
          ${p.notes.length ? p.notes.map((n) => `<div class="why"><div class="why-text">${esc(n.item)}: ${esc(n.text)}</div>${evidenceHtml(n.evidence, 1)}</div>`).join("") : `<p class="empty">Nothing unusual remembered for this day.</p>`}
          <h3 style="margin-top:12px">Latest from the kitchen</h3>${feedHtml(mems.memories)}</section>
      </div>
    </div>`;
}

// -- quick logs (kitchen and stores) ---------------------------------------------------------------
const ING = [["chicken", "Chicken"], ["mutton", "Mutton"], ["paneer", "Paneer"], ["curd", "Curd"], ["cream", "Cream"], ["butter", "Butter"], ["onion", "Onion"], ["tomato", "Tomato"], ["mixed_veg", "Mixed veg"], ["rice", "Rice"]];
const SUP = [["Sri Lakshmi", "Sri Lakshmi Poultry"], ["Royal Chicken", "Royal Chicken Centre"], ["Sai Krishna", "Sai Krishna Dairy"], ["Fresh Farm", "Fresh Farm Traders"], ["Annapurna", "Annapurna Wholesale"]];
const opts = (list) => list.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
const ingName = (v) => (ING.find((x) => x[0] === v) || [v, v])[1];

async function drawLog(el) {
  const chef = S.me.role === "chef";
  const forms = chef ? `
    <section class="card"><h2>Something ran out</h2><form class="form" data-log="runout" style="margin-top:10px">
      <label>What<select name="ing">${opts(ING)}</select></label><label>At<input type="time" name="time" value="${esc(S.st.clock)}" required></label>
      <label>Orders turned away<input type="number" name="n" min="0" max="200" value="0"></label><div class="toolbar"><button class="btn accent">Save</button></div></form></section>
    <section class="card"><h2>Thrown away</h2><form class="form" data-log="waste" style="margin-top:10px">
      <label>What<select name="ing">${opts(ING)}</select></label><label>How much (kg / L)<input type="number" name="qty" min="0.1" step="0.1" value="1" required></label>
      <label>Why<input type="text" name="why" maxlength="80" placeholder="Spoiled, made too much…"></label><div class="toolbar"><button class="btn accent">Save</button></div></form></section>`
    : `
    <section class="card"><h2>Late delivery</h2><form class="form" data-log="late" style="margin-top:10px">
      <label>Supplier<select name="sup">${opts(SUP)}</select></label><label>Arrived at<input type="time" name="time" value="${esc(S.st.clock)}" required></label>
      <div class="toolbar"><button class="btn accent">Save</button></div></form></section>
    <section class="card"><h2>Price changed</h2><form class="form" data-log="price" style="margin-top:10px">
      <label>Supplier<select name="sup">${opts(SUP)}</select></label><label>Item<select name="ing">${opts(ING)}</select></label>
      <label>Old rate ₹<input type="number" name="old" min="1" required></label><label>New rate ₹<input type="number" name="new" min="1" required></label>
      <div class="toolbar"><button class="btn accent">Save</button></div></form></section>
    <section class="card"><h2>Bad quality</h2><form class="form" data-log="quality" style="margin-top:10px">
      <label>Supplier<select name="sup">${opts(SUP)}</select></label><label>Item<select name="ing">${opts(ING)}</select></label>
      <label class="wide">What was wrong<input type="text" name="why" maxlength="120" placeholder="Smelled, sour, watery, 1 kg sent back…" required></label>
      <div class="toolbar"><button class="btn accent">Save</button></div></form></section>`;
  el.innerHTML = `<div class="grid2"><div class="col">${forms}
      <section class="card"><h2>Anything else</h2><p class="muted">Write it the way you'd say it: English, Hindi or Hinglish.</p>
        <form class="form" data-log="free" style="margin-top:10px"><label class="wide"><textarea name="text" rows="2" maxlength="500" required placeholder="${chef ? "Aaj baarish hai, delivery orders zyada" : "Sai Krishna paneer bill pe 3 kg, aaya 2.6 kg"}"></textarea></label>
        <div class="toolbar"><button class="btn accent">Check and save</button></div></form><div id="log-check"></div></section>
      <div class="msg-line" id="log-msg"></div></div>
    <section class="card"><div class="card-head"><h2>Recent ${chef ? "kitchen" : "stores"} messages</h2></div><div id="log-feed"></div></section></div>`;
  const loadFeed = async () => {
    const mems = (await api("/api/memories?limit=12")).memories;
    $("log-feed").innerHTML = feedHtml(mems, true);
    wireMemActions($("log-feed"), mems, loadFeed);
  };
  const showSaved = (item) => { const box = $("log-msg"); box.className = "msg-line ok"; savedLine(box, item, loadFeed); };
  // Free text: show what was understood, and save only after the person checks it (or fixes it).
  const showCheck = async (text, r, form) => {
    const spec = await noteSpec();
    const d = r.draft;
    const box = $("log-check");
    // One dashed line = not saved yet: what kind, what it read, and ✓ save / ✎ fix / ✕ discard.
    box.innerHTML = `<div class="draft" role="group" aria-label="Not saved yet">
        <div class="draft-line"><span class="draft-kind">${esc(d.kind_label)}</span><span class="draft-sum">${esc(d.summary)}</span>
          <span class="row-tools">${ibtn("check", "Save to memory", `data-act="save"`, "go")}${ibtn("edit", "Fix the details", `data-act="fix" aria-pressed="false"`)}${ibtn("close", "Discard", `data-act="cancel"`)}</span></div>
        ${r.suggestion ? `<p class="small muted draft-note">Only the owner sets buying rules, so this is saved as a suggestion for them.</p>` : ""}
        <div class="note-fix" hidden></div>
        <div class="msg-line" data-msg></div></div>`;
    const draft = box.querySelector(".draft");
    const fix = box.querySelector(".note-fix");
    let mounted = false;
    box.querySelector('[data-act="fix"]').addEventListener("click", (ev) => {
      const open = fix.hidden;
      if (open && !mounted) { mountNoteForm(fix, spec, d.kind, d.data, d.kind_label); mounted = true; }
      fix.hidden = !open;
      draft.classList.toggle("fixing", open);
      ev.currentTarget.setAttribute("aria-pressed", String(open));
    });
    box.querySelector('[data-act="cancel"]').addEventListener("click", () => { box.innerHTML = ""; });
    box.querySelector('[data-act="save"]').addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      // With the details open, they are what gets saved; closed again, the first reading is.
      const body = !fix.hidden ? { text, ...readNoteForm(fix) } : { text, kind: d.kind, data: d.data, summary: d.summary };
      try {
        const s = await post("/api/remember", body);
        box.innerHTML = "";
        form.reset();
        showSaved(s.item);
        loadFeed();
      } catch (err) { flash(box.querySelector("[data-msg]"), err.message, false); btn.disabled = false; }
    });
  };
  el.querySelectorAll("form[data-log]").forEach((f) => f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const v = Object.fromEntries(new FormData(f));
    const text = {
      runout: () => `${ingName(v.ing)} ran out at ${v.time}` + (Number(v.n) ? `, ${v.n} orders turned away` : ""),
      waste: () => `${v.qty} kg ${ingName(v.ing).toLowerCase()} thrown away` + (v.why ? `: ${v.why}` : ""),
      late: () => `${v.sup} came late, delivery arrived at ${v.time}`,
      price: () => `${v.sup} ${ingName(v.ing).toLowerCase()} price went from ${v.old} to ${v.new}`,
      quality: () => `${v.sup} ${ingName(v.ing).toLowerCase()} quality problem: ${v.why}`,
      free: () => v.text,
    }[f.dataset.log]();
    try {
      if (f.dataset.log === "free") {
        $("log-msg").textContent = "";
        await showCheck(text, await post("/api/notes/preview", { text }), f);
        return;
      }
      const r = await post("/api/remember", { text });
      showSaved(r.item);
      f.reset();
      loadFeed();
    } catch (err) { flash($("log-msg"), err.message, false); }
  }));
  await loadFeed();
}

// -- team (owner) ----------------------------------------------------------------------------------
async function drawTeam(el) {
  const t = await api("/api/team");
  el.innerHTML = `
    <section class="card"><div class="card-head"><div><h2>Logins</h2><p class="muted">Owner sees everything. Kitchen sees prep, orders, stock and rush hours, never money. Purchase & stores sees deliveries, the buy list and low stock only.</p></div></div>
      <table class="t"><thead><tr><th>Name</th><th>Username</th><th>Role</th><th>Status</th><th></th></tr></thead><tbody>
      ${t.users.map((u) => `<tr class="${u.active ? "" : "dim"}"><td>${esc(u.name)}</td><td>${esc(u.username)}</td><td>${esc(t.roles[u.role])}</td><td>${u.active ? badge("ok", "Active") : badge("cancelled", "Off")}</td>
        <td class="toolbar">${ibtn("key", "Set password", `data-pw="${esc(u.username)}"`)}
        ${u.username !== S.me.username ? ibtn("power", u.active ? "Switch off" : "Switch on", `data-act="${esc(u.username)}" data-on="${u.active ? 0 : 1}"`, u.active ? "danger" : "go") : ""}</td></tr>`).join("")}
      </tbody></table></section>
    <section class="card"><h2>Add a person</h2>
      <form class="form" id="team-form" style="margin-top:10px">
        <label>Name<input type="text" id="t-name" maxlength="40" required></label>
        <label>Username<input type="text" id="t-user" maxlength="30" pattern="[A-Za-z0-9._]+" required></label>
        <label>Role<select id="t-role">${Object.entries(t.roles).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select></label>
        <label>Password (8+)<input type="password" id="t-pw" minlength="8" autocomplete="new-password" required></label>
        <div class="toolbar wide"><button class="btn accent">Add</button><span class="msg-line" id="t-msg"></span></div>
      </form></section>
    <section class="card"><h2>Demo tools</h2><p class="muted">Reload the 9-week demo history and today's orders. Logins are kept.</p>
      <div class="toolbar" style="margin-top:10px"><button class="btn danger" id="reset-demo" type="button">Reset demo data</button>
      <label class="btn ghost">Import POS sales CSV<input type="file" id="pos-file" accept=".csv,text/csv" hidden></label></div>
      <div class="msg-line" id="demo-msg"></div></section>`;
  el.querySelectorAll("[data-pw]").forEach((b) => b.addEventListener("click", async () => {
    const pw = prompt(`New password for ${b.dataset.pw} (8+ characters):`);
    if (!pw) return;
    try { await post(`/api/team/${encodeURIComponent(b.dataset.pw)}/password`, { password: pw }); toast("Password changed. They'll need to log in again."); if (b.dataset.pw === S.me.username) location.href = "/login"; } catch (e) { toast(e.message); }
  }));
  el.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", async () => {
    try { await post(`/api/team/${encodeURIComponent(b.dataset.act)}/active`, { active: b.dataset.on === "1" }); drawTeam(el); } catch (e) { toast(e.message); }
  }));
  $("team-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await post("/api/team", { name: $("t-name").value, username: $("t-user").value, role: $("t-role").value, password: $("t-pw").value });
      toast("Added.");
      drawTeam(el);
    } catch (err) { flash($("t-msg"), err.message, false); }
  });
  $("reset-demo").addEventListener("click", async () => {
    if (!confirm("Reload all demo data? Notes added today will be removed. Logins are kept.")) return;
    flash($("demo-msg"), "Reloading…");
    try { const r = await post("/api/reset-demo"); flash($("demo-msg"), `Done: ${r.sales} sales rows, ${r.memories} memories.`); await loadState(); } catch (err) { flash($("demo-msg"), err.message, false); }
  });
  $("pos-file").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try { const r = await api("/api/pos-upload", { method: "POST", body: fd }); flash($("demo-msg"), `Imported ${r.rows} sales rows.`); } catch (err) { flash($("demo-msg"), err.message, false); }
  });
}

// -- top bar ------------------------------------------------------------------------------------------
let _clockTimer = null;
function syncSystemClock() {
  // The restaurant's day is always the demo day the server reports (its data is for that day). Only the
  // time of day follows this computer, and only when the server's clock is "live". This used to show the
  // browser's own date and time even when the server was pinned to 19:00, so the screen and the numbers
  // disagreed.
  if (!S.st) return;
  if (S.st.clock_live) {
    const now = new Date();
    S.st.clock = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  }
  const pill = $("today-pill");
  if (pill) {
    pill.textContent = `${S.st.today_label} · ${S.st.clock}`;
    pill.title = S.st.clock_live ? "Demo day, with this computer's time of day" : "Demo day and time";
  }
  const stamp = document.querySelector(".today-stamp");
  if (stamp) stamp.textContent = S.st.today_label;
}

function greeting() {
  const h = Number(String(S.st?.clock || "12:00").split(":")[0]);
  return h < 12 ? "Good morning!" : h < 17 ? "Good afternoon!" : "Good evening!";
}

async function loadState() {
  const s = await api(`/api/state?${wk()}`);
  S.st = s;
  S.maxWeek = s.max_week;
  if (S.week > S.maxWeek) S.week = S.maxWeek;
  $("restaurant").textContent = `${s.restaurant.name} · ${s.restaurant.city}`;
  syncSystemClock();
  if (!_clockTimer) _clockTimer = setInterval(syncSystemClock, 15000);
  if (s.memory) {
    const hindsight = s.memory.mode === "hindsight";
    const mem = $("memory-pill");
    mem.hidden = false;
    mem.textContent = hindsight ? (s.memory.ok ? "Memory: Hindsight ✓" : "Memory: Hindsight (error)") : "Memory: offline file";
    mem.className = "pill " + (hindsight && s.memory.ok ? "ok" : "warn");
    mem.title = s.memory.detail || "";
    const llm = $("llm-pill");
    llm.hidden = false;
    llm.textContent = s.llm.mode === "groq" ? `AI: ${s.llm.label || "Groq"} on Groq ✓` : "AI: offline rules";
    llm.className = "pill " + (s.llm.mode === "groq" ? "ok" : "warn");
    llm.title = s.llm.model || s.llm.detail || "";
  }
}

// -- chat (floating widget) ------------------------------------------------------------------------------
const QUICK = {
  owner: [["Order for Friday?", "What should I order for Friday?"], ["How was last week?", "How was last week?"], ["Why run out?", "Why do we keep running out of chicken?"], ["Log: chicken ran out", "Chicken khatam 8:30 pe, 12 biryani orders mana kiye"]],
  chef: [["Aaj kitne plates?", "Aaj kitne plates expect karein?"], ["What's running low?", "What stock is running low?"], ["Why run out on Fridays?", "Why does chicken run out on Fridays?"], ["Log: paneer thrown", "2 kg paneer kharab ho gaya, phenk diya"]],
  worker: [["Kal kya kharidna hai?", "Kal kya kharidna hai?"], ["What's running low?", "What stock is running low?"], ["Is Sai Krishna reliable?", "Is Sai Krishna reliable?"], ["Log: paneer short", "Sai Krishna paneer bill pe 1.5 kg, aaya 1.3 kg"]],
};
let chatOpen = false;
let unread = 0;
let closeTimer = null;

function updateBadge() {
  const b = $("chat-badge");
  b.hidden = chatOpen || unread === 0;
  b.textContent = unread > 9 ? "9+" : String(unread);
}
function setChatOpen(open) {
  chatOpen = open;
  const panel = $("chat-panel");
  $("chat-bubble").setAttribute("aria-expanded", String(open));
  clearTimeout(closeTimer);
  if (open) {
    panel.classList.remove("closing");
    panel.hidden = false;
    unread = 0;
    updateBadge();
    $("chat").scrollTop = $("chat").scrollHeight;
    $("msg").focus();
  } else {
    if (panel.hidden) return;
    panel.classList.add("closing");
    closeTimer = setTimeout(() => { panel.hidden = true; panel.classList.remove("closing"); }, 200);
  }
}
function addMsg(who, text, extra = "") {
  const div = document.createElement("div");
  div.className = `msg ${who}`;
  div.innerHTML = fmt(text) + extra;
  $("chat").appendChild(div);
  $("chat").scrollTop = $("chat").scrollHeight;
  if (who === "bot" && !chatOpen) { unread++; updateBadge(); }
  return div;
}
async function send(text) {
  if (!text.trim()) return;
  addMsg("me", text);
  const typing = addMsg("bot typing", "Thinking…");
  try {
    // The history is the conversation *before* this message (the server adds the message itself).
    const r = await post("/api/chat", { message: text, week: S.week, history: S.history.slice(-8) });
    S.history.push({ role: "user", content: text });
    typing.remove();
    const saved = (r.saved || []).map((e) => `<span class="saved" data-eid="${esc(e.event_id)}">✓ Saved to memory: ${esc(e.summary)}</span>`).join("");
    const byLabel = r.by === "groq" ? `${S.st.llm?.label || "AI"} + memory tools` : r.by === "hindsight" ? "Hindsight reflect" : "built-in rules";
    const by = `<span class="by">${esc(byLabel)}${r.tools?.length ? " · " + esc(r.tools.join(", ")) : ""}${r.note ? " · " + esc(r.note) : ""}</span>`;
    const msgDiv = addMsg("bot", r.reply, saved + by);
    (r.saved || []).forEach((e) => {
      const el = msgDiv.querySelector(`.saved[data-eid="${CSS.escape(e.event_id)}"]`);
      if (el) savedLine(el, e, loadState);
    });
    S.history.push({ role: "assistant", content: r.reply });
    if (r.saved?.length) { await loadState(); }
  } catch (e) {
    typing.remove();
    addMsg("bot", "Something went wrong: " + e.message);
  }
}
function setupChat() {
  $("chat-bubble").addEventListener("click", () => setChatOpen(!chatOpen));
  $("chat-close").addEventListener("click", () => setChatOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && chatOpen && !document.querySelector("dialog[open]")) setChatOpen(false); });
  $("quick").innerHTML = (QUICK[S.me.role] || []).map(([l, q]) => `<button type="button" data-q="${esc(q)}">${esc(l)}</button>`).join("");
  $("quick").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => send(b.dataset.q)));
  $("composer").addEventListener("submit", (ev) => { ev.preventDefault(); const v = $("msg").value; $("msg").value = ""; send(v); });
  $("msg").placeholder = { owner: "Type or speak… e.g. “Royal se Friday ko mat lo”", chef: "Type or speak… e.g. “Paneer khatam 9 baje”", worker: "Type or speak… e.g. “Royal late aaya 9:40 pe”" }[S.me.role];
  const hello = {
    owner: `Namaste ${S.me.name}! Ask me what to order, how last week went, or tell me what happened in the kitchen. I'll remember it.`,
    chef: `Namaste ${S.me.name}! Ask me about today's prep or stock, or tell me when something runs out or gets thrown away.`,
    worker: `Namaste ${S.me.name}! Ask me what to buy tomorrow or what's low, or tell me when a delivery is late, short or bad.`,
  }[S.me.role];
  addMsg("bot", hello);
  unread = 0;
  updateBadge();
  setupMic();
}

// Voice input (Chrome/Edge): speak in English or Hindi, with live feedback.
function setupMic() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const mic = $("mic");
  const langBtn = $("mic-lang");
  const input = $("msg");
  const defaultPlaceholder = input.placeholder;
  let rec = null;
  let listening = false; // shared by the click handler and the recognizer's events
  let micLang = "en-IN";
  let placeholderTimer = null;

  function setMicLang(l) {
    micLang = l;
    langBtn.textContent = l === "hi-IN" ? "हि" : "EN";
    langBtn.title = l === "hi-IN" ? "Voice language: Hindi / Hinglish (click for English)" : "Voice language: English (click for Hindi / Hinglish)";
  }
  setMicLang(micLang);
  langBtn.addEventListener("click", () => setMicLang(micLang === "en-IN" ? "hi-IN" : "en-IN"));
  function flashPlaceholder(text, ms = 5000) {
    clearTimeout(placeholderTimer);
    input.placeholder = text;
    placeholderTimer = setTimeout(() => { input.placeholder = defaultPlaceholder; }, ms);
  }
  function stopUi() {
    mic.classList.remove("live");
    input.classList.remove("listening");
    mic.title = "Speak (click to start, click again to stop)";
  }
  if (!SR) {
    mic.disabled = true;
    mic.title = "Voice input is not supported in this browser. Try Chrome or Edge.";
    langBtn.disabled = true;
    return;
  }
  mic.addEventListener("click", () => {
    if (rec) { listening = false; rec.stop(); return; } // second click: stop early
    if (!window.isSecureContext) {
      flashPlaceholder("Voice needs HTTPS or localhost. Open http://localhost:8000 on this computer.", 7000);
      return;
    }
    rec = new SR();
    rec.lang = micLang;
    rec.interimResults = true;
    rec.continuous = true;
    rec.maxAlternatives = 1;
    let finalText = "";
    listening = true;
    let silenceTimer = null;
    const SILENCE_MS = 4000;
    const MAX_MS = 30000;
    const maxTimer = setTimeout(() => { listening = false; if (rec) rec.stop(); }, MAX_MS);
    const resetSilence = () => {
      clearTimeout(silenceTimer);
      silenceTimer = setTimeout(() => { listening = false; if (rec) rec.stop(); }, SILENCE_MS);
    };
    resetSilence();
    mic.classList.add("live");
    input.classList.add("listening");
    mic.title = "Listening… click to stop";
    input.placeholder = micLang === "hi-IN" ? "सुन रहा हूँ… बोलिए" : "Listening… speak now";
    rec.onresult = (e) => {
      resetSilence();
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) finalText += t; else interim += t;
      }
      input.value = finalText + interim;
    };
    rec.onerror = (e) => {
      const messages = {
        "not-allowed": "Mic blocked. Allow microphone access for this site in your browser settings.",
        "service-not-allowed": "Mic blocked by the browser (voice needs HTTPS or localhost).",
        "no-speech": "I didn't hear anything. Click the mic and speak a little louder.",
        "audio-capture": "No microphone found. Check your input device.",
        "network": "Voice needs an internet connection (the browser sends audio to its speech service).",
      };
      if (["not-allowed", "service-not-allowed", "audio-capture"].includes(e.error)) listening = false;
      if (messages[e.error]) flashPlaceholder(messages[e.error], 6000);
    };
    rec.onend = () => {
      if (listening) {
        try { rec.start(); return; } catch (err) { /* fall through to finish */ }
      }
      clearTimeout(silenceTimer);
      clearTimeout(maxTimer);
      stopUi();
      rec = null;
      listening = false;
      input.placeholder = defaultPlaceholder;
      if (input.value.trim()) $("composer").requestSubmit();
    };
    rec.start();
  });
}

// -- account -------------------------------------------------------------------------------------------------
function setupAccount() {
  $("logout").addEventListener("click", async () => { await post("/api/logout").catch(() => {}); location.href = "/login"; });
  $("change-pw").addEventListener("click", () => { $("pw-msg").textContent = ""; $("pw-form").reset(); $("pw-dialog").showModal(); });
  $("pw-form").addEventListener("submit", async (e) => {
    if (e.submitter?.value === "cancel") return;
    e.preventDefault();
    if ($("pw-new").value !== $("pw-again").value) return flash($("pw-msg"), "The two passwords don't match.", false);
    try { await post("/api/me/password", { current: $("pw-old").value, password: $("pw-new").value }); location.href = "/login"; } catch (err) { flash($("pw-msg"), err.message, false); }
  });
}

function setupSidebar() {
  const app = document.querySelector(".app");
  const btn = $("side-toggle");
  if (!app || !btn) return;
  const apply = (collapsed) => {
    app.classList.toggle("collapsed", collapsed);
    btn.setAttribute("aria-expanded", String(!collapsed));
    btn.title = collapsed ? "Expand sidebar" : "Collapse sidebar";
    btn.setAttribute("aria-label", btn.title);
  };
  apply(localStorage.getItem("invenza_side_collapsed") === "1");
  btn.addEventListener("click", () => {
    const next = !app.classList.contains("collapsed");
    localStorage.setItem("invenza_side_collapsed", next ? "1" : "0");
    apply(next);
  });
}

function setupTheme() {
  const btn = $("theme-toggle");
  if (!btn) return;
  const apply = (theme) => {
    const dark = theme === "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    const label = dark ? "Switch to light theme" : "Switch to dark theme";
    btn.title = label;
    btn.setAttribute("aria-label", label);
    btn.setAttribute("aria-pressed", String(dark));
  };
  apply(localStorage.getItem("invenza_theme") || "light");
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    localStorage.setItem("invenza_theme", next);
    apply(next);
  });
}

(async function init() {
  setupTheme();
  setupSidebar();
  S.me = await api("/api/me");
  $("who-name").textContent = S.me.name;
  $("who-role").textContent = S.me.role_label;
  $("avatar").textContent = S.me.name.slice(0, 1).toUpperCase();
  await loadState();
  S.week = S.maxWeek;
  buildNav();
  setupAccount();
  setupChat();
  window.addEventListener("hashchange", route);
  await route();
})();
