"use strict";
const $ = (id) => document.getElementById(id);
const H = { "X-Requested-With": "comicforge", "Content-Type": "application/json" };
const state = { metron: false, path: "", jobId: null, next: 0, filter: "", rowsFor: null, active: null, pick: null };

function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const kid of kids) e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return e;
}

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: H, body: body ? JSON.stringify(body) : undefined });
  let data = {};
  try { data = await r.json(); } catch (e) { /* non-JSON */ }
  if (!r.ok) throw new Error(data.error || (r.status + " " + r.statusText));
  return data;
}

// ---- status pills ------------------------------------------------------
function pill(text, cls) { return el("span", { class: "pill " + (cls || "") }, text); }
function human(n) { if (n == null) return "?"; const u = ["B", "KB", "MB", "GB"]; let i = 0; while (n >= 1024 && i < 3) { n /= 1024; i++; } return n.toFixed(i ? 1 : 0) + " " + u[i]; }
async function refreshStatus() {
  try {
    const s = await api("GET", "/api/status");
    const p = $("pills"); p.replaceChildren();
    const cv = s.comicvine;
    p.append(pill(cv.installed ? "ComicVine DB " + human(cv.size) + (cv.last_update ? " · updated " + cv.last_update.slice(0, 10) : "") : "ComicVine DB: not installed", cv.installed ? "ok" : "bad"));
    for (const [t, ok] of Object.entries(s.tools)) p.append(pill(t, ok ? "ok" : "bad"));
    p.append(pill(s.library.writable ? "library writable" : "library READ-ONLY", s.library.writable ? "ok" : "bad"));
    const m = s.config.METRON_API_TOKEN; p.append(pill("Metron token " + m.status, m.status === "set" ? "ok" : ""));
    const was = state.metron; state.metron = m.status === "set"; if (was !== state.metron) renderForm();
    state.active = s.active;
    if (s.active && state.jobId !== s.active.id) watch(s.active.id);
  } catch (e) { $("pills").replaceChildren(pill("status unavailable: " + e.message, "bad")); }
}

// ---- folder picker -----------------------------------------------------
async function browse(path) {
  const d = await api("GET", "/api/browse?path=" + encodeURIComponent(path));
  state.path = d.path;
  $("pathshown").textContent = "/" + d.path;
  const c = $("crumbs"); c.replaceChildren(el("a", { onclick: () => browse("") }, "library"));
  let acc = "";
  for (const part of d.path.split("/").filter(Boolean)) {
    acc += (acc ? "/" : "") + part; const target = acc;
    c.append(el("span", {}, " / "), el("a", { onclick: () => browse(target) }, part));
  }
  const ul = $("dirs"); ul.replaceChildren();
  if (d.parent !== null) ul.append(el("li", { onclick: () => browse(d.parent) }, "↑ up"));
  for (const name of d.dirs) ul.append(el("li", { onclick: () => browse((d.path ? d.path + "/" : "") + name) }, name));
  $("comiccount").textContent = d.comics + " comic file(s) directly in this folder";
}

// ---- task form ----------------------------------------------------------
const OPTS = {
  "convert": [["keep_original", "Keep the original .cbr after converting"]],
  "tag-library": [["retag", "Also rewrite files that already have ComicInfo.xml"],
                  ["metron", "Fall back to Metron for unmatched rows whose folder has a Metron series id (needs token; slow, ~20 requests/min)"]],
};
const WARN = {
  "convert": "Converting deletes each original .cbr/.rar after its new .cbz is verified. Back up the library first.",
  "fix-names": "Renames .cbz files that are really RAR/7z to .cbr so they can be converted.",
  "tag-library": "Tagging rewrites each .cbz to add ComicInfo.xml. Big issues need free scratch space.",
  "sync-comicvine": "Downloads the ComicVine database (about 570 MB, several GB unpacked) only if it changed.",
};
function renderForm() {
  const kind = $("kind").value;
  $("pathbox").hidden = kind === "sync-comicvine";
  $("applybox").hidden = kind === "parse";
  const o = $("opts"); o.replaceChildren();
  for (const [key, label] of (OPTS[kind] || [])) if (key !== "metron" || state.metron) o.append(el("label", { class: "check" }, el("input", { type: "checkbox", "data-opt": key }), " " + label));
  if (kind === "tag-library") o.append(el("label", {}, "Limit to first N files ", el("input", { id: "limit", size: 5, placeholder: "all" })));
  if (kind === "sync-comicvine") o.append(el("label", { class: "check" }, el("input", { type: "checkbox", "data-opt": "force" }), " Force re-download"));
  const w = $("warn"); w.hidden = !WARN[kind] || kind === "parse"; w.textContent = WARN[kind] || "";
  $("apply").checked = false;
  if (kind === "sync-comicvine") $("applybox").querySelector("span").textContent = "(unchecked = only check whether an update exists)";
  else $("applybox").querySelector("span").textContent = "(unchecked = dry run, nothing is written)";
}

