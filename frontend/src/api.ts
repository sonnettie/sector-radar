// API types + fetchers for the sector-radar backend.

export interface Holding {
  ticker: string;
  name: string;
  qty: number;
  avg_cost: number;
  value: number;
  invested: number;
  share: number;
  sector: string;
  theme?: string | null;
}

export interface Pie {
  id: number;
  name: string;
  icon?: string | null;
  funded: boolean;
  value: number;
  invested: number;
  n_holdings: number;
  dominant_sector?: string | null;
  score: number;
  holdings: Holding[];
}

export interface WindowData {
  source: string;
  bars: number;
  portfolio: number[];
  pies: Record<string, number[]>;
  overlays: Record<string, number[]>;
  x_labels: string[];
}

export interface SectorRrg {
  label: string;
  rsr: number;
  rsm: number;
  quadrant: string;
  delta_rsm: number;
  transition?: string | null;
}

export interface Indicator {
  label: string;
  value: number;
  change_pct: number;
  inverse: boolean;
  pct_points?: boolean;
  as_of: string;
}

export interface NewsItem {
  ticker?: string | null;
  headline: string;
  source: string;
  url: string;
  published?: string | null;
}

export interface Alert {
  ic: string;
  cls?: string;
  txt: string;
}

export interface State {
  meta: {
    generated_at: string;
    snapshot_ts: string;
    market_data_fresh?: string | null;
    t212_sync?: { status: string; detail?: string; ts?: string } | null;
    n_pies: number;
    n_funded: number;
    n_holdings: number;
    exposure_thresholds?: { aligned: number; atrisk: number };
    caveats: string[];
  };
  summary: {
    ts: string;
    currency: string;
    total_value: number;
    cash_available: number;
    cash_in_pies: number;
    invest_value: number;
    invest_cost: number;
    unrealized: number;
    realized: number;
  };
  kpis: {
    total_value: number;
    invested: number;
    unrealized: number;
    pies_funded: string;
    holdings: number;
  };
  pies: Pie[];
  windows: Record<string, WindowData>;
  snapshot_deltas: Record<string, { portfolio: number | null; pies: Record<string, number | null> }>;
  rrg: Record<string, SectorRrg>;
  rrg_series: Record<string, { date: string; rsr: number; rsm: number; quadrant: string }[]>;
  indicators: Indicator[];
  news: { market: NewsItem[]; mine: NewsItem[]; fetched_at?: string | null };
  alerts: Alert[];
  banner: string;
}

export interface PieSeries {
  holdings: { ticker: string; name: string; series: number[]; x: string[] }[];
  window: string;
}

async function jget(url: string): Promise<Response> {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${url} -> HTTP ${r.status}`);
  return r;
}

export async function getState(): Promise<State> {
  const r = await jget("/api/state");
  return (await r.json()) as State;
}

export async function getPieSeries(pieId: number, win: string): Promise<PieSeries> {
  const r = await jget(`/api/pie-series?pie=${pieId}&win=${encodeURIComponent(win)}`);
  return (await r.json()) as PieSeries;
}

export async function refresh(): Promise<void> {
  const r = await fetch("/api/refresh", { method: "POST" });
  if (!r.ok) throw new Error(`refresh -> HTTP ${r.status}`);
}