import { initLab } from "./lab.js";

// The Strategies and Backtest pages. Strategies are Python plugins discovered by the server.
const when = seconds => new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" }).format(seconds * 1000);

export function initBacktest({ $, node, api, money, table }) {
  let strategies = [], loaded = false;
  const lab = initLab({ $, node, api, money });

  async function loadStrategies() {
    try {
      const data = await api("/api/strategies");
      strategies = data.strategies;
      renderStrategies(data.errors);
      renderPicker();
      loaded = true;
    } catch (error) {
      $("strategy-list").replaceChildren(node("p", `Could not load strategies. ${error.message}`, "empty"));
    }
  }

  function paramSummary(strategy) {
    const list = node("dl", undefined, "strategy-params");
    for (const p of strategy.params) {
      const item = node("div");
      item.append(node("dt", p.label), node("dd", `${p.default} (${p.min}–${p.max})`));
      list.append(item);
    }
    return list;
  }

  function renderStrategies(errors) {
    const cards = strategies.map(strategy => {
      const card = node("article", undefined, "strategy-card panel");
      const code = node("pre", undefined, "strategy-code");
      code.hidden = true;
      const view = node("button", "View code", "row-action");
      view.type = "button";
      view.onclick = async () => {
        if (code.hidden && !code.textContent) {
          try { code.textContent = (await api(`/api/strategies/${strategy.id}/source`)).source; }
          catch (error) { code.textContent = error.message; }
        }
        code.hidden = !code.hidden;
        view.textContent = code.hidden ? "View code" : "Hide code";
      };
      const run = node("button", "Backtest", "outline");
      run.type = "button";
      run.onclick = () => { lab.useStrategy(strategy.id); location.hash = "#backtest"; };
      const actions = node("div", undefined, "strategy-actions");
      actions.append(run, view);
      card.append(node("h3", strategy.name), node("code", strategy.file, "strategy-file"),
        node("p", strategy.description, "strategy-description"), paramSummary(strategy), actions, code);
      return card;
    });
    $("strategy-list").replaceChildren(...(cards.length ? cards : [node("p", "No strategies found. Add a .py file to the strategies/ folder.", "empty")]));
    $("strategy-errors").replaceChildren(...errors.map(e => node("p", `${e.id}.py could not be loaded: ${e.error}`, "strategy-error")));
  }

  function renderPicker() {
    $("run-strategy").replaceChildren(...strategies.map(s => new Option(s.name, s.id)));
    window.dispatchEvent(new CustomEvent("strategies-changed", { detail: strategies }));
  }

  async function loadSymbols() {
    const list = await api("/api/instruments?q=");
    lab.setSymbols(list.filter(s => s.currency === "USD").map(s => [s.symbol, `${s.symbol} · ${s.name}`]));
    $("run-symbol").replaceChildren(...[...$("lab-symbol").options].map(o => new Option(o.textContent, o.value)));
    $("run-symbol").value = "NVDA";
  }

  $("reload-strategies").onclick = async () => {
    try { const data = await api("/api/strategies/reload", {}); strategies = data.strategies; renderStrategies(data.errors); renderPicker(); }
    catch (error) { $("strategy-errors").replaceChildren(node("p", error.message, "strategy-error")); }
  };


  // ---- live paper runs ----
  const runStatus = (text = "") => { $("run-status").textContent = text; $("run-status").hidden = !text; };
  async function runAction(path, data = {}) {
    try { await api(path, data); runStatus(); } catch (error) { runStatus(error.message); }
    lastRuns = "";
    await refreshRuns();
  }
  function runCard(run) {
    const card = node("article", undefined, "run-card panel");
    const head = node("div", undefined, "run-head");
    head.append(node("strong", `${run.strategy_name} · ${run.symbol} · ${run.interval}`),
      node("span", run.status === "running" ? "Running" : "Stopped", "run-pill " + run.status));
    const stats = node("dl", undefined, "run-stats");
    for (const [label, value, tone] of [["Position", `${Number(run.position.toFixed(6))}`], ["Cash", money(run.cash)],
      ["Equity", money(run.equity)], ["P&L", money(run.pnl), run.pnl >= 0 ? "up" : "down"], ["Realized", money(run.realized), run.realized >= 0 ? "up" : "down"]]) {
      const item = node("div"); item.append(node("dt", label), node("dd", value, tone)); stats.append(item);
    }
    const actions = node("div", undefined, "run-actions");
    const button = (text, onclick) => { const b = node("button", text, "row-action"); b.type = "button"; b.onclick = onclick; return b; };
    actions.append(run.status === "running" ? button("Stop", () => runAction(`/api/runs/${run.id}/stop`)) : button("Resume", () => runAction(`/api/runs/${run.id}/resume`)));
    const pick = node("select"); pick.setAttribute("aria-label", "Swap strategy");
    pick.append(...strategies.map(s => new Option(s.name, s.id))); pick.value = run.strategy;
    actions.append(pick, button("Swap strategy", () => runAction(`/api/runs/${run.id}/swap`, { strategy: pick.value })),
      button("Remove", () => runAction(`/api/runs/${run.id}/remove`)));
    const log = node("ul", undefined, "run-log");
    run.log.slice(0, 4).forEach(entry => log.append(node("li", `${when(entry.time)} · ${entry.text}`)));
    card.append(head, stats, actions, log);
    return card;
  }
  async function refreshRuns() {
    if ($("strategies").hidden) return;
    try {
      loadRisk().catch(() => {});
      const { runs } = await api("/api/runs");
      const signature = JSON.stringify(runs) + strategies.length;
      if (signature === lastRuns) return;  // the market ticks every second; leave the cards alone unless something changed
      lastRuns = signature;
      $("run-list").replaceChildren(...(runs.length ? runs.map(runCard) : [node("p", "No strategies are running on your paper account.", "empty")]));
    } catch (error) { $("run-list").replaceChildren(node("p", error.message, "strategy-error")); }
  }
  $("run-form").onsubmit = async event => {
    event.preventDefault();
    await runAction("/api/runs", { strategy: $("run-strategy").value, symbol: $("run-symbol").value, interval: $("run-interval").value,
      params: lab.liveParams() });
  };
  $("kill-runs").onclick = () => runAction("/api/runs/kill", { close_positions: true });

  // ---- risk limits ----
  let lastRisk = "", lastRuns = "";
  async function loadRisk(force = false) {
    const risk = await api("/api/risk"), signature = JSON.stringify(risk);
    if (!force && signature === lastRisk) return;
    lastRisk = signature;
    if (document.activeElement?.closest("#risk-form") && !force) return;  // do not overwrite what is being typed
    $("risk-share").value = risk.portfolio_share_pct ?? "";
    $("risk-loss").value = risk.daily_loss_limit ?? ""; $("risk-halt").checked = risk.halted;
    $("risk-summary").textContent = risk.halted ? "Buying is halted. Sells still work."
      : risk.daily_loss_limit === null ? "No limits set."
      : `Down ${money(risk.day_loss)} today of your ${money(risk.daily_loss_limit)} daily loss limit`;
  }
  $("risk-form").onsubmit = async event => {
    event.preventDefault();
    const note = (text = "") => { $("risk-status").textContent = text; $("risk-status").hidden = !text; };
    try {
      const limit = id => $(id).value.trim() === "" ? null : Number($(id).value);  // blank means no limit
      await api("/api/risk", { portfolio_share_pct: limit("risk-share"),
        daily_loss_limit: limit("risk-loss"), halted: $("risk-halt").checked });
      note("Saved."); await loadRisk(true);
    } catch (error) { note(error.message); }
  };

  // ---- import a strategy file ----
  const importNote = (text = "") => { $("import-status").textContent = text; $("import-status").hidden = !text; };
  async function importFile(file, overwrite = false) {
    const source = await file.text();
    try {
      const data = await api("/api/strategies/import", { filename: file.name, source, overwrite });
      strategies = data.strategies; renderStrategies(data.errors); renderPicker();
      importNote(`Imported ${data.imported}.py.`);
    } catch (error) {
      if (/already exists/.test(error.message) && confirm(`${file.name} is already in your library. Replace it with this file?`)) return importFile(file, true);
      importNote(error.message);
    }
  }
  $("import-strategy").onclick = () => $("import-file").click();
  $("import-file").onchange = async () => {
    const file = $("import-file").files[0];
    $("import-file").value = "";
    if (!file) return;
    if (file.size > 100_000) return importNote("Strategy files are limited to 100 KB.");
    importNote("Importing…");
    await importFile(file);
  };

  return {
    refreshRuns,
    // Called by the router. Strategy data loads the first time either page opens.
    async show(view) {
      if (view !== "backtest") lab.hide();
      if (view !== "strategies" && view !== "backtest") return;
      if (!loaded) { await Promise.all([loadStrategies(), loadSymbols().catch(() => {})]); }
      if (view === "backtest") lab.show();
      if (view === "strategies") refreshRuns();
    },
  };
}
