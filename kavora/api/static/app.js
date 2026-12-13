/* Kavora control room - vanilla JS, no external dependencies (works offline). */
"use strict";

const $ = (sel) => document.querySelector(sel);
const POLL_MS = 2000;
const SVGNS = "http://www.w3.org/2000/svg";
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

let seenTxn = new Set();
let draggingRate = false;
let lastData = null;

// ---------------------------------------------------------------- formatting
const pct = (v) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(0)}%`);
const money = (v) => `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const hhmm = (epochS) => new Date(epochS * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const hhmmss = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const shortPod = (p) => (p || "").replace(/^kavora-api-/, "");

function niceMax(v) {
  if (!v || v <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * exp >= v) return m * exp;
  return 10 * exp;
}
function fmtTick(v) {
  if (v >= 10000) return `${(v / 1000).toFixed(0)}K`;
  return Number.isInteger(v) ? v.toLocaleString() : v.toFixed(1);
}

// ---------------------------------------------------------------- tooltip
const tooltip = $("#tooltip");
function showTip(evt, title, value) {
  tooltip.innerHTML = `<div class="tt-title">${esc(title)}</div><div class="tt-value">${esc(value)}</div>`;
  tooltip.hidden = false;
  const pad = 14;
  let x = evt.clientX + pad, y = evt.clientY + pad;
  const r = tooltip.getBoundingClientRect();
  if (x + r.width > window.innerWidth - 8) x = evt.clientX - r.width - pad;
  if (y + r.height > window.innerHeight - 8) y = evt.clientY - r.height - pad;
  tooltip.style.left = `${x}px`;
  tooltip.style.top = `${y}px`;
}
const hideTip = () => { tooltip.hidden = true; };

// ---------------------------------------------------------------- svg helpers
function svgEl(tag, attrs = {}, parent) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (parent) parent.appendChild(el);
  return el;
}

function frame(el, yMax, yFmt, n = 4) {
  const W = el.clientWidth || 300, H = el.clientHeight || 180;
  const m = { l: 40, r: 30, t: 14, b: 22 };
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" }, el);
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const y = (v) => m.t + ih - (v / yMax) * ih;
  for (let i = 0; i <= n; i++) {
    const v = (yMax / n) * i;
    svgEl("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: i === 0 ? "baseline" : "gridline" }, svg);
    const t = svgEl("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" }, svg);
    t.textContent = yFmt(v);
  }
  return { svg, W, H, m, iw, ih, y };
}

function xAxis(f, t0, t1, x) {
  const span = t1 - t0;
  const step = span > 420 ? 120 : 60;
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) {
    const lbl = svgEl("text", { x: x(t), y: f.H - 6, "text-anchor": "middle", class: "tick" }, f.svg);
    lbl.textContent = hhmm(t);
  }
}

