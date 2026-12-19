// Verifiable Cloud demo console. Plain JS, no build step. Every number comes from the control plane
// (/api/*, /jobs/*) or from Redis through it; nothing is simulated in the page.
"use strict";

const POOLS = ["private", "confidential", "public"];
const POOL_WHAT = {
  private: "our own machine: high-sensitivity jobs never leave it",
  confidential: "GCP confidential VM (AMD SEV, encrypted memory)",
  public: "GCP Spot VMs: cheapest, untrusted, for low-sensitivity jobs",
};
const COLORS = { private: "#2f6fb3", confidential: "#8a4fbf", public: "#d9822b" };
const FINAL = new Set(["done", "failed", "cancelled"]);
const TICK_MS = 2000, WINDOW_S = 600;

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const now = () => Date.now() / 1000;

const state = {
  overview: null,
  samples: [],                       // {t, q: {pool}, w: {pool}, b: {pool}}
  lastEventId: 0, evKind: "",
  sessionStart: Number(sessionStorage.getItem("vc-session-start")) || now(),
  drawerJob: null,
  run: null,                         // scenario being measured
  runs: JSON.parse(localStorage.getItem("vc-runs") || "{}"),
  econWin: "session",
};
sessionStorage.setItem("vc-session-start", state.sessionStart);

// ------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "content-type": "application/json" }, ...opts });
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try { const j = await r.json(); msg = j.detail || msg; } catch { /* not json */ }
    throw new Error(msg);
  }
  return r.json();
}
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body ?? {}) });

function usd(v, digits) {
  if (v == null || isNaN(v)) return "–";
  const a = Math.abs(v);
  const d = digits ?? (a === 0 ? 2 : a < 0.001 ? 6 : a < 0.1 ? 4 : 2);
  return (v < 0 ? "−$" : "$") + a.toFixed(d);
}
function secs(s) {
  if (s == null || isNaN(s)) return "–";
  if (s < 60) return `${s.toFixed(1)} s`;
  const m = Math.floor(s / 60), r = Math.round(s % 60);
  return m < 60 ? `${m} m ${r} s` : `${Math.floor(m / 60)} h ${m % 60} m`;
}
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
const pct = (v) => (v == null || isNaN(v) ? "–" : `${Math.round(v * 100)}%`);
const num = (v) => (v == null ? "–" : Number(v).toLocaleString());

// ------------------------------------------------------------------ tabs
function showTab(name) {
  const b = $(`.tabs button[data-tab="${name}"]`) || $(".tabs button");
  $$(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
  $$(".tab").forEach((t) => t.classList.toggle("on", t.id === `tab-${b.dataset.tab}`));
  if (b.dataset.tab === "econ") refreshEcon();
  if (b.dataset.tab === "load") renderResults();
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => { history.replaceState(null, "", `#${b.dataset.tab}`); showTab(b.dataset.tab); }));
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

