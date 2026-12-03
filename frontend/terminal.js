import "./tips.js";
import { ChartView, mountToolbar, appTheme } from "./chart.js";
import { initBacktest } from "./backtest.js";
import { initOptions } from "./options.js";
import { drawPerformance } from "./performance.js";
import { openStream } from "./stream.js";
import { maxBuyQuantity, fitsQuantity } from "./sizing.js";

const $ = id => document.getElementById(id);
const money = value => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
const signed = (value, digits = 2) => (value < 0 ? "−" : "+") + Math.abs(value).toFixed(digits);
const direction = n => n < 0 ? "down" : "up";
const titleCase = text => text.charAt(0).toUpperCase() + text.slice(1).replace("_", "-");
const intervalLabel = { "1d": "1D", "1w": "1W", "1mo": "1mo", "1y": "1Y" };
const RANGES = { "1D": ["5m", 288], "5D": ["15m", 480], "1M": ["4h", 180], "3M": ["1d", 90], "6M": ["1d", 180], YTD: ["1d", 0], "1Y": ["1d", 365], "5Y": ["1w", 260], All: ["1mo", Infinity] };
const views = { desk: "Trading desk", portfolio: "Portfolio", strategies: "Strategies", backtest: "Strategy lab" };
const intervalSeconds = { "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800, "1mo": 2592000, "1y": 31536000 };
const periodNames = { "1D": "Past day", "1W": "Past week", "1M": "Past month", "3M": "Past 3 months", "1Y": "Past year", ALL: "All time" };
let symbol = "NVDA", interval = "1m", period = "1D", side = "buy", snapshot, busy = false, sequence = 0, lastTick = null;
let pendingSubmission = null;
let activeRange = null, statusHold = 0, dockTab = "portfolio";
let mode = null, epoch = 0, liveBars = [], liveKey = "", subscribedKey = "", bases = {}, chartOptions = null;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function message(id, text = "") {
  $(id).textContent = text;
  $(id).hidden = !text;
}
async function api(path, data) {
  const response = await fetch(path, data ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
  } : {});
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error || "Request failed"), { http: true });
  return result;
}
// The market refreshes every second, so only rebuild a block of the page when its data really changed.
const lastDrawn = new Map();
function whenChanged(key, value, draw) {
  const signature = JSON.stringify(value);
  if (lastDrawn.get(key) === signature) return;
  lastDrawn.set(key, signature);
  draw();
}
function setControls() {
  $("submit").disabled = busy || !(snapshot && snapshot.symbol === symbol && snapshot.interval === interval);
}
async function refresh() {
  const id = ++sequence;
  setControls();
  try {
    const data = await api(`/api/workspace?symbol=${encodeURIComponent(symbol)}&interval=${interval}&period=${period}&bars=${streaming() ? 0 : 1}`);
    if (id !== sequence) return false;
    snapshot = data;
    options.follow(data.symbol);
    applyMode(data.mode);
    lastTick = data.clock;
    render();
    ensureSubscription();
    if (Date.now() > statusHold) message("status");
    return true;
  } catch (error) {
    if (id !== sequence) return false;
    if (snapshot && error.http) {  // the server refused this symbol or candle size: keep the chart as it was
      symbol = snapshot.symbol; interval = snapshot.interval;
      priceChart.setLoading(null);
      syncTimeframes();
      statusHold = Date.now() + 6000;
      message("status", error.message);
    } else {
      snapshot = null;
      message("status", `Could not load the terminal. ${error.message}`);
    }
    return false;
  } finally { setControls(); }
}
function syncTimeframes() {
  $("interval-select").value = interval;
  document.querySelectorAll("[data-tf]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.tf === interval)));
  document.querySelectorAll("[data-range]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.range === activeRange)));
}
// Poll a tiny endpoint; fetch the full workspace only when the simulated market has moved.
let polling = false;
async function poll() {
  if (document.hidden || busy || polling) return;  // never start another round while one is still waiting on the server
  polling = true;
  try {
    const state = await api("/api/clock");
    if (state.mode !== mode || state.epoch !== epoch) { epoch = state.epoch; return resetForMode(); }
    if (state.clock !== lastTick) await refresh();
  } catch { /* the next poll retries */ }
  finally { polling = false; }
}

// Watchlist rows are updated in place so a click is never lost to a redraw.
const rows = new Map();
function selectSymbol(code) {
  if (busy || symbol === code) return;
  symbol = code; pendingSubmission = null;
  $("stop").value = ""; $("limit").value = ""; message("receipt");
  priceChart.setLoading("Loading…");
  refresh();
}
function drawMarket() {
  const list = snapshot.watchlist;
  if ([...rows.keys()].join() !== list.map(q => q.symbol).join()) {
    rows.clear();
    $("markets").replaceChildren(...list.map(quote => {
      const button = node("button", undefined, "market");
      button.type = "button";
      button.setAttribute("aria-label", `Select ${quote.name}, ${quote.symbol}`);
      button.title = quote.name;
      const name = node("strong", quote.symbol, "ticker"), price = node("span", "", "market-price"), chg = node("span", "", "delta"), delta = node("span", "", "delta");
      button.append(name, price, chg, delta);
      button.onclick = () => selectSymbol(quote.symbol);
      rows.set(quote.symbol, { button, price, chg, delta });
      return button;
    }));
  }
  for (const quote of list) {
    bases[quote.symbol] = quote.price - quote.change;
    const row = rows.get(quote.symbol);
    row.button.setAttribute("aria-pressed", String(quote.symbol === symbol));
    row.price.textContent = quote.price.toFixed(2);
    row.chg.className = row.delta.className = "delta " + direction(quote.change);
    row.chg.textContent = signed(quote.change);
    row.delta.textContent = signed(quote.percent) + "%";
  }
}
function stat(label, value, outer = "div") {
  const item = node(outer);
  item.append(node("dt", label), node("dd", value)); return item;
}
function activeQuote() { return snapshot?.watchlist.find(q => q.symbol === symbol); }
const priceChart = new ChartView($("chart"), { storeKey: "desk" });
mountToolbar(priceChart, $("chart-toolbar"), { bar: $("chart-bar"), reset: $("chart-foot-tools") });
const options = initOptions({ $, node, api, chart: priceChart });
const streaming = () => stream.connected && liveKey === `${symbol}|${interval}` && liveBars.length > 0;
function drawChart() {
  if (!snapshot || $("desk").hidden) return;
  const held = snapshot.positions.find(p => p.symbol === snapshot.symbol && p.average !== null);
  const markers = snapshot.orders.filter(o => o.symbol === snapshot.symbol && o.status === "filled" && o.execution_time)
    .map(o => ({ time: o.execution_time, side: o.side, price: Number(o.filled_price), quantity: o.quantity }));
  chartOptions = { key: `${snapshot.mode}|${snapshot.symbol}|${snapshot.interval}`, step: intervalSeconds[snapshot.interval],
    markers, title: `${snapshot.symbol} · ${intervalLabel[snapshot.interval] ?? snapshot.interval}`, drawingsKey: `${snapshot.mode}.${snapshot.symbol}`,
    position: held ? { average: held.average, quantity: Number(held.quantity) } : null,
    exits: snapshot.exits[snapshot.symbol] ?? null };
  priceChart.setData(streaming() ? liveBars : snapshot.bars, chartOptions);
}
// Scrolling back loads earlier candles until the data ends; each reload re-checks, so the view always fills.
let olderBusy = false;
const olderDone = new Set();
priceChart.options.onNeedOlder = async first => {
  const key = chartOptions?.key;
  if (!key || olderBusy || olderDone.has(key) || !snapshot) return;
  const bars = streaming() ? liveBars : snapshot.bars;
  olderBusy = true;
  let add = [];
  try {
    const result = await api(`/api/candles?symbol=${encodeURIComponent(snapshot.symbol)}&interval=${snapshot.interval}&before=${first}&have=${bars.length}`);
    if (chartOptions?.key === key) add = (result.bars || []).filter(bar => bar.time < bars[0].time);
    else add = null;
  } catch { olderDone.add(key); add = null; }
  olderBusy = false;
  if (add === null) return;
  if (!add.length) { olderDone.add(key); return; }
  bars.unshift(...add);
  priceChart.setData(bars, chartOptions);  // re-checks the left edge at once and asks for the next batch if still short
};
priceChart.options.onClosePosition = () => {
  const held = snapshot?.positions.find(p => p.symbol === snapshot.symbol);
  if (!held) return;
  mutate(async () => {
    const { order } = await api(`/api/positions/${snapshot.symbol}/close`, {});
    return `Closed ${order.quantity} ${order.symbol} at ${money(order.filled_price)}.`;
  });
};
priceChart.options.onExits = levels => mutate(async () => { await api(`/api/positions/${snapshot.symbol}/exits`, levels); });
// The largest whole number of shares that fits. Under one share this is 0, and Max stays disabled.
const wholeShares = amount => {
  const whole = String(amount).split(".")[0];
  return /^\d+$/.test(whole) ? whole : "0";
};
function drawTicket() {
  const quote = activeQuote();
  if (!quote) return;
  const type = $("type").value;
  for (const field of ["limit", "stop"]) {
    const needed = type.includes(field);
    $(field + "-field").hidden = !needed;
    $(field).required = needed;
    if (needed && $(field).value === "" && document.activeElement !== $(field)) $(field).value = quote.price.toFixed(2);
  }
  document.querySelectorAll("[data-side]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.side === side)));
  const price = type.includes("limit") ? Number($("limit").value) : side === "buy" ? quote.ask : quote.bid;
  const units = Number($("quantity").value);
  $("cash").textContent = money(snapshot.cash);
  $("estimate").textContent = units > 0 && price > 0 ? money(units * price) : "—";
  const held = snapshot.positions.find(p => p.symbol === symbol)?.quantity ?? "0";
  const affordable = wholeShares(maxBuyQuantity(snapshot.cash, quote.ask)), owned = wholeShares(held);
  $("can-buy").textContent = affordable; $("can-sell").textContent = owned;
  const limit = side === "buy" ? affordable : owned;
  $("max-quantity").disabled = busy || limit === "0";
  $("max-quantity").dataset.limit = limit;
  $("quantity").max = limit === "0" ? "1000000000" : limit;
  $("submit").dataset.side = side;
  $("submit").textContent = `Place ${mode === "live" ? "LIVE " : ""}${side} order · ${symbol}`;
}
function table(target, columns, rows, empty) {
  if (!rows.length) { $(target).replaceChildren(node("p", empty, "empty")); return; }
  const wrap = node("div", undefined, "table-wrap"), table = node("table"), head = table.createTHead().insertRow();
  columns.forEach(([title, numeric]) => {
    const th = node("th", title, numeric ? "numeric" : ""); th.scope = "col"; head.append(th);
  });
  const body = table.createTBody();
  rows.forEach(values => {
    const row = body.insertRow();
    values.forEach((value, i) => {
      const cell = row.insertCell(); if (columns[i][1]) cell.className = "numeric";
      if (value instanceof HTMLElement) cell.append(value); else cell.textContent = value;
    });
  });
  wrap.append(table); $(target).replaceChildren(wrap);
}
const whenText = seconds => new Intl.DateTimeFormat("en-GB", { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }).format(seconds * 1000);
function drawHistory() {
  const filter = $("order-filter").value, list = snapshot.orders.filter(o => filter === "all" || o.status === filter);
  whenChanged("history", [filter, list], () => table("history",
    [["Time"], ["Symbol"], ["Side"], ["Type"], ["Quantity", true], ["Price", true], ["Status"], ["Action"]], list.map(o => {
      const price = o.filled_price ?? o.limit_price ?? o.stop_price;
      let action = "—";
      if (o.status === "new") {
        action = node("button", "Cancel", "row-action");
        action.onclick = () => mutate(async () => { await api(`/api/orders/${o.order_id}/cancel`, {}); });
      }
      return [o.execution_time ? whenText(o.execution_time) : "—", node("strong", o.symbol), node("span", titleCase(o.side), o.side === "buy" ? "up" : "down"),
        titleCase(o.type), o.quantity, price ? money(price) : "Market", o.status === "new" ? "Open" : titleCase(o.status), action];
    }), "Your paper trades will appear here, whether you place them or a strategy does."));
}
function drawAccount() {
  const positions = snapshot.positions;
  const value = positions.reduce((total, p) => total + p.value, 0);
  whenChanged("account", [snapshot.cash, positions], () => {
    $("metrics").replaceChildren(stat("Account value", money(Number(snapshot.cash) + value), "dl"),
      stat("Buying power", money(snapshot.cash), "dl"), stat("Position value", money(value), "dl"));
    table("positions", [["Symbol"], ["Quantity", true], ["Average cost", true], ["Market value", true], ["Unrealized P&L", true], ["Realized P&L", true]],
      positions.map(p => [node("strong", p.symbol), p.quantity, p.average === null ? "—" : money(p.average),
        money(p.value), node("span", money(p.unrealized), direction(p.unrealized)), money(p.realized)]), "Filled paper orders will appear here as positions.");
  });
  drawHistory();
}
function drawOverview() {
  const result = snapshot.performance, change = result.change;
  $("home-equity").textContent = money(result.equity);
  const percent = result.percent === null ? "" : ` (${signed(result.percent)}%)`;
  $("home-return").className = direction(change);
  $("home-return").textContent = `${signed(change)}${percent}`.replace(/^([+−])/, "$1$");
  $("range-description").textContent = periodNames[result.period];
  document.querySelectorAll("[data-period]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.period === result.period)));
  drawPerformance($("performance"), result.points);
}
const clockFormat = new Intl.DateTimeFormat("en-GB", { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "UTC" });
const showClock = seconds => { const text = clockFormat.format(new Date(seconds * 1000)) + " UTC"; $("clock").textContent = text; $("clock-chart").textContent = text; };
function render() {
  const q = activeQuote(), bars = snapshot.bars.slice(-60);
  $("symbol").textContent = q.symbol; $("company").textContent = q.name;
  $("exchange").textContent = q.exchange + " / " + q.currency;
  $("price").textContent = money(q.price);
  $("change").className = "delta " + direction(q.change);
  $("change").textContent = `${signed(q.change)} (${signed(q.percent)}%) · 1h`;
  showClock(snapshot.clock);
  $("instrument-search").placeholder = q.symbol;
  syncTimeframes();
  if (bars.length) whenChanged("stats", bars.map(b => b.close), () => $("stats").replaceChildren(stat("Open", money(bars[0].open)), stat("High", money(Math.max(...bars.map(b => b.high)))),
    stat("Low", money(Math.min(...bars.map(b => b.low)))), stat("Volume", new Intl.NumberFormat("en-US", { notation: "compact" }).format(bars.reduce((v, b) => v + b.volume, 0)))));
  backtest.refreshRuns(); drawOverview(); drawMarket(); drawChart(); drawTicket(); drawAccount();
}
function route() {
  const hash = location.hash.slice(1), view = Object.hasOwn(views, hash) ? hash : "desk";
  Object.keys(views).forEach(id => $(id).hidden = id !== view);
  document.body.dataset.view = view;
  $("chart-controls").hidden = view !== "desk";
  (view === "portfolio" ? $("portfolio-positions") : $("dock-positions")).append($("positions"));
  document.querySelectorAll("nav a").forEach(a => {
    if (a.hash === "#" + view) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  $("page-title").textContent = views[view];
  document.title = views[view] + " · VirtualBroker";
  drawChart();
  backtest.show(view);
}
async function mutate(action, statusId = "status") {
  if (busy) return;
  busy = true; setControls(); message(statusId);
  let notice = "";
  try { notice = await action() || ""; }
  catch (error) { notice = error.message; }
  await refresh();
  if (notice) message(statusId, notice);
  busy = false; setControls();
}
$("ticket-form").onsubmit = event => {
  event.preventDefault();
  if (!snapshot || symbol !== snapshot.symbol) return;
  const type = $("type").value;
  const data = { symbol, side, type, quantity: $("quantity").value };
  if (type.includes("limit")) data.limit_price = $("limit").value;
  if (type.includes("stop")) data.stop_price = $("stop").value;
  const terms = JSON.stringify(data);
  if (pendingSubmission?.terms !== terms) pendingSubmission = { terms, key: crypto.randomUUID() };
  mutate(async () => {
    try {
      const { order } = await api("/api/orders", { ...data, request_id: pendingSubmission.key });
      pendingSubmission = null;
      if (order.status === "filled") return `Filled ${order.quantity} ${order.symbol} at ${money(order.filled_price)}.`;
      return order.status === "new" ? "Order open. It fills when the market reaches your price." : "Paper order cancelled.";
    } catch (error) { if (error.http) pendingSubmission = null; throw error; }
  }, "receipt");
};
$("periods").onclick = e => {
  if (e.target.dataset.period && !busy) { period = e.target.dataset.period; refresh(); }
};
$("max-quantity").onclick = () => {
  const limit = $("max-quantity").dataset.limit;
  if (limit && fitsQuantity(limit, "1000000000")) { $("quantity").value = limit; drawTicket(); }
};
let searchTimer = 0, searchId = 0;
function chooseInstrument(code) {
  $("instrument-search").value = ""; hideResults();
  selectSymbol(code);
}
function hideResults() { $("search-results").hidden = true; $("instrument-search").setAttribute("aria-expanded", "false"); }
$("instrument-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  const text = $("instrument-search").value.trim(), id = ++searchId;
  if (!text) return hideResults();
  searchTimer = setTimeout(async () => {
    try {
      const matches = await api(`/api/instruments?q=${encodeURIComponent(text)}`);
      if (id !== searchId) return;
      const items = matches.slice(0, 8).map(m => {
        const option = node("button", undefined, "search-option");
        option.type = "button"; option.setAttribute("role", "option");
        option.append(node("strong", m.symbol), node("span", m.name));
        option.onclick = () => chooseInstrument(m.symbol);
        return option;
      });
      if (!items.length) items.push(node("p", "No matching instruments", "empty"));
      $("search-results").replaceChildren(...items);
      $("search-results").hidden = false; $("instrument-search").setAttribute("aria-expanded", "true");
    } catch { hideResults(); }
  }, 150);
});
$("instrument-search").addEventListener("keydown", e => {
  if (e.key === "Escape") hideResults();
  if (e.key === "Enter") { e.preventDefault(); $("search-results").querySelector("button")?.click(); }
});
document.addEventListener("pointerdown", e => { if (!$("search-box").contains(e.target)) hideResults(); });
new ResizeObserver(() => { if (snapshot) drawPerformance($("performance"), snapshot.performance.points); }).observe($("performance"));
$("interval-select").onchange = () => {
  if (busy) { $("interval-select").value = interval; return; }
  activeRange = null;
  interval = $("interval-select").value;
  priceChart.setLoading("Loading…");  // the chart shows work in progress while a long history is prepared
  syncTimeframes();
  refresh();
};
document.querySelectorAll("[data-tf]").forEach(b => b.onclick = () => {
  if (busy || b.dataset.tf === interval) return;
  $("interval-select").value = b.dataset.tf;
  $("interval-select").onchange();
});
document.querySelectorAll("[data-range]").forEach(b => b.onclick = async () => {
  if (busy) return;
  const name = b.dataset.range;
  let [size, bars] = RANGES[name];
  if (name === "YTD") {
    const now = new Date((lastTick ?? Date.now() / 1000) * 1000);
    bars = Math.max(2, Math.ceil((now.getTime() - Date.UTC(now.getUTCFullYear(), 0, 1)) / 86400000) + 1);
  }
  if (size !== interval) {
    interval = size; $("interval-select").value = size;
    priceChart.setLoading("Loading…");
    if (!await refresh()) return;
  }
  activeRange = name; syncTimeframes();
  priceChart.showLast(bars);
});
// ---- theme ----
function applyTheme(name, announce = true) {
  document.documentElement.dataset.theme = name;
  try { localStorage.setItem("vb.theme", name); } catch { /* private mode */ }
  const toggle = $("theme-toggle");
  toggle.firstElementChild.textContent = name === "dark" ? "☾" : "☀";
  toggle.setAttribute("aria-label", name === "dark" ? "Switch to light theme" : "Switch to dark theme");
  if (announce) window.dispatchEvent(new CustomEvent("vb-themechange", { detail: name }));
}
$("theme-toggle").onclick = () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
applyTheme(appTheme(), false);
// ---- docks ----
function showDock(name) {
  dockTab = name;
  document.querySelectorAll("[data-dock]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.dock === name)));
  for (const id of ["portfolio", "positions", "history", "options"]) $("dock-" + id).hidden = id !== name;
  options?.visible(name === "options");
  document.querySelector(".dock-tabs").dataset.tab = name;
  try { localStorage.setItem("vb.dock", name); } catch { /* ignore */ }
}
function setDockCollapsed(collapsed) {
  $("bottom-dock").dataset.collapsed = String(collapsed);
  $("dock-collapse").setAttribute("aria-expanded", String(!collapsed));
  $("dock-collapse").setAttribute("aria-label", collapsed ? "Expand panel" : "Collapse panel");
  try { localStorage.setItem("vb.dock.collapsed", String(collapsed)); } catch { /* ignore */ }
}
document.querySelectorAll("[data-dock]").forEach(b => b.onclick = () => { showDock(b.dataset.dock); setDockCollapsed(false); });
$("dock-collapse").onclick = () => setDockCollapsed($("bottom-dock").dataset.collapsed !== "true");
document.querySelectorAll("[data-collapse]").forEach(b => b.onclick = () => {
  const target = $(b.dataset.collapse), open = target.hidden;
  target.hidden = !open; b.setAttribute("aria-expanded", String(open));
});
try { showDock(localStorage.getItem("vb.dock") || "portfolio"); setDockCollapsed(localStorage.getItem("vb.dock.collapsed") === "true"); }
catch { showDock("portfolio"); }
document.querySelectorAll("[data-side]").forEach(b => b.onclick = () => {
  side = b.dataset.side; message("receipt"); drawTicket();
});
$("less").onclick = () => { $("quantity").value = Math.max(1, Number($("quantity").value) - 1); drawTicket(); };
$("more").onclick = () => { $("quantity").value = Number($("quantity").value) + 1; drawTicket(); };
$("ticket-form").addEventListener("input", () => { message("receipt"); drawTicket(); });
$("order-filter").onchange = () => { if (snapshot) drawHistory(); };
// ---- live market stream ----
const stream = openStream({
  onSnapshot(m) {
    if (`${m.symbol}|${m.interval}` !== `${symbol}|${interval}`) return;
    liveBars = m.bars; liveKey = `${m.symbol}|${m.interval}`;
    drawChart();
  },
  onCandle(m) {
    if (liveKey !== `${m.symbol}|${m.interval}` || !chartOptions) return;
    const last = liveBars.at(-1);
    if (last && last.time === m.bar.time) liveBars[liveBars.length - 1] = m.bar;
    else if (!last || m.bar.time > last.time) { liveBars.push(m.bar); if (liveBars.length > 20000) liveBars.shift(); }
    priceChart.setData(liveBars, chartOptions);
    $("price").textContent = money(m.bar.close);
  },
  onQuotes(m) {
    showClock(m.clock);
    for (const [code, quote] of Object.entries(m.quotes)) {
      const row = rows.get(code), base = bases[code];
      if (!row) continue;
      row.price.textContent = quote.price.toFixed(2);
      if (base) {
        const percent = 100 * (quote.price / base - 1);
        row.chg.className = row.delta.className = "delta " + direction(percent);
        row.chg.textContent = signed(quote.price - base);
        row.delta.textContent = signed(percent) + "%";
      }
    }
  },
  onReset() { subscribedKey = ""; liveBars = []; liveKey = ""; resetForMode(); },
  onConnection(open) { if (!open) { subscribedKey = ""; liveKey = ""; } else ensureSubscription(); },
});
function ensureSubscription() {
  const key = `${symbol}|${interval}`;
  if (subscribedKey === key || !stream.connected || !snapshot) return;
  subscribedKey = key;
  stream.subscribe(symbol, interval);
}

// ---- trading mode: paper, live or debug ----
function applyMode(next) {
  mode = next;
  document.body.dataset.mode = next;
  document.querySelectorAll("#mode-switch [data-mode]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mode === next)));
  const banner = next === "live" ? "LIVE: real orders on your Interactive Brokers account." : "";  // the mode switch already says the rest
  $("mode-banner").textContent = banner;
  $("mode-banner").hidden = !banner;
}
function resetForMode() {
  lastDrawn.clear(); rows.clear(); liveBars = []; liveKey = ""; subscribedKey = ""; snapshot = null; chartOptions = null;
  options.reset();
  $("markets").replaceChildren();
  return refresh();
}
$("mode-switch").onclick = async event => {
  const wanted = event.target.dataset?.mode;
  if (!wanted || wanted === mode || busy) return;
  busy = true; setControls(); message("status", "Switching…");
  try {
    const result = await api("/api/mode", { mode: wanted });
    message("status");
    if (result.mode === wanted) { applyMode(wanted); priceChart.setLoading("Loading…"); await resetForMode(); }  // show the new mode at once
  } catch (error) { message("status", error.message); }
  busy = false; setControls();
};
window.addEventListener("hashchange", route);
const backtest = initBacktest({ $, node, api, money, table });
route(); refresh();
setInterval(poll, 1000);