function emptyChart(el, msg = "Waiting for traffic…") {
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${el.clientWidth || 300} ${el.clientHeight || 180}` }, el);
  const t = svgEl("text", { x: "50%", y: "50%", "text-anchor": "middle", class: "empty" }, svg);
  t.textContent = msg;
}

/** Single-series line chart with crosshair tooltip, optional model-change markers. */
function lineChart(el, points, { color, yMax, yFmt = fmtTick, valueFmt = fmtTick, label, markers = [], area = false }) {
  const valid = points.filter((p) => p.v !== null && p.v !== undefined);
  if (!valid.length) return emptyChart(el, label === "recall" ? "Waiting for fraud labels…" : undefined);
  const max = yMax ?? niceMax(Math.max(...valid.map((p) => p.v)) * 1.15);
  const f = frame(el, max, yFmt);
  const t0 = points[0].t, t1 = Math.max(points[points.length - 1].t, t0 + 1);
  const x = (t) => f.m.l + ((t - t0) / (t1 - t0)) * f.iw;
  xAxis(f, t0, t1, x);

  for (const mk of markers) {
    if (mk.t < t0 || mk.t > t1) continue;
    svgEl("line", { x1: x(mk.t), x2: x(mk.t), y1: f.m.t, y2: f.H - f.m.b, class: "marker-line" }, f.svg);
    const tl = svgEl("text", { x: x(mk.t) + 4, y: f.m.t + 10, class: "marker-label" }, f.svg);
    tl.textContent = mk.label;
  }

  // split into segments at gaps
  const segs = [];
  let cur = [];
  for (const p of points) {
    if (p.v === null || p.v === undefined) { if (cur.length) segs.push(cur); cur = []; }
    else cur.push(p);
  }
  if (cur.length) segs.push(cur);
  for (const s of segs) {
    const d = s.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${f.y(p.v).toFixed(1)}`).join("");
    if (area && s.length > 1) {
      const a = `${d}L${x(s[s.length - 1].t).toFixed(1)},${f.y(0)}L${x(s[0].t).toFixed(1)},${f.y(0)}Z`;
      svgEl("path", { d: a, fill: color, "fill-opacity": 0.1, stroke: "none" }, f.svg);
    }
    svgEl("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, f.svg);
  }
  // end dot + direct label on the latest value
  const last = valid[valid.length - 1];
  svgEl("circle", { cx: x(last.t), cy: f.y(last.v), r: 4, fill: color, stroke: css("--surface-1"), "stroke-width": 2 }, f.svg);
  const endLbl = svgEl("text", { x: Math.min(x(last.t) + 7, f.W - 2), y: f.y(last.v) - 8, "text-anchor": "end", class: "marker-label" }, f.svg);
  endLbl.textContent = valueFmt(last.v);

  // hover layer
  const cross = svgEl("line", { y1: f.m.t, y2: f.H - f.m.b, class: "crosshair", visibility: "hidden" }, f.svg);
  const dot = svgEl("circle", { r: 5, fill: color, stroke: css("--surface-1"), "stroke-width": 2, visibility: "hidden" }, f.svg);
  const hit = svgEl("rect", { x: f.m.l, y: 0, width: f.iw, height: f.H, fill: "transparent" }, f.svg);
  hit.addEventListener("mousemove", (evt) => {
    const box = f.svg.getBoundingClientRect();
    const px = ((evt.clientX - box.left) / box.width) * f.W;
    let best = points[0];
    for (const p of points) if (Math.abs(x(p.t) - px) < Math.abs(x(best.t) - px)) best = p;
    cross.setAttribute("x1", x(best.t)); cross.setAttribute("x2", x(best.t)); cross.setAttribute("visibility", "visible");
    if (best.v !== null && best.v !== undefined) {
      dot.setAttribute("cx", x(best.t)); dot.setAttribute("cy", f.y(best.v)); dot.setAttribute("visibility", "visible");
    } else dot.setAttribute("visibility", "hidden");
    const extra = best.model ? ` · model v${best.model}` : "";
    showTip(evt, `${hhmm(best.t)}${extra}`, best.v === null || best.v === undefined ? "no labelled fraud" : valueFmt(best.v));
  });
  hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); hideTip(); });
}

