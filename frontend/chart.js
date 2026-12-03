import { INDICATORS, compute } from "./indicators.js";

// An interactive canvas chart: wheel zoom, drag pan, price-axis scaling, crosshair, indicators,
// drawing tools and trade markers. One ChartView owns one <canvas>.

const THEMES = {
  light: { bg: "#ffffff", text: "#787b86", strong: "#131722", grid: "#f0f3fa", axis: "#e0e3eb", up: "#089981", down: "#f23645",
    crosshair: "#9598a1", tag: "#131722", tagText: "#fff", volUp: "rgba(8,153,129,.3)", volDown: "rgba(242,54,69,.3)",
    line: "#2962ff", draw: "#f57c00", panel: "rgba(255,255,255,.7)" },
  dark: { bg: "#131722", text: "#787b86", strong: "#d1d4dc", grid: "#1f2432", axis: "#2a2e39", up: "#26a69a", down: "#ef5350",
    crosshair: "#787b86", tag: "#363a45", tagText: "#fff", volUp: "rgba(38,166,154,.32)", volDown: "rgba(239,83,80,.32)",
    line: "#4c8dff", draw: "#f5a623", panel: "rgba(19,23,34,.7)" },
};
// One source of truth for the colour theme: the app stores it in localStorage and on <html data-theme>.
export function appTheme() {
  let name = document.documentElement.dataset.theme;
  if (name !== "light" && name !== "dark") {
    try { name = localStorage.getItem("vb.theme"); } catch { name = null; }
  }
  return name === "light" ? "light" : "dark";
}
document.documentElement.dataset.theme = appTheme();
const PALETTE = ["#2962ff", "#ff9800", "#e91e63", "#9c27b0", "#00bcd4", "#8bc34a"];
const SANS = '-apple-system, BlinkMacSystemFont, "Trebuchet MS", Roboto, Ubuntu, sans-serif';
const FONT = `11px ${SANS}`;
const LEGEND_FONT = `12px ${SANS}`;
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const usd = v => (v < 0 ? "−$" : "$") + compact.format(Math.abs(v));
const TIME_STEPS = [60, 300, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400, 172800, 604800, 2592000, 7776000, 31536000];
const dateTime = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" });
const dateOnly = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
const monthYear = new Intl.DateTimeFormat("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function niceStep(raw) {
  const power = 10 ** Math.floor(Math.log10(raw)), f = raw / power;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * power;
}
function distanceToSegment(px, py, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay, len = dx * dx + dy * dy;
  const t = len ? clamp(((px - ax) * dx + (py - ay) * dy) / len, 0, 1) : 0;
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}
function heikinAshi(bars) {
  let previous = null;
  return bars.map(bar => {
    const close = (bar.open + bar.high + bar.low + bar.close) / 4;
    const open = previous ? (previous.open + previous.close) / 2 : (bar.open + bar.close) / 2;
    return (previous = { ...bar, open, close, high: Math.max(bar.high, open, close), low: Math.min(bar.low, open, close) });
  });
}

