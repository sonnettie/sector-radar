// Sector Radar v0.1 — dashboard front-end.
// Layout: approved mockup v2 (dark app shell). Every value rendered here is
// real data from /api/state — no sample numbers anywhere.

import { getState, getPieSeries, refresh, type State, type Pie, type PieSeries, type WindowData } from "./api";
import { el, svgEl, sparkSvg, basketSvg, donutSvg, PALETTE } from "./charts";

const WINS = ["1h", "4H", "1D", "1W", "1M", "3M", "6M", "1Y", "5Y"];

const ICONS: Record<string, string> = {
  "AI VS": "🤖", "Quantum": "⚛️", "Health": "🩺", "AI Platforms": "💻", "Financial": "🏦",
  "War": "🛡️", "AI Build Out": "🏗️", "US Industries": "🚂", "Agriculture": "🌾",
  "Energy Grid": "⚡", "Property": "🏠", "Volatile Tech": "📡", "Long term": "🌍",
  "Shipping": "🚢", "Consumer Discretionary": "🛍️", "Industrial Metals": "⛏️",
  "Space": "🚀", "Precious Metals": "🥇", "Bonds": "📜", "AI Hardware": "🔩",
  "Consumer Staples": "🛒", "Oil": "🛢️", "AI SW & Edge": "☁️", "All Sectors ETFs": "📊",
};

const OVERLAY_LABELS: Record<string, string> = {
  SPX: "S&P 500 ETF", NDX: "Nasdaq 100 ETF", GOLD: "Gold ETF", OIL: "Energy ETF",
  SPACE: "Space ETF", SEMI: "Semiconductor ETF", BOND: "Bond ETF", QUANT: "Quantum ETF", NONE: "No overlay",
};

// real instrument behind each overlay: ticker (shown in the chip) + full fund
// name (hover tooltip). Symbols match the backend config overlays/rrg sectors.
const OVERLAY_INFO: Record<string, { sym: string; name: string }> = {
  SPX: { sym: "SPY", name: "SPDR S&P 500 ETF Trust" },
  NDX: { sym: "QQQ", name: "Invesco QQQ Trust (Nasdaq-100)" },
  GOLD: { sym: "GLD", name: "SPDR Gold Shares" },
  OIL: { sym: "XLE", name: "Energy Select Sector SPDR Fund" },
  SPACE: { sym: "ARKX", name: "ARK Space Innovation ETF" },
  SEMI: { sym: "SMH", name: "VanEck Semiconductor ETF" },
  BOND: { sym: "BND", name: "Vanguard Total Bond Market ETF" },
  QUANT: { sym: "QTUM", name: "Defiance Quantum ETF" },
  SEC_XLK: { sym: "XLK", name: "Technology Select Sector SPDR Fund" },
  SEC_XLC: { sym: "XLC", name: "Communication Services Select Sector SPDR Fund" },
  SEC_XLY: { sym: "XLY", name: "Consumer Discretionary Select Sector SPDR Fund" },
  SEC_XLP: { sym: "XLP", name: "Consumer Staples Select Sector SPDR Fund" },
  SEC_XLE: { sym: "XLE", name: "Energy Select Sector SPDR Fund" },
  SEC_XLI: { sym: "XLI", name: "Industrial Select Sector SPDR Fund" },
  SEC_XLB: { sym: "XLB", name: "Materials Select Sector SPDR Fund" },
  SEC_XLV: { sym: "XLV", name: "Health Care Select Sector SPDR Fund" },
  SEC_XLRE: { sym: "XLRE", name: "Real Estate Select Sector SPDR Fund" },
  SEC_XLU: { sym: "XLU", name: "Utilities Select Sector SPDR Fund" },
  SEC_XLF: { sym: "XLF", name: "Financial Select Sector SPDR Fund" },
};

function overlayOptions(): [string, string][] {
  const opts: [string, string][] = Object.entries(OVERLAY_LABELS);
  for (const [k, v] of Object.entries(app.state?.rrg ?? {})) {
    opts.push(["SEC_" + k, v.label + " ETF"]);
  }
  return opts;
}

// Thematic pies get a matching overlay; everything else falls back to its
// dominant GICS sector's ETF (SEC_*), so clicking a tile "auto-chooses" the ETF.
const PIE_OVERLAY: Record<string, string> = {
  "Space": "SPACE", "Oil": "OIL", "Precious Metals": "GOLD", "Bonds": "BOND",
  "Quantum": "QUANT", "All Sectors ETFs": "SPX",
  "AI Hardware": "SEMI", "AI Platforms": "SEMI", "AI Build Out": "SEMI",
  "AI VS": "SEMI", "Volatile Tech": "SEMI",
};

function overlayForPie(p: Pie): string | null {
  const named = PIE_OVERLAY[p.name];
  if (named) return named;
  const lbl = p.dominant_sector;
  if (lbl) {
    for (const [k, v] of Object.entries(app.state?.rrg ?? {})) {
      if (v.label === lbl) return "SEC_" + k;
    }
  }
  return null;
}

// Auto-refresh: re-runs the backend pipeline on the chosen interval, then reloads.
// The backend has a lockfile so overlapping triggers are skipped, never queued.
let autoRefTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleAutoRef(minutes: number) {
  if (autoRefTimer) { clearTimeout(autoRefTimer); autoRefTimer = null; }
  if (!minutes) return;
  autoRefTimer = setTimeout(async () => {
    try { await refresh(); await load(); } catch (e) { console.error(e); }
    scheduleAutoRef(minutes);
  }, minutes * 60000);
}

const app = {
  win: "1D",
  basket: 0 as number,
  overlay: "SPACE",
  showAll: false,
  state: null as State | null,
  pieSeries: null as PieSeries | null,
  pieSeriesFor: 0,  // pie id the current pieSeries belongs to
};

