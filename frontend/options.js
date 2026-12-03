// The Options panel: the chain (implied volatility, call wall, put wall, per-strike data), an order builder for single options and
// vertical spreads, the simulated option account, and the recorded history of IV and walls. The same levels are drawn on the chart.
// Chains are fetched on demand and kept on the server, so this polls slowly.
const POLL_MS = 300_000;
const BOOK_MS = 20_000;
const MULTIPLIER = 100;
const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const fixed = (v, d = 2) => Number.isFinite(v) ? v.toFixed(d) : "—";
const percent = v => Number.isFinite(v) ? (v * 100).toFixed(1) + "%" : "—";
const size = v => Number.isFinite(v) ? compact.format(v) : "—";
const money = v => Number.isFinite(v) ? usd.format(v) : "—";
const signedMoney = v => Number.isFinite(v) ? (v < 0 ? "−" : "+") + usd.format(Math.abs(v)) : "—";
const expiryText = e => `${e.slice(0, 4)}-${e.slice(4, 6)}-${e.slice(6)}`;
const requestId = () => (crypto.randomUUID?.() ?? String(Math.random()).slice(2) + Date.now()).replace(/-/g, "").slice(0, 32);

// What one share of a leg costs to buy (the ask) or fetches when sold (the bid); the last price or close stands in without a quote.
function legPrice(side, how) {
  if (!side) return null;
  const edge = how === "buy" ? side.ask : side.bid;
  return (edge > 0 ? edge : null) ?? side.last ?? side.close ?? null;
}