/** Column chart (one series): 4px rounded caps, 2px gaps, per-bar tooltip. */
function columnChart(el, points, { color, valueFmt = (v) => `${v}` }) {
  if (!points.length) return emptyChart(el);
  const max = niceMax(Math.max(1, ...points.map((p) => p.v)) * 1.15);
  const f = frame(el, max, fmtTick);
  const t0 = points[0].t, t1 = Math.max(points[points.length - 1].t, t0 + 15);
  const slot = f.iw / ((t1 - t0) / 15 + 1);
  const bw = Math.max(2, Math.min(24, slot - 2));
  const x = (t) => f.m.l + ((t - t0) / 15) * slot + slot / 2;
  xAxis(f, t0, t1, x);
  for (const p of points) {
    if (!p.v) continue;
    const top = f.y(p.v), base = f.y(0), cx = x(p.t), r = Math.min(4, bw / 2, base - top);
    const d = `M${cx - bw / 2},${base}V${top + r}Q${cx - bw / 2},${top} ${cx - bw / 2 + r},${top}H${cx + bw / 2 - r}Q${cx + bw / 2},${top} ${cx + bw / 2},${top + r}V${base}Z`;
    const bar = svgEl("path", { d, fill: color }, f.svg);
    const hit = svgEl("rect", { x: cx - slot / 2, y: f.m.t, width: slot, height: f.ih, fill: "transparent" }, f.svg);
    hit.addEventListener("mousemove", (evt) => { bar.setAttribute("fill-opacity", 0.8); showTip(evt, hhmm(p.t), valueFmt(p.v)); });
    hit.addEventListener("mouseleave", () => { bar.setAttribute("fill-opacity", 1); hideTip(); });
  }
}

/** Horizontal bar list in HTML (direct value label at the tip). */
function barList(el, rows, { max, threshold, valueFmt = (v) => v, tip }) {
  if (!rows.length) { el.innerHTML = `<div class="empty-note">No data yet</div>`; return; }
  const m = max ?? niceMax(Math.max(...rows.map((r) => r.value)));
  el.innerHTML = rows.map((r, i) => `
    <div class="bar-row" data-i="${i}">
      <span class="bar-label" title="${esc(r.label)}">${esc(r.label)}${r.status ? ` <span class="status ${r.statusClass}">${esc(r.status)}</span>` : ""}</span>
      <span class="bar-track">
        <span class="bar-fill ${r.hot ? "hot" : ""}" style="width:${Math.min(100, (r.value / m) * 100)}%"></span>
        ${threshold !== undefined ? `<span class="bar-threshold" style="left:${Math.min(100, (threshold / m) * 100)}%"></span>` : ""}
      </span>
      <span class="bar-value">${esc(valueFmt(r.value))}</span>
    </div>`).join("");
  el.querySelectorAll(".bar-row").forEach((row) => {
    const r = rows[+row.dataset.i];
    row.addEventListener("mousemove", (evt) => showTip(evt, r.label, tip ? tip(r) : valueFmt(r.value)));
    row.addEventListener("mouseleave", hideTip);
  });
}

// ---------------------------------------------------------------- renderers
function renderHeader(d) {
  const i = d.info;
  $("#release-chip").textContent = `release v${i.version} · build #${i.build} · ${i.commit}`;
  const champ = (d.models.find((m) => m.status === "champion") || {}).version;
  $("#model-chip").innerHTML = `champion model <b>v${champ ?? i.model_version}</b>`;
  $("#footer-info").textContent = `page served by pod ${i.pod} · up ${Math.round(i.uptime_s / 60)} min · model hot-swaps on this pod: ${i.hot_swaps}`;
}

function renderKpis(d) {
  const s = d.stats, p = s.performance;
  $("#k-rps").textContent = s.throughput_rps.toFixed(1);
  $("#k-alerts").textContent = s.alerts_60s;
  $("#k-alerts-sub").textContent = `last 60 s · ${(s.alert_rate * 100).toFixed(1)}% of traffic`;
  const recall = $("#k-recall");
  recall.textContent = pct(p.recall);
  $("#k-recall-sub").innerHTML = p.recall === null ? "waiting for labels"
    : p.recall >= 0.7 ? `<span class="status st-good">healthy</span> ${p.caught}/${p.frauds} caught`
    : p.recall >= 0.5 ? `<span class="status st-warning">degrading</span> ${p.caught}/${p.frauds} caught`
    : `<span class="status st-critical">failing</span> ${p.missed} fraud missed`;
  $("#k-precision").textContent = pct(p.precision);
  $("#k-latency").textContent = `${s.p95_latency_ms.toFixed(1)} ms`;
  $("#k-latency-sub").textContent = `avg ${s.avg_latency_ms.toFixed(1)} ms · model scoring`;
  $("#k-pods").textContent = s.pods.length || "–";
  const latest = d.drift.latest;
  $("#k-drift").textContent = latest ? latest.max_psi.toFixed(2) : "–";
  $("#k-drift-sub").innerHTML = !latest ? "max PSI vs training data"
    : latest.drifted ? `<span class="status st-serious">drift detected</span>` : `<span class="status st-good">stable</span> max PSI`;
}