const gbp = (x: number) => "£" + x.toLocaleString("en-GB", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (x: number, d = 1) => (x >= 0 ? "▲ +" : "▼ ") + x.toFixed(d) + "%";
const CLS = (x: number) => (x >= 0 ? "pos" : "neg");
// escape untrusted strings (news feed) before they go into innerHTML
const esc = (s: unknown) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

const $ = (id: string) => document.getElementById(id) as HTMLElement;
const winData = (): WindowData => app.state!.windows[app.win];
const fundedPies = (): Pie[] => app.state!.pies.filter((p) => p.funded);

function pieChange(p: Pie): number | null {
  const d = app.state!.snapshot_deltas[app.win]?.pies?.[String(p.id)];
  if (d != null) return d;
  const s = winData().pies[String(p.id)];
  if (s && s.length > 1) return +(s[s.length - 1] - 100).toFixed(2);
  return null;
}

function portfolioChange(): number | null {
  const d = app.state!.snapshot_deltas[app.win]?.portfolio;
  if (d != null) return d;
  const s = winData().portfolio;
  if (s && s.length > 1) return +(s[s.length - 1] - 100).toFixed(2);
  return null;
}

/* ---------- renderers ---------- */

function renderWins() {
  const box = $("wins");
  box.innerHTML = "";
  for (const w of WINS) {
    const b = el("button", w === app.win ? "on" : "", w);
    b.onclick = () => { app.win = w; renderAll(); loadBasketSeries(); };
    box.appendChild(b);
  }
}

function renderKPIs() {
  const box = $("kpiRow");
  // keep the banner element (it lives in this row); replace only the cards
  box.querySelectorAll(".kpi").forEach((n) => n.remove());
  const banner = box.querySelector(".banner");
  const s = app.state!.summary;
  const k = app.state!.kpis;
  const chg = portfolioChange();
  const unrlPct = s.invest_cost ? (k.unrealized / s.invest_cost) * 100 : 0;

  // Card 1 — portfolio: title+value left, sparkline+change right, invested/unrealised below
  const c1 = el("div", "kpi");
  const row = el("div", "row");
  const left = el("div");
  left.innerHTML = `<div class="k">Total Portfolio</div><div class="v">${gbp(k.total_value)}</div>`;
  row.appendChild(left);
  const right = el("div", "sparkcol");
  const ser = winData().portfolio;
  if (ser && ser.length > 1) {
    const mn = Math.min(...ser), mx = Math.max(...ser);
    const svg = svgEl("svg", { width: 96, height: 34 });
    svg.appendChild(svgEl("polyline", {
      points: ser.map((v, i) => ((i / (ser.length - 1)) * 92 + 2).toFixed(1) + "," + (32 - ((v - mn) / Math.max(mx - mn, 1e-9)) * 28).toFixed(1)).join(" "),
      fill: "none", stroke: (chg ?? 0) >= 0 ? "#22c55e" : "#ef4444", "stroke-width": 1.6,
    }));
    right.appendChild(svg);
  }
  if (chg != null) {
    const dEl = el("div", "d " + CLS(chg), `${pct(chg)} (${app.win})`);
    if (app.win === "1Y" || app.win === "5Y") {
      dEl.title = "Hypothetical — your current holdings backtested over this window, not your account's actual return (the account is younger than this window)";
      dEl.style.cursor = "help";
    }
    right.appendChild(dEl);
  }
  if (right.childNodes.length) row.appendChild(right);
  c1.appendChild(row);
  const sub1 = el("div", "sub");
  sub1.innerHTML = `Invested <b>${gbp(k.invested)}</b><br>Unrealised <b class="${CLS(k.unrealized)}">${(k.unrealized >= 0 ? "+" : "") + gbp(k.unrealized)} (${pct(unrlPct, 1)})</b>`;
  c1.appendChild(sub1);
  box.insertBefore(c1, banner);

  // Card 2 — pies & holdings
  const c2 = el("div", "kpi");
  const empties = app.state!.meta.n_pies - app.state!.meta.n_funded;
  c2.innerHTML = `<div class="k">Pies &amp; Holdings</div>
    <div class="v">${k.pies_funded}</div>
    <div class="d"><span class="neu">${k.holdings} positions in pies</span></div>
    <div class="sub">${empties} empty &middot; ${app.state!.meta.n_pies} defined</div>`;
  box.insertBefore(c2, banner);
}

function loadPins(): number[] {
  try {
    const v = JSON.parse(localStorage.getItem("sr_pins") || "[]");
    return Array.isArray(v) ? v.filter((x) => typeof x === "number") : [];
  } catch { return []; }
}

function togglePin(id: number) {
  let pins = loadPins();
  const i = pins.indexOf(id);
  if (i >= 0) pins.splice(i, 1);
  else { pins.push(id); if (pins.length > 4) pins = pins.slice(pins.length - 4); }
  localStorage.setItem("sr_pins", JSON.stringify(pins));
  localStorage.setItem("sr_pins_init", "1");
  renderTiles();
}

function renderTiles() {
  const box = $("tiles");
  box.innerHTML = "";
  const sorted = fundedPies().slice().sort((a, b) => b.value - a.value);
  const empties = app.state!.pies.filter((p) => !p.funded);

  // rotation candidates: 2 highest + 2 lowest alignment scores
  const byScore = sorted.slice().sort((a, b) => b.score - a.score);
  const rot4: Pie[] = [];
  for (const p of [...byScore.slice(0, 2), ...byScore.slice(-2)]) {
    if (!rot4.includes(p)) rot4.push(p);
  }
  const rotIds = new Set(rot4.map((p) => p.id));

  const mkTile = (p: Pie, opts: { rot?: "pos" | "neg"; pin?: boolean } = {}) => {
    const chg = pieChange(p);
    const flat = chg == null || Math.abs(chg) < 0.05;
    const t = el("div", "tile " + (flat ? "flat" : chg! >= 0 ? "up" : "dn"));
    const badge = opts.rot
      ? `<span class="rotbadge ${opts.rot === "pos" ? "pos" : "neg"}">${opts.rot === "pos" ? "▲" : "▼"} ROT ${p.score >= 0 ? "+" : "-"}${Math.abs(p.score).toFixed(2)}</span>`
      : "";
    t.innerHTML = `<div class="t1"><span>${ICONS[p.name] || "📁"}</span>${p.name}${badge}</div>
      <div class="val">${gbp(p.value)}</div>
      <div class="chg ${flat ? "neu" : CLS(chg!)}">${chg != null ? pct(chg) + ` (${app.win})` : "—"}</div>`;
    t.style.cursor = "pointer";
    if (p.id === app.basket) t.classList.add("sel");
    const ser = winData().pies[String(p.id)] ?? [];
    // sparkline pie line: white neutral / green up / red down (tile accent bar
    // keeps its own grey-for-neutral). Each tile compares its pie against ITS OWN
    // matching ETF (static, per-pie) — never the shared basket overlay, so tiles
    // don't all jump to one ETF when you change the basket's selection.
    const sparkCol = flat ? "#f3f4f6" : chg! >= 0 ? "#22c55e" : "#ef4444";
    const tileOvKey = overlayForPie(p);
    const tileOv = tileOvKey ? (winData().overlays[tileOvKey] ?? null) : null;
    const svg = sparkSvg(ser, tileOv && tileOv.length > 1 ? tileOv : null, sparkCol);
    if (svg) t.appendChild(svg);
    if (opts.pin) {
      const on = loadPins().includes(p.id);
      const pb = el("button", "pinbtn" + (on ? " on" : ""), "📌");
      pb.title = on ? "Unpin from dashboard" : "Pin to dashboard";
      pb.onclick = (ev) => { ev.stopPropagation(); togglePin(p.id); };
      t.appendChild(pb);
    }
    t.onclick = () => {
      app.basket = p.id;
      const o2 = overlayForPie(p);
      if (o2 && o2 !== app.overlay) {
        app.overlay = o2;
        syncOverlayUI();
      }
      ($("basketSel") as HTMLSelectElement).value = String(p.id);
      renderTiles(); renderBasket(); loadBasketSeries();
    };
    return t;
  };

  if (!app.showAll) {
    // top section: the 4 biggest rotation candidates (2 positive, 2 negative)
    box.appendChild(el("div", "tileslabel", "🔄 Rotation candidates"));
    const g1 = el("div", "tiles");
    for (const p of rot4) g1.appendChild(mkTile(p, { rot: p.score >= 0 ? "pos" : "neg" }));
    box.appendChild(g1);
    // bottom section: 4 slots you fill by pinning other pies (📌)
    box.appendChild(el("div", "tileslabel", "📌 Pinned"));
    let pins = loadPins();
    if (pins.length === 0 && !localStorage.getItem("sr_pins_init")) {
      // first visit: pre-fill with the 4 largest non-rotation pies
      pins = sorted.filter((p) => !rotIds.has(p.id)).slice(0, 4).map((p) => p.id);
      localStorage.setItem("sr_pins_init", "1");
      localStorage.setItem("sr_pins", JSON.stringify(pins));
    }
    const g2 = el("div", "tiles");
    const pinned = pins
      .map((id) => sorted.find((p) => p.id === id))
      .filter((p): p is Pie => !!p)
      .slice(0, 4);
    for (const p of pinned) g2.appendChild(mkTile(p, { pin: true }));
    for (let i = pinned.length; i < 4; i++) {
      const s = el("div", "tile slot-empty", "＋<br>Pin a pie");
      s.onclick = () => { app.showAll = true; renderTiles(); };
      g2.appendChild(s);
    }
    box.appendChild(g2);
  } else {
    const g = el("div", "tiles");
    for (const p of sorted) g.appendChild(mkTile(p, { pin: true }));
    for (const p of empties) {
      const t = el("div", "tile");
      t.innerHTML = `<div class="t1"><span>${ICONS[p.name] || "📁"}</span>${p.name}</div>
        <div class="val neu">£0.00</div><div class="empty">defined — no positions</div>`;
      g.appendChild(t);
    }
    box.appendChild(g);
  }
  $("viewAll").textContent = app.showAll ? "Show Less ←" : "View All →";
}

function renderBasket() {
  const pie = app.state!.pies.find((p) => p.id === app.basket) ?? fundedPies()[0];
  const host = $("basketChart");
  if (!pie) {
    host.innerHTML = "";
    host.appendChild(el("div", "neu", "<i>No pies yet — run a full sync (pipeline.py --extras) to populate pies and holdings.</i>"));
    return;
  }
  $("basketTitle").textContent = pie.name;
  $("basketTitle").title = `${pie.n_holdings} holdings`;
  host.innerHTML = "";
  const W = Math.max(host.clientWidth || 420, 300), H = 250;
  let ser = winData().pies[String(pie.id)] ?? [];
  let srcWin = app.win;
  if (ser.length < 2) {
    for (const w of ["1M", "3M", "6M", "1Y", "5Y", "1W"]) {
      const alt = app.state!.windows[w]?.pies?.[String(pie.id)] ?? [];
      if (alt.length >= 2) { ser = alt; srcWin = w; break; }
    }
  }
  const WD = srcWin === app.win ? winData() : app.state!.windows[srcWin];
  const fb = srcWin !== app.win ? ` · showing ${srcWin} daily backtest (${app.win} has <2 snapshots)` : "";
  const ovS = app.overlay === "NONE" ? null : (WD.overlays[app.overlay] ?? null);
  const srcNote = $("basketSrc");
  if (srcNote) {
    const base = (winData().source || "").startsWith("t212")
      ? "Source: T212 snapshots — hourly, exact GBP, incl. after-hours moves"
      : "Source: Yahoo Finance — delayed market data";
    const hyp = app.win === "1Y" || app.win === "5Y"
      ? " · hypothetical — current holdings, not your account's history"
      : "";
    srcNote.textContent = base + hyp + fb;
  }
  syncOverlayUI();

  // pie line: white when neutral, green up / red down (relative to the selected window)
  const chg = pieChange(pie);
  const flat = chg == null || Math.abs(chg) < 0.05;
  const pieCol = flat ? "#f3f4f6" : chg! >= 0 ? "#22c55e" : "#ef4444";
  const sw = $("basketSw") as HTMLElement | null;
  if (sw) sw.style.borderTopColor = pieCol;

  if (ser.length < 2) {
    host.appendChild(el("div", "neu", "<i>Market data pending — run the market-data sync (python3 marketdata.py).</i>"));
    return;
  }
  // instant legend: names come from state immediately; lines appear when the
  // series fetch resolves (or from cache). pieSeriesFor guards against showing
  // the previous pie's holdings while the new pie loads.
  const fetched = app.pieSeriesFor === pie.id && app.pieSeries ? app.pieSeries.holdings : [];
  const holdings = fetched.length
    ? fetched
    : (pie.holdings ?? []).map((h) => ({ ticker: h.ticker, series: [] as number[] }));
  const svg = basketSvg({
    W, H, pieSeries: ser,
    holdings: holdings.map((h) => ({ ticker: h.ticker, series: h.series })),
    overlaySeries: ovS, xLabels: WD.x_labels, pieColor: pieCol,
  });
  host.appendChild(svg);

  const lg = $("basketLegend");
  lg.innerHTML = "";
  const add = (col: string, w: number, txt: string) => {
    const d = el("div", "it");
    d.innerHTML = `<span class="sw" style="border-top-color:${col};border-top-width:${w}px"></span>${txt}`;
    lg.appendChild(d);
  };
  // the two thick lines (pie index + overlay) are indicated by the coloured
  // swatches inside the dropdowns; the legend lists EVERY holding
  holdings.forEach((h, i) => add(PALETTE[i % PALETTE.length], 1.5, h.ticker.split("_")[0]));
  if (!holdings.length) add("#5d7280", 1.5, "per-holding lines loading…");
  else if (!fetched.length) add("#5d7280", 1.5, "lines loading…");
}

function renderRotation() {
  const rrg = app.state!.rrg;
  const entries = Object.entries(rrg);
  const fill = (id: string, list: [string, (typeof entries)[0][1]][], cls: string) => {
    const box = $(id);
    box.innerHTML = "";
    if (!list.length) {
      box.appendChild(el("div", "neu", "<i>No RRG data — run market-data sync.</i>"));
      return;
    }
    const max = Math.max(...list.map(([, v]) => Math.abs(v.delta_rsm)), 0.1);
    for (const [, v] of list) {
      const r = el("div", "rrow");
      r.innerHTML = `<span style="color:#b7c6d1">${cls === "pos" ? "▲" : "▼"} ${v.label}<br><span class="q">${v.quadrant}${v.transition ? " · " + v.transition.replace("->", "→") : ""}</span></span>
        <span class="bar" style="background:${cls === "pos" ? "#16a34a" : "#dc2626"};width:${(Math.abs(v.delta_rsm) / max) * 100}%"></span>
        <span class="pct ${cls}">${(v.delta_rsm >= 0 ? "+" : "") + v.delta_rsm.toFixed(1)}</span>`;
      box.appendChild(r);
    }
  };
  const byDelta = entries.slice().sort((a, b) => b[1].delta_rsm - a[1].delta_rsm);
  fill("rotIn", byDelta.slice(0, 4), "pos");
  fill("rotOut", entries.slice().sort((a, b) => a[1].delta_rsm - b[1].delta_rsm).slice(0, 4), "neg");
}

function renderExposure() {
  const pies = fundedPies();
  const totV = pies.reduce((a, p) => a + p.value, 0) || 1;
  const th = app.state!.meta.exposure_thresholds ?? { aligned: 0.5, atrisk: -0.5 };
  let al = 0, ne = 0, ri = 0, nAl = 0, nNe = 0, nRi = 0;
  for (const p of pies) {
    if (p.score >= th.aligned) { al += p.value; nAl++; }
    else if (p.score <= th.atrisk) { ri += p.value; nRi++; }
    else { ne += p.value; nNe++; }
  }
  const pa = (al / totV) * 100, pn = (ne / totV) * 100, pr = (ri / totV) * 100;
  const host = $("donut");
  host.innerHTML = "";
  host.appendChild(donutSvg(pa, pn, pr));

  const lg = $("explist");
  lg.innerHTML = "";
  ([[ "#22c55e", "Aligned (Strengthening)", pa, al, nAl ],
    [ "#6b7280", "Neutral", pn, ne, nNe ],
    [ "#ef4444", "At Risk (Weakening)", pr, ri, nRi ]] as [string, string, number, number, number][])
    .forEach(([c, l, v, amt, n]) => {
      const d = el("div", "it");
      d.innerHTML = `<span class="sw" style="background:${c}"></span>${l}
        <span class="epct">${Math.round(v)}%</span>
        <span class="eamt">${gbp(amt)} · ${n} ${n === 1 ? "pie" : "pies"}</span>`;
      lg.appendChild(d);
    });

  const sorted = pies.slice().sort((a, b) => b.score - a.score);
  const row = (p: Pie) => {
    const c = pieChange(p);
    return `<span>${p.name} <span class="q" style="color:#5d7280">score ${p.score >= 0 ? "+" : ""}${p.score.toFixed(2)}</span></span>
            <span class="${c != null ? CLS(c) : "neu"}">${c != null ? pct(c) : "—"}</span>`;
  };
  $("topStrong").innerHTML = `<h4 class="pos">Rotating In Most</h4>` + sorted.slice(0, 2).map((p) => `<div class="r">${row(p)}</div>`).join("");
  $("topRisk").innerHTML = `<h4 class="neg">Rotating Out Most</h4>` + sorted.slice(-2).reverse().map((p) => `<div class="r">${row(p)}</div>`).join("");
}

function renderInds() {
  const box = $("inds");
  box.innerHTML = "";
  if (!app.state!.indicators.length) {
    box.appendChild(el("div", "neu", "<i>Indicators pending — run market-data sync.</i>"));
    return;
  }
  for (const m of app.state!.indicators) {
    const c = el("div", "ind");
    const good = m.inverse ? m.change_pct <= 0 : m.change_pct >= 0;
    const valTxt = m.pct_points ? m.value.toFixed(2) + "%" : m.value.toLocaleString("en-GB", { maximumFractionDigits: 2 });
    const dTxt = m.pct_points
      ? `${m.change_pct >= 0 ? "+" : ""}${(m.change_pct / 100 * m.value).toFixed(2)} pts`
      : pct(m.change_pct, 2);
    c.innerHTML = `<div class="k">${m.label}</div><div class="v">${valTxt}</div>
      <div class="d ${good ? "pos" : "neg"}">${dTxt}</div>`;
    box.appendChild(c);
  }
}

function renderAlerts() {
  const box = $("alerts");
  box.innerHTML = "";
  for (const a of app.state!.alerts) {
    const d = el("div", "a");
    d.innerHTML = `<span class="ic">${a.ic}</span><span class="${a.cls || ""}">${a.txt}</span>`;
    box.appendChild(d);
  }
}

function fmtDate(iso?: string | null): string {
  if (!iso) return "—";
  try {
    return new Date(iso.replace(" ", "T") + (iso.includes("Z") ? "" : "Z")).toLocaleString("en-GB", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
    }) + " UTC";
  } catch { return iso; }
}

