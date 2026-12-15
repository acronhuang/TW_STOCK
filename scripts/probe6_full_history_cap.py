
#!/usr/bin/env python3
"""probe6: 全量歷史 cap 掃描(不等新樣本)——
A. agan_moat 全史 long: avg_lots 硬 cap 掃描 (5000/7000/10000/15000/20000/30000/None)
   每格 n + hit% + avgEx(h5/h10/h20), 找「被切群持續最差 & 保留群不再改善」的位置
B. quality_growth 全史 long: avg_lots cap 掃描 (2000/3000/5000/None)
C. 各源全史(07-16 起)重算 long 命中率基線 (取代 10-01 窗口的 24%)
D. 時間漂移: agan_moat 按月 h20 超額 (看 12-13 修法前是否已在衰減)
read-only."""
import sys
from datetime import date
from math import sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.config import get_db  # noqa: E402
import numpy as np  # noqa: E402

db = get_db()
snaps = db["research_signal_snapshots"]
outs = db["research_signal_outcomes"]
HZ = (5, 10, 20)


def f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return float(str(v))
        except Exception:
            return None


def wilson_lower(hits, n, z=1.96):
    if n == 0:
        return float("nan")
    p = hits / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - h


def load_latest():
    latest = {}
    for o in outs.find(
        {"horizon_trading_days": {"$in": list(HZ)}},
        {"snapshot_key": 1, "horizon_trading_days": 1, "revision": 1, "hit": 1, "excess_mkt_pct": 1},
    ):
        key = (o["snapshot_key"], o["horizon_trading_days"])
        cur = latest.get(key)
        if cur is None or o.get("revision", 0) >= cur.get("revision", 0):
            latest[key] = o
    return latest


print("loading latest-revision outcomes...", file=sys.stderr)
latest = load_latest()
print(f"  {len(latest)} outcome docs", file=sys.stderr)


def join_long(src, date_lo=None, date_hi=None):
    q = {"source": src, "direction": "long"}
    if date_lo:
        q["analysis_date"] = {"$gte": date_lo}
        if date_hi:
            q["analysis_date"]["$lt"] = date_hi
    rows = []
    for s in snaps.find(q, {"snapshot_key": 1, "analysis_date": 1, "source_payload": 1}):
        o5 = latest.get((s["snapshot_key"], 5))
        o10 = latest.get((s["snapshot_key"], 10))
        o20 = latest.get((s["snapshot_key"], 20))
        x = f((s.get("source_payload") or {}).get("avg_lots"))
        rows.append({
            "date": s["analysis_date"], "lots": x,
            "cells": {hz: (f(o.get("excess_mkt_pct")) if o and o.get("hit") is not None else None,
                           (o["hit"] in (True, "True")) if o and o.get("hit") is not None else None)
                      for hz, o in ((5, o5), (10, o10), (20, o20))},
        })
    return rows


def stat(cells):
    n = len(cells)
    if n == 0:
        return "n=0"
    exs = [e for e, _ in cells if e is not None]
    hits = sum(1 for _, h in cells if h)
    ex = sum(exs) / len(exs) if exs else float("nan")
    cilo = wilson_lower(hits, n)
    return f"n={n:5d} hit={hits/n*100:5.1f}(lo {cilo*100:.1f}) ex={ex:+.2f}%"


print()
print("=== A. agan_moat 全史 long: avg_lots cap 掃描 ===")
rows = join_long("agan_moat")
print(f"  total long rows (all history): {len(rows)}")
lots = [r["lots"] for r in rows if r["lots"] is not None]
print(f"  avg_lots p50={np.percentile(lots,50):.0f} p75={np.percentile(lots,75):.0f} p90={np.percentile(lots,90):.0f}")
caps = [3000, 5000, 7060, 10000, 13066, 15000, 20000, 30000, None]
hdr = f"  {'cap':>8s} | " + " | ".join(f"h{hz} kept" for hz in HZ)
print(hdr)
for cap in caps:
    label = "none" if cap is None else str(cap)
    line = f"  {label:>8s} | "
    for hz in HZ:
        cells = []
        for r in rows:
            if cap is not None and r["lots"] is not None and r["lots"] > cap:
                continue
            ex, hit = r["cells"][hz]
            if hit is None:
                continue
            cells.append((ex, hit))
        line += f"{stat(cells)}  "
    print(line)
print("  (切群 = avg_lots>cap 的 long 訊號被排除)")
print()
print("  對照: 被切群本身的表現")
for cap in (7060, 13066, 30000, None):
    line = f"  cut>{str("none" if cap is None else cap):>6s} | "
    for hz in HZ:
        cells = []
        for r in rows:
            if cap is not None and r["lots"] is not None and r["lots"] > cap:
                ex, hit = r["cells"][hz]
                if hit is not None:
                    cells.append((ex, hit))
        line += f"{stat(cells)}  "
    print(line)

print()
print("=== B. quality_growth 全史 long: avg_lots cap 掃描 ===")
rows = join_long("quality_growth")
print(f"  total long rows (all history): {len(rows)}")
lots = [r["lots"] for r in rows if r["lots"] is not None]
print(f"  avg_lots p50={np.percentile(lots,50):.0f} p75={np.percentile(lots,75):.0f} p90={np.percentile(lots,90):.0f}")
for cap in (2000, 3000, 5000, None):
    label = "none" if cap is None else str(cap)
    line = f"  cap{label:>7s} kept: "
    for hz in HZ:
        cells = []
        for r in rows:
            if cap is not None and r["lots"] is not None and r["lots"] > cap:
                continue
            ex, hit = r["cells"][hz]
            if hit is None:
                continue
            cells.append((ex, hit))
        line += f" h{hz}={stat(cells)}  "
    print(line)
print("  對照: 被切群")
for cap in (3000, 5000, None):
    label = "none" if cap is None else str(cap)
    line = f"  cut>{label:>7s}: "
    for hz in HZ:
        cells = []
        for r in rows:
            if cap is not None and r["lots"] is not None and r["lots"] > cap:
                ex, hit = r["cells"][hz]
                if hit is not None:
                    cells.append((ex, hit))
        line += f" h{hz}={stat(cells)}  "
    print(line)

print()
print("=== C. 各源全史(07-16 起) long 基線 ===")
for src in ("team_analysis", "technical", "daily_picks", "research_screen", "volume_price", "chip", "dual_signal", "news_sentiment", "hsieh_growth", "obv_bottom", "core_watchlist"):
    rows = join_long(src)
    line = f"  {src:16s} rows={len(rows):6d} | "
    for hz in HZ:
        cells = [(r["cells"][hz][0], r["cells"][hz][1]) for r in rows if r["cells"][hz][1] is not None]
        line += f"h{hz}={stat(cells)}  "
    print(line)

print()
print("=== D. agan_moat 按月 h20 (全史) ===")
rows = join_long("agan_moat")
by_month = {}
for r in rows:
    m = r["date"][:7]
    ex, hit = r["cells"][20]
    if hit is None:
        continue
    by_month.setdefault(m, []).append((ex, hit))
for m in sorted(by_month):
    print(f"  {m}: {stat(by_month[m])}")