// ------------------------------------------------------------------ overview: pools, mode, workers
function renderOverview(o) {
  $("#conn").className = "pill ok"; $("#conn").textContent = "live";
  $$(".mode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === o.mode));
  const ex = $("#exposed");
  ex.querySelector("b").textContent = o.secrets_exposed;
  ex.classList.toggle("bad", o.secrets_exposed > 0);
  $("#devbanner").hidden = !o.dev_mode_jobs;

  $("#pools").innerHTML = POOLS.map((p) => {
    const v = o.pools[p];
    const slots = Array.from({ length: v.workers }, (_, i) => `<i class="slot ${i < v.busy ? "busy" : ""}"></i>`).join("");
    return `<div class="pool" style="--c:${COLORS[p]}">
      <h2>${p}</h2><div class="what">${POOL_WHAT[p]} · $${v.rate_usd_per_hour}/h</div>
      <div class="nums">
        <div class="n"><b>${v.workers}</b><span>workers</span></div>
        <div class="n"><b>${v.busy}</b><span>busy</span></div>
        <div class="n"><b>${v.queue}</b><span>tasks queued</span></div>
      </div>
      <div class="slots" title="one square per live worker; filled = busy">${slots}</div>
    </div>`;
  }).join("");

  $("#workers").innerHTML = o.workers.length ? o.workers.map((w) => `
    <div class="worker ${w.state === "busy" ? "busy" : ""}" style="--c:${COLORS[w.pool] || "#999"}">
      <b>${esc(w.worker_id)}</b><div class="s">${esc(w.pool)} · ${esc(w.state)}${w.task_id ? ` · <span class="mono">${esc(w.task_id)}</span>` : ""}</div>
    </div>`).join("") : `<div class="empty">No live workers. Start some (control/demo_local.sh, compose, or the GCP pools) to see tasks run.</div>`;

  for (const opt of $$("select[name=program] option, #s-program option")) {
    const ok = o.programs[opt.value];
    opt.disabled = !ok;
    opt.textContent = opt.textContent.replace(/ \(not available here\)$/, "") + (ok ? "" : " (not available here)");
  }

  state.samples.push({
    t: o.now,
    q: Object.fromEntries(POOLS.map((p) => [p, o.pools[p].queue])),
    w: Object.fromEntries(POOLS.map((p) => [p, o.pools[p].workers])),
    b: Object.fromEntries(POOLS.map((p) => [p, o.pools[p].busy])),
  });
  state.samples = state.samples.filter((s) => s.t >= o.now - WINDOW_S);
  drawLiveChart(o.now);
}

$$(".mode button").forEach((b) => b.addEventListener("click", async () => {
  try { await post(`/admin/mode/${b.dataset.mode}`); tick(); } catch (e) { alert(`Mode change failed: ${e.message}`); }
}));

// ------------------------------------------------------------------ charts (inline SVG)
function drawChart(svg, series, t0, t1, xLabel) {
  // drawn in the element's own pixel size, so text is never stretched
  const W = Math.max(200, svg.clientWidth || 640), H = Math.max(80, svg.clientHeight || 200);
  const L = 30, R = 8, T = 8, B = 18;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const yMax = Math.max(2, ...series.flatMap((s) => s.pts.map((p) => p[1])));
  const nice = Math.ceil(yMax / 2) * 2;
  const x = (t) => L + ((t - t0) / Math.max(1, t1 - t0)) * (W - L - R);
  const y = (v) => T + (1 - v / nice) * (H - T - B);
  let g = "";
  for (const v of [0, nice / 2, nice]) g += `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 6}" y="${y(v) + 3}" text-anchor="end">${v}</text>`;
  xLabel.forEach(([t, label], i) => {
    const anchor = i === 0 ? "start" : i === xLabel.length - 1 ? "end" : "middle";
    g += `<text x="${x(t)}" y="${H - 4}" text-anchor="${anchor}">${label}</text>`;
  });
  for (const s of series) {
    if (!s.pts.length) continue;
    let d = "";                       // step line: a value holds until the next sample
    s.pts.forEach(([t, v], i) => { d += i ? `H${x(t).toFixed(1)}V${y(v).toFixed(1)}` : `M${x(t).toFixed(1)},${y(v).toFixed(1)}`; });
    d += `H${x(t1).toFixed(1)}`;
    g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.w || 2}" ${s.dash ? 'stroke-dasharray="5 4"' : ""}/>`;
  }
  svg.innerHTML = g;
}

function drawLiveChart(t1) {
  const t0 = t1 - WINDOW_S, labels = [[t0, "−10 min"], [t0 + 300, "−5 min"], [t1, "now"]];
  drawChart($("#chart-w"), POOLS.map((p) => ({ color: COLORS[p], pts: state.samples.map((s) => [s.t, s.w[p]]) })), t0, t1, labels);
  drawChart($("#chart-q"), POOLS.map((p) => ({ color: COLORS[p], pts: state.samples.map((s) => [s.t, s.q[p]]) })), t0, t1, labels);
  $("#legend").innerHTML = POOLS.map((p) => `<span><i style="background:${COLORS[p]}"></i>${p}</span>`).join("");
}

