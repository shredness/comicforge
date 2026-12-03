"use strict";
const $ = (id) => document.getElementById(id);
const H = { "X-Requested-With": "comicforge", "Content-Type": "application/json" };
const state = { returnTo: null, pickName: "", rows: [], current: null, mode: null, kind: "parse", path: "", jobId: null, next: 0, filter: "", rowsFor: null, metron: false, cvInstalled: null, pick: null, preview: null };

// Every file name and path in this page is untrusted text: it is only ever set via textContent.
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const kid of kids) if (kid !== null && kid !== undefined) e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return e;
}
async function api(method, url, body) {
  const r = await fetch(url, { method, headers: H, body: body ? JSON.stringify(body) : undefined });
  let data = {};
  try { data = await r.json(); } catch (e) { /* not JSON */ }
  if (!r.ok) throw new Error(data.error || (r.status + " " + r.statusText));
  return data;
}

// ---- time ------------------------------------------------------------------
function when(iso) { const d = new Date(iso); return isNaN(d) ? null : d; }
function ago(iso) {
  const d = when(iso); if (!d) return iso || "";
  const s = Math.round((Date.now() - d) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + ", " + d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}
function took(a, b) {
  const x = when(a), y = when(b); if (!x) return "";
  let s = Math.max(0, Math.round(((y || new Date()) - x) / 1000));
  if (s < 60) return s + " s";
  const m = Math.floor(s / 60); s %= 60;
  return m < 60 ? m + " min " + s + " s" : Math.floor(m / 60) + " h " + (m % 60) + " min";
}
function countsText(summary) {
  return Object.entries(summary || {}).filter(([, v]) => typeof v === "number").map(([k, v]) => v + " " + k).join(", ");
}

// ---- tasks ---------------------------------------------------------------
// Listed in the recommended order of work; the rail numbers them.
const TASKS = {
  "sync-comicvine": { title: "ComicVine database", writes: true, short: "Install once, refresh now and then.",
    hint: "Do this first. Downloads the local ComicVine database (about 570 MB) that tagging matches against. Afterwards it only downloads when the mirror has a newer copy.",
    desc: "Downloads the ComicVine database (about 570 MB, several GB unpacked) when the mirror has a newer copy." },
  "fix-names": { title: "Fix mislabelled .cbz", writes: true, short: "Rename .cbz files that are really RAR or 7z.",
    hint: "Before converting. Some .cbz files are really RAR or 7z inside; this renames them .cbr so step 3 picks them up.",
    desc: "Finds files named .cbz that are actually RAR or 7z archives and renames them .cbr so Convert can handle them." },
  "convert": { title: "Convert to CBZ", writes: true, short: "Turn .cbr and .rar into .cbz.",
    hint: "Tagging only works on .cbz. Each original is deleted only after its new .cbz is verified. Back up first.",
    desc: "Extracts each .cbr/.rar, rebuilds it as a .cbz, checks the page count, and only then deletes the original.",
    warn: "Applying deletes each original after its new .cbz is verified. Back up the library first." },
  "parse": { title: "Check comics", writes: false, short: "Which files are tagged, and how each name reads.",
    hint: "Read-only. Shows what is already tagged, what is not, broken archives, and stray cvinfo files. Run it on the whole library to see the size of the job.",
    desc: "Looks at every comic under the chosen folder: whether it already has ComicInfo.xml metadata (and from where), and the series, issue number and year read from its name and folders. Nothing is changed." },
  "tag-library": { title: "Tag from ComicVine", writes: true, short: "Write ComicInfo.xml into matched .cbz files.",
    hint: "Run per publisher folder. Confident matches are tagged in bulk; the rest get a Resolve button. Pin whole folders before fixing files one by one.",
    desc: "Matches each .cbz to the local ComicVine database and writes its ComicInfo.xml. Anything ambiguous is listed, never guessed.",
    warn: "Applying rewrites each tagged .cbz. Large issues need free scratch space." },
  "bulk-edit": { title: "Bulk edit a folder", writes: true, short: "Same details for every file in one folder.",
    hint: "For books no database knows. Type the shared details once and read number and title from the file names. Only the chosen folder, not its subfolders.",
    desc: "Writes the same ComicInfo.xml details into every .cbz directly in the chosen folder (subfolders are left alone). A name pattern can fill in each file's number and title.",
    warn: "Applying rewrites each changed .cbz. Run a dry run first and check the numbers and titles." },
};
const BULK_FIELDS = [["Series", "Series"], ["Count", "Issue count"], ["Year", "Year"], ["Volume", "Volume"], ["Publisher", "Publisher"],
                     ["Writer", "Writer"], ["Penciller", "Penciller"], ["Inker", "Inker"], ["Genre", "Genre"]];
function bulkForm() {
  const field = (label, attrs, cls) => el("label", { class: cls || "" }, el("span", {}, label), el("input", { autocomplete: "off", spellcheck: "false", ...attrs }));
  return [
    el("div", { class: "bulk" }, ...BULK_FIELDS.map(([tag, label]) => field(label, { "data-field": tag })),
      field("File name pattern (optional)", { id: "pattern", placeholder: "{*} - {number} - {title} (REMIX){*}" }, "wide"),
      field("Renumber (optional)", { id: "numbermap", placeholder: "M=12, S=13, X=14" }, "wide")),
    el("div", { class: "muted small" }, "Blank fields are left as they are. In the pattern, {number}, {title}, {series}, {volume} and {year} are read from each name (without .cbz); {*} skips any text. Files that do not fit are not touched."),
    el("label", {}, el("input", { type: "checkbox", "data-opt": "fill_blank" }), el("span", {}, "Only fill empty fields, never replace existing values")),
  ];
}
const OPTS = {
  "convert": [["keep_original", "Keep the original .cbr after converting"]],
  "tag-library": [["retag", "Also rewrite files that already have ComicInfo.xml"],
                  ["metron", "Fall back to Metron for unmatched rows whose folder has a Metron series id (about 10 files a minute)"]],
  "sync-comicvine": [["force", "Download again even if nothing changed"]],
};

function buildNav() {
  const nav = $("tasks"); nav.replaceChildren();
  let n = 0;
  for (const [kind, t] of Object.entries(TASKS)) {
    n += 1;
    const b = el("button", { class: "task", type: "button", "data-kind": kind, "data-writes": t.writes ? "yes" : "no", title: "Step " + n + ". " + t.hint },
      el("b", {}, el("span", { class: "step", "aria-hidden": "true" }, n), t.title), el("span", {}, t.short));
    b.addEventListener("click", () => selectTask(kind));
    nav.append(b);
  }
}
function selectTask(kind, apply) {
  state.kind = kind;
  document.querySelectorAll(".task").forEach((b) => b.setAttribute("aria-current", String(b.dataset.kind === kind)));
  renderForm();
  if (apply) { $("apply").checked = true; syncApplyUI(); }
}
function renderForm() {
  const kind = state.kind, t = TASKS[kind];
  $("run-title").textContent = t.title;
  $("taskdesc").textContent = t.desc;
  $("pathbox").hidden = kind === "sync-comicvine";
  $("applybox").hidden = kind === "parse";
  const o = $("opts"); o.replaceChildren();
  for (const [key, label] of (OPTS[kind] || [])) {
    if (key === "metron" && !state.metron) continue;
    o.append(el("label", {}, el("input", { type: "checkbox", "data-opt": key }), el("span", {}, label)));
  }
  if (kind === "tag-library") o.append(el("label", {}, el("span", {}, "Only the first"), el("input", { id: "limit", size: 5, inputmode: "numeric", placeholder: "all" }), el("span", {}, "files")));
  if (kind === "bulk-edit") o.append(...bulkForm());
  $("apply").checked = false; $("startmsg").textContent = "";
  syncApplyUI(); runsOn();
}
function syncApplyUI() {
  const kind = state.kind, on = $("apply").checked, sync = kind === "sync-comicvine";
  $("applylabel").textContent = sync ? (on ? "Download now" : "Check only") : (on ? "Apply changes" : "Dry run");
  $("applyhint").textContent = sync ? (on ? "Downloads and installs the database" : "Looks for an update, downloads nothing")
    : (on ? "Files will be changed" : "Shows what would happen, changes nothing");
  const go = $("start");
  go.textContent = kind === "parse" ? "Run check" : sync ? (on ? "Download database" : "Check for update") : (on ? "Apply changes" : "Preview changes");
  go.classList.toggle("danger", on && !sync && TASKS[kind].writes);
  const w = $("warn"); w.hidden = !(on && TASKS[kind].warn); w.textContent = TASKS[kind].warn || "";
}

// ---- status pills ------------------------------------------------------------
function pill(text, cls) { return el("span", { class: "pill " + (cls || "") }, text); }
function human(n) { if (n == null) return "?"; const u = ["B", "KB", "MB", "GB"]; let i = 0; while (n >= 1024 && i < 3) { n /= 1024; i++; } return n.toFixed(i ? 1 : 0) + " " + u[i]; }
async function refreshStatus() {
  try {
    const s = await api("GET", "/api/status"), p = $("pills"); p.replaceChildren();
    $("build").textContent = "build " + s.build; $("build").title = "version " + s.version + ", build " + s.build;
    const cv = s.comicvine;
    if (cv.installed) p.append(pill("ComicVine " + human(cv.size) + (cv.last_update ? ", updated " + cv.last_update.slice(0, 10) : ""), "ok"));
    else {
      const b = el("button", { class: "pill bad", type: "button" }, "ComicVine database missing. Install it");
      b.addEventListener("click", () => selectTask("sync-comicvine", true));
      p.append(b);
    }
    const missing = Object.entries(s.tools).filter(([, ok]) => !ok).map(([t]) => t);
    p.append(pill(missing.length ? "Missing tools: " + missing.join(", ") : "unrar, 7z, unar ready", missing.length ? "bad" : "ok"));
    p.append(pill(s.library.writable ? "Library writable" : "Library read-only", s.library.writable ? "ok" : "bad"));
    const m = s.config.METRON_API_TOKEN;
    p.append(pill(m.status === "set" ? "Metron token set" : "No Metron token", m.status === "set" ? "ok" : "warn"));
    const was = state.metron; state.metron = m.status === "set";
    if (was !== state.metron) { const keep = $("apply").checked; renderForm(); $("apply").checked = keep; syncApplyUI(); }
    if (s.active && state.jobId !== s.active.id) watch(s.active.id);
  } catch (e) { $("pills").replaceChildren(pill("Status unavailable: " + e.message, "bad")); }
}

// ---- folder picker -------------------------------------------------------------
const FOLDER_KEY = "comicforge.folder";
function lastFolder() { try { return localStorage.getItem(FOLDER_KEY) || ""; } catch (e) { return ""; } }
async function browse(path) {
  const d = await api("GET", "/api/browse?path=" + encodeURIComponent(path));
  state.path = d.path;
  try { localStorage.setItem(FOLDER_KEY, d.path); } catch (e) { /* storage blocked: just not remembered */ }
  const c = $("crumbs"); c.replaceChildren(el("a", { onclick: () => browse("") }, "library"));
  let acc = "";
  for (const part of d.path.split("/").filter(Boolean)) {
    acc += (acc ? "/" : "") + part; const target = acc;
    c.append(el("span", { class: "sep" }, "/"), el("a", { onclick: () => browse(target) }, part));
  }
  const ul = $("dirs"); ul.replaceChildren();
  if (d.parent !== null) ul.append(el("li", { class: "up", onclick: () => browse(d.parent) }, "..  up one level"));
  for (const name of d.dirs) ul.append(el("li", { class: "sub", "data-name": name, onclick: () => browse((d.path ? d.path + "/" : "") + name) },
    el("span", { class: "name" }, name), el("span", { class: "count" })));
  if (!d.dirs.length && d.parent === null) ul.append(el("li", { class: "up" }, "No folders here"));
  const f = $("dirfilter"); f.value = ""; f.disabled = !d.dirs.length;
  f.placeholder = d.dirs.length ? "Filter " + d.dirs.length + " folder" + (d.dirs.length === 1 ? "" : "s") : "No subfolders";
  ul.scrollTop = 0;
  state.comics = d.comics; state.untagged = null;
  runsOn();
  refreshUntagged();
}

// ---- untagged counts -----------------------------------------------------------
// "(12)" beside a folder is its untagged files, subfolders included; a tick means none left.
let countTimer = null, countSeq = 0;
function setCount(node, c) {
  const [left, all] = c || [0, 0];
  node.textContent = !all ? "" : left ? "(" + left + ")" : "\u2713";
  node.className = "count" + (!all ? "" : left ? " left" : " clear");
  node.title = !all ? "" : left ? left + " of " + all + " files untagged" : "all " + all + " files tagged";
}
async function refreshUntagged() {
  clearTimeout(countTimer);
  const seq = ++countSeq, path = state.path;
  let wait = 15000;
  try {
    const d = await api("GET", "/api/untagged?path=" + encodeURIComponent(path));
    if (seq !== countSeq || path !== state.path) return;
    if (d.here) {
      for (const li of $("dirs").querySelectorAll("li.sub")) if (d.dirs[li.dataset.name]) setCount(li.querySelector(".count"), d.dirs[li.dataset.name]);
      state.untagged = d.here;
      runsOn();
    }
    $("countnote").textContent = !d.scanning ? "" : d.here ? "Updating counts..." : "Counting untagged files (the first pass reads the whole library)...";
    if (d.scanning) wait = 1500; else if (d.job) wait = 5000;
  } catch (e) {
    if (seq !== countSeq) return;
    $("countnote").textContent = "Counts unavailable: " + e.message;
  }
  countTimer = setTimeout(refreshUntagged, wait);
}
function runsOn() {
  if (state.comics === undefined) return;
  const n = state.comics, count = n + " comic file" + (n === 1 ? "" : "s") + " directly here";
  const scope = state.kind === "bulk-edit" ? "(" + count + "; subfolders are not included)"
    : n ? "(" + count + ", plus every subfolder)" : "and every subfolder";
  const u = state.untagged;
  const left = u && u[1] ? el("span", { class: "count " + (u[0] ? "left" : "clear") }, u[0] ? " \u00b7 " + u[0] + " of " + u[1] + " untagged" : " \u00b7 all " + u[1] + " tagged") : null;
  $("comiccount").replaceChildren(el("b", {}, "Runs on /" + state.path), el("span", {}, " " + scope), ...(left ? [left] : []));
}

// Narrows the list only; the task still runs on the current folder. Every typed word must appear in the name.
function filterDirs() {
  const words = $("dirfilter").value.toLowerCase().split(/\s+/).filter(Boolean), ul = $("dirs");
  let shown = 0;
  for (const li of ul.querySelectorAll("li.sub")) {
    const name = li.dataset.name.toLowerCase();
    li.hidden = !words.every((w) => name.includes(w));
    if (!li.hidden) shown += 1;
  }
  const none = ul.querySelector("li.nomatch");
  if (none) none.remove();
  if (words.length && !shown) ul.append(el("li", { class: "up nomatch" }, "No folders match"));
  ul.scrollTop = 0;
}
$("dirfilter").addEventListener("input", filterDirs);
$("dirfilter").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    const first = e.target.value.trim() && $("dirs").querySelector("li.sub:not([hidden])");
    if (first) first.click();
  } else if (e.key === "Escape" && e.target.value) {
    e.preventDefault(); e.stopPropagation();
    e.target.value = ""; filterDirs();
  }
});