function renderNews() {
  const n = app.state!.news;
  const a = $("newsMarket");
  a.innerHTML = "";
  $("newsBadgeMarket").textContent = n.fetched_at ? "fetched " + fmtDate(n.fetched_at) : "no feed yet";
  if (!n.market.length) a.appendChild(el("div", "neu", "<i>No market headlines fetched yet.</i>"));
  for (const item of n.market) {
    const d = el("div", "item");
    d.innerHTML = `<a href="${esc(item.url)}" target="_blank" rel="noopener">${esc(item.headline)}</a><div class="src">${esc(item.source)}</div>`;
    a.appendChild(d);
  }
  const b = $("newsMine");
  b.innerHTML = "";
  if (!n.mine.length) b.appendChild(el("div", "neu", "<i>No holding headlines fetched yet.</i>"));
  for (const item of n.mine) {
    const d = el("div", "item");
    const tk = (item.ticker || "?").split("_")[0];
    d.innerHTML = `<span class="tk">${esc(tk)}</span><a href="${esc(item.url)}" target="_blank" rel="noopener">${esc(item.headline)}</a>
      <div class="src">${esc(item.source)}</div>`;
    b.appendChild(d);
  }
}

function renderBanner() {
  $("bannerTxt").textContent = app.state!.banner;
}

