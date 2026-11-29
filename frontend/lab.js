import { ChartView, mountToolbar } from "./chart.js";

// The Strategy lab: backtest, auto backtest, train and auto train. Every run is a background job on the server
// (POST /api/lab/run, then poll /api/lab/jobs/<id>). "Training" tunes parameters on an earlier period and checks
// them on a later held-out period; it never edits the strategy file.
const CANDLE_UNITS = { m: 60, h: 3600, d: 86400, w: 604800 };
// "7m", "4h", "1d", "2w": the chosen candle size, from the preset list or the custom fields.
const candleSeconds = size => { const m = /^(\d+)([mhdw])$/.exec(size ?? ""); return m ? Number(m[1]) * CANDLE_UNITS[m[2]] : 60; };
const UNITS = { minutes: 60, hours: 3600, days: 86400, weeks: 604800, months: 2592000, years: 31536000 };
const TABS = {
  backtest: { heading: "Backtest", run: "Run backtest", period: "Period", empty: "Run a backtest to see results." },
  auto_backtest: { heading: "Auto backtest", run: "Run auto backtest", period: "Pool to sample slices from", empty: "Run an auto backtest to see results." },
  train: { heading: "Train", run: "Run training", period: "Period (split into tuning and held-out)", empty: "Run training to see results." },
  auto_train: { heading: "Auto train", run: "Run auto train", period: "Period", empty: "Run auto train to see results." },
};
const VERDICTS = {
  holds_up: ["Holds up", "The best parameters also did well on data the tuning never saw."],
  possibly_overfit: ["Possibly overfit", "The best parameters lost a lot on data the tuning never saw."],
  overfit: ["Overfit", "The best parameters fell apart on data the tuning never saw."],
  inconclusive: ["Inconclusive", "There was not enough evidence to judge."],
};
const cssVar = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
// Canvas colours follow the CSS theme variables at draw time.
const COLORS = { get ink() { return cssVar("--text"); }, get dim() { return cssVar("--muted"); }, get line() { return cssVar("--grid"); },
  get up() { return cssVar("--up"); }, get down() { return cssVar("--down"); }, get accent() { return cssVar("--warn"); } };