function confirmApply(kind, params) {
  let what = { "convert": "convert and delete the original .cbr files", "fix-names": "rename files", "tag-library": "rewrite .cbz files", "bulk-edit": "rewrite .cbz files" }[kind];
  if (!what) return true;
  if (kind === "convert" && params.keep_original) what = "convert .cbr files, keeping the originals,";
  const first = params.limit ? " (first " + params.limit + " files only)" : "";
  return confirm("This will " + what + (kind === "bulk-edit" ? " directly in /" : " under /") + params.path + first + ". Continue?");
}

// A finished dry run that found something to change can be applied exactly as it was set up.
function canApply(j) {
  return j.status === "done" && TASKS[j.kind] && TASKS[j.kind].writes && j.kind !== "sync-comicvine" && !j.params.run
    && Object.entries(j.summary || {}).some(([k, v]) => k.startsWith("would") && v > 0);
}
async function applyPreview() {
  const j = state.preview;
  if (!j) return;
  const params = { ...j.params, run: true };
  if (!confirmApply(j.kind, params)) return;
  $("applymsg").textContent = ""; $("applyprev").disabled = true;
  try { watch((await api("POST", "/api/jobs", { kind: j.kind, params })).id); }
  catch (e) { $("applymsg").textContent = e.message; }
  finally { $("applyprev").disabled = false; }
}