function renderCharts(d) {
  const ts = d.timeseries;
  const blue = css("--series-1");
  lineChart($("#c-rps"), ts.map((p) => ({ t: p.t, v: p.rps, model: p.model_version })), {
    color: blue, area: true, valueFmt: (v) => `${v.toFixed(1)} tx/s`,
  });
  columnChart($("#c-alerts"), ts.map((p) => ({ t: p.t, v: p.alerts })), {
    color: css("--series-2"), valueFmt: (v) => `${v} alerts`,
  });
  const markers = [];
  for (let k = 1; k < ts.length; k++) {
    if (ts[k].model_version !== ts[k - 1].model_version && ts[k].model_version) markers.push({ t: ts[k].t, label: `v${ts[k].model_version}` });
  }
  lineChart($("#c-recall"), ts.map((p) => ({ t: p.t, v: p.recall, model: p.model_version })), {
    color: blue, yMax: 1, yFmt: (v) => `${Math.round(v * 100)}%`, valueFmt: pct, label: "recall", markers,
  });

  const latest = d.drift.latest;
  const thr = 0.2;
  $("#psi-threshold").textContent = thr.toFixed(2);
  const psiRows = latest ? Object.entries(latest.psi).map(([k, v]) => ({
    label: k.replace(/_/g, " "), value: v, hot: v > thr,
    status: v > thr ? "drift" : "", statusClass: "st-serious",
  })).sort((a, b) => b.value - a.value) : [];
  barList($("#c-psi"), psiRows, {
    max: Math.max(0.5, niceMax(Math.max(0, ...psiRows.map((r) => r.value)))), threshold: thr,
    valueFmt: (v) => v.toFixed(2),
    tip: (r) => `PSI ${r.value.toFixed(3)} · ${r.value > thr ? "significant shift" : r.value > 0.1 ? "moderate shift" : "stable"}`,
  });

  barList($("#c-pods"), d.stats.pods.map((p) => ({ label: p.pod, value: p.requests_30s, model: p.model_version })), {
    valueFmt: (v) => v.toLocaleString(),
    tip: (r) => `${r.value} requests in 30 s · model v${r.model}`,
  });
}

function renderEvents(d) {
  $("#events").innerHTML = d.events.map((e) => `
    <li><time>${hhmmss(e.ts)}</time>
      <div class="ev k-${esc(e.kind)}"><b>${esc(e.kind.replace(/_/g, " "))}</b>${esc(e.message)}</div></li>`).join("")
    || `<li><time></time><div class="ev">No events yet</div></li>`;
}