// ------------------------------------------------------------------ jobs table
function progressCell(j) {
  const segs = j.segments;
  const frac = j.status === "done" ? 1 : j.tasks_total ? j.tasks_done / Math.max(j.tasks_total, (segs || 0) * 2) : 0;
  const label = segs ? `${j.proven}/${segs} seg` : j.status === "queued" ? "waiting" : "executing";
  return `<span class="prog"><i style="width:${Math.min(100, frac * 100).toFixed(0)}%"></i></span><small>${label}</small>`;
}
function renderJobs(rows) {
  $("#jobs tbody").innerHTML = rows.length ? rows.map((j) => `
    <tr class="click" data-id="${esc(j.id)}">
      <td class="mono">${esc(j.id)}</td><td>${esc(j.program)}</td>
      <td><span class="tag ${esc(j.sensitivity)}">${esc(j.sensitivity)}</span></td>
      <td><span class="tag ${esc(j.pool)}">${esc(j.pool)}</span></td>
      <td><span class="st ${esc(j.status)}">${esc(j.status)}</span>${j.requeues ? `<span class="flag" title="tasks retried">↻${j.requeues}</span>` : ""}${j.dev_mode ? '<span class="fake" title="dev-mode proof: FAKE">fake</span>' : ""}</td>
      <td>${progressCell(j)}</td>
      <td class="r">${secs(j.seconds)}</td><td class="r">${usd(j.cost_usd)}</td>
      <td title="${esc(j.error || "")}">${j.error ? "⚠" : ""}</td>
    </tr>`).join("") : `<tr><td colspan="9" class="empty">No jobs yet: submit one.</td></tr>`;
}
$("#jobs tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (tr) openJob(tr.dataset.id);
});

// ------------------------------------------------------------------ events
async function refreshEvents(reset) {
  if (reset) { state.lastEventId = 0; $("#events").innerHTML = ""; }
  const first = state.lastEventId === 0;
  const q = `/api/events?after=${state.lastEventId}&limit=${first ? 80 : 200}${state.evKind ? `&kind=${state.evKind}` : ""}`;
  const evs = await api(q);
  if (!evs.length) return;
  state.lastEventId = evs[evs.length - 1].id;
  const html = evs.reverse().map((e) => `<li class="${first ? "" : "new"}"><span class="time">${clock(e.ts)}</span><span class="k ${esc(e.kind)}">${esc(e.kind)}</span><span>${esc(e.message)}</span></li>`).join("");
  $("#events").insertAdjacentHTML("afterbegin", html);
  const items = $$("#events li");
  items.slice(200).forEach((li) => li.remove());
}
$$("#evfilter button").forEach((b) => b.addEventListener("click", () => {
  $$("#evfilter button").forEach((x) => x.classList.toggle("on", x === b));
  state.evKind = b.dataset.k;
  refreshEvents(true).catch(() => {});
}));

// ------------------------------------------------------------------ submit form
const form = $("#submit");
function showParams() {
  const p = form.program.value;
  $$(".p-hash", form).forEach((el) => (el.hidden = p !== "hash_loop"));
  $$(".p-safety", form).forEach((el) => (el.hidden = p !== "agent_safety_check"));
  $$(".p-fraud", form).forEach((el) => (el.hidden = p !== "fraud_check"));
}
form.program.addEventListener("change", showParams);

function b64(buf) {
  const bytes = new Uint8Array(buf); let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#submit-msg"); msg.className = "msg"; msg.textContent = "submitting…";
  const body = {
    program: form.program.value, sensitivity: form.sensitivity.value, count: Number(form.count.value) || 1,
    loops: Number(form.loops.value) || 100, rows: Number(form.rows.value) || null,
    transfer: { to: form.to.value, amount_pkr: Number(form.amount_pkr.value) || 1, memo: form.memo.value },
  };
  if (form.file.files[0]) body.input_b64 = b64(await form.file.files[0].arrayBuffer());
  try {
    const r = await post("/api/demo/submit", body);
    const pools = [...new Set(r.jobs.map((j) => j.pool))].join(", ");
    msg.textContent = `submitted ${r.jobs.length} job${r.jobs.length > 1 ? "s" : ""} → ${pools}`;
    if (r.jobs.length === 1) openJob(r.jobs[0].job_id);
    tick();
  } catch (err) { msg.className = "msg err"; msg.textContent = err.message; }
});

