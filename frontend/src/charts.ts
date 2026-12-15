// Hand-rolled inline SVG charts (same approach as the approved mockup — no chart lib).

export function svgEl(tag: string, attrs: Record<string, string | number>): SVGElement {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const k in attrs) e.setAttribute(k, String(attrs[k]));
  return e;
}

export function el(tag: string, cls?: string, html?: string): HTMLElement {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (html != null) e.innerHTML = html;
  return e;
}

export const PALETTE = [
  "#60a5fa", "#f59e0b", "#a78bfa", "#34d399", "#f472b6", "#facc15",
  "#fb923c", "#22d3ee", "#c084fc", "#4ade80", "#f87171", "#38bdf8",
  "#e879f9", "#a3e635", "#fb7185", "#818cf8",
];

const line = (vals: number[], w: number, h: number, yOf: (v: number) => number, pad = 1) =>
  vals.map((v, i) => ((vals.length > 1 ? i / (vals.length - 1) : 0) * (w - pad * 2) + pad).toFixed(1) + "," + yOf(v).toFixed(1)).join(" ");

/** Tile sparkline: thick pie series (white/green/red by window change) + thick blue overlay. */
export function sparkSvg(pie: number[], ov: number[] | null, pieColor = "#f3f4f6"): SVGSVGElement | null {
  if (!pie || pie.length < 2) return null;
  const hasOv = !!(ov && ov.length > 1);
  const all = hasOv ? [...pie, ...ov!] : pie;
  const mn = Math.min(...all), mx = Math.max(...all);
  const y = (v: number) => 28 - ((v - mn) / Math.max(mx - mn, 1e-9)) * 26;
  const svg = svgEl("svg", { viewBox: "0 0 150 30", preserveAspectRatio: "none" }) as SVGSVGElement;
  if (hasOv)
    svg.appendChild(svgEl("polyline", {
      points: line(ov!, 150, 30, y), fill: "none", stroke: "#3b82f6", "stroke-width": 1.8,
    }));
  svg.appendChild(svgEl("polyline", {
    points: line(pie, 150, 30, y), fill: "none", stroke: pieColor, "stroke-width": 1.8,
  }));
  return svg;
}

export interface BasketOpts {
  W: number;
  H: number;
  pieSeries: number[];
  holdings: { ticker: string; series: number[] }[];
  overlaySeries: number[] | null;
  xLabels: string[];
  pieColor?: string;  // matches the tile accent (green/red/grey)
}