function renderFooter() {
  const m = app.state!.meta;
  const caveats = m.caveats.map((c) => "• " + c).join("<br>");
  $("footerNote").innerHTML =
    `Sector Radar v0.1 — live from the T212 API (read-only). Snapshot ${fmtDate(m.snapshot_ts)} · ` +
    `market data through ${fmtDate(m.market_data_fresh)} · state generated ${fmtDate(m.generated_at)}.<br>${caveats}`;
}

function renderSidebar() {
  const m = app.state!.meta;
  const st = m.t212_sync?.status;
  const conn = $("connStatus");
  if (st === "ok") {
    conn.innerHTML = `<span class="dot"></span>Trading 212<br><span style="color:#22c55e">Connected</span>`;
  } else {
    conn.innerHTML = `<span class="dot bad"></span>Trading 212<br><span style="color:#ef4444">Sync ${st || "stale"} — check API key</span>`;
  }
  $("lastUpdated").innerHTML = `Last Updated:<br>${fmtDate(m.generated_at)}`;
}

function renderLookthrough() {
  const box = $("lookthrough");
  if (!box) return;
  const lt = ((app.state as any).lookthrough || []).filter((s: any) => s.pct > 0);
  if (!lt.length) { box.innerHTML = `<div class="neu"><i>No exposure data.</i></div>`; return; }
  const rrgByLabel: Record<string, any> = {};
  for (const v of Object.values(app.state!.rrg)) rrgByLabel[(v as any).label] = v;
  const legend = `<div class="ltlegend"><span><i style="background:#22c55e"></i>rotating in</span>` +
    `<span><i style="background:#ef4444"></i>rotating out</span><span><i style="background:#5d7280"></i>neutral</span></div>`;
  box.innerHTML = legend + lt.map((s: any) => {
    const q = rrgByLabel[s.sector]?.quadrant;
    const col = q === "Leading" || q === "Improving" ? "#22c55e"
      : q === "Weakening" || q === "Lagging" ? "#ef4444" : "#5d7280";
    return `<div class="ltrow" title="£${s.value.toFixed(2)} · ${s.pct.toFixed(1)}% of invested"><span class="ltname">${esc(s.sector)}</span>` +
      `<span class="ltbar"><span style="width:${Math.min(100, s.pct)}%;background:${col}"></span></span>` +
      `<span class="ltpct">${s.pct.toFixed(1)}%</span></div>`;
  }).join("");
}