async function start() {
  const kind = state.kind, apply = $("apply").checked;
  const params = {};
  document.querySelectorAll("[data-opt]").forEach((c) => { params[c.dataset.opt] = c.checked; });
  if (kind === "sync-comicvine") params.check = !apply && !params.force;
  else { params.path = state.path; params.run = apply; }
  if (kind === "tag-library" && $("limit") && $("limit").value) params.limit = $("limit").value;
  if (kind === "bulk-edit") {
    params.fields = Object.fromEntries([...document.querySelectorAll("[data-field]")].map((i) => [i.dataset.field, i.value]));
    params.pattern = $("pattern").value; params.number_map = $("numbermap").value;
  }
  if (apply && kind !== "sync-comicvine" && !confirmApply(kind, params)) return;
  $("startmsg").textContent = "";
  try { watch((await api("POST", "/api/jobs", { kind, params })).id); }
  catch (e) { $("startmsg").textContent = e.message; }
}

// ---- tones: one place decides colour from status words ----------------------------
function tone(status) {
  const s = String(status);
  if (s.startsWith("would") || s === "medium") return "plan";
  if (/fail|error|conflict|mismatch/.test(s)) return "bad";
  if (/ambiguous|no-|needs|unparsed|low|none|interrupted|cancel/.test(s)) return "warn";
  if (/unreadable/.test(s)) return "bad";
  if (/salvag/.test(s)) return "warn";
  if (s === "untagged") return "warn";
  if (/tagged|converted|renamed|edited|unchanged|done|high|skipped/.test(s)) return "good";
  return "";
}