// ------------------------------------------------------------------ job drawer
async function openJob(id) { state.drawerJob = id; $("#drawer").hidden = false; await refreshDrawer(); }
function closeJob() { state.drawerJob = null; $("#drawer").hidden = true; }
$("#d-close").addEventListener("click", closeJob);
$("#drawer").addEventListener("click", (e) => { if (e.target.id === "drawer") closeJob(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeJob(); });

function box(t, label) {
  const tip = `${t.kind} ${t.lo ?? ""}${t.hi != null && t.hi !== t.lo ? "–" + t.hi : ""}\n${t.status}${t.worker_id ? " on " + t.worker_id : ""}` +
    `${t.seconds != null ? `\n${t.seconds} s, ${usd(t.cost_usd)}` : ""}${t.attempt > 1 ? `\nattempt ${t.attempt}` : ""}`;
  return `<div class="box ${t.status} ${t.attempt > 1 ? "retried" : ""}" title="${esc(tip)}">${esc(label)}</div>`;
}
async function refreshDrawer() {
  const id = state.drawerJob;
  if (!id) return;
  const [[j], tasks] = await Promise.all([api(`/api/jobs?ids=${encodeURIComponent(id)}`), api(`/api/jobs/${encodeURIComponent(id)}/tasks`)]);
  if (!j || state.drawerJob !== id) return;
  $("#d-title").textContent = j.id;
  $("#d-meta").innerHTML = [
    ["status", `<span class="st ${esc(j.status)}">${esc(j.status)}</span>`],
    ["program", esc(j.program)],
    ["sensitivity → pool", `<span class="tag ${esc(j.sensitivity)}">${esc(j.sensitivity)}</span> → <span class="tag ${esc(j.pool)}">${esc(j.pool)}</span>`],
    ["segments", j.segments ?? "–"],
    ["time", secs(j.seconds)],
    ["busy worker time", secs(j.worker_seconds)],
    ["cost", usd(j.cost_usd)],
    ["tasks retried", j.requeues],
  ].map(([k, v]) => `<div class="kpi"><span>${k}</span><b>${v}</b></div>`).join("") +
    (j.dev_mode ? `<div class="kpi bad"><span>proof</span><b>FAKE (dev mode)</b></div>` : "") +
    (j.error ? `<div class="kpi bad" style="grid-column:1/-1"><span>error</span><small>${esc(j.error)}</small></div>` : "");

  const by = (k) => tasks.filter((t) => t.kind === k);
  const levels = [["execute", by("execute").map((t) => box(t, "exec"))]];
  levels.push(["prove", by("prove").sort((a, b) => a.lo - b.lo).map((t) => box(t, t.lo))]);
  const joins = {};
  for (const t of by("join")) (joins[t.hi - t.lo + 1] ||= []).push(t);
  Object.keys(joins).map(Number).sort((a, b) => a - b).forEach((span) =>
    levels.push([`join ×${span}`, joins[span].sort((a, b) => a.lo - b.lo).map((t) => box(t, `${t.lo}–${t.hi}`))]));
  levels.push(["finalize", by("finalize").map((t) => box(t, "final"))]);
  $("#d-graph").innerHTML = levels.map(([name, boxes]) =>
    `<div class="level"><span>${name}</span><div class="boxes">${boxes.join("") || '<small class="hint">not yet</small>'}</div></div>`).join("");

  $("#d-cancel").disabled = FINAL.has(j.status);
  $("#d-receipt").disabled = j.status !== "done";
  $("#d-verify").href = `${location.protocol}//${location.hostname}:8501/verifier`;
}
$("#d-cancel").addEventListener("click", async () => {
  const id = state.drawerJob;
  if (!id || !confirm(`Cancel ${id}? Its queued tasks are dropped and its key and data deleted.`)) return;
  try { await post(`/jobs/${encodeURIComponent(id)}/cancel`, { reason: "cancelled from the demo console" }); refreshDrawer(); tick(); }
  catch (e) { alert(e.message); }
});
$("#d-receipt").addEventListener("click", async () => {
  const id = state.drawerJob;
  try {
    const r = await api(`/jobs/${encodeURIComponent(id)}/receipt`);
    const bin = Uint8Array.from(atob(r.receipt_b64), (c) => c.charCodeAt(0));
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([bin])); a.download = `${id}.receipt.bin`; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } catch (e) { alert(e.message); }
});