export class ChartView {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    canvas.chart = this;  // handy for debugging in the console
    this.options = options;
    this.storeKey = options.storeKey ? `vb.chart.${options.storeKey}` : null;
    const saved = this.storeKey ? JSON.parse(localStorage.getItem(this.storeKey) || "null") : null;
    this.type = saved?.type ?? options.type ?? "candles";
    this.themeName = appTheme();
    this.indicatorList = saved?.indicators ?? options.indicators ?? [{ id: "volume", uid: 1, params: {} }];
    for (const item of this.indicatorList) {  // settings saved before an indicator gained a parameter get its default
      for (const spec of INDICATORS[item.id]?.params ?? []) if (!(spec.key in item.params)) item.params[spec.key] = spec.value;
    }
    this.nextUid = Math.max(1, ...this.indicatorList.map(i => i.uid)) + 1;
    this.tool = "cursor";
    this.bars = []; this.markers = []; this.markerAt = new Map();
    this.step = 60; this.barWidth = 9; this.rightOffset = 8;
    this.manual = null;  // fixed price range after the user scales the axis
    this.exits = {}; this.frozen = null;  // take-profit and stop-loss prices; frozen scale while one is dragged
    this.levels = []; this.levelNote = "";  // outside price levels; never part of the auto scale
    this.optionData = null; this.wallBands = [];  // the option levels behind the walls indicator, and where its bands were drawn
    this.buttons = []; this.axisTags = []; this.exitLines = [];  // rebuilt on every draw, used for hit testing
    this.pointer = null; this.drag = null; this.pending = null; this.measure = null; this.selected = null;
    this.drawings = []; this.drawingsKey = null; this.seriesKey = null; this.series = [];
    this.title = ""; this.position = null; this.priceFormat = v => v.toFixed(2);
    canvas.tabIndex = 0;
    canvas.setAttribute("role", "img");
    canvas.style.touchAction = "none";
    this.bind();
    window.addEventListener("vb-themechange", event => { if (canvas.isConnected) this.setTheme(event.detail); });
    new ResizeObserver(() => this.invalidate()).observe(canvas);
    this.setType(this.type, false);
  }

  get theme() { return THEMES[this.themeName]; }

  /* ---------- public API ---------- */
  setData(bars, { key = "", step, markers = [], position = null, title = "", drawingsKey = null, priceFormat, showVolume, fit = false, exits = null } = {}) {
    const fresh = key !== this.seriesKey;
    this.bars = bars;
    this.step = step || (bars.length > 1 ? bars[1].time - bars[0].time : 60);
    this.title = title; this.position = position; this.loadingText = null;
    if (this.drag?.kind !== "exit") this.exits = position && exits ? { ...exits } : {};
    if (priceFormat) this.priceFormat = priceFormat;
    if (showVolume === false) this.hideVolume = true; else if (showVolume === true) this.hideVolume = false;
    this.markers = markers;
    this.indexMarkers();
    this.display = this.type === "heikin" ? heikinAshi(bars) : bars;
    this.recompute();
    if (fresh) {
      this.seriesKey = key;
      this.fit = fit; this.barWidth = this.defaultBarWidth();
      this.rightOffset = 8; this.manual = null; this.measure = null; this.pending = null; this.selected = null;
    }
    if (drawingsKey !== this.drawingsKey) {
      this.drawingsKey = drawingsKey;
      this.drawings = drawingsKey ? JSON.parse(localStorage.getItem(`vb.drawings.${drawingsKey}`) || "[]") : [];
    }
    this.invalidate();
    this.wantOlder();
  }
  setType(type, redraw = true) {
    this.type = type;
    this.display = type === "heikin" ? heikinAshi(this.bars) : this.bars;
    this.persist(); if (redraw) this.invalidate();
  }
  // Shown over the chart until the next setData, so a slow switch never looks like a dead button.
  setLoading(text) { this.loadingText = text; this.invalidate(); }
  setTheme(name) { if (!THEMES[name]) return; this.themeName = name; this.invalidate(); }
  setTool(tool) {
    this.tool = tool; this.pending = null; this.measure = null;
    this.canvas.style.cursor = tool === "cursor" ? "" : "crosshair";
    this.options.onTool?.(tool); this.invalidate();
  }
  addIndicator(id) {
    const params = Object.fromEntries(INDICATORS[id].params.map(p => [p.key, p.value]));
    if (id === "volume") { if (this.indicatorList.some(i => i.id === "volume")) return; }
    this.indicatorList.push({ id, uid: this.nextUid++, params });
    this.afterIndicators();
  }
  updateIndicator(uid, key, value) {
    const item = this.indicatorList.find(i => i.uid === uid), spec = INDICATORS[item.id].params.find(p => p.key === key);
    if (!Number.isFinite(value)) return;
    item.params[key] = clamp(value, spec.min, spec.max);
    this.afterIndicators();
  }
  removeIndicator(uid) {
    this.indicatorList = this.indicatorList.filter(i => i.uid !== uid);
    this.afterIndicators();
  }
  afterIndicators() { this.recompute(); this.persist(); this.options.onIndicators?.(); this.invalidate(); }
  clearDrawings() { this.drawings = []; this.selected = null; this.saveDrawings(); this.invalidate(); }
  resetView() { this.rightOffset = 8; this.manual = null; this.barWidth = this.defaultBarWidth(); this.invalidate(); }
  // Zoom so roughly `bars` candles fill the width, ending at the newest one.
  showLast(bars) {
    const count = Math.max(2, Math.min(bars, this.bars.length || 2));
    this.rightOffset = 8; this.manual = null;
    const room = this.plotRight || this.width() - 60;
    this.barWidth = clamp(room / (count + this.rightOffset), 0.3, 48);
    this.clampOffset(); this.invalidate();
  }
  // Live charts open on the latest ~90 bars. Fitted charts (backtests) show the whole series.
  defaultBarWidth() {
    const n = Math.max(this.bars.length, 1);
    return this.fit ? clamp((this.width() - 80) / (n + 8), 0.3, 14) : clamp(Math.floor(this.width() / Math.min(n, 90)), 4, 14);
  }

  /* ---------- state helpers ---------- */
  persist() {
    if (this.storeKey) localStorage.setItem(this.storeKey, JSON.stringify({ type: this.type, indicators: this.indicatorList }));
  }
  saveDrawings() {
    if (this.drawingsKey) localStorage.setItem(`vb.drawings.${this.drawingsKey}`, JSON.stringify(this.drawings));
  }
  width() { return this.canvas.getBoundingClientRect().width || 600; }
  recompute() {
    this.series = this.indicatorList.filter(i => i.id !== "volume").map((item, n) => ({
      ...item, spec: INDICATORS[item.id], color: PALETTE[n % PALETTE.length], ...compute(item.id, this.bars, item.params) }));
  }
  get showVolume() { return !this.hideVolume && this.indicatorList.some(i => i.id === "volume"); }
  indexMarkers() {
    this.markerAt = new Map();
    const bars = this.bars;
    for (const marker of this.markers) {
      let lo = 0, hi = bars.length;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (bars[mid].time <= marker.time) lo = mid + 1; else hi = mid; }
      const index = lo - 1;
      if (index < 0 || marker.time >= bars[index].time + this.step) continue;
      if (!this.markerAt.has(index)) this.markerAt.set(index, []);
      this.markerAt.get(index).push(marker);
    }
  }

  /* ---------- coordinates ---------- */
  idxToX(i) { return this.plotRight - (this.bars.length - 1 - i + this.rightOffset + 0.5) * this.barWidth; }
  xToIdx(x) { return this.bars.length - 1 + this.rightOffset + 0.5 - (this.plotRight - x) / this.barWidth; }
  timeToIdx(t) { return (t - this.bars[0].time) / this.step; }
  idxToTime(i) { return this.bars[0].time + i * this.step; }
  clampOffset() {
    const n = this.bars.length;
    this.rightOffset = clamp(this.rightOffset, 3 - n, this.plotRight / this.barWidth - 3.5);
    this.wantOlder();
  }
  // Asks for earlier candles whenever the left edge of the view runs past the first one, so the plot stays filled.
  wantOlder() {
    if (this.bars.length && this.options.onNeedOlder && this.xToIdx(0) < 12) this.options.onNeedOlder(this.bars[0].time);
  }
  priceToY(pane, v) { return pane.top + (pane.max - v) / (pane.max - pane.min) * (pane.bottom - pane.top); }
  yToPrice(pane, y) { return pane.max - (y - pane.top) / (pane.bottom - pane.top) * (pane.max - pane.min); }

  /* ---------- interaction ---------- */
  bind() {
    const c = this.canvas;
    const local = e => { const r = c.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
    c.addEventListener("pointermove", e => {
      const p = local(e);
      this.pointer = p;
      if (this.drag) this.dragTo(p);
      else if (this.pending) this.pending.p2 = this.snap(p);
      else this.hover(p);
      if (this.measure?.live) this.measure.p2 = this.snap(p, false);
      this.invalidate();
    });
    c.addEventListener("pointerleave", () => { if (!this.drag) { this.pointer = null; this.invalidate(); } });
    c.addEventListener("pointerdown", e => {
      if (e.button !== 0 || !this.bars.length) return;
      c.focus({ preventScroll: true });
      c.setPointerCapture(e.pointerId);
      const p = local(e), region = this.regionAt(p);
      this.pointer = p;
      if (region === "axis") {
        const pane = this.paneAt(p.y) || this.panes[0];
        if (pane === this.panes[0]) this.drag = { kind: "scale", y: p.y, min: pane.min, max: pane.max, pane };
        return;
      }
      if (region === "corner") { this.resetView(); return; }
      if (region !== "plot") return;
      const button = this.buttonAt(p);
      if (button) return this.press(button);
      const line = this.tool === "cursor" && this.exitLines.find(l => Math.abs(p.y - l.y) < 6);
      if (line) return this.startExitDrag(line.which);
      if (this.tool === "cursor") {
        this.selected = this.hitDrawing(p);
        this.drag = { kind: "pan", x: p.x, y: p.y, offset: this.rightOffset, moved: false, min: this.panes[0].min, max: this.panes[0].max };
        this.invalidate(); return;
      }
      const point = this.snap(p, this.tool !== "measure");
      if (this.tool === "hline") { this.addDrawing({ type: "hline", p1: point }); return; }
      if (this.tool === "measure") { this.measure = { p1: point, p2: point, live: true }; return; }
      if (this.pending) { this.finishPending(point); return; }
      this.pending = { type: "trend", p1: point, p2: point, start: p };
    });
    c.addEventListener("pointerup", e => {
      const p = local(e);
      if (this.drag) {
        const finished = this.drag;
        this.drag = null; c.style.cursor = "";
        if (finished.kind === "exit") { this.frozen = null; this.commitExits(); }
      }
      if (this.measure?.live) this.measure.live = false;
      if (this.pending && Math.hypot(p.x - this.pending.start.x, p.y - this.pending.start.y) > 8) this.finishPending(this.snap(p));
      this.invalidate();
    });
    c.addEventListener("dblclick", e => {
      const p = local(e), region = this.regionAt(p);
      if (region === "axis" && this.tool === "cursor") this.manual = null;
      else if (region !== "axis") this.resetView();
      this.invalidate();
    });
    c.addEventListener("wheel", e => {
      if (!this.bars.length) return;
      e.preventDefault();
      const p = local(e), region = this.regionAt(p);
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) { this.rightOffset -= e.deltaX / this.barWidth / 2; this.clampOffset(); }
      else if (region === "axis") this.zoomPrice(Math.exp(e.deltaY * 0.0015));  // scroll up narrows the range: zoom in
      else this.zoomTime(Math.exp(-e.deltaY * 0.0015), p.x);
      this.invalidate();
    }, { passive: false });
    c.addEventListener("keydown", e => {
      const n = this.bars.length;
      if (!n) return;
      const pan = d => { this.rightOffset += d; this.clampOffset(); };
      const actions = {
        ArrowLeft: () => pan(e.shiftKey ? 10 : 1), ArrowRight: () => pan(e.shiftKey ? -10 : -1),
        "+": () => this.zoomTime(1.15, this.plotRight / 2), "=": () => this.zoomTime(1.15, this.plotRight / 2),
        "-": () => this.zoomTime(1 / 1.15, this.plotRight / 2), Home: () => { this.rightOffset = 3 - n; this.clampOffset(); },
        End: () => { this.rightOffset = 8; },
        Escape: () => { this.pending = null; this.measure = null; this.selected = null; this.setTool("cursor"); },
        Delete: () => this.deleteSelected(), Backspace: () => this.deleteSelected(),
      };
      if (!actions[e.key]) return;
      e.preventDefault(); actions[e.key](); this.invalidate();
    });
  }
  buttonAt(p) {
    return this.buttons.find(b => p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h);
  }
  hover(p) {
    const c = this.canvas, button = this.buttonAt(p);
    c.title = button?.tip ?? (this.regionAt(p) === "corner" ? "Reset view (double-click the chart)" : "");
    if (button || this.regionAt(p) === "corner") c.style.cursor = "pointer";
    else if (this.tool === "cursor" && this.exitLines.some(l => Math.abs(p.y - l.y) < 6 && p.x < this.plotRight)) c.style.cursor = "ns-resize";
    else c.style.cursor = this.regionAt(p) === "axis" ? "ns-resize" : this.tool === "cursor" ? "" : "crosshair";
  }
  press(button) {
    if (button.action === "close") this.options.onClosePosition?.();
    else if (button.action === "tp" || button.action === "sl") this.startExitDrag(button.action);
    else if (button.action.startsWith("remove-")) {
      const { [button.action.slice(7)]: _removed, ...rest } = this.exits;
      this.exits = rest; this.commitExits();
    }
    this.invalidate();
  }
  // Grab a take-profit or stop-loss line, creating it near the current price if it does not exist yet.
  startExitDrag(which) {
    const last = this.bars.at(-1).close, pane = this.panes[0];
    this.frozen = { min: pane.min, max: pane.max };
    if (this.exits[which] === undefined) this.exits = { ...this.exits, [which]: Number((last * (which === "tp" ? 1.01 : 0.99)).toFixed(2)) };
    this.drag = { kind: "exit", which };
    this.invalidate();
  }
  commitExits() {
    this.options.onExits?.({ tp: this.exits.tp ?? null, sl: this.exits.sl ?? null });
  }
  regionAt(p) {
    if (p.x >= this.plotRight) return p.y < this.timeTop ? "axis" : "corner";
    return p.y < this.timeTop ? "plot" : "time";
  }
  paneAt(y) { return this.panes?.find(pane => y >= pane.top && y <= pane.bottom); }
  dragTo(p) {
    const d = this.drag;
    if (d.kind === "exit") {
      const last = this.bars.at(-1).close, price = this.yToPrice(this.panes[0], p.y);
      const level = d.which === "tp" ? Math.max(price, last + 0.01) : Math.min(Math.max(price, 0.01), last - 0.01);
      this.exits = { ...this.exits, [d.which]: Number(level.toFixed(2)) };
      return;
    }
    if (d.kind === "pan") {
      if (Math.hypot(p.x - d.x, p.y - d.y) > 3) d.moved = true;
      this.rightOffset = d.offset - (p.x - d.x) / this.barWidth;
      this.clampOffset();
      if (this.manual || Math.abs(p.y - d.y) > 4) {  // dragging vertically frees the price scale; horizontal drags keep auto-fit
        const span = d.max - d.min, shift = (p.y - d.y) / (this.panes[0].bottom - this.panes[0].top) * span;
        this.manual = { min: d.min + shift, max: d.max + shift };
      }
    } else if (d.kind === "scale") {
      const center = (d.min + d.max) / 2, factor = Math.exp((p.y - d.y) * 0.006)  /* drag up narrows the range: zoom in */, half = (d.max - d.min) / 2 * factor;
      this.manual = { min: center - half, max: center + half };
    }
  }
  zoomTime(factor, x) {
    const anchor = this.xToIdx(x);
    this.barWidth = clamp(this.barWidth * factor, 0.3, 48);
    this.rightOffset = anchor - (this.bars.length - 1) - 0.5 + (this.plotRight - x) / this.barWidth;
    this.clampOffset();
  }
  zoomPrice(factor) {
    const pane = this.panes[0], center = (pane.min + pane.max) / 2, half = (pane.max - pane.min) / 2 * factor;
    this.manual = { min: center - half, max: center + half };
  }
  // Convert a pointer position into a chart coordinate, snapping to the nearest bar and OHLC value.
  snap(p, magnet = true) {
    const pane = this.panes[0];
    let index = Math.round(this.xToIdx(p.x)), price = this.yToPrice(pane, p.y);
    if (magnet && this.bars[index]) {
      const bar = this.bars[index], near = [bar.open, bar.high, bar.low, bar.close]
        .map(v => ({ v, d: Math.abs(this.priceToY(pane, v) - p.y) })).sort((a, b) => a.d - b.d)[0];
      if (near.d < 12) price = near.v;
    }
    return { time: this.idxToTime(index), price };
  }
  addDrawing(drawing) {
    this.drawings.push(drawing); this.saveDrawings();
    this.setTool("cursor"); this.selected = this.drawings.length - 1; this.invalidate();
  }
  finishPending(point) {
    const { p1 } = this.pending;
    this.pending = null;
    if (point.time === p1.time && point.price === p1.price) return this.invalidate();
    this.addDrawing({ type: "trend", p1, p2: point });
  }
  deleteSelected() {
    if (this.selected === null) return;
    this.drawings.splice(this.selected, 1); this.selected = null; this.saveDrawings();
  }
  hitDrawing(p) {
    const pane = this.panes[0];
    for (let i = this.drawings.length - 1; i >= 0; i--) {
      const d = this.drawings[i], y1 = this.priceToY(pane, d.p1.price);
      if (d.type === "hline" ? Math.abs(p.y - y1) < 6 :
        distanceToSegment(p.x, p.y, this.idxToX(this.timeToIdx(d.p1.time)), y1,
          this.idxToX(this.timeToIdx(d.p2.time)), this.priceToY(pane, d.p2.price)) < 6) return i;
    }
    return null;
  }

  /* ---------- rendering ---------- */
  invalidate() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => { this.frame = 0; this.draw(); });
  }
  draw() {
    const canvas = this.canvas, rect = canvas.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
    const width = rect.width, height = rect.height;
    if (width < 2 || height < 2) return;
    const pw = Math.round(width * ratio), ph = Math.round(height * ratio);
    if (canvas.width !== pw) canvas.width = pw;
    if (canvas.height !== ph) canvas.height = ph;
    const ctx = this.ctx = canvas.getContext("2d");
    ctx.setTransform(pw / width, 0, 0, ph / height, 0, 0);
    ctx.font = FONT;
    const t = this.theme;
    ctx.fillStyle = t.bg; ctx.fillRect(0, 0, width, height);
    if (!this.bars.length) {
      ctx.fillStyle = t.text; ctx.textAlign = "center"; ctx.fillText("No data", width / 2, height / 2);
      return;
    }
    this.layout(ctx, width, height);
    this.clampOffset();
    const first = Math.max(0, Math.floor(this.xToIdx(0)) - 1), last = Math.min(this.bars.length - 1, Math.ceil(this.xToIdx(this.plotRight)) + 1);
    this.visible = [first, last];
    this.scalePanes(first, last);
    this.drawGrid(ctx, width);
    this.drawPricePane(ctx, first, last);
    this.series.filter(s => s.spec.pane === "sub").forEach((s, i) => this.drawSubPane(ctx, this.panes[i + 1], s, first, last));
    this.drawAxes(ctx, width, height);
    this.drawCrosshair(ctx, width);
    this.drawLegends(ctx);
    this.drawWallTip(ctx);
    if (this.loadingText) {
      ctx.fillStyle = t.bg + "cc"; ctx.fillRect(0, 0, width, height);
      ctx.fillStyle = t.strong; ctx.font = `13px ${SANS}`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.fillText(this.loadingText, this.plotRight / 2, height / 2);
    }
    const hovered = this.hoverIndex(), bar = this.bars[hovered ?? this.bars.length - 1];
    canvas.setAttribute("aria-label", `${this.title} chart. O ${this.priceFormat(bar.open)} H ${this.priceFormat(bar.high)} ` +
      `L ${this.priceFormat(bar.low)} C ${this.priceFormat(bar.close)}. Drag to pan, scroll to zoom, arrow keys to move.`);
  }
  layout(ctx, width, height) {
    const subs = this.series.filter(s => s.spec.pane === "sub");
    const timeH = 24, avail = height - timeH;
    const subH = subs.length ? Math.min(Math.max(70, avail * 0.2), avail * 0.6 / subs.length) : 0;
    const priceBottom = avail - subH * subs.length;
    const sample = this.priceFormat(Math.max(...this.bars.slice(-300).map(b => b.high)) * 1.01);
    this.axisWidth = Math.max(54, Math.ceil(ctx.measureText(sample).width) + 16);
    this.plotRight = width - this.axisWidth;
    this.timeTop = avail;
    this.panes = [{ kind: "price", top: 4, bottom: priceBottom - (subs.length ? 2 : 0) },
      ...subs.map((s, i) => ({ kind: "sub", series: s, top: priceBottom + subH * i + 2, bottom: priceBottom + subH * (i + 1) }))];
    this.size = { width, height };
  }
  scalePanes(first, last) {
    const price = this.panes[0];
    const fixed = this.frozen || this.manual;
    if (fixed) { price.min = fixed.min; price.max = fixed.max; }
    else {
      let lo = Infinity, hi = -Infinity;
      const line = this.type === "line" || this.type === "area";
      for (let i = first; i <= last; i++) {
        const b = this.display[i];
        lo = Math.min(lo, line ? b.close : b.low); hi = Math.max(hi, line ? b.close : b.high);
      }
      for (const s of this.series) {
        if (s.spec.pane !== "price") continue;
        for (const l of s.lines) for (let i = first; i <= last; i++) if (l.values[i] !== null) { lo = Math.min(lo, l.values[i]); hi = Math.max(hi, l.values[i]); }
      }
      const span = Math.max(hi - lo, Math.abs(hi) * 0.0005, 0.01);
      price.min = lo - span * (0.08 + (this.showVolume ? 0.16 : 0)); price.max = hi + span * 0.08;
    }
    for (const pane of this.panes.slice(1)) {
      const s = pane.series;
      if (s.range) { [pane.min, pane.max] = s.range; continue; }
      let lo = Infinity, hi = -Infinity;
      for (const l of [...s.lines, ...(s.hist ? [{ values: s.hist }] : [])])
        for (let i = first; i <= last; i++) if (l.values[i] !== null) { lo = Math.min(lo, l.values[i]); hi = Math.max(hi, l.values[i]); }
      if (!Number.isFinite(lo)) { lo = -1; hi = 1; }
      if (s.symmetric) { const m = Math.max(Math.abs(lo), Math.abs(hi)); lo = -m; hi = m; }
      const pad = (hi - lo || 1) * 0.1; pane.min = lo - pad; pane.max = hi + pad;
    }
  }
  priceTicks(pane) {
    const count = Math.max(2, Math.floor((pane.bottom - pane.top) / 46)), step = niceStep((pane.max - pane.min) / count);
    const ticks = [];
    for (let v = Math.ceil(pane.min / step) * step; v <= pane.max; v += step) ticks.push(v);
    return ticks;
  }
  timeTicks() {
    const perPx = this.step / this.barWidth, want = 100 * perPx;
    const stepSeconds = TIME_STEPS.find(s => s >= want) ?? TIME_STEPS.at(-1);
    const start = this.idxToTime(this.xToIdx(0)), end = this.idxToTime(this.xToIdx(this.plotRight));
    const ticks = [];
    for (let time = Math.ceil(start / stepSeconds) * stepSeconds; time <= end; time += stepSeconds) ticks.push(time);
    return { ticks, stepSeconds };
  }
  drawGrid(ctx, width) {
    const t = this.theme;
    ctx.strokeStyle = t.grid; ctx.lineWidth = 1; ctx.setLineDash([]);
    for (const pane of this.panes) {
      const levels = pane.kind === "price" ? this.priceTicks(pane) : (pane.series.guides ?? [(pane.min + pane.max) / 2]);
      ctx.beginPath();
      for (const v of levels) { const y = Math.round(this.priceToY(pane, v)) + 0.5; ctx.moveTo(0, y); ctx.lineTo(this.plotRight, y); }
      ctx.stroke();
    }
    ctx.beginPath();
    for (const time of this.timeTicks().ticks) { const x = Math.round(this.idxToX(this.timeToIdx(time))) + 0.5; ctx.moveTo(x, 0); ctx.lineTo(x, this.timeTop); }
    ctx.stroke();
    ctx.strokeStyle = t.axis;
    ctx.beginPath();
    for (const pane of this.panes.slice(1)) { ctx.moveTo(0, pane.top - 1.5); ctx.lineTo(width, pane.top - 1.5); }
    ctx.moveTo(this.plotRight + 0.5, 0); ctx.lineTo(this.plotRight + 0.5, this.timeTop);
    ctx.moveTo(0, this.timeTop + 0.5); ctx.lineTo(width, this.timeTop + 0.5);
    ctx.stroke();
    const cx = this.plotRight + this.axisWidth / 2, cy = this.timeTop + 12;  // reset-view icon in the axis corner
    ctx.strokeStyle = t.text; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(cx, cy, 5, -0.6, 4.6); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(cx + 5.5, cy - 5.5); ctx.lineTo(cx + 5, cy - 1.2); ctx.lineTo(cx + 1, cy - 3.2); ctx.stroke();
  }
  clipTo(ctx, pane) { ctx.save(); ctx.beginPath(); ctx.rect(0, pane.top, this.plotRight, pane.bottom - pane.top); ctx.clip(); }
  polyline(ctx, pane, values, first, last, color, width = 1.5) {
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.setLineDash([]); ctx.lineJoin = "round";
    ctx.beginPath();
    let open = false;
    for (let i = first; i <= last; i++) {
      if (values[i] === null) { open = false; continue; }
      const x = this.idxToX(i), y = this.priceToY(pane, values[i]);
      if (open) ctx.lineTo(x, y); else ctx.moveTo(x, y);
      open = true;
    }
    ctx.stroke();
  }
  drawPricePane(ctx, first, last) {
    const t = this.theme, pane = this.panes[0], bars = this.display, bw = this.barWidth;
    this.buttons = []; this.axisTags = []; this.exitLines = [];
    this.clipTo(ctx, pane);
    this.drawWalls(ctx, pane);  // behind everything else, candles included
    if (this.showVolume) {
      let top = 1;
      for (let i = first; i <= last; i++) top = Math.max(top, bars[i].volume);
      const room = (pane.bottom - pane.top) * 0.16;
      for (let i = first; i <= last; i++) {
        const h = bars[i].volume / top * room, w = Math.max(1, bw * 0.7);
        ctx.fillStyle = this.bars[i].close >= this.bars[i].open ? t.volUp : t.volDown;
        ctx.fillRect(this.idxToX(i) - w / 2, pane.bottom - h, w, h);
      }
    }
    for (const s of this.series) {  // shaded Bollinger channel
      if (s.spec.pane !== "price" || !s.band) continue;
      ctx.fillStyle = s.color + "1a"; ctx.beginPath();
      const [up, low] = s.band, points = [];
      for (let i = first; i <= last; i++) if (up[i] !== null) points.push(i);
      points.forEach((i, k) => ctx[k ? "lineTo" : "moveTo"](this.idxToX(i), this.priceToY(pane, up[i])));
      [...points].reverse().forEach(i => ctx.lineTo(this.idxToX(i), this.priceToY(pane, low[i])));
      ctx.fill();
    }
    this.drawSeries(ctx, pane, first, last);
    for (const s of this.series) {
      if (s.spec.pane !== "price") continue;
      s.lines.forEach((l, k) => this.polyline(ctx, pane, l.values, first, last, s.color, l.faint ? 1 : 1.5));
    }
    this.drawPosition(ctx, pane);
    this.drawExits(ctx, pane);
    this.drawLevels(ctx, pane);
    this.drawMarkers(ctx, pane, first, last);
    this.drawDrawings(ctx, pane);
    ctx.restore();
    for (const t of this.axisTags) if (t.y >= pane.top && t.y <= pane.bottom) this.tag(ctx, t.text, this.plotRight, t.y, t.fill, "#fff");
    const lastBar = this.bars.at(-1), y = this.priceToY(pane, lastBar.close);
    if (y >= pane.top && y <= pane.bottom) {
      ctx.strokeStyle = lastBar.close >= lastBar.open ? t.up : t.down; ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(0, Math.round(y) + 0.5); ctx.lineTo(this.plotRight, Math.round(y) + 0.5); ctx.stroke(); ctx.setLineDash([]);
    }
  }
  drawSeries(ctx, pane, first, last) {
    const t = this.theme, bars = this.display, bw = this.barWidth;
    if (this.type === "line" || this.type === "area") {
      const values = bars.map(b => b.close);
      if (this.type === "area") {
        ctx.beginPath();
        for (let i = first; i <= last; i++) ctx[i === first ? "moveTo" : "lineTo"](this.idxToX(i), this.priceToY(pane, values[i]));
        ctx.lineTo(this.idxToX(last), pane.bottom); ctx.lineTo(this.idxToX(first), pane.bottom); ctx.closePath();
        const gradient = ctx.createLinearGradient(0, pane.top, 0, pane.bottom);
        gradient.addColorStop(0, t.line + "55"); gradient.addColorStop(1, t.line + "05");
        ctx.fillStyle = gradient; ctx.fill();
      }
      this.polyline(ctx, pane, values, first, last, t.line, 2);
      return;
    }
    const body = Math.max(1, Math.floor(bw * 0.7)), odd = body % 2 ? 0.5 : 0;
    for (let i = first; i <= last; i++) {
      const b = bars[i], up = b.close >= b.open, color = up ? t.up : t.down;
      const x = Math.round(this.idxToX(i)) + 0.5 - (odd ? 0 : 0.5), top = this.priceToY(pane, b.high), bottom = this.priceToY(pane, b.low);
      ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 1; ctx.setLineDash([]);
      const yo = this.priceToY(pane, b.open), yc = this.priceToY(pane, b.close);
      if (this.type === "ohlc") {
        ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom);
        const tick = Math.max(2, bw * 0.35);
        ctx.moveTo(x - tick, yo); ctx.lineTo(x, yo); ctx.moveTo(x, yc); ctx.lineTo(x + tick, yc); ctx.stroke();
        continue;
      }
      ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, Math.min(yo, yc)); ctx.moveTo(x, Math.max(yo, yc)); ctx.lineTo(x, bottom); ctx.stroke();
      const h = Math.max(1, Math.abs(yo - yc)), left = x - body / 2, y = Math.min(yo, yc);
      if (this.type === "hollow" && up) { ctx.fillStyle = t.bg; ctx.fillRect(left, y, body, h); ctx.strokeRect(left + 0.5, y + 0.5, Math.max(0, body - 1), Math.max(0, h - 1)); }
      else ctx.fillRect(left, y, body, h);
    }
  }
  // Like TradingView's position marker: an entry line coloured by profit, with quantity and live P/L on it.
  drawPosition(ctx, pane) {
    const p = this.position, t = this.theme;
    if (!p?.average || !(p.quantity > 0)) return;
    const last = this.bars.at(-1).close, pnl = (last - p.average) * p.quantity, percent = (last / p.average - 1) * 100;
    const color = pnl >= 0 ? t.up : t.down, y = Math.round(this.priceToY(pane, p.average)) + 0.5;
    const inRange = y >= pane.top && y <= pane.bottom;
    const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", signDisplay: "always" }).format(pnl);
    const text = `${money} (${percent >= 0 ? "+" : "−"}${Math.abs(percent).toFixed(2)}%)`, qty = String(Number(p.quantity.toPrecision(6)));
    const clampY = Math.min(Math.max(y, pane.top + 11), pane.bottom - 11);
    ctx.strokeStyle = color; ctx.setLineDash([6, 4]); ctx.lineWidth = 1;
    if (inRange) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(this.plotRight, y); ctx.stroke(); }
    ctx.setLineDash([]);
    ctx.font = FONT; ctx.textAlign = "left"; ctx.textBaseline = "middle";
    const qtyW = ctx.measureText(qty).width + 14, textW = ctx.measureText(text).width + 16, x = 8, h = 20;
    ctx.fillStyle = t.strong; ctx.fillRect(x, clampY - h / 2, qtyW, h);
    ctx.fillStyle = color; ctx.fillRect(x + qtyW, clampY - h / 2, textW, h);
    ctx.fillStyle = "#fff"; ctx.fillText(qty, x + 7, clampY + 0.5); ctx.fillText(text, x + qtyW + 8, clampY + 0.5);
    if (inRange) this.axisTags.push({ y, text: this.priceFormat(p.average), fill: color });
    let bx = x + qtyW + textW + 6;
    for (const [label, action, tone, tip] of [["TP", "tp", t.up, "Take profit: drag onto the chart to set a price. The position closes automatically when it is reached."],
      ["SL", "sl", t.down, "Stop loss: drag onto the chart to set a price. The position closes automatically when it is reached."],
      ["✕", "close", t.text, "Close this position now at the market price"]]) {
      const w = ctx.measureText(label).width + 14, hot = this.pointer && this.pointer.x >= bx && this.pointer.x <= bx + w && Math.abs(this.pointer.y - clampY) <= h / 2;
      ctx.fillStyle = hot ? tone : t.bg; ctx.fillRect(bx, clampY - h / 2, w, h);
      ctx.strokeStyle = tone; ctx.lineWidth = 1; ctx.strokeRect(bx + 0.5, clampY - h / 2 + 0.5, w - 1, h - 1);
      ctx.fillStyle = hot ? "#fff" : tone; ctx.fillText(label, bx + 7, clampY + 0.5);
      this.buttons.push({ x: bx, y: clampY - h / 2, w, h, action, tip });
      bx += w + 4;
    }
  }

  // Draggable take-profit and stop-loss lines with the profit or loss the position would book if each is hit.
  // The option walls indicator: shaded horizontal bands at the strikes with the most open interest, behind the candles.
  setOptionData(data) { this.optionData = data; this.invalidate(); }
  drawWalls(ctx, pane) {
    const item = this.indicatorList.find(i => i.id === "optwalls"), data = this.optionData;
    this.wallBands = [];
    if (!item || !data?.strikes?.length || (data.symbol && this.title && !this.title.startsWith(data.symbol))) return;
    const t = this.theme, spot = data.spot, p = item.params, byGex = p.rank >= 1, strikes = data.strikes;
    let step = Infinity;
    for (let i = 1; i < strikes.length; i++) step = Math.min(step, strikes[i].strike - strikes[i - 1].strike);
    if (!Number.isFinite(step) || step <= 0) step = spot * 0.005;
    const metric = (level, key) => level[key] ? (byGex ? level[key].gex : level[key].oi) : 0;
    const biggest = Math.max(1e-9, ...strikes.flatMap(l => [metric(l, "call"), metric(l, "put")]));
    const pick = (key, keep) => strikes.filter(l => metric(l, key) > 0 && keep(l.strike)).sort((a, b) => metric(b, key) - metric(a, key)).slice(0, p.levels);
    ctx.font = FONT; ctx.textBaseline = "middle"; ctx.textAlign = "right";
    for (const [key, color, keep, name] of [["call", t.down, k => k >= spot, "Call wall"], ["put", t.up, k => k <= spot, "Put wall"]]) {
      pick(key, keep).forEach((level, rank) => {
        const share = metric(level, key) / biggest, top = this.priceToY(pane, level.strike + step / 2), bottom = this.priceToY(pane, level.strike - step / 2);
        const h = Math.max(3, bottom - top), mid = (top + bottom) / 2;
        if (mid + h / 2 < pane.top || mid - h / 2 > pane.bottom) return;
        ctx.fillStyle = color; ctx.globalAlpha = 0.03 + 0.14 * share; ctx.fillRect(0, mid - h / 2, this.plotRight, h);  // see-through: candles stay readable
        ctx.globalAlpha = 0.16 + 0.3 * share; ctx.fillRect(0, Math.round(mid) - 0.5, this.plotRight, 1); ctx.globalAlpha = 1;
        const side = level[key];
        ctx.fillStyle = color; ctx.globalAlpha = 0.9;
        ctx.fillText(`${rank === 0 ? name + "  " : ""}${this.priceFormat(level.strike)} · ${byGex ? usd(side.gex) + " GEX" : compact.format(side.oi) + " OI"}`, this.plotRight - 6, mid);
        ctx.globalAlpha = 1;
        if (rank === 0) this.axisTags.push({ y: mid, text: this.priceFormat(level.strike), fill: color });
        this.wallBands.push({ top: mid - Math.max(h, 8) / 2, bottom: mid + Math.max(h, 8) / 2, name: rank === 0 ? name : `${name} #${rank + 1}`, key, level });
      });
    }
    const s = data.summary, line = (price, color, label, dash) => {
      const y = Math.round(this.priceToY(pane, price)) + 0.5;
      if (y < pane.top || y > pane.bottom) return;
      ctx.strokeStyle = color; ctx.globalAlpha = 0.6; ctx.lineWidth = 1.25; ctx.setLineDash(dash); ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(this.plotRight, y); ctx.stroke();
      ctx.setLineDash([]); ctx.fillStyle = color; ctx.globalAlpha = 0.9; ctx.fillText(label, this.plotRight - 6, y - 8); ctx.globalAlpha = 1;
    };
    if (p.maxpain && s?.max_pain) line(s.max_pain, "#9575cd", `Max pain  ${this.priceFormat(s.max_pain)}`, [2, 4]);
    if (p.flip && s?.gamma_flip) line(s.gamma_flip, "#ffb74d", `Gamma flip  ${this.priceFormat(s.gamma_flip)}`, [6, 4]);
    const first = data.expiries?.[0], span = data.expiries?.length ?? 1;
    const note = [s?.atm_iv ? `IV ${(s.atm_iv * 100).toFixed(1)}% · ±${s.expected_move.toFixed(2)}` : null,
      Number.isFinite(s?.net_gex) ? `net GEX ${usd(s.net_gex)}` : null,
      first ? `${span} expir${span === 1 ? "y" : "ies"} from ${first.slice(4, 6)}-${first.slice(6)}` : null, data.source === "simulated" ? "simulated" : null].filter(Boolean).join(" · ");
    ctx.fillStyle = t.text; ctx.textBaseline = "bottom"; ctx.fillText(note, this.plotRight - 6, pane.bottom - 4);
  }
  // Hovering a band shows everything known about that strike.
  drawWallTip(ctx) {
    const p = this.pointer;
    if (!p || !this.wallBands?.length || p.x > this.plotRight || p.y > this.timeTop || this.drag) return;
    const band = this.wallBands.find(b => p.y >= b.top && p.y <= b.bottom);
    if (!band) return;
    const { level, key, name } = band, side = level[key], t = this.theme, spot = this.optionData.spot;
    const sign = n => (n < 0 ? "−" : "+") + compact.format(Math.abs(n));
    const lines = [[`${name} · ${this.priceFormat(level.strike)} (${level.distance_pct >= 0 ? "+" : "−"}${Math.abs(level.distance_pct).toFixed(1)}% from ${this.priceFormat(spot)})`, t.strong],
      [`GEX ${usd(side.gex)} per 1% move · notional ${usd(side.notional)}`, t.text],
      [`OI ${compact.format(side.oi)}${Number.isFinite(side.share) ? ` (${(side.share * 100).toFixed(0)}% of all ${key}s)` : ""} · volume ${compact.format(side.volume)}`, t.text],
      [`IV ${side.iv ? (side.iv * 100).toFixed(1) + "%" : "—"}${side.oi_change !== null && side.oi_change !== undefined ? ` · OI ${sign(side.oi_change)} since yesterday` : ""}`, t.text]];
    const expiries = Object.entries(level.by_expiry ?? {}).filter(([, v]) => v[key] > 0).sort(([a], [b]) => a.localeCompare(b)).slice(0, 6);
    if (expiries.length > 1) lines.push([`By expiry: ${expiries.map(([e, v]) => `${e.slice(4, 6)}-${e.slice(6)} ${compact.format(v[key])}`).join(" · ")}`, t.text]);
    ctx.font = FONT;
    const w = Math.max(...lines.map(([text]) => ctx.measureText(text).width)) + 20, h = lines.length * 17 + 10;
    const x = Math.min(Math.max(p.x + 14, 4), this.plotRight - w - 4), y = Math.min(Math.max(p.y + 14, 4), this.timeTop - h - 4);
    ctx.fillStyle = t.bg; ctx.globalAlpha = 0.95; ctx.fillRect(x, y, w, h); ctx.globalAlpha = 1;
    ctx.strokeStyle = key === "call" ? t.down : t.up; ctx.lineWidth = 1; ctx.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    ctx.textAlign = "left"; ctx.textBaseline = "middle";
    lines.forEach(([text, color], i) => { ctx.fillStyle = color; ctx.fillText(text, x + 10, y + 14 + i * 17); });
  }
  // Horizontal reference levels (option walls, max pain, expected move). Off-screen ones pin to the edge with an arrow.
  setLevels(levels, note = "") { this.levels = levels ?? []; this.levelNote = note; this.invalidate(); }
  drawLevels(ctx, pane) {
    const t = this.theme;
    ctx.font = FONT; ctx.textBaseline = "middle";
    for (const level of this.levels) {
      if (!(level.price > 0)) continue;
      const rawY = Math.round(this.priceToY(pane, level.price)) + 0.5, inside = rawY >= pane.top && rawY <= pane.bottom;
      const y = Math.min(Math.max(rawY, pane.top + 40), pane.bottom - 9), color = level.color ?? t.line;  // pinned ones sit under the legend
      if (inside) {
        ctx.strokeStyle = color; ctx.lineWidth = 1.25; ctx.setLineDash(level.dash ?? [6, 4]);
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(this.plotRight, y); ctx.stroke(); ctx.setLineDash([]);
        this.axisTags.push({ y, text: this.priceFormat(level.price), fill: color });
      }
      const arrow = inside ? "" : rawY < pane.top ? "▲ " : "▼ ";
      const text = `${arrow}${level.label}  ${this.priceFormat(level.price)}`, w = ctx.measureText(text).width + 12;
      ctx.fillStyle = color; ctx.globalAlpha = inside ? 0.92 : 0.6; ctx.fillRect(6, y - 8, w, 16); ctx.globalAlpha = 1;
      ctx.fillStyle = "#fff"; ctx.textAlign = "left"; ctx.fillText(text, 12, y + 0.5);
    }
    if (this.levelNote) {
      ctx.fillStyle = t.text; ctx.textAlign = "right"; ctx.textBaseline = "bottom";
      ctx.fillText(this.levelNote, this.plotRight - 8, pane.bottom - 4);  // away from the take-profit and stop pills at the top
    }
  }
  drawExits(ctx, pane) {
    const p = this.position, t = this.theme;
    if (!p?.average || !(p.quantity > 0)) return;
    const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", signDisplay: "always" });
    for (const which of ["tp", "sl"]) {
      const price = this.exits[which];
      if (price === undefined) continue;
      const rawY = Math.round(this.priceToY(pane, price)) + 0.5, color = which === "tp" ? t.up : t.down;
      const inside = rawY >= pane.top && rawY <= pane.bottom, y = Math.min(Math.max(rawY, pane.top + 11), pane.bottom - 11);  // off-screen levels pin to the edge
      const pnl = (price - p.average) * p.quantity, percent = (price / p.average - 1) * 100;
      const text = `${which === "tp" ? "TP" : "SL"}  ${money.format(pnl)} (${percent >= 0 ? "+" : "−"}${Math.abs(percent).toFixed(2)}%)`;
      ctx.strokeStyle = color; ctx.lineWidth = this.drag?.which === which ? 2 : 1.5; ctx.setLineDash([]);
      if (inside) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(this.plotRight, y); ctx.stroke(); }
      ctx.font = FONT; ctx.textAlign = "left"; ctx.textBaseline = "middle";
      const h = 20, textW = ctx.measureText(text).width + 16, closeW = 22, x = this.plotRight - textW - closeW - 14;
      const top = Math.min(Math.max(y - h / 2, pane.top + 1), pane.bottom - h - 1);
      ctx.fillStyle = color; ctx.fillRect(x, top, textW, h);
      ctx.fillStyle = "rgba(0,0,0,.28)"; ctx.fillRect(x + textW, top, closeW, h);
      ctx.fillStyle = "#fff"; ctx.fillText(text, x + 8, top + h / 2 + 0.5); ctx.textAlign = "center"; ctx.fillText("×", x + textW + closeW / 2, top + h / 2);
      this.buttons.push({ x: x + textW, y: top, w: closeW, h, action: `remove-${which}`, tip: "Remove this level" });
      if (inside) { this.exitLines.push({ which, y }); this.axisTags.push({ y, text: this.priceFormat(price), fill: color }); }
    }
  }
  drawMarkers(ctx, pane, first, last) {
    const t = this.theme;
    for (const [i, list] of this.markerAt) {
      if (i < first || i > last) continue;
      const bar = this.bars[i], x = this.idxToX(i), size = clamp(this.barWidth * 0.5, 4, 8);
      for (const side of ["buy", "sell"]) {
        if (!list.some(m => m.side === side)) continue;
        const buy = side === "buy", sign = buy ? 1 : -1;
        const tip = this.priceToY(pane, buy ? bar.low : bar.high) + sign * 4, base = tip + sign * size * 1.6;
        ctx.beginPath(); ctx.moveTo(x, tip); ctx.lineTo(x - size, base); ctx.lineTo(x + size, base); ctx.closePath();
        ctx.fillStyle = buy ? "#0a8a62" : "#c8452f"; ctx.strokeStyle = t.bg; ctx.lineWidth = 1.5; ctx.stroke(); ctx.fill();
      }
    }
  }
  toPoint(pane, d) { return { x: this.idxToX(this.timeToIdx(d.time)), y: this.priceToY(pane, d.price) }; }
  drawDrawings(ctx, pane) {
    const t = this.theme, items = this.drawings.map((d, i) => ({ d, selected: i === this.selected }));
    if (this.pending) items.push({ d: this.pending, selected: false });
    for (const { d, selected } of items) {
      const a = this.toPoint(pane, d.p1);
      ctx.strokeStyle = t.draw; ctx.fillStyle = t.draw; ctx.lineWidth = selected ? 2.5 : 1.5; ctx.setLineDash([]);
      ctx.beginPath();
      if (d.type === "hline") {
        ctx.moveTo(0, a.y); ctx.lineTo(this.plotRight, a.y); ctx.stroke();
        this.tag(ctx, this.priceFormat(d.p1.price), this.plotRight, a.y, t.draw, "#fff");
        continue;
      }
      const b = this.toPoint(pane, d.p2);
      ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      for (const p of [a, b]) { ctx.beginPath(); ctx.arc(p.x, p.y, selected ? 4.5 : 3, 0, Math.PI * 2); ctx.fillStyle = selected ? t.draw : t.bg; ctx.fill(); ctx.stroke(); }
    }
    const m = this.measure;
    if (m) {
      const a = this.toPoint(pane, m.p1), b = this.toPoint(pane, m.p2), change = m.p2.price - m.p1.price;
      const up = change >= 0, color = up ? t.up : t.down;
      ctx.fillStyle = color + "26"; ctx.fillRect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
      ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.strokeRect(Math.min(a.x, b.x) + 0.5, Math.min(a.y, b.y) + 0.5, Math.abs(b.x - a.x), Math.abs(b.y - a.y));
      const bars = Math.round(this.timeToIdx(m.p2.time) - this.timeToIdx(m.p1.time));
      const text = `${change >= 0 ? "+" : "−"}${this.priceFormat(Math.abs(change))} (${(100 * change / m.p1.price).toFixed(2)}%)  ·  ${bars} bars`;
      const w = ctx.measureText(text).width + 14, x = clamp((a.x + b.x) / 2 - w / 2, 2, this.plotRight - w - 2), y = clamp(Math.min(a.y, b.y) - 24, 2, pane.bottom - 22);
      ctx.fillStyle = color; ctx.fillRect(x, y, w, 20); ctx.fillStyle = "#fff"; ctx.textAlign = "left"; ctx.textBaseline = "middle"; ctx.fillText(text, x + 7, y + 10);
    }
  }
  drawSubPane(ctx, pane, s, first, last) {
    const t = this.theme;
    this.clipTo(ctx, pane);
    if (s.guides) {
      ctx.fillStyle = s.color + "12";
      const y1 = this.priceToY(pane, s.guides[1]), y2 = this.priceToY(pane, s.guides[0]);
      ctx.fillRect(0, y1, this.plotRight, y2 - y1);
    }
    if (s.hist) {
      const zero = this.priceToY(pane, 0), w = Math.max(1, this.barWidth * 0.6);
      for (let i = first; i <= last; i++) {
        if (s.hist[i] === null) continue;
        const rising = i > 0 && s.hist[i - 1] !== null && s.hist[i] >= s.hist[i - 1];
        ctx.fillStyle = s.hist[i] >= 0 ? (rising ? t.up : t.up + "88") : (rising ? t.down + "88" : t.down);
        const y = this.priceToY(pane, s.hist[i]);
        ctx.fillRect(this.idxToX(i) - w / 2, Math.min(y, zero), w, Math.max(1, Math.abs(y - zero)));
      }
    }
    s.lines.forEach((l, k) => this.polyline(ctx, pane, l.values, first, last, k ? "#ff9800" : s.color));
    ctx.restore();
    ctx.fillStyle = t.text; ctx.textAlign = "left"; ctx.textBaseline = "middle";
    for (const v of s.guides ?? []) this.edgeLabel(ctx, String(v), this.priceToY(pane, v));
  }
  edgeLabel(ctx, text, y) { ctx.textAlign = "left"; ctx.fillText(text, this.plotRight + 8, y); }
  tag(ctx, text, x, y, fill, color) {
    const h = 18;
    ctx.fillStyle = fill; ctx.fillRect(x, y - h / 2, this.axisWidth, h);
    ctx.fillStyle = color; ctx.textAlign = "left"; ctx.textBaseline = "middle"; ctx.fillText(text, x + 7, y + 0.5);
  }
  drawAxes(ctx, width, height) {
    const t = this.theme;
    ctx.textBaseline = "middle"; ctx.textAlign = "left"; ctx.fillStyle = t.text;
    const price = this.panes[0];
    for (const v of this.priceTicks(price)) ctx.fillText(this.priceFormat(v), this.plotRight + 8, this.priceToY(price, v));
    const { ticks } = this.timeTicks();
    ctx.textAlign = "center"; ctx.textBaseline = "alphabetic";
    for (const time of ticks) {
      const x = this.idxToX(this.timeToIdx(time)), date = time % 86400 === 0;
      ctx.fillStyle = date ? t.strong : t.text;
      const label = this.step >= 2_000_000 ? monthYear.format(time * 1000) : date ? dateOnly.format(time * 1000) : clock.format(time * 1000);
      if (x > 20 && x < this.plotRight - 20) ctx.fillText(label, x, this.timeTop + 16);
    }
    const lastBar = this.bars.at(-1), y = this.priceToY(price, lastBar.close);
    if (y >= price.top && y <= price.bottom) this.tag(ctx, this.priceFormat(lastBar.close), this.plotRight, y, lastBar.close >= lastBar.open ? t.up : t.down, "#fff");
  }
  hoverIndex() {
    if (!this.pointer || this.regionAt(this.pointer) !== "plot" && this.regionAt(this.pointer) !== "time") return null;
    return clamp(Math.round(this.xToIdx(this.pointer.x)), 0, this.bars.length - 1);
  }
  drawCrosshair(ctx, width) {
    const p = this.pointer, t = this.theme;
    if (!p || this.drag?.kind === "scale" || p.x > this.plotRight || p.y > this.timeTop) return;
    const index = clamp(Math.round(this.xToIdx(p.x)), 0, this.bars.length - 1);
    const x = Math.round(this.idxToX(index)) + 0.5;
    ctx.strokeStyle = t.crosshair; ctx.lineWidth = 1; ctx.setLineDash([4, 4]);
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, this.timeTop); ctx.moveTo(0, Math.round(p.y) + 0.5); ctx.lineTo(this.plotRight, Math.round(p.y) + 0.5); ctx.stroke();
    ctx.setLineDash([]);
    const pane = this.paneAt(p.y);
    if (pane) {
      const value = this.yToPrice(pane, p.y);
      this.tag(ctx, pane.kind === "price" ? this.priceFormat(value) : value.toFixed(2), this.plotRight, p.y, t.tag, t.tagText);
    }
    const slot = Math.round(this.xToIdx(p.x));  // beyond the last bar the time keeps extrapolating
    const label = (this.step >= 86400 ? dateOnly : dateTime).format(this.idxToTime(slot) * 1000);
    const w = ctx.measureText(label).width + 16;
    ctx.fillStyle = t.tag; ctx.fillRect(clamp(x - w / 2, 0, this.plotRight - w + this.axisWidth), this.timeTop + 3, w, 18);
    ctx.fillStyle = t.tagText; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(label, clamp(x, w / 2, this.plotRight + this.axisWidth - w / 2), this.timeTop + 12.5);
  }
  drawLegends(ctx) {
    const t = this.theme, pane = this.panes[0], index = this.hoverIndex() ?? this.bars.length - 1, bar = this.bars[index];
    const previous = this.bars[index - 1]?.close ?? bar.open, change = bar.close - previous;
    const color = change >= 0 ? t.up : t.down, f = v => this.priceFormat(v);
    let y = pane.top + 11;
    ctx.font = LEGEND_FONT;
    const row = parts => {
      let x = 8;
      ctx.textAlign = "left"; ctx.textBaseline = "middle";
      const total = parts.reduce((w, [text]) => w + ctx.measureText(text).width + 8, 0);
      ctx.fillStyle = t.panel; ctx.fillRect(4, y - 9, total + 6, 18);
      for (const [text, fill] of parts) { ctx.fillStyle = fill; ctx.fillText(text, x, y); x += ctx.measureText(text).width + 8; }
      y += 19;
    };
    row([[this.title, t.strong], ["O", t.text], [f(bar.open), color], ["H", t.text], [f(bar.high), color], ["L", t.text], [f(bar.low), color], ["C", t.text], [f(bar.close), color],
      [`${change >= 0 ? "+" : "−"}${f(Math.abs(change))} (${(100 * change / previous).toFixed(2)}%)`, color]].filter(([text]) => text !== ""));
    if (this.showVolume) row([["Vol", t.text], [new Intl.NumberFormat("en-US", { notation: "compact" }).format(bar.volume), t.strong]]);
    for (const s of this.series) {
      const values = s.lines.map(l => l.values[index]);
      const parts = [[s.title ?? s.lines[0].name.replace(/ [\d.]+$/, "") + " " + Object.values(s.params).join(" "), s.color]];
      if (s.spec.pane === "price" || s.spec.pane === "sub") values.forEach(v => parts.push([v === null ? "∅" : v.toFixed(2), s.color]));
      if (s.spec.pane === "price") row(parts);
      else {
        const sub = this.panes.find(p => p.series === s), save = y;
        y = sub.top + 11; row(parts); y = save;
      }
    }
    for (const marker of this.markerAt.get(index) ?? []) {
      row([[`${marker.side === "buy" ? "Buy" : "Sell"} ${Number(marker.quantity).toPrecision(5)} @ ${f(marker.price)}`, marker.side === "buy" ? t.up : t.down]]);
    }
  }
}