async function start() {
  const kind = $("kind").value, apply = $("apply").checked;
  const params = {};
  document.querySelectorAll("[data-opt]").forEach((c) => { params[c.dataset.opt] = c.checked; });
  if (kind === "sync-comicvine") { params.check = !apply && !params.force; }
  else { params.path = state.path; params.run = apply; }
  if (kind === "tag-library" && $("limit").value) params.limit = $("limit").value;
  if (apply && kind !== "sync-comicvine") {
    const what = { "convert": "convert and DELETE the original .cbr files", "fix-names": "rename files", "tag-library": "rewrite .cbz files" }[kind];
    if (!confirm("This will " + what + " under /" + state.path + ". Continue?")) return;
  }
  $("startmsg").textContent = "";
  try { const j = await api("POST", "/api/jobs", { kind, params }); watch(j.id); }
  catch (e) { $("startmsg").textContent = e.message; }
}

// ---- job + log -----------------------------------------------------------
let timer = null;
function watch(id) {
  state.jobId = id; state.next = 0; state.filter = ""; state.rowsFor = null;
  $("log").textContent = ""; $("results").hidden = true;
  clearTimeout(timer); poll();
}
async function poll() {
  if (!state.jobId) return;
  let j;
  try { j = await api("GET", "/api/jobs/" + state.jobId + "?since=" + state.next); }
  catch (e) { $("jobmeta").textContent = e.message; return; }
  const log = $("log"), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  if (j.log.length) log.textContent += j.log.join("\n") + "\n";
  state.next = j.next; if (stick) log.scrollTop = log.scrollHeight;
  const b = $("jobstatus"); b.textContent = j.status;
  b.className = "badge " + ({ done: "ok", failed: "bad", running: "run", interrupted: "bad" }[j.status] || "");
  $("jobmeta").textContent = j.kind + " · " + (j.params.path !== undefined ? "/" + j.params.path : "") + (j.params.run ? " · APPLIED" : j.kind === "sync-comicvine" ? "" : " · dry run") + " · " + (j.started || "queued") + (j.ended ? " → " + j.ended : "") + (Object.keys(j.summary).length ? " · " + JSON.stringify(j.summary) : "");
  $("cancel").hidden = j.status !== "running";
  if (j.status === "running" || j.status === "queued") { timer = setTimeout(poll, 1000); }
  else { refreshHistory(); refreshStatus(); if (state.rowsFor !== j.id) { state.rowsFor = j.id; loadRows(); } }
}

// ---- results -------------------------------------------------------------
const RESOLVABLE = new Set(["ambiguous", "no-volume", "no-issue", "volume-mismatch", "hint-conflict", "unparsed"]);
async function loadRows() {
  const q = state.filter ? "&status=" + encodeURIComponent(state.filter) : "";
  const d = await api("GET", "/api/jobs/" + state.jobId + "/rows?limit=500" + q);
  $("results").hidden = d.total === 0 && !Object.keys(d.counts).length;
  const chips = $("chips"); chips.replaceChildren(el("button", { class: state.filter ? "" : "on", onclick: () => { state.filter = ""; loadRows(); } }, "all"));
  for (const [s, n] of Object.entries(d.counts)) chips.append(el("button", { class: state.filter === s ? "on" : "", onclick: () => { state.filter = s; loadRows(); } }, s + " " + n));
  const tag = d.rows.length && "series" in d.rows[0] && "volume_id" in d.rows[0];
  const cols = tag ? ["status", "path", "series", "number", "year", "cv_series", "source", "detail"] : ["status", "path", "detail"];
  $("thead").replaceChildren(el("tr", {}, ...cols.map((c) => el("th", {}, c)), tag ? el("th", {}, "") : ""));
  const body = $("rows"); body.replaceChildren();
  for (const r of d.rows) {
    const tr = el("tr", {});
    for (const c of cols) tr.append(el("td", { class: c === "path" ? "path" : "" }, r[c] === undefined ? "" : r[c]));
    if (tag) tr.append(el("td", {}, RESOLVABLE.has(r.status) && r.path.toLowerCase().endsWith(".cbz") ? el("button", { onclick: () => openResolve(r) }, "Resolve") : ""));
    body.append(tr);
  }
  $("more").textContent = d.total > d.rows.length ? "Showing " + d.rows.length + " of " + d.total + ". Use the filters above." : "";
}