// ---- job + log --------------------------------------------------------------------
let timer = null;
function watch(id) {
  state.jobId = id; state.next = 0; state.filter = ""; state.rowsFor = null;
  $("log").replaceChildren(); $("results").hidden = true; closeResolve();
  state.preview = null; $("applyrow").hidden = true; $("applymsg").textContent = "";
  clearTimeout(timer); poll();
}
function appendLog(lines) {
  const log = $("log");
  const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
  for (const line of lines) log.append(el("div", { class: "line " + (/^(error|failed)/i.test(line) ? "bad" : /^tagged|^converted|^renamed|^edited/.test(line) ? "good" : /^would/.test(line) ? "plan" : /^(ambiguous|no-|volume-|hint-|unparsed|cancelled|needs)/.test(line) ? "warn" : "") }, line));
  while (log.childElementCount > 5000) log.firstElementChild.remove();
  if (stick) log.scrollTop = log.scrollHeight;
}
function metaRow(k, v, cls) { return el("div", {}, el("dt", {}, k), el("dd", { class: cls || "" }, v)); }
async function poll() {
  if (!state.jobId) return;
  let j;
  try { j = await api("GET", "/api/jobs/" + state.jobId + "?since=" + state.next); }
  catch (e) { $("startmsg").textContent = e.message; return; }
  const finished = !["running", "queued"].includes(j.status);
  if (state.next === 0 && !j.log.length && finished) {
    const out = countsText(j.summary);
    $("log").replaceChildren(el("div", { class: "empty" }, j.status === "done" ? "Finished" + (out ? ": " + out + "." : ".") + " Nothing needed attention, so there is no log." : "No log lines."));
  }
  $("log").classList.toggle("quiet", state.next === 0 && !j.log.length && finished);
  if (j.log.length) { if (state.next === 0) $("log").replaceChildren(); appendLog(j.log); }
  state.next = j.next;
  $("job").dataset.state = j.status;
  const chip = $("jobstatus"); chip.hidden = false; chip.textContent = j.status;
  chip.className = "chip " + ({ running: "run", done: "good", failed: "bad", interrupted: "warn", cancelled: "warn" }[j.status] || "");
  const m = $("jobmeta"); m.replaceChildren();
  m.append(metaRow("Task", (TASKS[j.kind] || { title: j.kind }).title));
  if (j.params.path !== undefined) m.append(metaRow("Folder", "/" + j.params.path, "mono"));
  if (!["sync-comicvine", "parse"].includes(j.kind)) m.append(metaRow("Mode", j.params.run ? "Applied" : "Dry run", j.params.run ? "apply" : "dry"));
  if (j.started) m.append(metaRow("Started", ago(j.started)));
  if (j.started) m.append(metaRow(j.ended ? "Took" : "Running for", took(j.started, j.ended)));
  if (j.summary && typeof j.summary.error === "string") m.append(metaRow("Error", j.summary.error, "apply"));
  if (j.summary && j.summary.result) m.append(metaRow("Result", typeof j.summary.result === "object" ? JSON.stringify(j.summary.result) : j.summary.result));
  $("cancel").hidden = j.status !== "running";
  state.preview = canApply(j) ? j : null; $("applyrow").hidden = !state.preview;
  if (j.status === "running" || j.status === "queued") { timer = setTimeout(poll, 1000); }
  else {
    refreshHistory(); refreshStatus(); refreshUntagged();
    if (state.returnTo && j.params.resolve_in === state.returnTo) {
      const back = state.returnTo, tagged = (j.summary && j.summary.tagged) || 0;
      const left = countsText(Object.fromEntries(Object.entries(j.summary || {}).filter(([k]) => !["tagged", "skipped-has-comicinfo"].includes(k))));
      state.returnTo = null;
      watch(back);
      setTimeout(async () => {
        await loadRows();
        const next = state.rows.find(fixable);
        const msg = "Folder pinned: tagged " + tagged + " file" + (tagged === 1 ? "" : "s") + (left ? "; not matched: " + left : "") + ".";
        if (next) { openResolve(next, false); $("rdone").textContent = msg; } else $("more").textContent = msg + " Nothing left to fix in this view.";
      }, 400);
      return;
    }
    if (state.rowsFor !== j.id) { state.rowsFor = j.id; loadRows(); }
  }
}