/* ---------- toolbar ---------- */
const TOOL_LABELS = { cursor: "Cursor: pan and select drawings", trend: "Trend line: click two points to draw a line",
  hline: "Horizontal line: click once to mark a price level", measure: "Measure: drag to see the price and time change", trash: "Remove all drawings" };
const ICONS = {
  cursor: "M5 3l12 6-5 1.6L10.4 16z", trend: "M3 16L16 4M3 16m-1.6 0a1.6 1.6 0 103.2 0a1.6 1.6 0 10-3.2 0M16 4m-1.6 0a1.6 1.6 0 103.2 0a1.6 1.6 0 10-3.2 0",
  hline: "M2 10h16M5 10m-1.4 0a1.4 1.4 0 102.8 0a1.4 1.4 0 10-2.8 0", measure: "M3 14L14 3l3 3L6 17zM6 11l2 2M9 8l2 2",
  trash: "M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10",
};
const svg = (name, extra = "") => `<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="${ICONS[name]}"/>${extra}</svg>`;

// Builds the drawing tools, chart type, indicator picker and view reset for one chart. By default everything goes into
// `host`; `parts` can place the drawing tools in `host` and the other controls in separate containers.
export function mountToolbar(chart, host, parts = {}) {
  host.classList.add("tv-toolbar");
  const bar = parts.bar ?? host, foot = parts.reset ?? bar;
  const make = (tag, className, html) => { const e = document.createElement(tag); if (className) e.className = className; if (html !== undefined) e.innerHTML = html; return e; };
  const toolButtons = {};
  const group = ids => {
    const g = make("div", "tv-group");
    for (const id of ids) {
      const label = TOOL_LABELS[id], b = make("button", "tv-btn", svg(id));
      b.type = "button"; b.title = label; b.setAttribute("aria-label", label);
      if (id === "trash") b.onclick = () => chart.clearDrawings();
      else { b.setAttribute("aria-pressed", String(id === "cursor")); b.onclick = () => chart.setTool(id); toolButtons[id] = b; }
      g.append(b);
    }
    return g;
  };
  host.append(group(["cursor"]), group(["trend", "hline", "measure"]), group(["trash"]));
  chart.options.onTool = tool => Object.entries(toolButtons).forEach(([id, b]) => b.setAttribute("aria-pressed", String(id === tool)));

  const type = make("select", "tv-select");
  type.setAttribute("aria-label", "Chart type"); type.title = "How price is drawn. Candles show open, high, low and close for each period; Heikin Ashi smooths them to make trends clearer.";
  for (const [v, l] of [["candles", "Candles"], ["hollow", "Hollow candles"], ["heikin", "Heikin Ashi"], ["ohlc", "Bars"], ["line", "Line"], ["area", "Area"]]) type.append(new Option(l, v));
  type.value = chart.type; type.onchange = () => chart.setType(type.value);

  const wrap = make("div", "tv-pop-wrap"), button = make("button", "tv-text", "ƒx Indicators");
  button.type = "button"; button.title = "Overlays and panels that analyse price, such as moving averages and RSI."; button.setAttribute("aria-haspopup", "true"); button.setAttribute("aria-expanded", "false");
  const pop = make("div", "tv-pop"); pop.hidden = true;
  wrap.append(button, pop);
  const renderPop = () => {
    pop.replaceChildren();
    const active = make("div", "tv-active");
    for (const item of chart.indicatorList) {
      const spec = INDICATORS[item.id], row = make("div", "tv-row"), name = make("span", "tv-name");
      name.textContent = spec.short ?? spec.label; name.title = spec.desc; row.append(name);
      for (const p of spec.params) {
        const label = make("label", "tv-param"), input = make("input");
        input.type = "number"; input.value = item.params[p.key]; input.min = p.min; input.max = p.max; input.step = p.step ?? 1;
        input.setAttribute("aria-label", `${spec.label} ${p.label}`);
        input.onchange = () => { chart.updateIndicator(item.uid, p.key, Number(input.value)); };
        label.title = `${p.label} for ${spec.short ?? spec.label}`; label.append(p.label + " ", input); row.append(label);
      }
      const remove = make("button", "tv-remove", "✕"); remove.type = "button"; remove.setAttribute("aria-label", `Remove ${spec.label}`);
      remove.onclick = () => chart.removeIndicator(item.uid); row.append(remove); active.append(row);
    }
    if (!chart.indicatorList.length) active.append(make("p", "tv-empty", "No indicators on this chart."));
    const add = make("div", "tv-add"); add.append(make("strong", "", "Add indicator"));
    for (const [id, spec] of Object.entries(INDICATORS)) {
      if (id === "volume" && chart.indicatorList.some(i => i.id === "volume")) continue;
      const b = make("button", "tv-option"); b.type = "button"; b.textContent = spec.label; b.title = spec.desc;
      b.onclick = () => chart.addIndicator(id); add.append(b);
    }
    pop.append(active, add);
  };
  chart.options.onIndicators = renderPop;
  button.onclick = () => { pop.hidden = !pop.hidden; button.setAttribute("aria-expanded", String(!pop.hidden)); if (!pop.hidden) renderPop(); };
  document.addEventListener("pointerdown", e => { if (!wrap.contains(e.target)) { pop.hidden = true; button.setAttribute("aria-expanded", "false"); } });

  const reset = make("button", "tv-text", "⟲"); reset.type = "button"; reset.setAttribute("aria-label", "Reset view"); reset.title = "Reset view: fit the candles and clear zoom and pan (or double-click the chart)"; reset.onclick = () => chart.resetView();
  bar.append(type, wrap); foot.append(reset);

}