function renderFeed(d) {
  const fresh = new Set();
  $("#feed").innerHTML = d.transactions.map((t) => {
    const isNew = !seenTxn.has(t.id);
    fresh.add(t.id);
    const truth = t.label === null ? `<span class="mono">pending</span>`
      : t.label === 1 ? (t.is_fraud ? `<span class="status st-good">fraud · caught</span>` : `<span class="status st-critical">fraud · missed</span>`)
      : (t.is_fraud ? `<span class="status st-warning">false alarm</span>` : `<span class="mono">genuine</span>`);
    return `<tr class="${t.is_fraud ? "flagged" : ""} ${isNew && seenTxn.size ? "new" : ""}">
      <td class="mono">${hhmmss(t.ts)}</td>
      <td class="mono">${esc(t.id.slice(0, 10))}</td>
      <td class="num">${money(t.amount)}</td>
      <td>${esc(t.merchant_category.replace(/_/g, " "))}</td>
      <td><span class="score"><span class="score-track"><span class="score-fill ${t.is_fraud ? "hot" : ""}" style="width:${(t.fraud_probability * 100).toFixed(0)}%"></span></span>${(t.fraud_probability * 100).toFixed(1)}%</span></td>
      <td>${t.is_fraud ? `<span class="status st-critical">BLOCK</span>` : `<span class="status st-good">approve</span>`}</td>
      <td>${truth}</td>
      <td class="mono">${esc(shortPod(t.served_by))}</td>
      <td class="mono">v${t.model_version}</td></tr>`;
  }).join("");
  seenTxn = fresh;
}

function renderAlerts(d) {
  $("#alerts").innerHTML = d.alerts.map((a) => `
    <li><div class="a-head"><b>${money(a.amount)} · ${esc(a.merchant_category.replace(/_/g, " "))}</b><span>${(a.fraud_probability * 100).toFixed(0)}%</span></div>
      <div class="a-meta">${hhmmss(a.ts)} · ${esc(a.id.slice(0, 10))} · pod ${esc(shortPod(a.served_by))} · model v${a.model_version}
        ${a.label === 1 ? " · confirmed fraud" : a.label === 0 ? " · was genuine" : ""}</div>
      <ul>${(a.risk_signals || []).map((s) => `<li>${esc(s)}</li>`).join("") || "<li>combined pattern of weak signals</li>"}</ul></li>`).join("")
    || `<li style="border-color:var(--axis)">No alerts yet</li>`;
}

function renderRegistry(d) {
  $("#registry").innerHTML = d.models.map((m) => {
    const ev = (m.metrics && m.metrics.evaluation) || null;
    const bench = m.metrics && m.metrics.benchmark;
    const ch = ev ? ev.challenger.pr_auc : bench ? bench.pr_auc : null;
    const cp = ev ? ev.champion.pr_auc : null;
    const origin = m.source.startsWith("retrain:") ? `auto-retrain (${m.source.split(":")[1].replace(/_/g, " ")})`
      : m.source.startsWith("bundled:") ? `release ${m.source.split(":")[1]}` : m.source;
    const reason = (m.decision && m.decision.reason) || "";
    return `<tr>
      <td><b>v${m.version}</b></td>
      <td><span class="pill ${esc(m.status)}">${esc(m.status)}</span></td>
      <td>${esc(origin)}</td>
      <td class="num">${ch === null || ch === undefined ? "–" : ch.toFixed(3)}</td>
      <td class="num">${cp === null || cp === undefined ? "–" : cp.toFixed(3)}</td>
      <td title="${esc(reason)}" style="max-width:340px;overflow:hidden;text-overflow:ellipsis">${esc(reason)}</td>
      <td class="mono">${hhmmss(m.created_at)}</td></tr>`;
  }).join("") || `<tr><td colspan="7" class="mono">Registry empty - the monitor registers the first model on start-up.</td></tr>`;
}

function renderControls(d) {
  const sim = d.simulator;
  document.querySelectorAll(".seg").forEach((b) => b.classList.toggle("active", b.dataset.scenario === sim.scenario));
  if (!draggingRate) { $("#rate").value = sim.rate; $("#rate-value").textContent = sim.rate; }
  $("#pause").textContent = sim.enabled ? "Pause" : "Resume";
  $("#pause").classList.toggle("active", !sim.enabled);
}

