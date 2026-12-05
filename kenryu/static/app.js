// kenryu: the canvas. Node types come from api/nodes (your functions);
// runs go to api/run, which answers with a status and preview per node.
// Addresses are relative so the same page works on its own (at /) and inside
// kenkyu, which serves it at /kenryu/.
"use strict";

const $ = (s) => document.querySelector(s);

// Inside kenkyu the canvas edits one of kenkyu's flows: ?flow=ID. kenkyu
// keeps the graph, so it is loaded from and saved to kenkyu instead of local
// storage and saved graphs, and the page tells kenkyu (its parent frame)
// which node is selected so a figure can go into a document.
const PARAMS = new URLSearchParams(location.search);
const FLOW = /^\d+$/.test(PARAMS.get("flow") || "") ? PARAMS.get("flow") : null;
const FLOW_URL = FLOW && `/flows/${FLOW}/graph`;
const tell = (msg) => { if (FLOW && window.parent !== window) window.parent.postMessage({ ...msg, flow: +FLOW }, location.origin); };
const TYPE_COLOURS = { DataFrame: "#e0a33a", Series: "#d07a45", Figure: "#5b9bd5", ndarray: "#9a7fd6", AnnData: "#4fb07b", str: "#b0b0b0", "*": "#8c8c8c" };
const STATUS_COLOURS = { ok: "#5fb36b", error: "#e05a4f", waiting: "#c9a640" };
const STORE = FLOW ? `kenryu.flow.${FLOW}` : "kenryu.graph";

let specs = {}; // spec id -> spec
let specsSig = "";
const graph = new LGraph();
let canvas;
let results = {};
let selected = null;
let runTimer = null;
let running = false, again = false;

