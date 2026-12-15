
#!/usr/bin/env python3
"""probe6b: cap 下限確認——agan cap 1000/1500/2000, quality cap 1000/1500/2000 (全史 long)"""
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

latest = {}
for o in outs.find({"horizon_trading_days": {"$in": list(HZ)}},
                   {"snapshot_key": 1, "horizon_trading_days": 1, "revision": 1, "hit": 1, "excess_mkt_pct": 1}):
    key = (o["snapshot_key"], o["horizon_trading_days"])
    cur = latest.get(key)
    if cur is None or o.get("revision", 0) >= cur.get("revision", 0):
        latest[key] = o

def join_long(src):
    rows = []
    for s in snaps.find({"source": src, "direction": "long"},
                        {"snapshot_key": 1, "analysis_date": 1, "source_payload": 1}):
        cells = {}
        for hz in HZ:
            o = latest.get((s["snapshot_key"], hz))
            if o and o.get("hit") is not None:
                cells[hz] = (f(o.get("excess_mkt_pct")), o["hit"] in (True, "True"))
        rows.append({"lots": f((s.get("source_payload") or {}).get("avg_lots")), "cells": cells})
    return rows

def stat(cells):
    n = len(cells)
    if n == 0:
        return "n=0"
    exs = [e for e, _ in cells if e is not None]
    hits = sum(1 for _, h in cells if h)
    ex = sum(exs) / len(exs) if exs else float("nan")
    return f"n={n:5d} hit={hits/n*100:5.1f}(lo {wilson_lower(hits,n)*100:.1f}) ex={ex:+.2f}%"

for src, caps in (("agan_moat", (1000, 1500, 2000, 3000)), ("quality_growth", (1000, 1500, 2000, 3000))):
    rows = join_long(src)
    print(f"=== {src} cap 下限掃描 (全史 long, rows={len(rows)}) ===")
    for cap in caps:
        line = f"  kept<={cap:>5d}: "
        for hz in HZ:
            cells = []
            for r in rows:
                if r["lots"] is not None and r["lots"] > cap:
                    continue
                c = r["cells"].get(hz)
                if c:
                    cells.append(c)
            line += f" h{hz}={stat(cells)}"
        print(line)
    # bottom bucket
    for name, lo, hi in [("<500", 0, 500), ("500-1000", 500, 1000), ("1000-1500", 1000, 1500)]:
        line = f"  {name:>9s}: "
        for hz in HZ:
            cells = []
            for r in rows:
                if r["lots"] is None or not (lo <= r["lots"] < hi):
                    continue
                c = r["cells"].get(hz)
                if c:
                    cells.append(c)
            line += f" h{hz}={stat(cells)}"
        print(line)
    print()