function renderRRGMap() {
  const box = $("rrgMap");
  if (!box) return;
  const series: Record<string, any[]> = (app.state as any).rrg_series || {};
  const keys = Object.keys(series).filter((k) => series[k] && series[k].length > 1);
  if (!keys.length) { box.innerHTML = `<div class="neu"><i>No RRG series yet.</i></div>`; return; }
  const W = 380, H = 320, pad = 30;
  let xmin = Infinity, xmax = -Infinity, ymin = Infinity, ymax = -Infinity;
  for (const k of keys) for (const p of series[k]) {
    xmin = Math.min(xmin, p.rsr); xmax = Math.max(xmax, p.rsr);
    ymin = Math.min(ymin, p.rsm); ymax = Math.max(ymax, p.rsm);
  }
  xmin = Math.min(xmin, 96); xmax = Math.max(xmax, 104);
  ymin = Math.min(ymin, 96); ymax = Math.max(ymax, 104);
  const X = (v: number) => pad + ((v - xmin) / (xmax - xmin)) * (W - 2 * pad);
  const Y = (v: number) => H - pad - ((v - ymin) / (ymax - ymin)) * (H - 2 * pad);
  const cx = X(100), cy = Y(100);
  let s = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">`;
  s += `<rect x="${cx}" y="${pad}" width="${W - pad - cx}" height="${cy - pad}" fill="#22c55e" opacity="0.09"/>`;
  s += `<rect x="${pad}" y="${cy}" width="${cx - pad}" height="${H - pad - cy}" fill="#ef4444" opacity="0.09"/>`;
  s += `<line x1="${cx}" y1="${pad}" x2="${cx}" y2="${H - pad}" stroke="#2a3a46" stroke-width="1"/>`;
  s += `<line x1="${pad}" y1="${cy}" x2="${W - pad}" y2="${cy}" stroke="#2a3a46" stroke-width="1"/>`;
  for (const t of [95, 100, 105]) {
    s += `<text x="${X(t).toFixed(1)}" y="${H - 8}" fill="#5d7280" font-size="9" text-anchor="middle">${t}</text>`;
    s += `<text x="${pad - 6}" y="${(Y(t) + 3).toFixed(1)}" fill="#5d7280" font-size="9" text-anchor="end">${t}</text>`;
  }
  s += `<text x="${W - pad - 4}" y="${pad + 12}" fill="#22c55e" font-size="10" text-anchor="end">Leading</text>`;
  s += `<text x="${W - pad - 4}" y="${H - pad - 4}" fill="#ef4444" font-size="10" text-anchor="end">Weakening</text>`;
  s += `<text x="${pad + 4}" y="${H - pad - 4}" fill="#ef4444" font-size="10">Lagging</text>`;
  s += `<text x="${pad + 4}" y="${pad + 12}" fill="#22c55e" font-size="10">Improving</text>`;
  for (const k of keys) {
    const pts = series[k];
    const last = pts[pts.length - 1];
    const col = last.quadrant === "Leading" || last.quadrant === "Improving" ? "#22c55e"
      : last.quadrant === "Weakening" || last.quadrant === "Lagging" ? "#ef4444" : "#9fb0bc";
    for (let i = 1; i < pts.length; i++) {
      const op = (0.12 + 0.55 * (i / (pts.length - 1))).toFixed(2);
      s += `<line x1="${X(pts[i - 1].rsr).toFixed(1)}" y1="${Y(pts[i - 1].rsm).toFixed(1)}" x2="${X(pts[i].rsr).toFixed(1)}" y2="${Y(pts[i].rsm).toFixed(1)}" stroke="${col}" stroke-width="1.5" opacity="${op}"/>`;
    }
    s += `<circle cx="${X(last.rsr).toFixed(1)}" cy="${Y(last.rsm).toFixed(1)}" r="4.5" fill="${col}" stroke="#0b141d" stroke-width="1"><title>${k} · ${last.quadrant} · RSR ${last.rsr} · RSM ${last.rsm}</title></circle>`;
    s += `<text x="${(X(last.rsr) + 6).toFixed(1)}" y="${(Y(last.rsm) - 5).toFixed(1)}" fill="#c7d3dc" font-size="10">${k}</text>`;
  }
  s += `</svg>`;
  const rrgNow = app.state!.rrg as any;
  // money-flow proxy: strongest momentum inflow at top, outflow at bottom.
  // (true flows layer deferred; delta_rsm is the rotation-strength metric)
  const ordered = keys.slice().sort((a, b) => (rrgNow[b]?.delta_rsm ?? 0) - (rrgNow[a]?.delta_rsm ?? 0));
  const leg = ordered.map((k) => {
    const pts2 = series[k];
    const last2 = pts2[pts2.length - 1];
    const col = last2.quadrant === "Leading" || last2.quadrant === "Improving" ? "#22c55e"
      : last2.quadrant === "Weakening" || last2.quadrant === "Lagging" ? "#ef4444" : "#9fb0bc";
    const info = OVERLAY_INFO["SEC_" + k];
    const sym = info ? info.sym : k;
    const nm = info ? info.name : (((app.state!.rrg as any)[k] || {}).label || k) + " ETF";
    return `<div class="rgleg" data-sym="${sym}" data-name="${nm}"><i style="background:${col}"></i><b>${sym}</b><span>${nm}</span></div>`;
  }).join("");
  box.innerHTML = `<div class="rrgwrap"><div class="rrglegend">${leg}</div>${s}</div>`;
  box.querySelectorAll(".rgleg").forEach((r) => {
    (r as HTMLElement).style.cursor = "pointer";
    (r as HTMLElement).onclick = () => openSectorFlow((r as HTMLElement).dataset.sym || "", (r as HTMLElement).dataset.name || "");
  });
}