// ---- results ------------------------------------------------------------------------
const RESOLVABLE = new Set(["ambiguous", "no-volume", "no-issue", "volume-mismatch", "hint-conflict", "unparsed"]);
function pathCell(path) {
  const i = path.lastIndexOf("/");
  return el("td", { class: "path" }, i >= 0 ? el("span", { class: "dir" }, path.slice(0, i + 1)) : null, el("span", { class: "file" }, path.slice(i + 1)));
}
async function loadRows() {
  const q = state.filter ? "&status=" + encodeURIComponent(state.filter) : "&hide=resolved";
  const d = await api("GET", "/api/jobs/" + state.jobId + "/rows?limit=500" + q);
  $("results").hidden = !Object.keys(d.counts).length;
  const tiles = $("chips"); tiles.replaceChildren();
  const all = Object.values(d.counts).reduce((a, b) => a + b, 0);
  const mk = (label, n, status) => {
    const t = el("button", { class: "tile tone-" + (status ? tone(status) : ""), type: "button", "aria-pressed": String(state.filter === (status || "")) }, el("b", {}, n), el("span", {}, label));
    t.addEventListener("click", () => { state.filter = status || ""; loadRows(); });
    return t;
  };
  tiles.append(mk("all", all, ""));
  for (const [s, n] of Object.entries(d.counts)) tiles.append(mk(s, n, s));
  const tag = d.rows.length && "volume_id" in d.rows[0];
  const check = d.rows.length && "tagged_by" in d.rows[0];
  let cols = tag ? ["status", "path", "series", "number", "year", "cv_series", "source", "detail"]
    : check ? ["status", "path", "tagged_by", "tagged_series", "series_id", "series", "number", "year", "name", "detail"]
    : ["status", "path", "series", "number", "title", "year", "detail"];
  cols = cols.filter((c) => c === "status" || c === "path" || d.rows.some((r) => r[c] !== undefined && r[c] !== ""));
  $("thead").replaceChildren(el("tr", {}, ...cols.map((c) => el("th", {}, ({ cv_series: "matched series", tagged_by: "tagged by", tagged_series: "tagged as", series_id: "folder pin", name: "name reads", series: check ? "name: series" : "series" })[c] || c)), tag || check ? el("th", {}, "") : null));
  state.rows = d.rows;
  const body = $("rows"); body.replaceChildren();
  for (const r of d.rows) {
    const tr = el("tr", { "data-path": r.path, class: r.path === state.current ? "current" : "" });
    for (const c of cols) {
      if (c === "status") tr.append(el("td", {}, el("span", { class: "st " + tone(r.status) }, r.status)));
      else if (c === "path") tr.append(pathCell(r.path));
      else if (c === "cv_series") tr.append(el("td", {}, r.cv_series ? r.cv_series + (r.cv_start_year ? " (" + r.cv_start_year + ")" : "") : ""));
      else tr.append(el("td", { class: c === "detail" ? "detail" : c === "number" || c === "year" ? "num" : "" }, r[c] === undefined ? "" : r[c]));
    }
    const isCbz = r.path.toLowerCase().endsWith(".cbz");
    if (tag) tr.append(el("td", {}, RESOLVABLE.has(r.status) && isCbz ? el("button", { class: "ghost", type: "button", onclick: () => openResolve(r) }, "Resolve") : null));
    else if (check) tr.append(el("td", {}, isCbz && r.status !== "unreadable" ? el("button", { class: "ghost", type: "button", onclick: () => openResolve(r, true) }, r.status === "tagged" ? "Edit" : "Tag") : null));
    body.append(tr);
  }
  const done = d.counts.resolved || 0;
  $("more").textContent = (d.total > d.rows.length ? "Showing " + d.rows.length + " of " + d.total + ". Use the tiles above to filter. " : "") +
    (done && state.filter !== "resolved" ? done + (done === 1 ? " fixed file is" : " fixed files are") + " hidden; the resolved tile shows them." : "");
}