/** Basket chart: thin per-holding lines + thick white pie index + thick blue overlay. */
export function basketSvg(o: BasketOpts): SVGSVGElement {
  const { W, H } = o;
  const X0 = 34, Y0 = 8, X1 = W - 8, Y1 = H - 24;
  const shown = o.holdings.filter((h) => h.series.length > 1);  // skip not-yet-fetched
  const allSets = [o.pieSeries, ...(o.overlaySeries ? [o.overlaySeries] : []), ...shown.map((h) => h.series)].filter((s) => s.length > 1);
  const all = allSets.flat();
  const mn = Math.min(...all), mx = Math.max(...all);
  const lo = Math.floor(mn / 5) * 5 - 5, hi = Math.ceil(mx / 5) * 5 + 5;
  const y = (v: number) => Y1 - ((v - lo) / Math.max(hi - lo, 1e-9)) * (Y1 - Y0);
  const x = (i: number, n: number) => X0 + (n > 1 ? i / (n - 1) : 0) * (X1 - X0);

  const svg = svgEl("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}` }) as SVGSVGElement;

  // gridlines + y labels (indexed to 100 -> label the delta); adaptive step so
  // wide windows (6M/1Y/5Y) don't get a cluttered axis
  const span = hi - lo;
  const target = span / 6;
  const step = target <= 5 ? 5 : target <= 10 ? 10 : target <= 20 ? 20 : target <= 50 ? 50 : 100;
  for (let g = Math.ceil(lo / step) * step; g <= hi; g += step) {
    svg.appendChild(svgEl("line", { x1: X0, y1: y(g), x2: X1, y2: y(g), stroke: "#1c2a36", "stroke-width": 1 }));
    const t = svgEl("text", { x: X0 - 5, y: y(g) + 3, fill: "#7d92a0", "font-size": 9, "text-anchor": "end" });
    t.textContent = (g - 100 > 0 ? "+" : "") + (g - 100) + "%";
    svg.appendChild(t);
  }
  // 100 baseline
  if (100 >= lo && 100 <= hi)
    svg.appendChild(svgEl("line", { x1: X0, y1: y(100), x2: X1, y2: y(100), stroke: "#2a3d4d", "stroke-width": 1, "stroke-dasharray": "3 3" }));

  // faint grey envelope: at each point, the fill between the LOWEST and the
  // HIGHEST holding line (follows the lines over time — several lines can be
  // "the top" at different points)
  const holdSeries = shown.filter((h) => h.series.length > 1).map((h) => h.series);
  if (holdSeries.length > 1) {
    const maxLen = Math.max(...holdSeries.map((s) => s.length));
    const up: [number, number][] = [];
    const lo2: [number, number][] = [];
    for (let i = 0; i < maxLen; i++) {
      const vals = holdSeries.filter((s) => i < s.length).map((s) => s[i]);
      if (!vals.length) continue;
      up.push([i, Math.max(...vals)]);
      lo2.push([i, Math.min(...vals)]);
    }
    if (up.length > 1) {
      const n = up.length;
      const pts = up.map(([i, v]) => x(i, n).toFixed(1) + "," + y(v).toFixed(1))
        .concat(lo2.slice().reverse().map(([i, v]) => x(i, n).toFixed(1) + "," + y(v).toFixed(1)))
        .join(" ");
      svg.appendChild(svgEl("polygon", { points: pts, fill: "#9db0bd", opacity: 0.1, stroke: "none" }));
    }
  }

  // x labels: 5 evenly spaced
  const xl = o.xLabels;
  if (xl.length) {
    for (let i = 0; i < 5; i++) {
      const idx = Math.min(xl.length - 1, Math.round((i / 4) * (xl.length - 1)));
      const t = svgEl("text", { x: X0 + (i / 4) * (X1 - X0), y: H - 8, fill: "#7d92a0", "font-size": 9, "text-anchor": "middle" });
      t.textContent = xl[idx];
      svg.appendChild(t);
    }
  }

  // thin holding lines (subdued: thinner + lower opacity so the two thick lines dominate)
  shown.forEach((h, i) => {
    if (h.series.length < 2) return;
    const n = Math.max(o.pieSeries.length, h.series.length);
    const pts = h.series.map((v, j) => x(j, n) + "," + y(v).toFixed(1)).join(" ");
    svg.appendChild(svgEl("polyline", { points: pts, fill: "none", stroke: PALETTE[i % PALETTE.length], "stroke-width": 1.0, opacity: 0.55 }));
  });

  // thick pie index (colour matches the tile accent: green/red/grey)
  if (o.pieSeries.length > 1) {
    const pts = o.pieSeries.map((v, j) => x(j, o.pieSeries.length) + "," + y(v).toFixed(1)).join(" ");
    svg.appendChild(svgEl("polyline", { points: pts, fill: "none", stroke: o.pieColor ?? "#f3f4f6", "stroke-width": 2.6, "stroke-linejoin": "round" }));
  }
  // thick blue overlay
  if (o.overlaySeries && o.overlaySeries.length > 1) {
    const n = Math.max(o.pieSeries.length, o.overlaySeries.length);
    const pts = o.overlaySeries.map((v, j) => x(j, n) + "," + y(v).toFixed(1)).join(" ");
    svg.appendChild(svgEl("polyline", { points: pts, fill: "none", stroke: "#3b82f6", "stroke-width": 2.6, "stroke-linejoin": "round" }));
  }
  return svg;
}

/** Exposure donut (same geometry as the mockup). */
export function donutSvg(pa: number, pn: number, pr: number): SVGSVGElement {
  const svg = svgEl("svg", { width: 110, height: 110, viewBox: "0 0 110 110" }) as SVGSVGElement;
  const C = 2 * Math.PI * 42;
  let off = 0;
  ([[pa, "#22c55e"], [pn, "#6b7280"], [pr, "#ef4444"]] as [number, string][]).forEach(([v, col]) => {
    if (v <= 0) return;
    svg.appendChild(svgEl("circle", {
      cx: 55, cy: 55, r: 42, fill: "none", stroke: col, "stroke-width": 14,
      "stroke-dasharray": `${(C * v) / 100} ${C}`, "stroke-dashoffset": (-C * off) / 100,
      transform: "rotate(-90 55 55)",
    }));
    off += v;
  });
  const t1 = svgEl("text", { x: 55, y: 52, fill: "#e6edf3", "font-size": 17, "font-weight": 700, "text-anchor": "middle" });
  t1.textContent = Math.round(pa) + "%";
  svg.appendChild(t1);
  const t2 = svgEl("text", { x: 55, y: 66, fill: "#7d92a0", "font-size": 9, "text-anchor": "middle" });
  t2.textContent = "Aligned";
  svg.appendChild(t2);
  return svg;
}