// ------------------------------------------------------------------ workload scenarios
function sensitivities(n, mix) {
  if (mix !== "mixed") return Array(n).fill(mix);
  return Array.from({ length: n }, (_, i) => (i % 5 === 0 ? "high" : i % 5 === 1 ? "medium" : "low"));
}
async function runScenario(name, count) {
  if (state.run) return alert("A scenario is already running.");
  const program = $("#s-program").value, loops = Number($("#s-loops").value) || 100;
  const mix = $("#s-mix").value, spread = Math.max(0, Number($("#s-spread").value) || 0);
  const run = state.run = { name, count, program, loops, mix, ids: [], samples: [], start: now(), stopped: false };
  $("#run").hidden = false; $("#run-name").textContent = `${name}: submitting ${count} jobs…`; $("#run-bar").style.width = "0";
  $("#run-stop").hidden = false;
  $$(".scen button").forEach((b) => (b.disabled = true));
  try {
    const sens = sensitivities(count, mix);
    if (spread === 0) {
      const groups = {};
      sens.forEach((s) => (groups[s] = (groups[s] || 0) + 1));
      for (const [s, c] of Object.entries(groups)) {
        const r = await post("/api/demo/submit", { program, sensitivity: s, count: c, loops });
        run.ids.push(...r.jobs.map((j) => j.job_id));
      }
    } else {
      for (const s of sens) {
        if (run.stopped) break;
        const r = await post("/api/demo/submit", { program, sensitivity: s, count: 1, loops });
        run.ids.push(r.jobs[0].job_id);
        await new Promise((res) => setTimeout(res, (spread * 1000) / count));
      }
    }
  } catch (e) {
    alert(`Submitting failed: ${e.message}`);
    if (!run.ids.length) { state.run = null; $("#run").hidden = true; $$(".scen button").forEach((b) => (b.disabled = false)); return; }
  }
  $("#run-name").textContent = `${name}: ${run.ids.length} jobs`;
}
$$(".scen").forEach((el) => $("button", el).addEventListener("click", () =>
  runScenario(el.dataset.s, Math.max(1, Math.min(200, Number($("input", el).value) || 1)))));
$("#run-stop").addEventListener("click", () => { if (state.run) { state.run.stopped = true; finishRun(state.run.lastRows || []); } });

async function updateRun() {
  const run = state.run;
  if (!run || !run.ids.length) return;
  const o = state.overview;
  if (o) run.samples.push({
    t: now() - run.start,
    q: POOLS.reduce((a, p) => a + o.pools[p].queue, 0),
    w: POOLS.reduce((a, p) => a + o.pools[p].workers, 0),
    b: POOLS.reduce((a, p) => a + o.pools[p].busy, 0),
  });
  const rows = await api(`/api/jobs?ids=${run.ids.join(",")}`);
  run.lastRows = rows;
  const fin = rows.filter((j) => FINAL.has(j.status)).length;
  $("#run-bar").style.width = `${(100 * fin) / run.count}%`;
  $("#run-stats").textContent = `${fin}/${run.count} finished · ${secs(now() - run.start)} elapsed · queued ${run.samples.at(-1)?.q ?? 0} · workers ${run.samples.at(-1)?.w ?? 0}`;
  drawRunChart(run);
  if (fin === run.count && run.ids.length === run.count) finishRun(rows);
}

function finishRun(rows) {
  const run = state.run;
  if (!run) return;
  const done = rows.filter((j) => j.status === "done");
  const ct = done.map((j) => j.finished_at - j.created_at).sort((a, b) => a - b);
  const t0 = Math.min(...rows.map((j) => j.created_at));
  const t1 = done.length ? Math.max(...done.map((j) => j.finished_at)) : null;
  const makespan = t1 ? t1 - t0 : null;
  const withW = run.samples.filter((s) => s.w > 0);
  const cost = done.reduce((a, j) => a + j.cost_usd, 0);
  state.runs[run.name] = {
    at: new Date().toISOString(), program: run.program, loops: run.loops, mix: run.mix,
    jobs: run.count, done: done.length, failed: rows.filter((j) => j.status !== "done" && FINAL.has(j.status)).length,
    unfinished: rows.filter((j) => !FINAL.has(j.status)).length,
    segments: done.reduce((a, j) => a + (j.segments || 0), 0),
    peak_workers: Math.max(0, ...run.samples.map((s) => s.w)),
    peak_busy: Math.max(0, ...run.samples.map((s) => s.b)),
    peak_queue: Math.max(0, ...run.samples.map((s) => s.q)),
    utilization: withW.length ? withW.reduce((a, s) => a + s.b / s.w, 0) / withW.length : null,
    mean_s: ct.length ? ct.reduce((a, b) => a + b, 0) / ct.length : null,
    p95_s: ct.length ? ct[Math.max(0, Math.ceil(0.95 * ct.length) - 1)] : null,
    makespan_s: makespan,
    jobs_per_min: makespan ? (done.length / makespan) * 60 : null,
    retries: rows.reduce((a, j) => a + j.requeues, 0),
    worker_s: done.reduce((a, j) => a + j.worker_seconds, 0),
    cost, cost_per_job: done.length ? cost / done.length : null,
    dev_mode: rows.some((j) => j.dev_mode), t0, samples: run.samples,
  };
  state.runs._last = run.name;
  localStorage.setItem("vc-runs", JSON.stringify(state.runs));
  state.run = null;
  $("#run-name").textContent = `${run.name}: finished`;
  $("#run-stop").hidden = true;
  $$(".scen button").forEach((b) => (b.disabled = false));
  renderResults();
}

