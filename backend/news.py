#!/usr/bin/env python3
"""News via RSS — stdlib only. Market feed + per-ticker feeds matched to holdings.

Sources: Google News RSS (search per query, works without keys) with CNBC
fallback for the market panel. Items stored in the `news` table with source +
fetched_at (the UI labels them, like the mockup). Fails soft: an unreachable
feed just leaves the panel empty; never blocks the pipeline.
"""
import hashlib
import os
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from db import connect, load_config, log_sync  # noqa: E402

UA = ("Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0")


def fetch_rss(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, */*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
    except Exception:  # noqa: BLE001
        return []
    items = []
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if not title or not link:
            continue
        # Google News titles look like "Headline - Source"; split if source tag missing
        if not source and " - " in title:
            title, source = title.rsplit(" - ", 1)
        items.append({"title": title, "link": link, "published": pub, "source": source or "RSS"})
    return items


def _store(con, kind, ticker, items, fetched_at, limit):
    n = 0
    for it in items[:limit]:
        hid = hashlib.sha1((it["link"] + it["title"]).encode()).hexdigest()[:16]
        con.execute(
            """INSERT OR REPLACE INTO news (id, kind, ticker, headline, source, url, published_at, fetched_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (hid, kind, ticker, it["title"], it["source"], it["link"], it["published"], fetched_at),
        )
        n += 1
    con.commit()
    return n


def update_news(con, cfg):
    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ncfg = cfg["news"]
    stats = {}

    # --- market panel ---
    market_items = []
    for url in ncfg["market_feeds"]:
        market_items = fetch_rss(url)
        if market_items:
            break
    stats["market"] = _store(con, "market", None, market_items, fetched_at, ncfg["max_items_per_panel"])

    # --- my-stocks panel: top holdings by current value ---
    rows = con.execute(
        """SELECT s.ticker, COALESCE(i.name, s.ticker) AS name, SUM(s.value) AS v
           FROM snapshots s LEFT JOIN instruments i ON i.ticker = s.ticker
           WHERE s.pie_id = 0 GROUP BY s.ticker ORDER BY v DESC LIMIT ?""",
        (ncfg["per_ticker_top_n"],),
    ).fetchall()
    mine_total = 0
    for ticker, name, _v in rows:
        base = ticker.split("_")[0].replace("-", " ")
        q = urllib.parse.quote(f'"{name}" OR "{base}" stock')
        items = fetch_rss(
            f"https://news.google.com/rss/search?q={q}&hl=en-GB&gl=GB&ceid=GB:en"
        )
        mine_total += _store(con, "holding", ticker, items[:2], fetched_at, 2)
    stats["holdings"] = mine_total

    # prune > 7 days old
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    con.execute("DELETE FROM news WHERE fetched_at < ?", (cutoff,))
    con.commit()
    log_sync(con, "news", "ok", f"market={stats['market']} holdings={stats['holdings']}")
    return stats


def main():
    cfg = load_config()
    con = connect(cfg["db_path"])
    stats = update_news(con, cfg)
    print(f"news: market={stats['market']} items, holdings={stats['holdings']} items")


if __name__ == "__main__":
    main()