/* ---------- sector flow modal (click a sector in the RRG legend) ---------- */

function sfSpark(vals: number[], col: string, w = 260, h = 40): string {
  if (!vals || vals.length < 2) return "";
  const mn = Math.min(...vals), mx = Math.max(...vals);
  const pts = vals.map((v, i) => ((i / (vals.length - 1)) * w).toFixed(1) + "," + (h - 2 - ((v - mn) / Math.max(mx - mn, 1e-9)) * (h - 4)).toFixed(1)).join(" ");
  return `<svg width="${w}" height="${h}"><polyline points="${pts}" fill="none" stroke="${col}" stroke-width="1.5"/></svg>`;
}
function sfBars(vals: number[], w = 260, h = 40): string {
  if (!vals || !vals.length) return "";
  const mx = Math.max(...vals.map(Math.abs)) || 1;
  const bw = Math.max(1, w / vals.length);
  let s = `<svg width="${w}" height="${h}"><line x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" stroke="#2a3a46"/>`;
  vals.forEach((v, i) => {
    const hh = (Math.abs(v) / mx) * (h / 2 - 2);
    const y = v >= 0 ? h / 2 - hh : h / 2;
    s += `<rect x="${(i * bw).toFixed(1)}" y="${y.toFixed(1)}" width="${(bw * 0.8).toFixed(1)}" height="${Math.max(0.5, hh).toFixed(1)}" fill="${v >= 0 ? "#22c55e" : "#ef4444"}"/>`;
  });
  return s + "</svg>";
}
function sfSection(t: string, q: string, svg: string, val: string): string {
  return `<div class="sfsec"><div class="sft">${t}</div><div class="sfq">${q}</div>${svg ? `<div class="sfg">${svg}</div>` : ""}<div class="sfv">${val}</div></div>`;
}
const SF_RANGES: [string, string][] = [["1M", "1mo"], ["3M", "3mo"], ["6M", "6mo"], ["1Y", "1y"]];
function sfBS(buy: number, sell: number): string {
  const tot = buy + sell || 1;
  const pb = (buy / tot) * 100;
  return `<div class="sfbs"><span class="b" style="width:${pb.toFixed(1)}%"></span><span class="s" style="width:${(100 - pb).toFixed(1)}%"></span></div>` +
    `<div class="sfb">Buyers ${Math.round(buy).toLocaleString()} · Sellers ${Math.round(sell).toLocaleString()} (${pb.toFixed(1)}% / ${(100 - pb).toFixed(1)}%)</div>`;
}
function openSectorFlow(sym: string, name: string, range = "6mo") {
  if (!sym) return;
  let m = document.getElementById("sfModal") as HTMLElement | null;
  if (!m) {
    m = document.createElement("div");
    m.id = "sfModal"; m.className = "sfmodal";
    m.innerHTML = '<div class="sfpanel"></div>';
    document.body.appendChild(m);
    m.addEventListener("click", (e) => { if (e.target === m) m!.remove(); });
  }
  const p = m.querySelector(".sfpanel") as HTMLElement;
  p.innerHTML = `<div class="sfhead">Loading ${sym}…</div>`;
  const lab = (SF_RANGES.find((r) => r[1] === range) || ["6M", "6mo"])[0];
  fetch("/api/sector-flow?sym=" + encodeURIComponent(sym) + "&range=" + range).then((r) => r.json()).then((d) => {
    if (d.error) { p.innerHTML = `<div class="sfhead">${sym}</div><div class="neu">${d.error}</div>`; return; }
    const up = d.netDelta >= 0;
    const col = up ? "#22c55e" : "#ef4444";
    const ofiL = d.ofi[d.ofi.length - 1];
    const vdV = up ? "BUYERS" : "SELLERS";
    const cvdV = d.cvd[d.cvd.length - 1] > 0 ? "BUYERS" : "SELLERS";
    const ofiV = ofiL > 0.05 ? "BUYING rising" : ofiL < -0.05 ? "SELLING rising" : "BALANCED";
    const depthV = d.avgDollar > 5e8 ? "DEEP" : d.avgDollar > 1e8 ? "MODERATE" : "THIN";
    const impV = d.amihud > 0.05 ? "STRONG" : d.amihud > 0.01 ? "MODERATE" : "LOW";
    p.innerHTML =
      `<div class="sfhead"><b>${sym}</b> ${name}` +
      `<span class="sfbadge ${d.dir}">${d.dir === "in" ? "▲ ROTATING IN" : "▼ ROTATING OUT"} · ${d.conv} conviction</span>` +
      `<span class="sfr">${SF_RANGES.map((r) => `<button class="sfrb${r[1] === range ? " on" : ""}" data-r="${r[1]}">${r[0]}</button>`).join("")}</span>` +
      `<button class="sfx">✕</button></div>` +
      sfSection("Volume Delta", "Who is trading more aggressively?", sfBars(d.signed), `<div class="sfans">${vdV}</div>${up ? "+" : ""}${Math.round(d.netDelta).toLocaleString()} net signed shares (${lab})` + sfBS(d.buy, d.sell)) +
      sfSection("Cumulative Volume Delta", "Which side has dominated over time?", sfSpark(d.cvd, col), `<div class="sfans">${cvdV}</div>CVD ${Math.round(d.cvd[d.cvd.length - 1]).toLocaleString()}` + sfBS(d.buyBars, d.sellBars)) +
      sfSection("Order Flow Imbalance", "How is buying/selling liquidity changing?", sfSpark(d.ofi, "#38bdf8"), `<div class="sfans">${ofiV}</div>14-bar ratio ${ofiL}` + sfBS(Math.max(0, (1 + ofiL) / 2), Math.max(0, (1 - ofiL) / 2))) +
      sfSection("Market Depth", "How much liquidity is waiting?", "", `<div class="sfans">${depthV}</div>≈$${(d.avgDollar / 1e6).toFixed(1)}M/day · avg daily range ${d.spreadPct}% <i>(proxy; true depth needs an L2 book)</i>` + sfBS(Math.min(d.avgDollar, 1e9), Math.max(0, 1e9 - d.avgDollar))) +
      sfSection("Price Impact", "How strongly does trading move the price?", "", `<div class="sfans">${impV}</div>Amihud ${d.amihud} <i>(|return| per $1B traded)</i>` + sfBS(Math.min(d.amihud, 0.1), Math.max(0, 0.1 - d.amihud)));
    p.querySelector(".sfx")!.onclick = () => m!.remove();
    p.querySelectorAll(".sfrb").forEach((b) => {
      (b as HTMLElement).onclick = () => openSectorFlow(sym, name, (b as HTMLElement).dataset.r || "6mo");
    });
  });
}