function drawRunChart(run) {
  const s = run.samples, t1 = Math.max(10, s.at(-1)?.t || 10);
  const labels = [[0, "0 s"], [t1 / 2, secs(t1 / 2)], [t1, secs(t1)]];
  drawChart($("#runchart-w"), [
    { color: "#2e8b57", pts: s.map((x) => [x.t, x.w]) },
    { color: "#2f6fb3", dash: true, pts: s.map((x) => [x.t, x.b]) },
  ], 0, t1, labels);
  drawChart($("#runchart-q"), [{ color: "#1d2733", pts: s.map((x) => [x.t, x.q]) }], 0, t1, labels);
}

const RESULT_ROWS = [
  ["Number of jobs submitted", (r) => num(r.jobs)],
  ["Jobs processed (done / failed)", (r) => `${r.done} / ${r.failed}${r.unfinished ? ` (+${r.unfinished} unfinished)` : ""}`],
  ["Workload", (r) => `${r.program}${r.program === "hash_loop" ? ` ×${r.loops}` : ""}, ${r.mix}`],
  ["Segments proven", (r) => num(r.segments)],
  ["Peak live workers (VMs / containers)", (r) => num(r.peak_workers)],
  ["Peak busy workers", (r) => num(r.peak_busy)],
  ["Peak queued tasks", (r) => num(r.peak_queue)],
  ["Worker utilization (busy ÷ live)", (r) => pct(r.utilization)],
  ["Mean job completion time", (r) => secs(r.mean_s)],
  ["95th percentile completion time", (r) => secs(r.p95_s)],
  ["Time until all jobs done", (r) => secs(r.makespan_s)],
  ["Throughput", (r) => (r.jobs_per_min == null ? "–" : `${r.jobs_per_min.toFixed(2)} jobs/min`)],
  ["Tasks retried (fault recovery)", (r) => num(r.retries)],
  ["Busy worker time", (r) => secs(r.worker_s)],
  ["Measured operating cost", (r) => usd(r.cost)],
  ["Cost per job", (r) => usd(r.cost_per_job)],
  ["Proofs", (r) => (r.dev_mode ? "FAKE (dev mode)" : "real")],
  ["Recorded", (r) => new Date(r.at).toLocaleString()],
];
function renderResults() {
  const cols = ["low", "normal", "peak"].map((k) => state.runs[k]);
  $("#results tbody").innerHTML = RESULT_ROWS.map(([label, f]) =>
    `<tr><td>${label}</td>${cols.map((r) => `<td>${r ? f(r) : "–"}</td>`).join("")}</tr>`).join("");
  const last = state.runs[state.runs._last];
  if (last && !state.run) drawRunChart(last);
}
$("#res-clear").addEventListener("click", () => {
  if (!confirm("Clear the recorded scenario results in this browser?")) return;
  state.runs = {}; localStorage.removeItem("vc-runs"); renderResults();
});
$("#res-csv").addEventListener("click", () => {
  const cols = ["low", "normal", "peak"].map((k) => state.runs[k]);
  const q = (v) => `"${String(v).replace(/"/g, '""')}"`;
  const lines = [["Metric", "Low demand", "Normal demand", "Peak demand"].map(q).join(",")]
    .concat(RESULT_ROWS.map(([label, f]) => [label, ...cols.map((r) => (r ? f(r) : ""))].map(q).join(",")));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
  a.download = "workload_scenarios.csv"; a.click();
});