// ---- resolve --------------------------------------------------------------------------
function fixable(r) {
  if (!r.path.toLowerCase().endsWith(".cbz")) return false;
  if ("volume_id" in r) return RESOLVABLE.has(r.status);
  if ("tagged_by" in r) return r.status === "untagged";
  return false;
}
function markCurrent() {
  document.querySelectorAll("#rows tr").forEach((tr) => tr.classList.toggle("current", tr.dataset.path === state.current));
  const cur = document.querySelector("#rows tr.current");
  if (cur) cur.scrollIntoView({ block: "nearest" });
  const left = state.rows.filter(fixable).length;
  $("rpos").textContent = left ? left + " left to fix in this view" : "";
}
function closeResolve() { $("resolve").hidden = true; $("bench").classList.remove("open"); state.current = null; markCurrent(); }
async function advance(message) {
  const from = state.rows.findIndex((x) => x.path === state.current);
  await loadRows();
  const after = state.rows.slice(Math.max(from, 0)).concat(state.rows.slice(0, Math.max(from, 0)));
  const next = after.find((x) => fixable(x) && x.path !== state.current);
  if (!next) { closeResolve(); $("more").textContent = message + " Nothing left to fix in this view."; return; }
  openResolve(next, state.mode === "manual");
  $("rdone").textContent = message;
}
// A new <img> for every file, so one file's cover is never left showing beside another's name.
function showCover(path) {
  const note = el("span", { class: "muted small" }, "Loading cover...");
  const img = el("img", { alt: "First page of this file" });
  const zoom = el("button", { type: "button", class: "coverbtn", "aria-pressed": "false", title: "Click to enlarge or shrink" }, img);
  zoom.hidden = true;
  zoom.addEventListener("click", () => zoom.setAttribute("aria-pressed", String(zoom.getAttribute("aria-pressed") !== "true")));
  img.addEventListener("load", () => { zoom.hidden = false; note.remove(); });
  img.addEventListener("error", () => { note.textContent = "No cover preview for this file."; });
  img.src = "/api/cover?path=" + encodeURIComponent(path);
  $("rcover").replaceChildren(note, zoom);
}
function openResolve(r, manual) {
  state.current = r.path; state.mode = manual ? "manual" : "match";
  $("bench").classList.add("open"); $("rdone").textContent = "";
  state.pick = null; $("resolve").hidden = false; $("rfile").textContent = "/" + r.path; $("rfile").dataset.path = r.path;
  showCover(r.path);
  const volm = /\b(?:vol(?:ume)?\.?|v)\s*0*(\d{1,3})\b/i.exec(r.path.split("/").pop());
  $("rseries").value = r.series || ""; $("ryear").value = r.year || "";
  $("rnumber").value = r.number !== undefined && r.number !== "" ? r.number : (volm ? volm[1] : "");
  $("rissues").hidden = true; $("rissues").replaceChildren(); $("pinrow").hidden = true;
  $("rcands").replaceChildren(); $("rout").textContent = ""; $("rapply").disabled = true; $("rcvid").value = "";
  closeManual(); if (manual) openManual();
  markCurrent();
  if (!window.matchMedia("(min-width: 1200px)").matches) $("resolve").scrollIntoView({ behavior: "smooth", block: "start" });
}
async function rsearch() {
  try {
    const d = await api("GET", "/api/search?source=" + $("rsource").value + "&series=" + encodeURIComponent($("rseries").value) + "&year=" + encodeURIComponent($("ryear").value));
    const box = $("rcands"); box.replaceChildren();
    if (!d.candidates.length) box.append(el("div", { class: "muted" }, "No matching series. Try a shorter name."));
    for (const c of d.candidates) {
      const radio = el("input", { type: "radio", name: "cand", value: c.id });
      radio.addEventListener("change", () => { state.pick = c.id; state.pickName = c.name + " (" + c.start_year + ")"; $("rapply").disabled = true; $("rout").textContent = ""; loadIssues(c); syncPin(); });
      box.append(el("label", {}, radio, el("span", {}, `${c.name} (${c.start_year}), ${c.publisher || "unknown publisher"}, ${c.count_of_issues} issues${c.exact ? ", exact name" : ""}`), el("span", { class: "id" }, "id " + c.id)));
    }
  } catch (e) { $("rout").textContent = e.message; }
}
function folderOf(path) { const i = path.lastIndexOf("/"); return i < 0 ? "" : path.slice(0, i); }
function syncPin() {
  const path = $("rfile").dataset.path || "", folder = folderOf(path), name = folder.split("/").pop() || "";
  const container = !folder || name.startsWith("_");
  $("pinrow").hidden = !state.pick;
  $("rpin").disabled = container;
  const siblings = state.rows.filter((r) => folderOf(r.path) === folder && fixable(r)).length;
  $("pinhint").textContent = container
    ? "Not available here: " + (name || "the library root") + " holds different series."
    : "Pins /" + folder + " to " + state.pickName + " and tags its untagged files" + (siblings > 1 ? " (" + siblings + " in this list)." : ".");
}
async function pinFolder() {
  const folder = folderOf($("rfile").dataset.path);
  if (!confirm("Pin /" + folder + " to " + state.pickName + " and tag every untagged file in it?")) return;
  try {
    const d = await api("POST", "/api/pin", { path: $("rfile").dataset.path, volume_id: state.pick, source: $("rsource").value, job_id: state.jobId });
    state.returnTo = state.jobId;
    watch(d.job.id);
  } catch (e) { $("rout").textContent = e.message; }
}
async function loadIssues(c) {
  const box = $("rissues"); box.hidden = false;
  box.replaceChildren(el("div", { class: "muted small" }, "Loading issues..."));
  let d;
  try { d = await api("GET", "/api/issues?source=" + $("rsource").value + "&volume_id=" + c.id); }
  catch (e) { box.replaceChildren(el("div", { class: "errtext" }, e.message)); return; }
  if (state.pick !== c.id) return;
  if (!d.issues.length) {
    box.replaceChildren(el("div", { class: "errtext" }, "The database has this series but none of its issues. Try Metron as the source, paste a ComicVine issue ID, or use Edit by hand."));
    return;
  }
  box.replaceChildren(el("div", { class: "muted small" }, d.issues.length + " issue" + (d.issues.length === 1 ? "" : "s") + " in " + c.name + ". Pick one:"));
  const list = el("div", { class: "issuelist" });
  const want = $("rnumber").value.trim().replace(/^0+(?=\d)/, "");
  for (const i of d.issues) {
    const b = el("button", { type: "button", class: "issue", "aria-pressed": "false" },
      el("b", {}, "#" + i.number), el("span", {}, i.title || "untitled"), el("span", { class: "muted" }, i.date));
    b.addEventListener("click", () => {
      list.querySelectorAll(".issue").forEach((x) => x.setAttribute("aria-pressed", "false"));
      b.setAttribute("aria-pressed", "true");
      $("rnumber").value = i.number; rcall("preview");
    });
    if (want && String(i.number).replace(/^0+(?=\d)/, "") === want) b.setAttribute("aria-pressed", "true");
    list.append(b);
  }
  box.append(list);
  if (d.issues.length === 1) { $("rnumber").value = d.issues[0].number; list.firstChild.setAttribute("aria-pressed", "true"); }
}
async function rcall(kind) {
  const cvid = $("rcvid").value.trim();
  if (!cvid && !state.pick) { $("rout").textContent = "Enter a ComicVine ID, or search and choose a series."; return; }
  const body = { path: $("rfile").dataset.path, volume_id: state.pick, number: $("rnumber").value, source: $("rsource").value, job_id: state.jobId };
  if (cvid) body.cv_id = cvid;
  try {
    const d = await api("POST", "/api/" + kind, body);
    if (d.status !== "matched") {
      $("rout").textContent = d.status === "no-issue" && !$("rnumber").value.trim() && !cvid
        ? "This series has more than one issue. Pick the right one from the list above."
        : "No match (" + d.status + "). " + (d.detail || "Check the issue number, or pick from the list above.");
      $("rapply").disabled = true; return;
    }
    const f = d.fields, keys = ["Series", "Number", "Title", "Publisher", "Year", "Writer", "Notes"];
    $("rout").textContent = (d.wrote ? "Written to the file.\n" : "Preview. Nothing written yet.\n") + keys.filter((k) => f[k] !== undefined).map((k) => k + ": " + f[k]).join("\n");
    $("rapply").disabled = !!d.wrote;
    if (d.wrote) refreshUntagged();
    if (d.wrote) await advance("Tagged " + $("rfile").textContent.split("/").pop() + ".");
  } catch (e) { $("rout").textContent = e.message; }
}