const finite = v => typeof v === "number" && Number.isFinite(v);
const pct = (v, signed = true) => !finite(v) ? "—" : (signed && v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(2) + "%";
const wholePct = v => finite(v) ? v.toFixed(0) + "%" : "—";
const num = (v, digits = 2) => finite(v) ? (v < 0 ? "−" : "") + Math.abs(v).toFixed(digits) : "—";
const score = v => finite(v) && v > -1e6 ? num(v) : "—";
const tone = v => finite(v) ? (v > 0 ? "up" : v < 0 ? "down" : "") : "";
const stamp = seconds => new Date(seconds * 1000).toISOString().slice(0, 16).replace("T", " ");
const rangeText = w => w ? `${stamp(w.start)} → ${stamp(w.end)} UTC` : "—";
const clock = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" });
const when = seconds => clock.format(seconds * 1000);
const day = seconds => new Date(seconds * 1000).toISOString().slice(0, 10);
const isoLocal = seconds => new Date(seconds * 1000).toISOString().slice(0, 16);
const parseLocal = text => text ? Date.parse(text + ":00Z") / 1000 : NaN;
const nowSeconds = () => Math.floor(Date.now() / 1000);
const isInt = p => [p.default, p.min, p.max, p.step].every(Number.isInteger);
// Keep the unit the user picked while the number stays small; otherwise use the natural unit for the size.
// Durations are snapped to the candle grid, so they are rarely an exact number of weeks or days.
function bestUnit(seconds, prefer) {
  if (prefer && seconds % UNITS[prefer] === 0 && seconds / UNITS[prefer] < 120) return prefer;
  return seconds >= 2 * UNITS.days ? "days" : seconds >= 2 * UNITS.hours ? "hours" : "minutes";
}
function durationText(seconds) {
  const unit = bestUnit(seconds), v = +(seconds / UNITS[unit]).toFixed(2);
  return `${v} ${v === 1 ? unit.slice(0, -1) : unit}`;
}
const paramText = params => Object.entries(params ?? {}).map(([k, v]) => `${k} ${Number(Number(v).toPrecision(6))}`).join(" · ") || "—";

export function initLab({ $, node, api, money }) {
  function labInterval() {
    if ($("lab-interval").value !== "custom") return $("lab-interval").value;
    const n = Math.round(Number($("lab-custom-n").value));
    return `${n >= 1 ? Math.min(n, 9999) : 1}${$("lab-custom-unit").value}`;
  }
  let strategies = [], tab = "backtest", wantedStrategy = null, profiles = [], profileCache = new Map(), runProfiles = [];
  let job = null, priceChart, equityChart, running = false;
  const results = {}, metaByKind = {}, periods = {}, timers = {};
  const periodFields = { start: $("lab-start"), end: $("lab-end"), duration: $("lab-duration") };

  const status = (text = "") => { $("lab-status").textContent = text; $("lab-status").hidden = !text; };
  const button = (text, onclick, className = "row-action") => { const b = node("button", text, className); b.type = "button"; b.onclick = onclick; return b; };
  const strategy = () => strategies.find(s => s.id === $("lab-strategy").value);

  // ---- small builders ----
  function tiles(items, className = "bt-metrics") {
    const list = node("dl", undefined, className);
    for (const [label, value, kind] of items) {
      const item = node("div", undefined, kind || "");
      item.append(node("dt", label), node("dd", value));
      list.append(item);
    }
    return list;
  }
  // columns: [[title, numeric, className]], rows: [values] or {cells, onclick}. A cell is text or an element.
  function makeTable(columns, rows, empty) {
    if (!rows.length) return node("p", empty, "empty");
    const wrap = node("div", undefined, "table-wrap"), table = node("table"), head = table.createTHead().insertRow();
    columns.forEach(([title, numeric, extra]) => {
      const th = node("th", title, [numeric ? "numeric" : "", extra ?? ""].join(" ").trim()); th.scope = "col"; head.append(th);
    });
    const body = table.createTBody();
    for (const row of rows) {
      const cells = Array.isArray(row) ? row : row.cells, tr = body.insertRow();
      if (row.onclick) { tr.className = "lab-click"; tr.tabIndex = 0; tr.onclick = row.onclick; tr.onkeydown = e => { if (e.key === "Enter") row.onclick(); }; }
      cells.forEach((value, i) => {
        const cell = tr.insertCell();
        cell.className = [columns[i][1] ? "numeric" : "", columns[i][2] ?? ""].join(" ").trim();
        if (value instanceof HTMLElement) cell.append(value); else cell.textContent = value;
      });
    }
    wrap.append(table);
    return wrap;
  }
  const heading = (text, caption) => {
    const line = node("div", undefined, "section-line"), h = node("h2", text);
    line.append(h);
    if (caption) line.title = caption;
    return line;
  };

  // ---- canvas plots ----
  function plot(canvas, draw) {
    const render = () => {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.round(w * ratio); canvas.height = Math.round(h * ratio);
      const ctx = canvas.getContext("2d");
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0); ctx.clearRect(0, 0, w, h);
      ctx.font = "11px -apple-system, BlinkMacSystemFont, 'Trebuchet MS', Roboto, Ubuntu, sans-serif";
      draw(ctx, w, h);
    };
    const onTheme = () => { if (canvas.isConnected) render(); else window.removeEventListener("vb-themechange", onTheme); };
    window.addEventListener("vb-themechange", onTheme);
    new ResizeObserver(render).observe(canvas);
    render();
  }
  const pad = { l: 46, r: 10, t: 14, b: 24 };
  function frame(ctx, w, h, lo, hi, format, ticks = 4) {
    const y = v => pad.t + (h - pad.t - pad.b) * (1 - (v - lo) / (hi - lo || 1));
    ctx.strokeStyle = COLORS.line; ctx.fillStyle = COLORS.dim; ctx.lineWidth = 1; ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (let i = 0; i <= ticks; i++) {
      const v = lo + (hi - lo) * i / ticks, py = Math.round(y(v)) + .5;
      ctx.beginPath(); ctx.moveTo(pad.l, py); ctx.lineTo(w - pad.r, py); ctx.stroke();
      ctx.fillText(format(v), pad.l - 6, py);
    }
    return y;
  }
  function canvasBox(label, className = "lab-canvas") {
    const canvas = node("canvas", undefined, className);
    canvas.setAttribute("role", "img"); canvas.setAttribute("aria-label", label);
    return canvas;
  }
  function panelWith(title, canvas, caption) {
    const panel = node("section", undefined, "panel bt-chart-panel");
    panel.append(node("div", title, "bt-chart-title"));
    if (caption) panel.title = caption;
    const holder = node("div", undefined, "plot"); holder.append(canvas); panel.append(holder);
    return panel;
  }
  function drawHistogram(canvas, histogram) {
    plot(canvas, (ctx, w, h) => {
      const { edges, counts } = histogram, top = Math.max(1, ...counts), y = frame(ctx, w, h, 0, top, v => String(Math.round(v)), Math.min(top, 4));
      const slot = (w - pad.l - pad.r) / counts.length;
      counts.forEach((count, i) => {
        const mid = (edges[i] + edges[i + 1]) / 2, x = pad.l + slot * i + 2;
        ctx.fillStyle = mid < 0 ? COLORS.down : COLORS.up; ctx.globalAlpha = .85;
        ctx.fillRect(x, y(count), slot - 4, y(0) - y(count)); ctx.globalAlpha = 1;
        if (count) { ctx.fillStyle = COLORS.ink; ctx.textAlign = "center"; ctx.textBaseline = "bottom"; ctx.fillText(String(count), x + (slot - 4) / 2, y(count) - 2); }
      });
      ctx.fillStyle = COLORS.dim; ctx.textAlign = "center"; ctx.textBaseline = "top";
      edges.forEach((e, i) => { if (i % 2 === 0) ctx.fillText((e * 100).toFixed(1) + "%", pad.l + slot * i, h - pad.b + 6); });
      const first = edges[0], last = edges.at(-1);
      if (first < 0 && last > 0) {  // mark break-even where the bins cross zero
        let at = 0;
        for (let i = 0; i < counts.length; i++) if (edges[i] <= 0 && edges[i + 1] >= 0) at = i + (0 - edges[i]) / ((edges[i + 1] - edges[i]) || 1);
        const x = Math.round(pad.l + slot * at) + .5;
        ctx.strokeStyle = COLORS.ink; ctx.setLineDash([4, 3]); ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b); ctx.stroke(); ctx.setLineDash([]);
      }
    });
  }
  function drawOverlay(canvas, slices) {
    const curves = slices.map(s => s.equity).filter(e => Array.isArray(e) && e.length > 1);
    plot(canvas, (ctx, w, h) => {
      if (!curves.length) return;
      let lo = 1, hi = 1;
      for (const c of curves) for (const v of c) { if (v < lo) lo = v; if (v > hi) hi = v; }
      const room = (hi - lo || .02) * .06; lo -= room; hi += room;
      const y = frame(ctx, w, h, lo, hi, v => ((v - 1) * 100).toFixed(1) + "%");
      ctx.lineWidth = 1;
      for (const c of curves) {
        ctx.strokeStyle = (c.at(-1) >= 1 ? COLORS.up : COLORS.down) + "44";
        ctx.beginPath();
        c.forEach((v, i) => { const x = pad.l + (w - pad.l - pad.r) * i / (c.length - 1); if (i) ctx.lineTo(x, y(v)); else ctx.moveTo(x, y(v)); });
        ctx.stroke();
      }
      ctx.strokeStyle = COLORS.ink; ctx.setLineDash([4, 3]); ctx.beginPath(); ctx.moveTo(pad.l, y(1)); ctx.lineTo(w - pad.r, y(1)); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = COLORS.dim; ctx.textAlign = "left"; ctx.textBaseline = "top";
      ctx.fillText("start of slice", pad.l, h - pad.b + 6); ctx.textAlign = "right"; ctx.fillText("end of slice", w - pad.r, h - pad.b + 6);
    });
  }
  function drawSplitEquity(canvas, equity) {
    const train = equity?.train ?? [], held = equity?.validation ?? [], all = [...train, ...held];
    plot(canvas, (ctx, w, h) => {
      if (all.length < 2) return;
      let lo = Math.min(...all.map(p => p.equity)), hi = Math.max(...all.map(p => p.equity));
      const room = (hi - lo || 1) * .06; lo -= room; hi += room;
      const t0 = all[0].time, t1 = all.at(-1).time, x = t => pad.l + (w - pad.l - pad.r) * (t - t0) / ((t1 - t0) || 1);
      const y = frame(ctx, w, h, lo, hi, v => v >= 1000 ? Math.round(v).toLocaleString("en-US") : v.toFixed(1));
      const split = train.length ? train.at(-1).time : t0;
      if (held.length) { ctx.fillStyle = COLORS.accent + "18"; ctx.fillRect(x(split), pad.t, w - pad.r - x(split), h - pad.t - pad.b); }
      const line = (points, color) => {
        ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.beginPath();
        points.forEach((p, i) => { if (i) ctx.lineTo(x(p.time), y(p.equity)); else ctx.moveTo(x(p.time), y(p.equity)); });
        ctx.stroke();
      };
      line(train, COLORS.ink);
      line(train.length ? [train.at(-1), ...held] : held, COLORS.accent);
      if (held.length && train.length) {
        const dx = Math.round(x(split)) + .5;
        ctx.strokeStyle = COLORS.dim; ctx.setLineDash([4, 3]); ctx.beginPath(); ctx.moveTo(dx, pad.t); ctx.lineTo(dx, h - pad.b); ctx.stroke(); ctx.setLineDash([]);
        ctx.fillStyle = COLORS.dim; ctx.textBaseline = "top"; ctx.textAlign = "right"; ctx.fillText("Tuning", dx - 5, pad.t + 2);
        ctx.textAlign = "left"; ctx.fillStyle = COLORS.accent; ctx.fillText("Held-out", dx + 5, pad.t + 2);
      }
      ctx.fillStyle = COLORS.dim; ctx.textBaseline = "top"; ctx.textAlign = "left"; ctx.fillText(day(t0), pad.l, h - pad.b + 6);
      ctx.textAlign = "right"; ctx.fillText(day(t1), w - pad.r, h - pad.b + 6);
    });
  }

  // ---- strategies, parameters and profiles ----
  function renderStrategySelect() {
    const current = wantedStrategy ?? $("lab-strategy").value;
    $("lab-strategy").replaceChildren(...strategies.map(s => new Option(s.name, s.id)));
    if (strategies.some(s => s.id === current)) $("lab-strategy").value = current;
    wantedStrategy = null;
    renderParams(); renderTune();
    loadProfiles();
    refreshRunParams();
  }
  function renderParams() {
    const fields = (strategy()?.params ?? []).map(p => {
      const wrap = node("div"), input = node("input"), id = "lab-param-" + p.key;
      const label = node("label", p.label); label.htmlFor = id;
      Object.assign(input, { id, type: "number", min: p.min, max: p.max, step: isInt(p) ? 1 : p.step, value: p.default });
      input.dataset.key = p.key;
      input.addEventListener("input", markCustom);
      wrap.append(label, input);
      return wrap;
    });
    $("lab-params").replaceChildren(node("legend", "Strategy parameters"), ...fields);
    $("lab-params").hidden = !fields.length;
  }
  function paramValues() {
    const out = {};
    for (const p of strategy()?.params ?? []) {
      const v = Number($("lab-param-" + p.key)?.value);
      out[p.key] = isInt(p) ? Math.round(v) : v;
    }
    return out;
  }
  function setParams(values) {
    for (const p of strategy()?.params ?? []) {
      const input = $("lab-param-" + p.key);
      if (input && values && p.key in values) input.value = values[p.key];
    }
  }
  function markCustom() {
    const select = $("lab-profile");
    if (select.value === "__custom") return;
    if (![...select.options].some(o => o.value === "__custom")) select.append(new Option("Custom values", "__custom"));
    select.value = "__custom";
  }
  function renderTune() {
    const rows = (strategy()?.params ?? []).map(p => {
      const row = node("div", undefined, "lab-tune-row"), check = node("input"), label = node("label", undefined, "lab-check");
      check.type = "checkbox"; check.checked = true; check.dataset.key = p.key; check.id = "lab-tune-" + p.key;
      label.htmlFor = check.id; label.append(check, document.createTextNode(" " + p.label));
      label.title = `Tick to search for the best ${p.label}. Untick to keep it at the value in the parameter box above.`;
      row.append(label);
      for (const [name, value] of [["min", p.min], ["max", p.max], ["step", p.step]]) {
        const input = node("input");
        Object.assign(input, { type: "number", value, step: "any" });
        input.dataset.field = name; input.setAttribute("aria-label", `${p.label} ${name}`);
        row.append(input);
      }
      check.onchange = () => row.querySelectorAll("input[data-field]").forEach(i => { i.disabled = !check.checked; });
      return row;
    });
    const head = node("div", undefined, "lab-tune-row lab-tune-head");
    for (const [text, tip] of [["Tune", "Tick to search for the best value of this parameter."], ["Min", "Smallest value to try."], ["Max", "Largest value to try."], ["Step", "Gap between the values tried."]]) {
      const cell = node("span", text); cell.title = tip; head.append(cell);
    }
    $("lab-tune").replaceChildren(...(rows.length ? [node("div", "Parameters to tune", "lab-sub"), head, ...rows] : []));
  }
  function tuneRanges() {
    const optimize = {};
    for (const check of $("lab-tune").querySelectorAll("input[type=checkbox]")) {
      if (!check.checked) continue;
      const row = check.closest(".lab-tune-row"), get = f => Number(row.querySelector(`[data-field=${f}]`).value);
      const range = { min: get("min"), max: get("max"), step: get("step") };
      if (![range.min, range.max, range.step].every(Number.isFinite) || range.min > range.max || range.step <= 0)
        throw new Error(`Check the range for ${strategy().params.find(p => p.key === check.dataset.key).label}: min must not exceed max, and step must be above zero.`);
      optimize[check.dataset.key] = range;
    }
    if (!Object.keys(optimize).length) throw new Error("Tick at least one parameter to tune.");
    return optimize;
  }

  async function fetchProfiles(id, force = false) {
    if (!id) return [];
    if (!force && profileCache.has(id)) return profileCache.get(id);
    const { profiles: list } = await api(`/api/lab/profiles?strategy=${encodeURIComponent(id)}`);
    profileCache.set(id, list);
    return list;
  }
  const profileScore = (p, which) => p.metrics?.[which]?.score ?? p.metrics?.[`${which}_score`] ?? null;
  async function loadProfiles(force = false, selectId = null) {
    const id = $("lab-strategy").value;
    try { profiles = await fetchProfiles(id, force); } catch { profiles = []; }
    if ($("lab-strategy").value !== id) return;
    const keep = selectId ?? $("lab-profile").value;
    $("lab-profile").replaceChildren(new Option("Default", ""), ...profiles.map(p => new Option(`${p.name} · ${p.symbol} ${p.interval}`, p.id)));
    $("lab-profile").value = profiles.some(p => p.id === keep) ? keep : "";
    renderProfileList();
  }
  function useProfile(id) {
    const profile = profiles.find(p => p.id === id);
    if (profile) setParams(profile.params);
    else setParams(Object.fromEntries((strategy()?.params ?? []).map(p => [p.key, p.default])));
  }
  function renderProfileList() {
    const list = $("lab-profile-list");
    if (!profiles.length) { list.replaceChildren(node("p", "None yet. Train a strategy and save the best parameters to see them here.", "empty")); return; }
    list.replaceChildren(...profiles.map(p => {
      const row = node("div", undefined, "lab-profile-row"), info = node("div");
      const train = profileScore(p, "train"), held = profileScore(p, "validation");
      info.append(node("strong", p.name),
        node("span", `${p.symbol} · ${p.interval} · tuned on ${p.objective ?? "—"}`, "caption"),
        node("span", `Tuning score ${score(train)} · Held-out score ${score(held)} · ${finite(p.created_at) ? day(p.created_at) : ""}`, "caption"),
        node("span", paramText(p.params), "caption"));
      const actions = node("div", undefined, "lab-actions");
      actions.append(
        button("Use", () => { $("lab-profile").value = p.id; useProfile(p.id); }),
        button("Delete", async () => {
          if (!confirm(`Delete the saved parameter set "${p.name}"?`)) return;
          try { await api(`/api/lab/profiles/${p.id}/delete`, {}); } catch (error) { status(error.message); return; }
          profileCache.delete(p.strategy);
          await loadProfiles(true); refreshRunParams(true);
        }));
      row.append(info, actions);
      return row;
    }));
  }
  async function refreshRunParams(force = false) {
    const select = $("run-params"), id = $("run-strategy").value, keep = select.value;
    try { runProfiles = await fetchProfiles(id, force === true); } catch { runProfiles = []; }
    if ($("run-strategy").value !== id) return;
    select.replaceChildren(new Option("Default", ""), ...runProfiles.map(p => new Option(`${p.name} · ${p.symbol} ${p.interval}`, p.id)));
    select.value = runProfiles.some(p => p.id === keep) ? keep : "";
  }
  const liveParams = () => runProfiles.find(p => p.id === $("run-params").value)?.params;

  // ---- period control: the two most recently edited of start/end/duration win, the server derives the third ----
  const makePeriod = seconds => { const end = nowSeconds(); return { start: end - seconds, end, duration: seconds, recent: ["end", "duration"], ok: false, pending: false, bars: null, error: "", stale: true, seq: 0 }; };
  const current = () => periods[tab];
  const usesWindow = kind => kind !== "auto_train";
  function setDurationField(seconds) {
    const unit = bestUnit(seconds, $("lab-unit").value);
    $("lab-unit").value = unit;
    periodFields.duration.value = +(seconds / UNITS[unit]).toFixed(4);
  }
  function renderPeriod(skip) {
    const p = current();
    if (!p) return;
    if (skip !== "start") periodFields.start.value = isoLocal(p.start);
    if (skip !== "end") periodFields.end.value = isoLocal(p.end);
    if (skip !== "duration") setDurationField(p.duration);
    $("lab-bars").textContent = p.ok && p.bars !== null ? p.bars.toLocaleString("en-US") : "—";
    const note = $("lab-window-note");
    note.className = "bt-status" + (!p.ok && !p.pending && p.error ? " down" : "");
    note.textContent = p.pending ? "Checking…" : p.ok ? `${p.bars.toLocaleString("en-US")} bars of ${labInterval()} candles` : p.error;
    updateSplit(); updateRun();
  }
  function touch(p, name) { p.recent = [name, ...p.recent.filter(n => n !== name)].slice(0, 2); }
  function schedule(p, delay = 200) {
    p.ok = false; p.pending = true; p.error = "";
    clearTimeout(timers[tab]);
    if (p === current()) renderPeriod(p.edited);
    timers[tab] = setTimeout(() => validate(p), delay);
  }
  async function validate(p) {
    const id = ++p.seq, sent = {};
    for (const name of p.recent) sent[name] = p[name];
    p.stale = false;
    try {
      const w = await api("/api/lab/window", { interval: labInterval(), pool: periods.auto_backtest === p, ...sent });
      if (id !== p.seq) return;
      const active = periodFields[p.edited] && document.activeElement === periodFields[p.edited];
      const kept = p.edited && active && p.edited in sent && Math.abs(w[p.edited] - sent[p.edited]) < 60 ? p.edited : undefined;
      for (const name of ["start", "end", "duration"]) if (name !== kept) p[name] = w[name];
      Object.assign(p, { bars: w.bars, ok: true, pending: false, error: "" });
    } catch (error) {
      if (id !== p.seq) return;
      Object.assign(p, { ok: false, pending: false, error: error.message });
    }
    if (p === current()) renderPeriod(p.edited && document.activeElement === periodFields[p.edited] ? p.edited : undefined);
  }
  function editPeriod(name) {
    const p = current();
    if (!p) return;
    const value = name === "duration" ? Number(periodFields.duration.value) * UNITS[$("lab-unit").value] : parseLocal(periodFields[name].value);
    p.edited = name;
    if (!(value > 0)) {
      p.ok = false; p.pending = false; p.seq++;
      p.error = name === "duration" ? "Enter a duration longer than zero." : "Enter a full date and time.";
      clearTimeout(timers[tab]);
      renderPeriod(name);
      return;
    }
    p[name] = value; touch(p, name);
    if (name === "duration") p.recent = ["duration", "end"];  // a longer duration reaches further back from the end date
    schedule(p);
  }
  for (const name of ["start", "end", "duration"]) periodFields[name].addEventListener("input", () => editPeriod(name));
  $("lab-unit").onchange = () => editPeriod("duration");
  $("lab-presets").onclick = event => {
    const seconds = Number(event.target.dataset?.preset), p = current();
    if (!seconds || !p) return;
    Object.assign(p, { duration: seconds, end: nowSeconds(), edited: undefined });
    p.recent = ["end", "duration"]; p.start = p.end - seconds;
    renderPeriod(); schedule(p, 0);
  };
  function setWindow(kind, start, end) {
    const p = periods[kind] ??= makePeriod(7 * 86400);
    Object.assign(p, { start, end, duration: end - start, recent: ["start", "end"], edited: undefined, stale: false });
    clearTimeout(timers[kind]);
    return p;
  }
  function revalidateAll() {
    for (const p of Object.values(periods)) { p.ok = false; p.stale = true; p.seq++; }
    const p = current();
    if (p && usesWindow(tab)) schedule(p, 0);
  }

  // ---- tab-specific fields ----
  function secondsFrom(valueId, unitId, label) {
    const v = Number($(valueId).value) * UNITS[$(unitId).value];
    if (!(v > 0)) throw new Error(`Enter a ${label} longer than zero.`);
    return Math.round(v);
  }
  function updateSplit() {
    const p = periods.train, split = Number($("lab-split").value);
    $("lab-split-out").textContent = `${split}%`;
    if (!p || !p.ok) { $("lab-split-note").textContent = ""; return; }
    const cut = Math.round(p.start + (p.end - p.start) * split / 100);
    $("lab-split-note").textContent = `Tune on ${rangeText({ start: p.start, end: cut })}. Check on ${rangeText({ start: cut, end: p.end })}.`;
  }
  $("lab-split").oninput = updateSplit;
  function updateRun() {
    const valid = usesWindow(tab) ? current()?.ok : true;
    $("lab-run").disabled = Boolean(job) || running || !valid || !strategy();
    $("lab-run").textContent = TABS[tab].run;
  }
  function switchTab(next) {
    if (!TABS[next]) return;
    tab = next;
    document.querySelectorAll("#lab-tabs [data-tab]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === next)));
    $("lab-heading").textContent = TABS[next].heading;
    $("lab-period-title").textContent = TABS[next].period;
    $("lab-period").hidden = !usesWindow(next);
    $("lab-auto-bt").hidden = next !== "auto_backtest";
    $("lab-train").hidden = next !== "train";
    $("lab-advanced").hidden = next !== "train";
    $("lab-auto-train").hidden = next !== "auto_train";
    $("lab-goal-wrap").hidden = next !== "train" && next !== "auto_train";
    status();
    if (usesWindow(next)) {
      const fresh = !periods[next];
      periods[next] ??= makePeriod(next === "auto_backtest" ? 90 * 86400 : next === "train" ? 30 * 86400 : 7 * 86400);
      renderPeriod();
      if ((fresh || periods[next].stale) && !$("backtest").hidden) schedule(periods[next], 0);
    }
    updateRun(); updatePanes();
  }
  $("lab-tabs").onclick = event => { const t = event.target.dataset?.tab; if (t && t !== tab) switchTab(t); };
  $("lab-strategy").onchange = () => { renderParams(); renderTune(); loadProfiles(); };
  $("lab-profile").onchange = () => { if ($("lab-profile").value !== "__custom") useProfile($("lab-profile").value); };
  $("lab-interval").onchange = () => { $("lab-custom").hidden = $("lab-interval").value !== "custom"; revalidateAll(); };
  $("lab-custom-n").addEventListener("input", revalidateAll);
  $("lab-custom-unit").onchange = revalidateAll;
  $("run-strategy").addEventListener("change", () => refreshRunParams());

  function updatePanes() {
    $("bt-output").hidden = !(tab === "backtest" && results.backtest);
    for (const kind of ["auto_backtest", "train", "auto_train"]) $("lab-pane-" + kind).hidden = !(tab === kind && results[kind]);
    $("lab-empty").hidden = Boolean(results[tab]);
    $("lab-empty").textContent = TABS[tab].empty;
    if (tab === "backtest") { priceChart?.invalidate(); equityChart?.invalidate(); }
  }

  // ---- running jobs ----
  function commonBody() {
    const capital = Number($("lab-capital").value);
    if (!(capital >= 100)) throw new Error("Capital must be at least $100.");
    const fee = Number($("lab-fee").value), slip = Number($("lab-slip").value);
    if (!(fee >= 0) || !(slip >= 0)) throw new Error("Commission and slippage cannot be negative.");
    return { strategy: $("lab-strategy").value, symbol: $("lab-symbol").value, interval: labInterval(),
      params: paramValues(), capital, commission_bps: fee, slippage_bps: slip };
  }
  const optionalSeed = id => $(id).value.trim() === "" ? {} : { seed: Math.trunc(Number($(id).value)) };
  function integerField(id, low, high, label) {
    const v = Number($(id).value);
    if (!Number.isInteger(v) || v < low || v > high) throw new Error(`${label} must be a whole number from ${low} to ${high}.`);
    return v;
  }
  function buildRequest(kind) {
    const body = commonBody(), p = periods[kind];
    if (kind === "backtest") return { kind, ...body, start: p.start, end: p.end };
    if (kind === "auto_backtest") {
      return { kind, ...body, slice_duration: secondsFrom("lab-slice", "lab-slice-unit", "slice duration"),
        iterations: integerField("lab-ab-iter", 1, 1000000, "Iterations"), pool_start: p.start, pool_end: p.end, ...optionalSeed("lab-ab-seed") };
    }
    if (kind === "train") {
      return { kind, ...body, window: { start: p.start, end: p.end }, split: Number($("lab-split").value) / 100, optimize: tuneRanges(),
        objective: $("lab-goal").value, method: $("lab-method").value, iterations: integerField("lab-tr-iter", 1, 1000000, "Iterations"),
        min_trades: integerField("lab-mintrades", 0, 100000, "Minimum trades"), top_k: integerField("lab-topk", 1, 50, "Top results to keep"), ...optionalSeed("lab-tr-seed") };
    }
    const request = { kind, ...body, duration: secondsFrom("lab-at-duration", "lab-at-unit", "duration"), objective: $("lab-goal").value, save_if_passes: $("lab-at-save").checked };
    if ($("lab-at-end").value) {
      const end = parseLocal($("lab-at-end").value);
      if (!(end > 0)) throw new Error("Enter a full end date and time, or clear the field.");
      request.end = end;
    }
    return request;
  }
  async function run() {
    if (job || running) return;
    const kind = tab;
    let request;
    try { request = buildRequest(kind); } catch (error) { status(error.message); return; }
    running = true; updateRun(); status();
    try {
      const { job: id } = await api("/api/lab/run", request);
      job = { id, kind, timer: 0, cancelling: false };
      metaByKind[kind] = { strategy: request.strategy, symbol: request.symbol, interval: request.interval, params: request.params, saveRequested: Boolean(request.save_if_passes) };
      showJob({ status: "queued", progress: { done: 0, total: 0 } });
      poll();
    } catch (error) { status(error.message); }
    running = false; updateRun();
  }
  function showJob(state) {
    const panel = $("lab-job");
    panel.hidden = !job;
    if (!job) return;
    const { done = 0, total = 0, note = "" } = state.progress ?? {};
    $("lab-job-title").textContent = `${TABS[job.kind].heading}: ${state.status === "queued" ? "waiting to start" : job.cancelling ? "cancelling" : "running"}`;
    $("lab-bar-fill").style.width = total ? Math.min(100, 100 * done / total) + "%" : "0%";
    $("lab-job-text").textContent = total ? `${note ? note + " · " : ""}${done.toLocaleString("en-US")} of ${total.toLocaleString("en-US")}` : (note || "Starting…");
    $("lab-cancel").disabled = job.cancelling;
  }
  async function poll() {
    const mine = job;
    if (!mine) return;
    clearTimeout(mine.timer);
    try {
      const state = await api(`/api/lab/jobs/${mine.id}`);
      if (job !== mine) return;
      if (state.status === "queued" || state.status === "running") {
        showJob(state);
        if (!$("backtest").hidden) mine.timer = setTimeout(poll, 400);
        return;
      }
      finish(mine, state);
    } catch (error) {
      if (job === mine) finish(mine, { status: "error", error: error.message });
    }
  }
  function finish(mine, state) {
    job = null;
    showJob(state); updateRun();
    if (state.status === "done" && state.result) {
      results[mine.kind] = state.result;
      renderResult(mine.kind, state.result);
      status();
    } else if (state.status === "cancelled") status("The run was cancelled.");
    else status(state.error || "The run failed.");
    updatePanes();
  }
  $("lab-cancel").onclick = async () => {
    if (!job || job.cancelling) return;
    job.cancelling = true; showJob({ status: "running", progress: {} });
    try { await api(`/api/lab/jobs/${job.id}/cancel`, {}); } catch (error) { status(error.message); }
  };
  $("lab-form").onsubmit = event => { event.preventDefault(); run(); };

  // ---- results ----
  function renderResult(kind, result) {
    if (kind === "backtest") renderBacktest(result);
    else if (kind === "auto_backtest") renderAuto(result);
    else renderTrain(kind, result);
  }
  function renderBacktest(result) {
    const m = result.metrics;
    $("bt-metrics").replaceChildren(...tiles([
      ["Strategy return", pct(m.total_return), tone(m.total_return)],
      ["Buy and hold", pct(m.buy_hold_return), tone(m.buy_hold_return)],
      ["Final equity", money(m.final_equity)],
      ["Max drawdown", pct(m.max_drawdown, false), m.max_drawdown < -0.2 ? "down" : ""],
      ["Sharpe (annualised)", num(m.sharpe)],
      ["Trades", String(m.trades)],
      ["Win rate", m.trades ? (m.win_rate * 100).toFixed(0) + "%" : "—"],
      ["Profit factor", m.profit_factor === null ? (m.trades ? "∞" : "—") : num(m.profit_factor)],
      ["Average trade", money(m.avg_trade), tone(m.avg_trade)]]).children);
    $("bt-output").hidden = false;
    if (!priceChart) {
      priceChart = new ChartView($("bt-chart"), { storeKey: "backtest" });
      mountToolbar(priceChart, $("bt-toolbar"));
      equityChart = new ChartView($("bt-equity"), { type: "area", indicators: [] });
    }
    const key = `${result.symbol}|${result.interval}|${performance.now()}`, step = candleSeconds(result.interval);
    priceChart.setData(result.bars, { key, step, markers: result.markers, fit: true, title: `${result.symbol} · ${result.interval}` });
    equityChart.setData(result.equity.map(p => ({ time: p.time, open: p.equity, high: p.equity, low: p.equity, close: p.equity, volume: 0 })),
      { key, step, title: "Equity", showVolume: false, fit: true, priceFormat: v => v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) });
    $("bt-trades").replaceChildren(makeTable([["Entered"], ["Exited"], ["Quantity", true], ["Entry", true], ["Exit", true], ["P&L", true], ["Return", true]],
      result.trades.map(t => [when(t.entry_time), t.open ? "Open at end" : when(t.exit_time), Number(t.quantity.toPrecision(6)).toString(),
        money(t.entry_price), t.exit_price === null ? "—" : money(t.exit_price),
        node("span", money(t.pnl), t.pnl >= 0 ? "up" : "down"), node("span", pct(t.return), t.return >= 0 ? "up" : "down")]),
      "This strategy did not trade over the period."));
    updatePanes();
  }

  async function openSlice(slice) {
    const p = setWindow("backtest", slice.start, slice.end);
    switchTab("backtest");
    p.ok = false; p.pending = true; renderPeriod();
    await validate(p);
    if (p.ok) run(); else status(p.error);
  }
  function renderAuto(result) {
    const s = result.summary, pane = $("lab-pane-auto_backtest");
    const hist = canvasBox("Histogram of slice returns"), overlay = canvasBox("Equity curves of every slice");
    const slices = result.slices ?? [];
    pane.replaceChildren(
      node("p", `${s.slices} random slices of ${durationText(result.slice_seconds)} from ${rangeText(result.pool)} · seed ${result.seed ?? "—"}`, "lab-caption"),
      tiles([
        ["Profitable slices", wholePct(s.profitable_pct), s.profitable_pct >= 50 ? "up" : "down"],
        ["Median return", pct(s.median_return), tone(s.median_return)],
        ["Mean return", pct(s.mean_return), tone(s.mean_return)],
        ["Worst slice", pct(s.worst_return), tone(s.worst_return)],
        ["Best slice", pct(s.best_return), tone(s.best_return)],
        ["Worst drawdown", pct(s.worst_drawdown, false), s.worst_drawdown < -0.2 ? "down" : ""],
        ["Median drawdown", pct(s.median_drawdown, false)],
        ["Median Sharpe", num(s.median_sharpe)],
        ["Beats buy and hold", wholePct(s.beats_buy_hold_pct)],
        ["Median trades", finite(s.median_trades) ? String(+s.median_trades.toFixed(1)) : "—"]]),
      panelWith("Slice returns: how many slices ended in each return range", hist),
      panelWith("Every slice's equity, scaled to start at 1.0 (dashed line)", overlay),
      heading("Slices", "Click a slice to run it on the Backtest tab"),
      makeTable([["Start"], ["End"], ["Return", true], ["Max drawdown", true], ["Trades", true], ["Vs buy and hold", true]],
        slices.map(slice => {
          const m = slice.metrics ?? {}, diff = finite(m.total_return) && finite(m.buy_hold_return) ? m.total_return - m.buy_hold_return : null;
          return { cells: [stamp(slice.start), stamp(slice.end), node("span", pct(m.total_return), tone(m.total_return)), pct(m.max_drawdown, false),
            String(slice.trades ?? m.trades ?? "—"), node("span", pct(diff), tone(diff))], onclick: () => openSlice(slice) };
        }), "No slices were produced."));
    drawHistogram(hist, result.histogram); drawOverlay(overlay, slices);
  }

  function verdictBanner(verdict) {
    const [title, plain] = VERDICTS[verdict?.verdict] ?? VERDICTS.inconclusive;
    const banner = node("section", undefined, `lab-verdict v-${VERDICTS[verdict?.verdict] ? verdict.verdict : "inconclusive"}`);
    banner.setAttribute("role", "status");
    banner.append(node("strong", title), node("span", plain, "lab-verdict-note"));
    const reasons = node("ul");
    for (const r of verdict?.reasons ?? []) reasons.append(node("li", r));
    if (reasons.children.length) banner.append(reasons);
    return banner;
  }
  function renderTrain(kind, result) {
    const pane = $("lab-pane-" + kind), meta = metaByKind[kind] ?? {}, best = result.best ?? result.leaderboard?.[0];
    const held = "held lab-held";
    const board = makeTable(
      [["Rank", true], ["Parameters"], ["Tuning score", true], ["Tuning return", true], ["Held-out score", true, held], ["Held-out return", true, held], ["Degradation", true, held], ["Verdict", false, held]],
      (result.leaderboard ?? []).map(row => [String(row.rank), paramText(row.params), score(row.train?.score), node("span", pct(row.train?.metrics?.total_return), tone(row.train?.metrics?.total_return)),
        score(row.validation?.score), node("span", pct(row.validation?.metrics?.total_return), tone(row.validation?.metrics?.total_return)),
        finite(row.degradation) ? num(row.degradation) : "—", VERDICTS[row.verdict]?.[0] ?? row.verdict ?? "—"]),
      "No parameter set made the minimum number of trades.");
    const parts = [
      verdictBanner(result.verdict),
      node("p", `Tuning period ${rangeText(result.train_window)} · Held-out period ${rangeText(result.validation_window)} · ${result.evaluated?.toLocaleString("en-US") ?? "?"} parameter sets tried by ${result.method} search · goal ${result.objective} · seed ${result.seed ?? "—"}`, "lab-caption")];
    if (kind === "auto_train") {
      const line = node("p", undefined, "lab-saved panel");
      if (result.saved_profile_id) {
        profileCache.delete(meta.strategy);  // the server saved it, so the open page has to reload its lists
        if ($("lab-strategy").value === meta.strategy) loadProfiles(true);
        if ($("run-strategy").value === meta.strategy) refreshRunParams(true);
        line.append(node("span", "The best parameters held up and were saved as a profile. "), button("Open it", () => openProfile(result.saved_profile_id, meta.strategy)));
      } else line.append(node("span", meta.saveRequested ? "Not saved: the best parameters did not hold up on the held-out period." : "Nothing was saved. Tick the save option to keep the best parameters automatically."));
      parts.push(line);
    }
    parts.push(heading("Leaderboard", "Ranking uses the tuning period only. The shaded columns are the held-out check the tuning never saw."), board);
    const neighbours = result.sensitivity?.neighbours ?? [];
    if (result.sensitivity) {
      const s = result.sensitivity;
      parts.push(heading("Sensitivity", "Does a small nudge to each parameter wreck the score?"),
        node("p", `${s.label ?? "—"}${finite(s.stability) ? ` · stability ${(s.stability * 100).toFixed(0)}%` : ""} · best tuning score ${score(s.best_score)}`, "lab-caption"),
        makeTable([["Parameter"], ["Nudge"], ["Value", true], ["Score", true], ["Change", true]],
          neighbours.map(n => {
            const diff = finite(n.score) && finite(s.best_score) ? n.score - s.best_score : null;
            return [n.param, n.direction < 0 ? "lower" : "higher", String(Number(Number(n.value).toPrecision(6))), score(n.score), node("span", diff === null ? "—" : num(diff), tone(diff))];
          }), "No neighbouring values were tested."));
    }
    const canvas = canvasBox("Equity of the best parameters, tuning then held-out");
    parts.push(panelWith("Equity of the best parameters: tuning period, then held-out period", canvas, best ? paramText(best.params) : ""));
    const actions = node("div", undefined, "lab-actions panel lab-save");
    if (best) {
      const saveBox = node("span", undefined, "lab-inline lab-name"), name = node("input");
      name.type = "text"; name.maxLength = 60; name.placeholder = "Name this parameter set"; name.setAttribute("aria-label", "Profile name");
      saveBox.hidden = true;
      const note = node("span", "", "caption");
      const save = button("Save", async () => {
        const title = name.value.trim();
        if (!title) { note.textContent = "Give it a name first."; return; }
        try {
          await api("/api/lab/profiles", { strategy: meta.strategy, name: title, params: best.params, symbol: meta.symbol, interval: meta.interval, window: result.window,
            metrics: { train: { score: best.train?.score, total_return: best.train?.metrics?.total_return }, validation: { score: best.validation?.score, total_return: best.validation?.metrics?.total_return },
              degradation: best.degradation, verdict: best.verdict }, objective: result.objective });
          note.textContent = "Saved. Find it under Saved parameter sets.";
          saveBox.hidden = true; toggle.disabled = true;
          profileCache.delete(meta.strategy);
          if ($("lab-strategy").value === meta.strategy) await loadProfiles(true);
          if ($("run-strategy").value === meta.strategy) refreshRunParams(true);
        } catch (error) { note.textContent = error.message; }
      });
      saveBox.append(name, save);
      const toggle = button("Save as profile", () => { saveBox.hidden = !saveBox.hidden; if (!saveBox.hidden) name.focus(); }, "outline");
      toggle.title = "Keep these parameters under a name so you can reuse them in the lab or run them live on paper.";
      const apply = button("Backtest these parameters", () => backtestParams(best.params, result.window), "outline");
      actions.append(toggle, saveBox, apply, note);
    }
    parts.push(actions);
    pane.replaceChildren(...parts);
    drawSplitEquity(canvas, result.equity);
  }
  async function backtestParams(params, window) {
    switchTab("backtest");
    setParams(params); markCustom();
    const p = setWindow("backtest", window.start, window.end);
    p.ok = false; p.pending = true; renderPeriod();
    await validate(p);
    if (p.ok) run(); else status(p.error);
  }
  async function openProfile(id, strategyId) {
    if (strategyId && $("lab-strategy").value !== strategyId) {
      $("lab-strategy").value = strategyId; renderParams(); renderTune();
    }
    profileCache.delete($("lab-strategy").value);
    await loadProfiles(true, id);
    useProfile(id);
    $("lab-profile-list").scrollIntoView?.({ block: "nearest" });
  }

  window.addEventListener("strategies-changed", event => { strategies = event.detail ?? []; renderStrategySelect(); updateRun(); });
  periods.backtest = makePeriod(7 * 86400);
  switchTab("backtest");

  return {
    setSymbols(options) {
      $("lab-symbol").replaceChildren(...options.map(([value, text]) => new Option(text, value)));
      $("lab-symbol").value = options.some(o => o[0] === "NVDA") ? "NVDA" : options[0]?.[0] ?? "";
    },
    useStrategy(id) {
      wantedStrategy = id;
      if (strategies.some(s => s.id === id)) { $("lab-strategy").value = id; renderParams(); renderTune(); loadProfiles(); wantedStrategy = null; }
    },
    liveParams,
    show() {
      if (job) poll();
      const p = current();
      if (p && usesWindow(tab) && (p.stale || (!p.ok && !p.pending && !p.error))) schedule(p, 0);
      updatePanes();
    },
    hide() { if (job) clearTimeout(job.timer); },
  };
}