// ------------------------------------------------------------------ economics
$$("#econwin button").forEach((b) => b.addEventListener("click", () => {
  $$("#econwin button").forEach((x) => x.classList.toggle("on", x === b));
  state.econWin = b.dataset.w; refreshEcon();
}));
$$("#tab-econ input").forEach((i) => i.addEventListener("input", () => state.econ && renderEcon(state.econ)));

async function refreshEcon() {
  const last = state.runs[state.runs._last];
  const since = state.econWin === "all" ? 0 : state.econWin === "run" ? (last?.t0 ?? state.sessionStart) : state.sessionStart;
  try { state.econ = await api(`/api/economics?since=${since}`); renderEcon(state.econ); } catch { /* next tick */ }
}

function bars(items, fmt) {
  const max = Math.max(1e-12, ...items.map((i) => Math.abs(i.v)));
  return `<div class="bars">${items.map((i) => `<div class="brow"><span>${i.label}</span>
    <span class="track"><i style="width:${(100 * Math.abs(i.v)) / max}%;background:${i.color}"></i></span><span class="v">${fmt(i.v)}</span></div>`).join("")}</div>`;
}

function renderEcon(e) {
  const perJob = e.jobs ? e.total_usd / e.jobs : null;
  $("#econ-measured").innerHTML = [
    ["jobs finished", num(e.jobs)], ["segments proven", num(e.segments)],
    ["measured cost", usd(e.total_usd)], ["cost per job", usd(perJob)],
    ["cost per segment", usd(e.segments ? e.total_usd / e.segments : null)],
    ["in PKR", e.total_usd ? `Rs ${(e.total_usd * e.usd_to_pkr).toFixed(2)}` : "–"],
  ].map(([k, v]) => `<div class="kpi"><span>${k}</span><b>${v}</b></div>`).join("") +
    (e.dev_mode_jobs ? `<div class="kpi bad"><span>dev-mode jobs</span><b>${e.dev_mode_jobs}</b><small>fake proofs: timings aren't real</small></div>` : "");
  $("#econ-pools tbody").innerHTML = POOLS.map((p) => `<tr><td><span class="tag ${p}">${p}</span></td>
    <td class="r">$${e.rates_usd_per_hour[p]}</td><td class="r">${secs(e.worker_seconds[p])}</td><td class="r">${usd(e.cost_usd[p])}</td></tr>`).join("");

  // provider: revenue from per-segment prices, minus metered cost and a fixed monthly cost
  const price = { low: +$("#p-low").value || 0, medium: +$("#p-medium").value || 0, high: +$("#p-high").value || 0 };
  const fixed = +$("#p-fixed").value || 0;
  const sens = e.by_sensitivity;
  const revenue = Object.entries(sens).reduce((a, [k, v]) => a + v.segments * (price[k] || 0), 0);
  const margin = revenue - e.total_usd;
  const unit = e.jobs ? margin / e.jobs : 0;
  const revJob = e.jobs ? revenue / e.jobs : 0;
  const breakeven = unit > 0 ? Math.ceil(fixed / unit) : null;
  const priced = price.low > 0 || price.medium > 0 || price.high > 0;
  if (e.jobs && !priced) {
    $("#provider").innerHTML = `<div class="empty">Enter your prices per segment (Assignment 2) to see revenue, margin and break-even
      for these ${num(e.jobs)} jobs (measured cost ${usd(e.total_usd)}).</div>`;
  } else $("#provider").innerHTML = e.jobs ? `
    <div class="kpis">
      <div class="kpi"><span>revenue (these jobs)</span><b>${usd(revenue)}</b></div>
      <div class="kpi"><span>infrastructure cost</span><b>${usd(e.total_usd)}</b></div>
      <div class="kpi ${margin >= 0 ? "good" : "bad"}"><span>gross margin</span><b>${usd(margin)}</b><small>${revenue ? pct(margin / revenue) : "–"} of revenue</small></div>
      <div class="kpi"><span>break-even</span><b>${breakeven ? num(breakeven) : "never"}</b><small>jobs / month to cover $${fixed} fixed</small></div>
    </div>
    <table class="t"><thead><tr><th>Usage (jobs / month, this mix)</th><th class="r">revenue</th><th class="r">compute cost</th><th class="r">fixed</th><th class="r">profit</th></tr></thead><tbody>
    ${[100, 1000, 10000, 100000].map((n) => {
      const rev = n * revJob, cost = n * (e.total_usd / e.jobs), p = rev - cost - fixed;
      return `<tr><td>${num(n)}</td><td class="r">${usd(rev, 2)}</td><td class="r">${usd(cost, 2)}</td><td class="r">${usd(fixed, 2)}</td><td class="r" style="color:${p >= 0 ? "var(--good)" : "var(--bad)"}">${usd(p, 2)}</td></tr>`;
    }).join("")}</tbody></table>
    <p class="note">Per-job revenue and cost are this window's averages (${num(e.jobs)} jobs). Low demand: the fixed cost dominates. Peak: compute cost grows with the work, but Spot VMs are added only while there is a queue and removed when idle.</p>`
    : `<div class="empty">No finished jobs in this window yet.</div>`;

  // customer: price per job vs running their own always-on prover VM
  const hours = 730, own = { private: e.rates_usd_per_hour.private * hours, confidential: e.rates_usd_per_hour.confidential * hours };
  const tiers = Object.entries(sens);
  $("#customer").innerHTML = tiers.length ? `
    <table class="t"><thead><tr><th>Sensitivity</th><th class="r">mean time</th><th class="r">price per job</th><th class="r">our cost per job</th><th class="r">own VM / month</th><th class="r">cheaper below</th></tr></thead><tbody>
    ${tiers.map(([k, v]) => {
      const pj = (v.segments / v.jobs) * (price[k] || 0);
      const alt = k === "low" ? own.private : own.confidential;   // a secret job needs at least a confidential VM
      return `<tr><td><span class="tag ${k}">${k}</span></td><td class="r">${secs(v.mean_seconds)}</td><td class="r">${pj > 0 ? usd(pj) : "–"}</td><td class="r">${usd(v.cost_per_job_usd)}</td>
        <td class="r">${usd(alt, 2)}</td><td class="r">${pj > 0 ? num(Math.floor(alt / pj)) + " jobs/mo" : "–"}</td></tr>`;
    }).join("")}</tbody></table>
    <p class="note">Alternative: renting one always-on 4 vCPU prover VM (${hours} h/month at the on-demand rate; a confidential VM for secret
      jobs). Using the service is cheaper for any customer who needs fewer proofs a month than "cheaper below", and they get parallel proving
      (many workers at once) instead of one machine.</p>` : `<div class="empty">No finished jobs in this window yet.</div>`;

  // same busy time, other placements
  const exposedIfPublic = (sens.high?.jobs || 0) + (sens.medium?.jobs || 0);
  $("#compare").innerHTML = e.jobs ? bars([
    { label: "measured (current placement)", v: e.total_usd, color: "#1d2733" },
    { label: "all on public Spot", v: e.if_all_in.public, color: COLORS.public },
    { label: "all on confidential VMs", v: e.if_all_in.confidential, color: COLORS.confidential },
    { label: "all on private (on-demand)", v: e.if_all_in.private, color: COLORS.private },
  ], usd) + `<p class="note">All-public is cheapest but would send <b>${exposedIfPublic}</b> secret job input${exposedIfPublic === 1 ? "" : "s"} to untrusted
    Spot VMs (try it: switch the scheduler to "all public" and watch the red counter). Hybrid pays the confidential/private rate only for secret jobs.</p>`
    : `<div class="empty">No finished jobs in this window yet.</div>`;
}

// ------------------------------------------------------------------ main loop
let busy = false;
async function tick() {
  if (busy) return;
  busy = true;
  try {
    state.overview = await api("/api/overview");
    renderOverview(state.overview);
    const [jobs] = await Promise.all([api("/api/jobs?limit=60"), refreshEvents(false)]);
    renderJobs(jobs);
    if (state.drawerJob) await refreshDrawer();
    if (state.run) await updateRun();
    if ($("#tab-econ").classList.contains("on")) await refreshEcon();
  } catch (e) {
    $("#conn").className = "pill bad"; $("#conn").textContent = `API unreachable (${e.message})`;
  } finally { busy = false; }
}
showParams();
renderResults();
if (location.hash) showTab(location.hash.slice(1));
tick();
setInterval(tick, TICK_MS);