// ---- manual edit --------------------------------------------------------------
const MFIELDS = [
  ["Series", "Series"], ["Number", "Issue number"], ["Volume", "Series start year"], ["Title", "Story title"],
  ["Year", "Cover year"], ["Month", "Month"], ["Day", "Day"], ["Count", "Issues in series"],
  ["Publisher", "Publisher"], ["Imprint", "Imprint"], ["Format", "Format (e.g. Trade Paperback)"], ["AgeRating", "Age rating"],
  ["Writer", "Writer"], ["Penciller", "Penciller"], ["Inker", "Inker"], ["Colorist", "Colorist"],
  ["Letterer", "Letterer"], ["CoverArtist", "Cover artist"], ["Editor", "Editor"], ["StoryArc", "Story arc"],
  ["Characters", "Characters"], ["Teams", "Teams"], ["Genre", "Genre"], ["Web", "Web link"],
  ["Summary", "Summary", true], ["Notes", "Notes", true],
];
const NUMERIC = new Set(["Volume", "Year", "Month", "Day", "Count"]);
let mOriginal = {};
function closeManual() { $("mform").hidden = true; $("medit").setAttribute("aria-expanded", "false"); $("mout").textContent = ""; $("msave").disabled = true; }
async function openManual() {
  $("mform").hidden = false; $("medit").setAttribute("aria-expanded", "true"); $("mout").textContent = ""; $("msave").disabled = true;
  const box = $("mfields"); box.replaceChildren(el("div", { class: "muted" }, "Reading the file..."));
  let d;
  try { d = await api("GET", "/api/comicinfo?path=" + encodeURIComponent($("rfile").dataset.path)); }
  catch (e) { box.replaceChildren(el("div", { class: "errtext" }, e.message)); return; }
  const start = d.tagged ? d.fields : d.suggested;
  mOriginal = d.fields;
  $("mnote").textContent = d.tagged ? "Showing the metadata already in this file. Empty a field to remove it."
    : "This file has no metadata yet. Fields are filled from its name; check them before saving.";
  box.replaceChildren();
  for (const [key, label, long] of MFIELDS) {
    const v = start[key] === undefined ? "" : String(start[key]);
    const input = long ? el("textarea", { rows: 3, "data-tag": key }) : el("input", { "data-tag": key, autocomplete: "off", inputmode: NUMERIC.has(key) ? "numeric" : "text" });
    input.value = v;
    input.addEventListener("input", () => { $("msave").disabled = true; $("mout").textContent = ""; });
    box.append(el("label", { class: long ? "wide" : "" }, label, input));
  }
}
function manualFields() {
  const out = {};
  document.querySelectorAll("#mfields [data-tag]").forEach((i) => {
    const k = i.dataset.tag, v = i.value.trim(), was = mOriginal[k] === undefined ? "" : String(mOriginal[k]);
    if (v !== was) out[k] = v;            // only send what changed; "" removes the field
  });
  return out;
}
async function mcall(run) {
  const fields = manualFields();
  if (!Object.keys(fields).length) { $("mout").textContent = "Nothing changed yet."; return; }
  if (run && !confirm("Write this metadata into " + $("rfile").textContent + "?")) return;
  try {
    const d = await api("POST", "/api/edit", { path: $("rfile").dataset.path, fields, run, job_id: state.jobId });
    const f = d.fields;
    $("mout").textContent = (d.wrote ? "Saved to the file.\n" : "Preview. Nothing written yet.\n") +
      Object.keys(f).filter((k) => k !== "PageCount").map((k) => k + ": " + f[k]).join("\n");
    $("msave").disabled = d.wrote;
    if (d.wrote) { mOriginal = f; refreshUntagged(); await advance("Saved " + $("rfile").textContent.split("/").pop() + "."); }
  } catch (e) { $("mout").textContent = e.message; $("msave").disabled = true; }
}