function colourFor(type) {
  if (TYPE_COLOURS[type]) return TYPE_COLOURS[type];
  let h = 0;
  for (const c of type) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsl(${h} 45% 60%)`;
}

// ---------- node types from Python functions ----------

function registerTypes(list) {
  for (const spec of list) {
    specs[spec.id] = spec;
    const path = spec.category + "/" + spec.id.split(".").pop();
    function NodeCtor() {
      this.spec_id = spec.id;
      this.serialize_widgets = true;
      for (const s of spec.inputs) {
        const c = colourFor(s.type);
        this.addInput(s.name, s.type === "*" ? "" : s.type, { color_on: c, color_off: c });
      }
      for (const s of spec.outputs) {
        const c = colourFor(s.type);
        this.addOutput(s.name, s.type === "*" ? "" : s.type, { color_on: c, color_off: c });
      }
      for (const p of spec.params) addParam(this, p);
      this.size = this.computeSize();
      this.size[0] = Math.max(this.size[0], 210);
    }
    NodeCtor.title = spec.title;
    NodeCtor.desc = spec.doc;
    NodeCtor.prototype.onDrawForeground = drawResult;
    // Called for clicks and for selection from code alike.
    NodeCtor.prototype.onSelected = function () { selected = this; showPanel(this); tellSelection(); };
    NodeCtor.prototype.onDeselected = function () { if (selected === this) { selected = null; showPanel(null); tellSelection(); } };
    LiteGraph.registerNodeType(path, NodeCtor);
    spec.path = path;
  }
  for (const [t, c] of Object.entries(TYPE_COLOURS)) LGraphCanvas.link_type_colors[t] = c;
  for (const spec of list) for (const s of [...spec.inputs, ...spec.outputs]) LGraphCanvas.link_type_colors[s.type] = colourFor(s.type);
}

function addParam(node, p) {
  const changed = () => changedGraph();
  if (p.type === "bool") node.addWidget("toggle", p.name, !!p.default, changed);
  else if (p.type === "int") node.addWidget("number", p.name, p.default, (v, w) => { w.value = Math.round(v); changed(); }, { precision: 0, step: 10 });
  else if (p.type === "float") node.addWidget("number", p.name, p.default, changed, { precision: 3, step: 1 });
  else if (p.type === "choice") node.addWidget("combo", p.name, p.default, changed, { values: p.choices });
  else node.addWidget("text", p.name, p.default ?? "", changed);
}

// The status line and, for figures, a thumbnail inside the node.
const thumbs = new Map(); // node id -> Image
function drawResult(ctx) {
  const r = results[this.id];
  if (!r) return;
  const base = this.computeSize()[1];
  ctx.fillStyle = STATUS_COLOURS[r.status] || "#999";
  ctx.beginPath(); ctx.arc(11, base + 7, 4, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = "#b8b8bd";
  ctx.font = "11px system-ui, sans-serif";
  let line = r.status === "ok" ? (r.summary || "done") : (r.error || r.status);
  if (r.status === "ok") line += r.cached ? "  · cached" : `  · ${r.seconds}s`;
  const max = this.size[0] - 26;
  while (ctx.measureText(line).width > max && line.length > 4) line = line.slice(0, -2);
  ctx.fillText(line, 20, base + 11);
  const img = thumbs.get(this.id);
  if (img && img.complete && img.naturalWidth) {
    const w = this.size[0] - 12, h = Math.min(w * img.naturalHeight / img.naturalWidth, 220);
    const fw = h * img.naturalWidth / img.naturalHeight;
    ctx.fillStyle = "#fff";
    ctx.fillRect(6, base + 20, w, h);
    ctx.drawImage(img, 6 + (w - fw) / 2, base + 20, fw, h);
  }
}

function fitNode(node) {
  const base = node.computeSize()[1];
  const img = thumbs.get(node.id);
  let h = base + 20;
  if (img && img.naturalWidth) {
    node.size[0] = Math.max(node.size[0], 260);
    const w = node.size[0] - 12;
    h += Math.min(w * img.naturalHeight / img.naturalWidth, 220) + 4;
  }
  node.size[1] = h;
}

// ---------- the graph as plain JSON for the engine ----------

function plainGraph() {
  const nodes = [], links = [];
  for (const n of graph._nodes) {
    if (!n.spec_id) continue;
    const params = {};
    for (const w of n.widgets || []) params[w.name] = w.value;
    nodes.push({ id: String(n.id), type: n.spec_id, params });
  }
  for (const id in graph.links) {
    const l = graph.links[id];
    if (!l) continue;
    const target = graph.getNodeById(l.target_id);
    if (!target || !target.inputs[l.target_slot]) continue;
    links.push({ from: String(l.origin_id), out: l.origin_slot, to: String(l.target_id), input: target.inputs[l.target_slot].name });
  }
  return { nodes, links };
}

// ---------- running ----------

// Tell kenkyu which node is selected and whether it draws a figure.
function tellSelection() {
  const n = selected;
  const r = n && results[n.id];
  tell({ type: "kenryu:select", node: n ? String(n.id) : null, title: n ? n.title : "",
    figure: !!(r && r.status === "ok" && r.preview && r.preview.kind === "image") });
}

function changedGraph() {
  save();
  if ($("#live").checked) {
    clearTimeout(runTimer);
    runTimer = setTimeout(run, 350);
  }
}

async function run() {
  if (running) { again = true; return; }
  running = true;
  $("#status").textContent = "running…";
  const t0 = performance.now();
  try {
    const res = await fetch("api/run", { method: "POST", body: JSON.stringify({ graph: plainGraph() }) });
    const data = await res.json();
    if (data.error) throw new Error(data.error);
    results = {};
    for (const [id, r] of Object.entries(data.results)) results[+id] = r;
    for (const n of graph._nodes) {
      const r = results[n.id];
      n.boxcolor = r ? STATUS_COLOURS[r.status] : null;
      if (r && r.preview && r.preview.kind === "image") {
        const img = new Image();
        img.onload = () => { fitNode(n); canvas.setDirty(true, true); };
        img.src = "data:image/png;base64," + r.preview.png;
        thumbs.set(n.id, img);
      } else {
        thumbs.delete(n.id);
        fitNode(n);
      }
    }
    const counts = Object.values(results).reduce((a, r) => (a[r.status] = (a[r.status] || 0) + 1, a), {});
    const ran = Object.values(results).filter((r) => r.status === "ok" && !r.cached).length;
    $("#status").textContent = `${counts.ok || 0} ok · ${ran} ran · ${counts.error || 0} errors · ${Math.round(performance.now() - t0)} ms`;
  } catch (e) {
    $("#status").textContent = "run failed: " + e.message;
  } finally {
    running = false;
    canvas.setDirty(true, true);
    showPanel(selected);
    tellSelection();
    if (again) { again = false; run(); }
  }
}

// ---------- the preview panel ----------

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

function showPanel(node) {
  const p = $("#panel");
  if (!node || !node.spec_id) { p.innerHTML = '<p class="muted">Select a node to see its output.</p>'; return; }
  const spec = specs[node.spec_id] || { title: node.title, doc: "" };
  const r = results[node.id];
  let html = `<h2>${esc(spec.title)}</h2><p class="doc">${esc(spec.doc || node.spec_id)}</p>`;
  if (!r) return (p.innerHTML = html + '<p class="muted">Not run yet.</p>');
  html += `<div class="badges"><span class="badge ${r.status}">${r.status}</span>`;
  if (r.status === "ok") html += `<span class="badge">${r.cached ? "from cache" : r.seconds + " s"}</span>${r.summary ? `<span class="badge">${esc(r.summary)}</span>` : ""}`;
  html += "</div>";
  if (r.error) html += `<pre class="pv-error">${esc(r.traceback || r.error)}</pre>`;
  const pv = r.preview;
  if (pv && pv.kind === "image") html += `<img alt="${esc(spec.title)} output" src="data:image/png;base64,${pv.png}">`;
  else if (pv && pv.kind === "table") html += `<p class="muted">${pv.shape[0]} rows × ${pv.shape[1]} columns (first 15 × 12 shown)</p><div class="table-wrap">${pv.html}</div>`;
  else if (pv) html += `<pre>${esc(pv.text)}</pre>`;
  p.innerHTML = html;
}

// ---------- palette ----------

function buildPalette(data) {
  const box = $("#palette");
  const q = $("#filter").value.trim().toLowerCase();
  const byCat = {};
  for (const s of Object.values(specs)) {
    if (q && !(s.title + " " + s.doc + " " + s.id).toLowerCase().includes(q)) continue;
    (byCat[s.category] ||= []).push(s);
  }
  let html = "";
  for (const cat of Object.keys(byCat).sort()) {
    html += `<div class="cat">${esc(cat)}</div>`;
    for (const s of byCat[cat]) html += `<button class="pal-item" data-id="${esc(s.id)}">${esc(s.title)}<small>${esc(s.doc)}</small></button>`;
  }
  for (const [f, err] of Object.entries((data && data.errors) || {})) html += `<p class="load-error">${esc(f)}: ${esc(err)}</p>`;
  box.innerHTML = html || '<p class="muted">No functions found.</p>';
}

$("#palette").addEventListener("click", (e) => {
  const b = e.target.closest(".pal-item");
  if (!b) return;
  const spec = specs[b.dataset.id];
  const n = LiteGraph.createNode(spec.path);
  const ds = canvas.ds;
  const c = canvas.canvas;
  n.pos = [(-ds.offset[0] + c.width / 2 / ds.scale) - n.size[0] / 2 + Math.random() * 40, (-ds.offset[1] + c.height / 2 / ds.scale) - 40 + Math.random() * 40];
  graph.add(n);
  canvas.selectNode(n);
  changedGraph();
});
$("#filter").addEventListener("input", () => buildPalette());

// ---------- saving, loading, export ----------

let flowTimer = null, flowSaving = null, flowLoaded = false;
function save() {
  if (FLOW) {
    if (!flowLoaded) return; // not until kenkyu's copy is on the canvas
    clearTimeout(flowTimer);
    flowTimer = setTimeout(saveFlow, 600);
    return;
  }
  try { localStorage.setItem(STORE, JSON.stringify(graph.serialize())); } catch (_) { /* storage may be off */ }
}

// Saves the graph to kenkyu. kenkyu answers with the graph's hash, which
// changes only when nodes, settings or links change (not when nodes move).
async function saveFlow() {
  clearTimeout(flowTimer);
  const body = JSON.stringify({ graph: plainGraph(), canvas: graph.serialize() });
  const job = (async () => {
    try {
      const res = await fetch(FLOW_URL, { method: "POST", headers: { "Content-Type": "application/json" }, body });
      if (!res.ok) throw new Error((await res.text()).trim() || res.status);
      tell({ type: "kenryu:saved", ...(await res.json()) });
    } catch (e) {
      $("#status").textContent = "not saved to kenkyu: " + e.message;
    }
  })();
  flowSaving = job;
  await job;
}

async function loadFlow() {
  const res = await fetch(FLOW_URL);
  if (!res.ok) throw new Error((await res.text()).trim() || res.status);
  const data = await res.json();
  document.title = data.name + " · Flow";
  const nameEl = $("#flow-name");
  nameEl.hidden = false;
  nameEl.textContent = data.name;
  return data.canvas;
}

// Select a node and bring it into view (kenkyu asks for this when a figure is clicked).
function focusNode(id) {
  const n = graph.getNodeById(+id);
  if (!n) return;
  canvas.selectNode(n);
  const c = canvas.canvas, ds = canvas.ds;
  ds.offset = [c.width / 2 / ds.scale - n.pos[0] - n.size[0] / 2, c.height / 2 / ds.scale - n.pos[1] - n.size[1] / 2];
  canvas.setDirty(true, true);
}

window.addEventListener("message", async (e) => {
  if (!FLOW || e.origin !== location.origin || !e.data) return;
  if (e.data.type === "kenkyu:select") focusNode(e.data.node);
  if (e.data.type === "kenkyu:flush") {
    if (flowTimer) await saveFlow(); else if (flowSaving) await flowSaving;
    tell({ type: "kenryu:flushed", id: e.data.id });
  }
});

function load(data, focus) {
  results = {}; thumbs.clear();
  graph.configure(data);
  for (const n of graph._nodes) fitNode(n);
  canvas.setDirty(true, true);
  showPanel(null);
  if (FLOW) run(); // opening is not an edit: nothing to save
  else {
    changedGraph();
    if (!$("#live").checked) run();
  }
  setTimeout(() => (focus && graph.getNodeById(+focus) ? focusNode(focus) : fitView()), 600);
}

async function listGraphs() {
  if (FLOW) return;
  const names = await (await fetch("api/graphs")).json();
  $("#graphs").innerHTML = '<option value="">Open…</option>' + names.map((n) => `<option>${esc(n)}</option>`).join("");
}

$("#graphs").addEventListener("change", async (e) => {
  const name = e.target.value;
  e.target.value = "";
  if (!name) return;
  const data = await (await fetch("api/graphs/" + encodeURIComponent(name))).json();
  load(data.litegraph || data);
  $("#status").textContent = "opened " + name;
});

$("#save").addEventListener("click", async () => {
  const name = (prompt("Save graph as (letters, digits, - and _):", "pipeline") || "").trim();
  if (!name) return;
  const res = await fetch("api/graphs/" + encodeURIComponent(name), {
    method: "POST", body: JSON.stringify({ litegraph: graph.serialize(), graph: plainGraph() }),
  });
  const data = await res.json();
  $("#status").textContent = data.error ? data.error : "saved " + name;
  listGraphs();
});

$("#export").addEventListener("click", async () => {
  const res = await fetch("api/export", { method: "POST", body: JSON.stringify({ graph: plainGraph() }) });
  const text = await res.text();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/x-python" }));
  a.download = (FLOW ? ($("#flow-name").textContent || "flow").replace(/[^\w\- ]+/g, "").trim() || "flow" : "pipeline") + ".py";
  a.click();
  URL.revokeObjectURL(a.href);
});

$("#new").addEventListener("click", () => { graph.clear(); results = {}; thumbs.clear(); save(); showPanel(null); $("#status").textContent = ""; });
$("#demo").addEventListener("click", () => { buildDemo(); if (FLOW) $("#demo").hidden = true; });
$("#run").addEventListener("click", run);
$("#live").addEventListener("change", () => { if ($("#live").checked) run(); });
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() === "r" && !e.ctrlKey && !e.metaKey && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) run();
});

// The RNA-seq demo: simulate → filter → normalise → PCA / DE → plots.
function buildDemo() {
  graph.clear(); results = {}; thumbs.clear();
  const at = (type, x, y) => {
    const spec = specs[type];
    if (!spec) throw new Error("missing node " + type);
    const n = LiteGraph.createNode(spec.path);
    n.pos = [x, y];
    graph.add(n);
    return n;
  };
  try {
    const sim = at("rnaseq.simulate_counts", 40, 80);
    const filt = at("rnaseq.filter_low_counts", 320, 80);
    const norm = at("rnaseq.normalise_cpm", 580, 80);
    const pca = at("rnaseq.pca", 840, 20);
    const ppca = at("rnaseq.plot_pca", 1100, 20);
    const de = at("rnaseq.differential_expression", 840, 260);
    const vol = at("rnaseq.volcano_plot", 1100, 330);
    const top = at("rnaseq.top_genes", 840, 470);
    sim.connect(0, filt, 0); filt.connect(0, norm, 0);
    norm.connect(0, pca, 0); pca.connect(0, ppca, 0);
    norm.connect(0, de, 0); de.connect(0, vol, 0); de.connect(0, top, 0);
    changedGraph();
    run();
    setTimeout(fitView, 600); // once the plot thumbnails have sized their nodes
  } catch (e) {
    $("#status").textContent = "demo needs examples/rnaseq.py: " + e.message;
  }
}

// Zoom and pan so every node is in view.
function fitView() {
  if (!graph._nodes.length) return;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const n of graph._nodes) {
    x0 = Math.min(x0, n.pos[0]); y0 = Math.min(y0, n.pos[1] - LiteGraph.NODE_TITLE_HEIGHT);
    x1 = Math.max(x1, n.pos[0] + n.size[0]); y1 = Math.max(y1, n.pos[1] + n.size[1]);
  }
  const c = canvas.canvas, pad = 30;
  // LiteGraph leaves out node text below 0.6x, so in kenkyu's narrower
  // frame the view stops there and starts from the left instead.
  const fit = Math.min(1, (c.width - 2 * pad) / (x1 - x0), (c.height - 2 * pad) / (y1 - y0));
  const scale = FLOW ? Math.max(fit, 0.6) : fit;
  canvas.ds.scale = scale;
  canvas.ds.offset = [pad / scale - x0 + Math.max(0, ((c.width - 2 * pad) / scale - (x1 - x0)) / 2), pad / scale - y0];
  canvas.setDirty(true, true);
}

// ---------- start ----------

async function fetchSpecs() {
  const data = await (await fetch("api/nodes")).json();
  return { data, sig: JSON.stringify(data.types) };
}

// When the functions change shape (a new setting or socket), the page has to
// re-register node types; the graph is kept in local storage across the reload.
window.addEventListener("focus", async () => {
  const { sig } = await fetchSpecs();
  if (specsSig && sig !== specsSig) {
    const n = $("#notice");
    n.hidden = false;
    n.innerHTML = 'Your functions changed shape. <button id="reload">Reload nodes</button>';
    $("#reload").onclick = () => { save(); location.reload(); };
  } else if ($("#live").checked) {
    run(); // a function's body may have changed: the cache notices and reruns it
  }
});

(async function start() {
  const { data, sig } = await fetchSpecs();
  specsSig = sig;
  registerTypes(data.types);
  buildPalette(data);

  canvas = new LGraphCanvas("#canvas", graph);
  canvas.background_image = null;
  canvas.render_canvas_border = false;
  canvas.show_info = false;
  graph.onNodeAdded = () => changedGraph();
  graph.onNodeRemoved = (n) => { delete results[n.id]; changedGraph(); };
  graph.onConnectionChange = () => changedGraph();
  const resize = () => { const w = $(".canvas-wrap"); canvas.resize(w.clientWidth, w.clientHeight); };
  window.addEventListener("resize", resize);
  resize();

  if (FLOW) {
    document.body.classList.add("in-kenkyu");
    for (const el of document.querySelectorAll("[data-standalone]")) el.hidden = true;
    let data = null;
    try { data = await loadFlow(); } catch (e) { $("#status").textContent = "could not open the flow: " + e.message; return; }
    // A page reload keeps unsaved edits only if kenkyu has nothing newer;
    // kenkyu's copy is the one figures follow, so it wins.
    const has = !!(data && data.nodes && data.nodes.length);
    $("#demo").hidden = has || !specs["rnaseq.simulate_counts"];
    if (has) load(data, PARAMS.get("node")); // configuring the canvas is not an edit
    flowLoaded = true;
    if (!has) tellSelection();
    return;
  }
  let saved = null;
  // Before 0.3 the canvas was saved under "nagare." keys: pick those up once.
  try { saved = JSON.parse(localStorage.getItem(STORE) || localStorage.getItem(STORE.replace(/^kenryu\./, "nagare.")) || "null"); } catch (_) { saved = null; }
  if (saved && saved.nodes && saved.nodes.length) load(saved);
  else if (specs["rnaseq.simulate_counts"]) buildDemo();
  listGraphs();
})();
