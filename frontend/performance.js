const charts = new WeakMap();
const painted = new Set();
const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const FONT_STACK = '-apple-system, BlinkMacSystemFont, "Trebuchet MS", Roboto, Ubuntu, sans-serif';
// Colours come from the CSS theme variables, so a theme switch only needs a repaint.
window.addEventListener("vb-themechange", () => {
  for (const canvas of painted) {
    if (!canvas.isConnected) { painted.delete(canvas); continue; }
    paint(canvas, charts.get(canvas));
  }
});
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", signDisplay: "exceptZero",
});
const shortDollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 1, signDisplay: "exceptZero",
});
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const month = new Intl.DateTimeFormat("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
const timestamp = new Intl.DateTimeFormat("en-GB", {
  year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
});

function inspect(canvas, state) {
  const select = index => {
    if (state.active === index) return;
    state.active = index;
    paint(canvas, state);
  };
  function pointer(event) {
    const { points, bounds } = state;
    if (!bounds || !points.length) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    if (x < bounds.left || x > bounds.right || y > bounds.bottom || y < bounds.top) return select(null);
    const fraction = (x - bounds.left) / (bounds.right - bounds.left);
    const target = points[0].time + fraction * (points.at(-1).time - points[0].time);
    let low = 0, high = points.length - 1;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (points[mid].time < target) low = mid + 1;
      else high = mid;
    }
    const previous = Math.max(0, low - 1);
    select(target - points[previous].time < points[low].time - target ? previous : low);
  }
  canvas.tabIndex = 0;
  canvas.addEventListener("pointermove", pointer);
  canvas.addEventListener("pointerdown", pointer);
  canvas.addEventListener("pointerleave", () => select(null));
  canvas.addEventListener("blur", () => select(null));
  canvas.addEventListener("keydown", event => {
    if (!state.points.length) return;
    const last = state.points.length - 1, index = state.active ?? last;
    const keys = { ArrowLeft: Math.max(index - 1, 0), ArrowRight: Math.min(index + 1, last),
      Home: 0, End: last, Escape: null };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    select(keys[event.key]);
  });
}