// ---------------------------------------------------------------- data loop
async function refresh() {
  try {
    const res = await fetch("/api/v1/dashboard", { cache: "no-store" });
    if (!res.ok) throw new Error(res.status);
    const d = await res.json();
    lastData = d;
    $("#live-chip").className = "chip chip-live ok";
    $("#live-text").textContent = "live";
    for (const fn of [renderHeader, renderKpis, renderCharts, renderEvents, renderFeed, renderAlerts, renderRegistry, renderControls]) {
      try { fn(d); } catch (e) { console.error(fn.name, e); }
    }
  } catch (e) {
    $("#live-chip").className = "chip chip-live bad";
    $("#live-text").textContent = "reconnecting";
  }
}

async function putSimulator(patch) {
  const cur = lastData ? lastData.simulator : { enabled: true, scenario: "normal", rate: 8 };
  await fetch("/api/v1/simulator", {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...cur, ...patch }),
  });
  refresh();
}

async function admin(path, label) {
  const token = $("#admin-token").value.trim();
  localStorage.setItem("kavora-admin-token", token);
  const msg = $("#admin-msg");
  msg.textContent = `${label}…`;
  const res = await fetch(path, { method: "POST", headers: { "X-Admin-Token": token } });
  const body = await res.json().catch(() => ({}));
  msg.textContent = res.ok ? `${label}: ${JSON.stringify(body)}` : `${label} failed (${res.status}): ${body.detail || ""}`;
  refresh();
}

const SAMPLES = {
  safe: { amount: 42.5, hour: 14, distance_from_home_km: 3.2, distance_from_last_txn_km: 0.8, ratio_to_median_purchase: 0.9,
          repeat_retailer: true, used_chip: true, used_pin: true, online_order: false, txn_count_1h: 1, merchant_category: "grocery" },
  cnp:  { amount: 1890, hour: 3, distance_from_home_km: 412, distance_from_last_txn_km: 380, ratio_to_median_purchase: 9.4,
          repeat_retailer: false, used_chip: false, used_pin: false, online_order: true, txn_count_1h: 4, merchant_category: "electronics" },
  skim: { amount: 95, hour: 2, distance_from_home_km: 3.1, distance_from_last_txn_km: 1.2, ratio_to_median_purchase: 1.4,
          repeat_retailer: true, used_chip: true, used_pin: true, online_order: false, txn_count_1h: 8, merchant_category: "fuel" },
};

function wire() {
  const host = location.hostname;
  $("#link-kibana").href = `${location.protocol}//${host}:5601/app/dashboards`;
  $("#link-vault").href = `${location.protocol}//${host}:8200/ui/vault/secrets/secret/kv/list/kavora/`;
  $("#admin-token").value = localStorage.getItem("kavora-admin-token") || "";

  document.querySelectorAll(".seg").forEach((b) => b.addEventListener("click", () => putSimulator({ scenario: b.dataset.scenario, enabled: true })));
  document.querySelectorAll("[data-rate]").forEach((b) => b.addEventListener("click", () => putSimulator({ rate: +b.dataset.rate, enabled: true })));
  $("#pause").addEventListener("click", () => putSimulator({ enabled: !(lastData && lastData.simulator.enabled) }));
  const rate = $("#rate");
  rate.addEventListener("input", () => { draggingRate = true; $("#rate-value").textContent = rate.value; });
  rate.addEventListener("change", async () => { await putSimulator({ rate: +rate.value, enabled: true }); draggingRate = false; });
  $("#btn-retrain").addEventListener("click", () => admin("/api/v1/admin/retrain", "Retrain"));
  $("#btn-rollback").addEventListener("click", () => admin("/api/v1/admin/rollback", "Rollback"));

  document.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", async () => {
    const out = $("#tester-out");
    out.textContent = "Scoring…";
    const res = await fetch("/api/v1/predict", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(SAMPLES[b.dataset.sample]),
    });
    out.textContent = `POST /api/v1/predict  →  ${res.status}\n\n${JSON.stringify(await res.json(), null, 2)}`;
  }));
  window.addEventListener("resize", () => lastData && renderCharts(lastData));
}

wire();
refresh();
setInterval(refresh, POLL_MS);
