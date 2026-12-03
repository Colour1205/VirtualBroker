// Browser-side indicators. They mirror backend/app/sdk/indicators.py so charts and strategies agree.

export function sma(values, period) {
  const out = new Array(values.length).fill(null);
  let total = 0;
  values.forEach((value, i) => {
    total += value;
    if (i >= period) total -= values[i - period];
    if (i >= period - 1) out[i] = total / period;
  });
  return out;
}

export function ema(values, period) {
  const out = new Array(values.length).fill(null), alpha = 2 / (period + 1), seed = [];
  let previous = null;
  values.forEach((value, i) => {
    if (value === null) return;
    if (previous === null) {
      seed.push(value);
      if (seed.length === period) out[i] = previous = seed.reduce((a, b) => a + b, 0) / period;
    } else out[i] = previous = previous + alpha * (value - previous);
  });
  return out;
}

export function rsi(values, period) {
  const out = new Array(values.length).fill(null);
  if (values.length <= period) return out;
  let gain = 0, loss = 0;
  for (let i = 1; i <= period; i++) {
    const change = values[i] - values[i - 1];
    gain += Math.max(change, 0); loss += Math.max(-change, 0);
  }
  gain /= period; loss /= period;
  const strength = () => loss === 0 ? 100 : 100 - 100 / (1 + gain / loss);
  out[period] = strength();
  for (let i = period + 1; i < values.length; i++) {
    const change = values[i] - values[i - 1];
    gain = (gain * (period - 1) + Math.max(change, 0)) / period;
    loss = (loss * (period - 1) + Math.max(-change, 0)) / period;
    out[i] = strength();
  }
  return out;
}

export function macd(values, fast, slow, signal) {
  const a = ema(values, fast), b = ema(values, slow);
  const line = a.map((v, i) => v === null || b[i] === null ? null : v - b[i]);
  const signalLine = ema(line, signal);
  return { line, signalLine, hist: line.map((v, i) => v === null || signalLine[i] === null ? null : v - signalLine[i]) };
}

export function bollinger(values, period, deviations) {
  const mid = sma(values, period), upper = new Array(values.length).fill(null), lower = upper.slice();
  for (let i = period - 1; i < values.length; i++) {
    let sum = 0;
    for (let j = i - period + 1; j <= i; j++) sum += (values[j] - mid[i]) ** 2;
    const spread = Math.sqrt(sum / period) * deviations;
    upper[i] = mid[i] + spread; lower[i] = mid[i] - spread;
  }
  return { mid, upper, lower };
}

// Volume-weighted average price, restarting at each UTC midnight.
export function vwap(bars) {
  let day = -1, volume = 0, value = 0;
  return bars.map(bar => {
    const today = Math.floor(bar.time / 86400);
    if (today !== day) { day = today; volume = 0; value = 0; }
    volume += bar.volume; value += bar.volume * (bar.high + bar.low + bar.close) / 3;
    return volume ? value / volume : null;
  });
}

const period = (value = 20, label = "Period", max = 500) => ({ key: "period", label, value, min: 1, max });

// pane: "price" draws on the candles, "sub" gets its own panel. Volume is handled by the chart itself.
export const INDICATORS = {
  volume: { label: "Volume", pane: "volume", params: [], desc: "Bars showing how many shares traded in each candle. Big bars mean strong interest." },
  sma: { label: "Moving average (SMA)", short: "SMA", pane: "price", params: [period(20)], desc: "Simple moving average: the average closing price over the last N candles. It smooths out noise and shows the trend direction." },
  ema: { label: "Exponential MA (EMA)", short: "EMA", pane: "price", params: [period(50)], desc: "Exponential moving average: like a moving average but newer prices count more, so it reacts faster." },
  boll: { label: "Bollinger Bands", short: "BB", pane: "price", desc: "A moving average with a band above and below it. The band widens when prices swing more. Touching an edge can mean the move is stretched.",
    params: [period(20), { key: "dev", label: "Std dev", value: 2, min: 0.5, max: 5, step: 0.5 }] },
  vwap: { label: "VWAP", short: "VWAP", pane: "price", params: [], desc: "Volume-weighted average price: the day's average price weighted by how much traded at each level. Often used as a fair-value line." },
  optwalls: { label: "Option walls (GEX / OI)", short: "Walls", pane: "price", desc: "Faint bands behind the candles at the strikes with the most gamma exposure (GEX) or open interest, over the nearest expiries: red for calls above the price (resistance), green for puts below it (support). Darker means a bigger number. Hover a band for GEX, notional, OI, volume, IV and the change since yesterday.",
    params: [{ key: "levels", label: "Levels per side", value: 5, min: 1, max: 20 }, { key: "rank", label: "Rank by (1 GEX, 0 OI)", value: 1, min: 0, max: 1 },
      { key: "expiries", label: "Expiries", value: 4, min: 1, max: 8 }, { key: "maxpain", label: "Max pain (1/0)", value: 1, min: 0, max: 1 },
      { key: "flip", label: "Gamma flip (1/0)", value: 1, min: 0, max: 1 }] },
  rsi: { label: "Relative Strength Index (RSI)", short: "RSI", pane: "sub", desc: "Momentum gauge from 0 to 100. Above 70 suggests the price rose too far too fast (overbought); below 30 suggests oversold.", params: [period(14, "Period", 100)] },
  macd: { label: "MACD", short: "MACD", pane: "sub", desc: "Moving Average Convergence Divergence: compares a fast and a slow average to show momentum. When the MACD line crosses above its signal line, momentum is turning up.", params: [
    { key: "fast", label: "Fast", value: 12, min: 2, max: 100 }, { key: "slow", label: "Slow", value: 26, min: 3, max: 200 },
    { key: "signal", label: "Signal", value: 9, min: 2, max: 100 }] },
};

// Returns the lines (and optional band or histogram) to draw for one indicator instance.
export function compute(id, bars, p) {
  const close = bars.map(bar => bar.close);
  switch (id) {
    case "sma": return { lines: [{ name: `SMA ${p.period}`, values: sma(close, p.period) }] };
    case "ema": return { lines: [{ name: `EMA ${p.period}`, values: ema(close, p.period) }] };
    case "vwap": return { lines: [{ name: "VWAP", values: vwap(bars) }] };
    case "optwalls": return { lines: [], title: "Option walls" };  // drawn by the chart from the option chain, not from candles
    case "boll": {
      const b = bollinger(close, p.period, p.dev);
      return { lines: [{ name: "Basis", values: b.mid, faint: true }, { name: "Upper", values: b.upper }, { name: "Lower", values: b.lower }],
        band: [b.upper, b.lower], title: `BB ${p.period} ${p.dev}` };
    }
    case "rsi": return { lines: [{ name: `RSI ${p.period}`, values: rsi(close, p.period) }], range: [0, 100], guides: [30, 70] };
    case "macd": {
      const m = macd(close, p.fast, Math.max(p.slow, p.fast + 1), p.signal);
      return { lines: [{ name: "MACD", values: m.line }, { name: "Signal", values: m.signalLine }], hist: m.hist,
        title: `MACD ${p.fast} ${p.slow} ${p.signal}`, symmetric: true };
    }
  }
  return { lines: [] };
}