function paint(canvas, state) {
  const { width, height } = canvas.getBoundingClientRect();
  if (width < 1 || height < 1) return;
  const ratio = window.devicePixelRatio || 1;
  const w = Math.round(width * ratio), h = Math.round(height * ratio);
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(w / width, 0, 0, h / height, 0, 0);
  ctx.fillStyle = css("--bg");
  ctx.fillRect(0, 0, width, height);
  ctx.font = `11px ${FONT_STACK}`;
  ctx.textBaseline = "middle";

  const { points } = state;
  if (!points.length) {
    state.bounds = null;
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Portfolio profit and loss. No recorded valuations for this period.");
    for (const attr of ["aria-valuemin", "aria-valuemax", "aria-valuenow", "aria-valuetext"]) canvas.removeAttribute(attr);
    ctx.textAlign = "center";
    ctx.fillStyle = css("--muted");
    ctx.fillText("No valuations for this period", width / 2, height / 2);
    return;
  }

  const first = points[0], last = points.at(-1);
  let min = 0, max = 0;
  for (const point of points) {
    min = Math.min(min, point.pnl);
    max = Math.max(max, point.pnl);
  }
  const pad = Math.max((max - min) * .14, .01);
  const low = min - pad, high = max + pad;
  const axisLabel = v => Math.abs(v) < 10000 ? dollars.format(v) : shortDollars.format(v);
  const axisWidth = Math.max(...[min, max, 0].map(v => ctx.measureText(axisLabel(v)).width));
  const left = 10, right = Math.max(left + 1, width - axisWidth - 20);
  const top = 13, bottom = Math.max(top + 1, height - 26);
  state.bounds = { left, right, top, bottom };
  const span = last.time - first.time;
  const xAt = t => span ? left + (t - first.time) / span * (right - left) : (left + right) / 2;
  const yAt = p => top + (high - p) / (high - low) * (bottom - top);
  const base = yAt(0);
  const muted = css("--muted"), tone = last.pnl < 0 ? css("--down") : last.pnl > 0 ? css("--up") : muted;

  function segment(x1, y1, x2, y2, color, dash) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.setLineDash(dash);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.textAlign = "left";
  for (const value of new Set([0, min, max])) {
    const y = yAt(value);
    if (value && Math.abs(y - base) < 17) continue;
    segment(left, y, right, y, value ? css("--grid") : css("--input-border"), value ? [] : [3, 4]);
    ctx.fillStyle = muted;
    ctx.fillText(axisLabel(value), right + 8, y);
  }

  ctx.beginPath();
  ctx.moveTo(xAt(first.time), yAt(first.pnl));
  for (const p of points) ctx.lineTo(xAt(p.time), yAt(p.pnl));
  ctx.lineWidth = 1.6;
  ctx.lineJoin = "round";
  ctx.strokeStyle = tone;
  ctx.stroke();
  ctx.lineTo(xAt(last.time), base);
  ctx.lineTo(xAt(first.time), base);
  ctx.closePath();
  ctx.fillStyle = tone + "1a";
  ctx.fill();

  const dateFormat = span < 86400 ? clock : span < 86400 * 180 ? day : month;
  const count = span ? Math.max(2, Math.min(5, Math.floor((right - left) / 95))) : 1;
  let previousLabel = "";
  ctx.fillStyle = muted;
  for (let i = 0; i < count; i++) {
    const t = first.time + span * i / Math.max(1, count - 1);
    const label = dateFormat.format(t * 1000);
    if (label === previousLabel) continue;
    previousLabel = label;
    ctx.textAlign = count === 1 ? "center" : i === 0 ? "left" : i === count - 1 ? "right" : "center";
    ctx.fillText(label, xAt(t), height - 10);
  }

  const index = state.active ?? points.length - 1;
  const selected = points[index];
  const x = xAt(selected.time), y = yAt(selected.pnl);
  const time = timestamp.format(selected.time * 1000) + " UTC";
  const value = dollars.format(selected.pnl);
  canvas.setAttribute("role", "slider");
  canvas.setAttribute("aria-label", "Portfolio profit and loss. Use the arrow keys to inspect recorded valuations.");
  canvas.setAttribute("aria-valuemin", "0");
  canvas.setAttribute("aria-valuemax", String(points.length - 1));
  canvas.setAttribute("aria-valuenow", String(index));
  canvas.setAttribute("aria-valuetext", time + ", " + value);
  if (state.active !== null) segment(x, top, x, bottom, muted, [3, 3]);
  ctx.fillStyle = tone;
  ctx.beginPath();
  ctx.arc(x, y, 3.8, 0, 2 * Math.PI);
  ctx.fill();
  if (state.active === null) return;

  const tipWidth = Math.min(width - 4, Math.max(ctx.measureText(time).width, ctx.measureText(value).width) + 18);
  const tipX = Math.max(2, Math.min(width - tipWidth - 2, x > (left + right) / 2 ? x - tipWidth - 8 : x + 8));
  const tipY = y > top + 43 ? y - 42 : Math.min(height - 42, y + 7);
  ctx.fillStyle = css("--raised");
  ctx.fillRect(tipX, tipY, tipWidth, 39);
  ctx.strokeStyle = css("--border");
  ctx.strokeRect(tipX + .5, tipY + .5, tipWidth - 1, 38);
  ctx.textAlign = "left";
  ctx.fillStyle = muted;
  ctx.fillText(time, tipX + 8, tipY + 11, tipWidth - 16);
  ctx.fillStyle = css("--text");
  ctx.fillText(value, tipX + 8, tipY + 28, tipWidth - 16);
}

export function drawPerformance(canvas, points) {
  let state = charts.get(canvas);
  if (!state) {
    state = { points: [], active: null, bounds: null };
    charts.set(canvas, state);
    inspect(canvas, state);
  }
  painted.add(canvas);
  if (points !== state.points) state.active = null;
  state.points = points;
  paint(canvas, state);
}