export function initOptions({ $, node, api, chart }) {
  const root = $("options");
  let symbol = "", expiry = null, data = null, busy = false, timer = null, shown = false, error = "", wanted = 0;
  let view = "chain", legs = [], book = null, bookError = "", message = "", history = [], levelsOn = true, lv = null, lvBusy = false;
  try { levelsOn = localStorage.getItem("vb.options.levels") !== "false"; } catch { /* private mode */ }

  // ---- layout ----
  const select = node("select"), refresh = node("button", "⟳"), toggle = node("button", "Walls on chart"), status = node("span", "", "caption");
  select.setAttribute("aria-label", "Expiry"); select.title = "Which expiry to show";
  refresh.type = toggle.type = "button"; refresh.className = "icon-btn"; refresh.title = "Fetch the chain again now"; refresh.setAttribute("aria-label", "Refresh");
  toggle.className = "row-action"; toggle.title = "Add or remove the option walls indicator on the price chart: shaded bands at the strikes with the most call and put open interest";
  const tabs = node("div", "", "opt-tabs");
  const tabButtons = {};
  for (const [id, label] of [["chain", "Chain"], ["history", "History"], ["positions", "Positions"]]) {
    const button = node("button", label, "row-action"); button.type = "button"; button.onclick = () => show(id);
    tabs.append(button); tabButtons[id] = button;
  }
  const bar = node("div", "", "opt-bar"); bar.append(tabs, select, refresh, toggle, status);
  const chips = node("div", "", "opt-chips"), builder = node("div", "", "opt-builder"), body = node("div", "", "opt-body");
  root.replaceChildren(bar, chips, builder, body);

  const chip = (label, value, tone, tip) => {
    const el = node("div", "", "opt-chip" + (tone ? " " + tone : "")); el.append(node("span", label, "caption"), node("b", value));
    if (tip) el.title = tip;
    return el;
  };
  const px = (s, key) => !s ? "—" : fixed(key === "px" ? (s.bid && s.ask ? (s.bid + s.ask) / 2 : s.last ?? s.close) : s[key]);

  // ---- the walls indicator on the chart ----
  const indicator = () => chart.indicatorList.find(i => i.id === "optwalls");
  const wantedExpiries = () => indicator()?.params.expiries ?? 4;
  function sync() {
    levelsOn = Boolean(indicator());
    chart.setOptionData(levelsOn ? lv : null);
    toggle.classList.toggle("active", levelsOn);
    if (!levelsOn || !symbol) return;
    if (!data && !busy) load();
    else if (data && (!lv || lv.expiries.length !== Math.min(wantedExpiries(), data.expirations.length))) loadLevels();
  }
  // Strike levels over several expiries: slower than one chain (each expiry is its own fetch), so the chart waits for it quietly.
  async function loadLevels(force = false) {
    if (!symbol || lvBusy || !levelsOn) return;
    const mine = symbol;
    lvBusy = true;
    try {
      const result = await api(`/api/options/levels?symbol=${encodeURIComponent(symbol)}&expiries=${wantedExpiries()}${force ? "&fresh=1" : ""}`);
      if (mine === symbol) { lv = result; chart.setOptionData(lv); renderBody(); }
    } catch (failure) {
      if (mine === symbol) { lv = null; error = failure.message; render(); }
    } finally { lvBusy = false; }
    if (levelsOn && symbol === mine && lv && lv.expiries.length !== Math.min(wantedExpiries(), data?.expirations.length ?? 99)) loadLevels();
  }

  // ---- the order builder ----
  const rowAt = strike => data?.rows.find(r => r.strike === strike);
  function sideOf(leg) { return leg.right === "C" ? rowAt(leg.strike)?.call : rowAt(leg.strike)?.put; }
  function describeLegs() {
    if (legs.length === 1) return `${legs[0].side === "buy" ? "Buy" : "Sell"} ${fixed(legs[0].strike)} ${legs[0].right === "C" ? "call" : "put"}`;
    if (legs.length === 2) {
      const [a, b] = legs, long = a.side === "buy" ? a : b, short = a.side === "buy" ? b : a;
      const debit = (long.right === "C") === (long.strike < short.strike);  // bull call and bear put pay up front
      return `${debit ? "Debit" : "Credit"} ${long.right === "C" ? "call" : "put"} spread ${fixed(long.strike)}/${fixed(short.strike)}`;
    }
    return "";
  }
  function legsValid() {
    if (legs.length === 1) return true;
    if (legs.length !== 2) return false;
    const [a, b] = legs;
    return a.right === b.right && a.strike !== b.strike && a.side !== b.side;
  }
  function estimate() {
    let net = 0;
    for (const leg of legs) {
      const price = legPrice(sideOf(leg), leg.side);
      if (price === null) return null;
      net += leg.side === "buy" ? price : -price;
    }
    return net;
  }
  function renderBuilder() {
    builder.hidden = view !== "chain";
    if (view !== "chain") return;
    const parts = [];
    const list = node("div", "", "opt-legs");
    legs.forEach((leg, i) => {
      const tag = node("button", `${leg.side === "buy" ? "Buy" : "Sell"} ${fixed(leg.strike)} ${leg.right}`, "opt-leg " + leg.side);
      tag.type = "button"; tag.title = "Click to flip between buy and sell; the × removes it";
      tag.onclick = () => { leg.side = leg.side === "buy" ? "sell" : "buy"; renderBuilder(); };
      const remove = node("button", "×", "opt-leg-x"); remove.type = "button"; remove.setAttribute("aria-label", "Remove leg");
      remove.onclick = () => { legs.splice(i, 1); renderBuilder(); };
      const wrap = node("span", "", "opt-leg-wrap"); wrap.append(tag, remove); list.append(wrap);
    });
    if (!legs.length) list.append(node("span", "Click a price in the chain to start an order. Click two strikes of the same side for a vertical spread.", "caption"));
    parts.push(list);
    if (legs.length) {
      const quantity = node("input"), type = node("select"), limit = node("input"), place = node("button", "Place order", "opt-place");
      quantity.type = "number"; quantity.min = "1"; quantity.step = "1"; quantity.value = builder.dataset.qty || "1"; quantity.setAttribute("aria-label", "Contracts"); quantity.title = "Number of contracts (each is 100 shares)";
      type.append(new Option("Market", "market"), new Option("Limit", "limit")); type.value = builder.dataset.type || "market"; type.setAttribute("aria-label", "Order type");
      limit.type = "number"; limit.step = "0.01"; limit.placeholder = "Net price"; limit.value = builder.dataset.limit || ""; limit.hidden = type.value !== "limit";
      limit.title = "Net price per share: a debit is positive, a credit negative"; limit.setAttribute("aria-label", "Limit price");
      place.type = "button";
      const info = node("span", "", "caption opt-estimate");
      const refreshEstimate = () => {
        builder.dataset.qty = quantity.value; builder.dataset.type = type.value; builder.dataset.limit = limit.value; limit.hidden = type.value !== "limit";
        const net = estimate(), n = Math.max(1, Math.round(Number(quantity.value) || 1));
        const width = legs.length === 2 ? Math.abs(legs[0].strike - legs[1].strike) : null;
        info.textContent = !legsValid() ? "A spread needs the same right, two strikes, one bought and one sold." :
          net === null ? "No price for a leg yet." :
          `${describeLegs()} · ${net >= 0 ? "debit" : "credit"} ${fixed(Math.abs(net))} per share = ${money(Math.abs(net) * MULTIPLIER * n)}` +
          (width !== null ? ` · max ${net >= 0 ? "loss" : "loss"} ${money((net >= 0 ? net : width - Math.abs(net)) * MULTIPLIER * n)}, max profit ${money((net >= 0 ? width - net : Math.abs(net)) * MULTIPLIER * n)}` : "");
        place.disabled = !legsValid();
      };
      quantity.oninput = type.onchange = limit.oninput = refreshEstimate;
      place.onclick = async () => {
        place.disabled = true; message = "";
        try {
          const body = { symbol, expiry: data.expiry, legs: legs.map(l => ({ right: l.right, strike: l.strike, side: l.side })),
            quantity: Math.max(1, Math.round(Number(quantity.value) || 1)), type: type.value, request_id: requestId() };
          if (type.value === "limit") body.limit_price = Number(limit.value);
          const { order } = await api("/api/option-orders", body);
          message = order.status === "filled" ? `Filled at ${fixed(order.net_price)} per share.` : order.status === "working" ? "Limit order working." : `Order ${order.status}.`;
          legs = []; await loadBook();
        } catch (failure) { message = failure.message; }
        renderBuilder();
      };
      refreshEstimate();
      const row = node("div", "", "opt-order-row"); row.append(quantity, type, limit, place, info);
      parts.push(row);
    }
    if (message) parts.push(node("div", message, "caption opt-message"));
    builder.replaceChildren(...parts);
  }
  function toggleLeg(strike, right) {
    const at = legs.findIndex(l => l.strike === strike && l.right === right);
    if (at === -1) { if (legs.length >= 2) legs.shift(); legs.push({ strike, right, side: legs.length && legs[0].right === right ? (legs[0].side === "buy" ? "sell" : "buy") : "buy" }); }
    else if (legs[at].side === "buy") legs[at].side = "sell";
    else legs.splice(at, 1);
    message = "";
    renderBuilder(); renderBody();
  }

  // ---- the chain view ----
  function renderChain() {
    if (!data) return [];
    const s = data.summary;
    const head = node("div", "", "opt-row opt-head");
    for (const label of ["OI", "Vol", "IV", "Price", "Strike", "Price", "IV", "Vol", "OI"]) head.append(node("span", label));
    const maxOi = Math.max(1, ...data.rows.flatMap(r => [r.call?.oi ?? 0, r.put?.oi ?? 0]));
    const nearest = data.rows.reduce((best, r) => Math.abs(r.strike - data.spot) < Math.abs(best.strike - data.spot) ? r : best, data.rows[0]);
    const rows = data.rows.map(r => {
      const row = node("div", "", "opt-row" + (r === nearest ? " atm" : "") + (r.strike === s.call_wall ? " call-wall" : "") + (r.strike === s.put_wall ? " put-wall" : ""));
      const cells = [size(r.call?.oi), size(r.call?.volume), percent(r.call?.iv), px(r.call, "px"), fixed(r.strike), px(r.put, "px"), percent(r.put?.iv), size(r.put?.volume), size(r.put?.oi)];
      cells.forEach((text, i) => {
        const cell = node("span", text, i === 4 ? "strike" : "");
        if (i === 3 || i === 5) {
          const right = i === 3 ? "C" : "P", pick = legs.find(l => l.strike === r.strike && l.right === right);
          cell.classList.add("pick"); if (pick) cell.classList.add(pick.side === "buy" ? "picked-buy" : "picked-sell");
          cell.title = "Click to buy it, click again to sell it, once more to drop it";
          cell.onclick = () => toggleLeg(r.strike, right);
        }
        row.append(cell);
      });
      row.style.setProperty("--call-oi", `${100 * (r.call?.oi ?? 0) / maxOi}%`);
      row.style.setProperty("--put-oi", `${100 * (r.put?.oi ?? 0) / maxOi}%`);
      return row;
    });
    return [head, ...rows];
  }

  // ---- the simulated account ----
  function renderPositions() {
    if (bookError) return [node("p", bookError, "caption")];
    if (!book) return [node("p", "Loading…", "caption")];
    const out = [];
    const totals = node("div", "", "opt-chips");
    totals.append(chip("Positions value", money(book.value), "", "What closing everything would be worth at the mid prices"),
      chip("Margin reserved", money(book.reserved), "", "Cash set aside for short options and spreads"),
      chip("Realized profit", signedMoney(book.realized), book.realized >= 0 ? "up" : "down"), chip("Fees paid", money(book.fees), "", "$0.65 per contract per leg"));
    out.push(totals);
    const table = node("div", "", "opt-list");
    const head = node("div", "", "opt-list-row opt-head");
    for (const label of ["Position", "Expiry", "Qty", "Entry", "Mark", "P&L", ""]) head.append(node("span", label));
    table.append(head);
    if (!book.positions.length) table.append(node("p", "No open option positions.", "caption"));
    for (const p of book.positions) {
      const row = node("div", "", "opt-list-row"), close = node("button", "Close", "row-action");
      close.type = "button"; close.title = "Close the whole position at the market";
      close.onclick = async () => {
        close.disabled = true;
        try { await api(`/api/option-positions/${p.id}/close`, { request_id: requestId() }); message = ""; } catch (failure) { bookError = ""; message = failure.message; }
        await loadBook(); renderBody();
      };
      const pnl = node("span", signedMoney(p.unrealized), p.unrealized >= 0 ? "up" : "down");
      row.append(node("span", `${p.symbol} ${p.name}`), node("span", expiryText(p.expiry)), node("span", String(p.qty)), node("span", fixed(Math.abs(p.entry)) + (p.entry < 0 ? " cr" : " dr")),
        node("span", fixed(p.mark === null ? NaN : Math.abs(p.mark))), pnl, close);
      table.append(row);
    }
    out.push(table);
    const working = book.orders.filter(o => o.status === "working");
    if (working.length) {
      const box = node("div", "", "opt-list");
      box.append(node("p", "Working orders", "caption"));
      for (const o of working) {
        const row = node("div", "", "opt-list-row"), cancel = node("button", "Cancel", "row-action");
        cancel.type = "button";
        cancel.onclick = async () => { try { await api(`/api/option-orders/${o.id}/cancel`, {}); } catch { /* already gone */ } await loadBook(); renderBody(); };
        row.append(node("span", `${o.symbol} ${o.legs.map(l => `${l.side === "buy" ? "B" : "S"} ${l.strike} ${l.right}`).join(" / ")}`), node("span", expiryText(o.expiry)),
          node("span", String(o.quantity)), node("span", `limit ${fixed(o.limit_price)}`), node("span", ""), node("span", ""), cancel);
        box.append(row);
      }
      out.push(box);
    }
    const done = book.orders.filter(o => o.status !== "working").slice(0, 8);
    if (done.length) {
      out.push(node("p", "Recent orders", "caption"));
      for (const o of done) {
        const row = node("div", "", "opt-list-row dim");
        row.append(node("span", o.legs.length ? `${o.symbol} ${o.legs.map(l => `${l.side === "buy" ? "B" : "S"} ${l.strike} ${l.right}`).join(" / ")}` : `${o.symbol} expired`),
          node("span", expiryText(o.expiry)), node("span", String(o.quantity)), node("span", o.net_price === null ? "" : fixed(o.net_price)),
          node("span", o.status), node("span", o.realized !== undefined ? signedMoney(o.realized) : ""), node("span", o.note));
        out.push(row);
      }
    }
    return out;
  }

  // ---- the history view ----
  function drawLine(canvas, points, series, title, format) {
    const ratio = window.devicePixelRatio || 1, width = canvas.clientWidth || 600, height = canvas.clientHeight || 120;
    canvas.width = width * ratio; canvas.height = height * ratio;
    const ctx = canvas.getContext("2d"); ctx.scale(ratio, ratio); ctx.clearRect(0, 0, width, height);
    const t = chart.theme, pad = { l: 8, r: 58, t: 18, b: 6 };
    ctx.font = "11px sans-serif"; ctx.fillStyle = t.text; ctx.textBaseline = "top"; ctx.fillText(title, pad.l, 2);
    const values = series.flatMap(s => points.map(p => p[s.key]).filter(Number.isFinite));
    if (points.length < 2 || !values.length) { ctx.fillText("History builds as chains are fetched: nothing recorded for this expiry yet.", pad.l, height / 2); return; }
    const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1;
    const t0 = points[0].asof, t1 = points.at(-1).asof || t0 + 1;
    const x = a => pad.l + (a - t0) / Math.max(t1 - t0, 1) * (width - pad.l - pad.r), y = v => pad.t + (1 - (v - lo) / span) * (height - pad.t - pad.b);
    ctx.strokeStyle = t.grid; ctx.lineWidth = 1;
    for (const v of [lo, (lo + hi) / 2, hi]) { ctx.beginPath(); ctx.moveTo(pad.l, y(v)); ctx.lineTo(width - pad.r, y(v)); ctx.stroke(); ctx.fillStyle = t.text; ctx.textBaseline = "middle"; ctx.fillText(format(v), width - pad.r + 4, y(v)); }
    for (const s of series) {
      ctx.strokeStyle = s.color(t); ctx.lineWidth = 1.5; ctx.setLineDash(s.dash ?? []); ctx.beginPath();
      let started = false;
      for (const p of points) {
        if (!Number.isFinite(p[s.key])) continue;
        started ? ctx.lineTo(x(p.asof), y(p[s.key])) : ctx.moveTo(x(p.asof), y(p[s.key])); started = true;
      }
      ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.textBaseline = "top"; let at = width - pad.r - 4; ctx.textAlign = "right";
    for (const s of series.slice().reverse()) { ctx.fillStyle = s.color(t); ctx.fillText(s.label, at, 2); at -= ctx.measureText(s.label).width + 12; }
    ctx.textAlign = "left";
  }
  function renderHistory() {
    const points = history.filter(p => !data || p.expiry === data.expiry);
    const iv = node("canvas", "", "opt-canvas"), levels = node("canvas", "", "opt-canvas");
    queueMicrotask(() => {
      drawLine(iv, points, [{ key: "atm_iv", label: "ATM IV", color: t => t.line }], `${symbol} implied volatility (${data ? expiryText(data.expiry) : ""})`, v => percent(v));
      drawLine(levels, points, [{ key: "spot", label: "Price", color: t => t.strong }, { key: "call_wall", label: "Call wall", color: t => t.down, dash: [5, 3] },
        { key: "put_wall", label: "Put wall", color: t => t.up, dash: [5, 3] }, { key: "max_pain", label: "Max pain", color: () => "#9575cd", dash: [2, 3] }], "Price and walls", v => fixed(v));
    });
    return [iv, levels];
  }

  // ---- drawing the panel ----
  function renderBody() {
    for (const [id, button] of Object.entries(tabButtons)) button.classList.toggle("active", id === view);
    select.hidden = view === "positions";
    if (view === "positions") { chips.replaceChildren(); body.replaceChildren(...renderPositions()); renderBuilder(); return; }
    if (!data) { chips.replaceChildren(); body.replaceChildren(); renderBuilder(); return; }
    const s = data.summary;
    chips.replaceChildren(
      chip("Implied vol", percent(s.atm_iv), "", "At-the-money implied volatility of this expiry (the nearest strike's call and put)"),
      chip("Expected move", s.expected_move ? `±${fixed(s.expected_move)} (${fixed(100 * s.expected_move / data.spot, 1)}%)` : "—", "", "One standard deviation to expiry implied by the volatility"),
      chip("Call wall", s.call_wall ? `${fixed(s.call_wall)} · ${size(s.call_wall_oi)}` : "—", "down", "Strike at or above the price with the most call open interest: often acts as resistance"),
      chip("Put wall", s.put_wall ? `${fixed(s.put_wall)} · ${size(s.put_wall_oi)}` : "—", "up", "Strike at or below the price with the most put open interest: often acts as support"),
      chip("Max pain", s.max_pain ? fixed(s.max_pain) : "—", "", "Strike where option holders in total would lose the most at expiry"),
      chip("Put/call OI", fixed(s.put_call_oi), "", "Total put open interest divided by total call open interest in the strikes shown"),
      ...(lv ? [chip("Net GEX", `${lv.summary.net_gex < 0 ? "−" : ""}$${compact.format(Math.abs(lv.summary.net_gex))}`, lv.summary.net_gex >= 0 ? "up" : "down",
          `Call GEX minus put GEX over ${lv.expiries.length} expiries, in dollars per 1% move. Positive: dealers' hedging tends to dampen moves; negative: amplify them (assuming customers are long calls and short puts)`),
        chip("Gamma flip", lv.summary.gamma_flip ? fixed(lv.summary.gamma_flip) : "—", "", "The price where net GEX changes sign"),
        chip("Walls by GEX", `${lv.summary.walls.gex.put ? fixed(lv.summary.walls.gex.put) : "—"} / ${lv.summary.walls.gex.call ? fixed(lv.summary.walls.gex.call) : "—"}`, "", "Put wall / call wall ranked by gamma exposure over the expiries combined")] : []));
    body.replaceChildren(...(view === "history" ? renderHistory() : renderChain()));
    renderBuilder();
  }
  function render() {
    toggle.setAttribute("aria-pressed", String(levelsOn));
    status.textContent = error || (data ? `${data.source === "simulated" ? "Simulated · " : ""}${symbol} · updated ${new Date(data.asof * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : busy ? "Loading…" : "");
    status.className = "caption" + (error ? " down" : "");
    if (data) { select.replaceChildren(...data.expirations.map(e => new Option(expiryText(e), e))); select.value = data.expiry; }
    renderBody();
    toggle.classList.toggle("active", levelsOn);
  }

  // ---- loading ----
  async function load(force = false) {
    if (!symbol || busy) return;
    const mine = ++wanted;
    busy = true; error = ""; render();
    try {
      const result = await api(`/api/options?symbol=${encodeURIComponent(symbol)}${expiry ? `&expiry=${expiry}` : ""}${force ? "&fresh=1" : ""}`);
      if (mine !== wanted || result.symbol !== symbol) return;
      data = result; expiry = result.expiry; legs = legs.filter(l => rowAt(l.strike));
      if (levelsOn) loadLevels(force);
      try { history = (await api(`/api/options/history?symbol=${encodeURIComponent(symbol)}`)).points; } catch { history = []; }
    } catch (failure) {
      if (mine === wanted) { data = null; error = failure.message; }
    } finally {
      busy = false; render();
    }
  }
  async function loadBook() {
    try { book = await api("/api/option-book"); bookError = ""; }
    catch (failure) { book = null; bookError = failure.message; }
  }
  function show(next) {
    view = next;
    if (next === "positions") loadBook().then(renderBody);
    render();
  }
  function schedule() {
    clearInterval(timer);
    timer = setInterval(() => { if (shown || levelsOn) load(); }, POLL_MS);
    setInterval(() => { if (shown && view === "positions") loadBook().then(renderBody); }, BOOK_MS);
  }

  select.onchange = () => { expiry = select.value; legs = []; load(); };
  refresh.onclick = () => { lv = null; load(true); };
  toggle.onclick = () => {
    const item = indicator();
    if (item) chart.removeIndicator(item.uid); else chart.addIndicator("optwalls");
  };
  const prior = chart.options.onIndicators;  // the indicator menu redraws itself; this also follows the walls indicator
  chart.options.onIndicators = () => { prior?.(); sync(); render(); };
  schedule();
  render();
  sync();

  return {
    // The chart's symbol changed (or the market mode did): drop the old chain and fetch the new one.
    follow(next) {
      if (next === symbol) return;
      symbol = next; expiry = null; data = null; lv = null; error = ""; legs = []; history = [];
      render();
      if (shown || levelsOn) setTimeout(() => { if (symbol === next) load(); }, 600);
    },
    reset() { symbol = ""; expiry = null; data = null; lv = null; error = ""; legs = []; book = null; history = []; chart.setOptionData(null); render(); },
    visible(on) { shown = on; if (on && !data && !busy) load(); if (on && view === "positions") loadBook().then(renderBody); },
  };
}