function renderAnalytics() {
  const box = $("analytics");
  if (!box) return;
  const ov = (app.state as any).overlap || [];
  const nameOf = (id: number) => app.state!.pies.find((p) => p.id === id)?.name || String(id);
  const ovHtml = ov.length
    ? ov.map((o: any) => `<div class="ovrow"><b>${esc(nameOf(o.a))}</b> + <b>${esc(nameOf(o.b))}</b> share ${o.n}: ${o.tickers.map(esc).join(", ")}</div>`).join("")
    : `<div class="neu"><i>No overlaps.</i></div>`;
  const pies = fundedPies().slice().sort((a, b) => ((b as any).unrealised || 0) - ((a as any).unrealised || 0));
  const pl = pies.slice(0, 5).map((p) => {
    const u = (p as any).unrealised || 0;
    return `<div class="plrow"><span>${esc(p.name)}</span><span class="${u >= 0 ? "pos" : "neg"}">${u >= 0 ? "+" : ""}£${u.toFixed(2)}</span></div>`;
  }).join("");
  box.innerHTML = `<h4 class="pos">Most overlapping pies</h4>${ovHtml}<h4 class="neg">Best pie P/L (unrealised)</h4>${pl}`;
}

function relDate(ts: string | null): string {
  if (!ts) return "—";
  const d = Math.floor((Date.now() - new Date(ts).getTime()) / 86400000);
  return d <= 0 ? "today" : d === 1 ? "1d ago" : `${d}d ago`;
}
function renderFreshness() {
  const box = $("freshness");
  const m = app.state!.meta;
  const days = m.market_data_fresh ? Math.floor((Date.now() - new Date(m.market_data_fresh).getTime()) / 86400000) : null;
  const stale = days != null && days > 3;
  if (box) box.innerHTML =
    `Market data: <b>${m.market_data_fresh || "—"}</b> (${relDate(m.market_data_fresh)})${stale ? ` <span class="neg">stale</span>` : ""}<br>` +
    `Snapshots: <b>${relDate(m.snapshot_ts)}</b><br>State generated: <b>${relDate(m.generated_at)}</b>`;
  const lb = $("liveBadge");
  if (lb) lb.innerHTML = stale ? `<span class="dot" style="background:#ef4444"></span>Stale (${days}d)` : `<span class="dot"></span>Live Data`;
}

function renderAll() {
  if (!app.state) return;
  renderWins(); renderKPIs(); renderTiles(); renderBasket(); renderRotation();
  renderExposure(); renderInds(); renderAlerts(); renderNews(); renderBanner();
  renderLookthrough(); renderRRGMap(); renderAnalytics(); renderFreshness();
  renderFooter(); renderSidebar();
}

/* ---------- basket series (on demand) ---------- */

// client-side cache: repeat clicks on a pie/window are instant (no round trip)
const pieSeriesCache = new Map<number, { win: string; data: PieSeries }>();

async function loadBasketSeries() {
  const pie = app.state!.pies.find((p) => p.id === app.basket);
  if (!pie || !pie.funded) { app.pieSeries = null; app.pieSeriesFor = 0; renderBasket(); return; }
  const cached = pieSeriesCache.get(pie.id);
  if (cached && cached.win === app.win) {
    app.pieSeries = cached.data;
    app.pieSeriesFor = pie.id;
    renderBasket();
    return;
  }
  const reqPie = pie.id, reqWin = app.win;
  try {
    const d = await getPieSeries(reqPie, reqWin);
    pieSeriesCache.set(reqPie, { win: reqWin, data: d });
    if (app.basket !== reqPie || app.win !== reqWin) return; // superseded by a newer click
    app.pieSeries = d;
    app.pieSeriesFor = reqPie;
  } catch {
    if (app.basket !== reqPie || app.win !== reqWin) return;
    app.pieSeries = null;
    app.pieSeriesFor = 0;
  }
  renderBasket();
}