// ---- resolve -------------------------------------------------------------
function openResolve(r) {
  state.pick = null; $("resolve").hidden = false; $("rfile").textContent = "/" + r.path;
  $("rfile").dataset.path = r.path; $("rseries").value = r.series || ""; $("ryear").value = r.year || "";
  $("rnumber").value = r.number || ""; $("rcands").replaceChildren(); $("rout").textContent = ""; $("rapply").disabled = true;
  $("resolve").scrollIntoView({ behavior: "smooth" });
}
async function rsearch() {
  try {
    const d = await api("GET", "/api/search?source=" + $("rsource").value + "&series=" + encodeURIComponent($("rseries").value) + "&year=" + encodeURIComponent($("ryear").value));
    const box = $("rcands"); box.replaceChildren();
    if (!d.candidates.length) box.append(el("div", { class: "muted" }, "No volumes found."));
    for (const c of d.candidates) {
      const radio = el("input", { type: "radio", name: "cand", value: c.id });
      radio.addEventListener("change", () => { state.pick = c.id; $("rapply").disabled = true; $("rout").textContent = ""; });
      box.append(el("label", {}, radio, ` ${c.name} (${c.start_year}) · ${c.publisher || "?"} · ${c.count_of_issues} issues${c.exact ? " · exact" : ""} · id ${c.id}`));
    }
  } catch (e) { $("rout").textContent = e.message; }
}
async function rcall(kind) {
  if (!state.pick) { $("rout").textContent = "Choose a volume first."; return; }
  const body = { path: $("rfile").dataset.path, volume_id: state.pick, number: $("rnumber").value, source: $("rsource").value };
  try {
    const d = await api("POST", "/api/" + kind, body);
    if (d.status !== "matched") { $("rout").textContent = "No match: " + d.status + " (check the issue number)"; $("rapply").disabled = true; return; }
    const f = d.fields, keys = ["Series", "Number", "Title", "Publisher", "Year", "Writer", "Notes"];
    $("rout").textContent = (d.wrote ? "WRITTEN\n" : "Preview (nothing written)\n") + keys.filter((k) => f[k] !== undefined).map((k) => k + ": " + f[k]).join("\n");
    $("rapply").disabled = !!d.wrote;
    if (kind === "preview") $("rapply").disabled = false;
  } catch (e) { $("rout").textContent = e.message; }
}

// ---- history ---------------------------------------------------------------
async function refreshHistory() {
  const d = await api("GET", "/api/jobs"), ul = $("history"); ul.replaceChildren();
  for (const j of d.jobs.slice(0, 15)) ul.append(el("li", { onclick: () => watch(j.id) }, `${j.started || j.id} · ${j.kind} · ${j.status}` + (j.params.path ? " · /" + j.params.path : "") + (j.params.run ? " · applied" : "")));
}

$("kind").addEventListener("change", renderForm);
$("start").addEventListener("click", start);
$("cancel").addEventListener("click", async () => { await api("POST", "/api/jobs/" + state.jobId + "/cancel"); });
$("rsearch").addEventListener("click", rsearch);
$("rsource").addEventListener("change", () => { state.pick = null; $("rcands").replaceChildren(); $("rapply").disabled = true; });
$("rpreview").addEventListener("click", () => rcall("preview"));
$("rapply").addEventListener("click", () => rcall("apply"));
$("rclose").addEventListener("click", () => { $("resolve").hidden = true; });
renderForm(); browse("").catch((e) => { $("comiccount").textContent = e.message; });
refreshStatus(); refreshHistory(); setInterval(refreshStatus, 6000);