// ---- history ------------------------------------------------------------------------------
async function refreshHistory() {
  const d = await api("GET", "/api/jobs"), ul = $("history"); ul.replaceChildren();
  if (!d.jobs.length) ul.append(el("li", { class: "empty" }, "No jobs yet."));
  for (const j of d.jobs.slice(0, 15)) {
    const t = tone(j.status) || (j.status === "running" ? "plan" : "");
    const li = el("li", { tabindex: "0" }, el("span", { class: "dot " + t }), el("span", { class: "what" }, (TASKS[j.kind] || { title: j.kind }).title),
      el("span", { class: "where" }, (j.params.path !== undefined ? "/" + j.params.path : "") + (["sync-comicvine", "parse"].includes(j.kind) ? "" : (j.params.run ? "  applied" : "  dry run"))),
      el("span", { class: "sum" }, j.status === "done" ? countsText(j.summary) : j.status),
      el("span", { class: "when", title: j.started || "" }, ago(j.started || "")));
    li.addEventListener("click", () => watch(j.id));
    li.addEventListener("keydown", (e) => { if (e.key === "Enter") watch(j.id); });
    ul.append(li);
  }
}

$("help").addEventListener("click", () => $("guide").showModal());
$("guideclose").addEventListener("click", () => $("guide").close());
$("guide").addEventListener("click", (e) => { if (e.target === $("guide")) $("guide").close(); });
$("apply").addEventListener("change", syncApplyUI);
$("start").addEventListener("click", start);
$("cancel").addEventListener("click", async () => { await api("POST", "/api/jobs/" + state.jobId + "/cancel"); });
$("rsearch").addEventListener("click", rsearch);
$("rsource").addEventListener("change", () => { state.pick = null; $("rcands").replaceChildren(); $("rissues").hidden = true; $("pinrow").hidden = true; $("rapply").disabled = true; });
$("rpreview").addEventListener("click", () => rcall("preview"));
// Enter searches or previews; writing a file always takes a click.
function onEnter(id, fn) { $(id).addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); fn(); } }); }
onEnter("rseries", rsearch); onEnter("ryear", rsearch);
onEnter("rcvid", () => rcall("preview")); onEnter("rnumber", () => rcall("preview"));
$("applyprev").addEventListener("click", applyPreview);
$("medit").addEventListener("click", () => ($("mform").hidden ? openManual() : closeManual()));
$("mpreview").addEventListener("click", () => mcall(false));
$("msave").addEventListener("click", () => mcall(true));
$("rcvid").addEventListener("input", () => { $("rapply").disabled = true; $("rout").textContent = ""; });
$("rapply").addEventListener("click", () => rcall("apply"));
$("rclose").addEventListener("click", closeResolve);
$("rpin").addEventListener("click", pinFolder);
$("rskip").addEventListener("click", () => {
  const i = state.rows.findIndex((x) => x.path === state.current);
  const next = state.rows.slice(i + 1).concat(state.rows.slice(0, i)).find(fixable);
  if (next) openResolve(next, state.mode === "manual"); else closeResolve();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("resolve").hidden) closeResolve(); });
buildNav(); selectTask("parse");
// A remembered folder may since have been renamed or removed: fall back to the library root.
const saved = lastFolder();
browse(saved).catch((e) => { if (!saved) throw e; return browse(""); }).catch((e) => { $("comiccount").textContent = e.message; });
refreshStatus(); refreshHistory(); setInterval(refreshStatus, 6000); setInterval(() => { if (!state.jobId || $("job").dataset.state !== "running") refreshHistory(); }, 60000);