/* ---------- selects & controls ---------- */

/* ---------- overlay dropdown (Option B: ticker box per row + instant tooltip) ---------- */

let overlayTipEl: HTMLElement | null = null;
let overlayDocWired = false;

function buildOverlayDropdown() {
  const dd = $("overlayDD");
  const trigger = $("overlayTrigger") as HTMLButtonElement | null;
  const panel = $("overlayPanel");
  if (!dd || !trigger || !panel) return;

  if (!overlayTipEl) {
    overlayTipEl = document.createElement("div");
    overlayTipEl.id = "overlayTip";
    document.body.appendChild(overlayTipEl);
  }

  panel.innerHTML = "";
  for (const [k, label] of overlayOptions()) {
    const info = OVERLAY_INFO[k];
    const row = document.createElement("div");
    row.className = "ddRow" + (k === app.overlay ? " sel" : "");
    row.dataset.key = k;
    const nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = label;
    row.appendChild(nm);
    if (info) {
      const box = document.createElement("span");
      box.className = "tickbox";
      box.textContent = info.sym;
      row.appendChild(box);
      // instant tooltip on hover (replaces the slow native title attribute)
      row.addEventListener("mouseenter", () => showOverlayTip(info.name, row));
      row.addEventListener("mouseleave", hideOverlayTip);
    }
    row.addEventListener("click", () => {
      app.overlay = k;
      syncOverlayUI();
      dd.classList.remove("open");
      renderTiles(); renderBasket();
    });
    panel.appendChild(row);
  }

  trigger.onclick = (e) => {
    e.stopPropagation();
    const opening = !dd.classList.contains("open");
    dd.classList.toggle("open");
    if (opening) syncOverlayUI();
  };

  if (!overlayDocWired) {
    overlayDocWired = true;
    document.addEventListener("click", (e) => {
      const d = $("overlayDD");
      if (d && !d.contains(e.target as Node)) d.classList.remove("open");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        const d = $("overlayDD");
        if (d) d.classList.remove("open");
        hideOverlayTip();
      }
    });
  }
  syncOverlayUI();
}

function syncOverlayUI() {
  const cur = $("overlayCur");
  const found = overlayOptions().find(([k]) => k === app.overlay);
  if (cur) cur.textContent = found ? found[1] : (OVERLAY_LABELS[app.overlay] ?? app.overlay);
  document.querySelectorAll("#overlayPanel .ddRow").forEach((r) => {
    (r as HTMLElement).classList.toggle("sel", (r as HTMLElement).dataset.key === app.overlay);
  });
}

function showOverlayTip(text: string, row: HTMLElement) {
  const tip = overlayTipEl;
  if (!tip) return;
  tip.textContent = text;
  tip.style.display = "block";
  tip.style.visibility = "hidden";
  tip.style.opacity = "0";
  const r = row.getBoundingClientRect();
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  let top = r.bottom + 6;
  if (top + th > window.innerHeight - 8) top = r.top - th - 6;
  let left = r.left;
  if (left + tw > window.innerWidth - 8) left = window.innerWidth - tw - 8;
  if (left < 8) left = 8;
  tip.style.top = top + "px";
  tip.style.left = left + "px";
  tip.style.visibility = "visible";
  tip.style.opacity = "1";
}

function hideOverlayTip() {
  if (overlayTipEl) overlayTipEl.style.opacity = "0";
}

function buildSelects() {
  const bs = $("basketSel") as HTMLSelectElement;
  bs.innerHTML = "";
  for (const p of fundedPies().slice().sort((a, b) => b.value - a.value)) {
    const o = document.createElement("option");
    o.value = String(p.id);
    o.textContent = p.name;
    if (p.id === app.basket) o.selected = true;
    bs.appendChild(o);
  }
  bs.onchange = () => { app.basket = parseInt(bs.value, 10); renderTiles(); loadBasketSeries(); };

  buildOverlayDropdown();

  // auto-refresh control (sidebar): Off / 24hr / 12hr / 6hr / 3hr / 1hr / 30min
  const ar = $("autoRef") as HTMLSelectElement;
  const saved = localStorage.getItem("sr_autoref");
  if (saved != null && [...ar.options].some((o) => o.value === saved)) ar.value = saved;
  ar.onchange = () => {
    localStorage.setItem("sr_autoref", ar.value);
    scheduleAutoRef(parseInt(ar.value, 10) || 0);
  };
  scheduleAutoRef(parseInt(ar.value, 10) || 0);

  $("viewAll").onclick = () => { app.showAll = !app.showAll; renderTiles(); };

  $("refreshBtn").onclick = async () => {
    const btn = $("refreshBtn") as HTMLButtonElement;
    btn.disabled = true;
    btn.textContent = "⟳ Syncing…";
    try {
      await refresh();
      await load();
    } catch (e) {
      console.error(e);
    }
    btn.disabled = false;
    btn.textContent = "⟳ Refresh Now";
  };
}

/* ---------- boot ---------- */

async function load() {
  app.state = await getState();
  // render everything even with zero pies (KPIs, banner, messages) — only the
  // basket-series fetch needs a funded pie.
  const fp = fundedPies();
  if (fp.length) {
    const byVal = fp.slice().sort((a, b) => b.value - a.value);
    // prefer a funded pie that actually has a drawable series, so the detail
    // graph isn't blank for a pie with no priced holdings
    const hasSer = (p: Pie) => WINS.some((w) => (app.state!.windows[w]?.pies?.[String(p.id)] ?? []).length >= 2);
    const biggest = byVal.find(hasSer) ?? byVal[0];
    if (!app.state.pies.find((p) => p.id === app.basket && p.funded)) app.basket = biggest.id;
  }
  buildSelects();
  renderAll();
  if (fp.length) await loadBasketSeries();
}

async function boot() {
  try {
    await load();
  } catch (e) {
    document.querySelector("main")!.innerHTML =
      `<div class="panel"><h2>Could not load dashboard state</h2><p class="neu">${String(e)}</p>
       <p class="neu">Start the backend: <code>python3 backend/server.py</code> then reload.</p></div>`;
  }
}

let rt: ReturnType<typeof setTimeout>;
window.addEventListener("resize", () => {
  clearTimeout(rt);
  rt = setTimeout(renderBasket, 150);
});

boot();