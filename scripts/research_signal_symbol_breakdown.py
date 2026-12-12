#!/usr/bin/env python3
"""研究訊號帳本逐檔拆解:某來源(或來源+方向)在 20 交易日的 hit/超額,
依平均超額排序,找出拖累與貢獻個股。

用法:
  python scripts/research_signal_symbol_breakdown.py --source agan_moat
  python scripts/research_signal_symbol_breakdown.py --source chip --direction risk_reduce
  python scripts/research_signal_symbol_breakdown.py --source team_analysis --symbol 8031
  python scripts/research_signal_symbol_breakdown.py --source risk --top 40 --csv x.csv

方法:同 snapshot_key 每 horizon 只取最新 revision;hit 與 excess_mkt_pct 直接
用夜間評估器寫入的值(與 LINE 回測同一口径)。純核心(aggregate_symbol /
build_breakdown / format_breakdown)離機可測;DB shell 讀帳本。

Exit-code 契約(REPORT):成功即回 0;DB 掛掉或無該來源 outcome 才回非 0。
"""

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_db  # noqa: E402
from src.domain.collections import (  # noqa: E402
    COLL_RESEARCH_SIGNAL_OUTCOMES,
    COLL_RESEARCH_SIGNAL_SNAPSHOTS,
)

HORIZON = 20


# ─────────────────────────── 純核心(無 DB) ───────────────────────────

def aggregate_symbol(rows: list[dict]) -> dict:
    """rows: [{hit, excess, entry_date, exit_date}]。回傳該檔的統計。

    hit=None(不計入,如 hold)的筆數單列 measurable;排序用 avg_excess。
    """
    measurable = [r for r in rows if r.get("hit") is not None]
    excesses = sorted(r["excess"] for r in measurable if r.get("excess") is not None)
    hits = sum(1 for r in measurable if r.get("hit"))
    return {
        "n": len(rows),
        "measurable": len(measurable),
        "hits": hits,
        "hit_rate": (hits / len(measurable)) if measurable else None,
        "avg_excess_pct": (sum(excesses) / len(excesses)) if excesses else None,
        "best_excess_pct": (excesses[-1]) if excesses else None,
        "worst_excess_pct": (excesses[0]) if excesses else None,
        "first": (min(r["entry_date"] for r in rows)),
        "last": (max(r["entry_date"] for r in rows)),
    }


def build_breakdown(rows: list[dict], top: int = 25, symbol: str | None = None) -> list[dict]:
    """rows: [{symbol, hit, excess, entry_date, exit_date, verdict?}]。

    symbol 給定則只回該檔;否則每檔一列,依 avg_excess_pct 升序(最爛在前),
    回前 top 爛 + 前 top 好(兩段)。
    """
    by_symbol: dict[str, list] = defaultdict(list)
    for row in rows:
        by_symbol[row["symbol"]].append(row)
    stats = {sym: aggregate_symbol(rs) for sym, rs in by_symbol.items()}
    if symbol is not None:
        if symbol not in stats:
            return []
        return [{**stats[symbol], "symbol": symbol}]
    ranked = sorted(
        (s for s in stats if stats[s]["avg_excess_pct"] is not None),
        key=lambda s: stats[s]["avg_excess_pct"],
    )
    worst = [{**stats[s], "symbol": s, "rank": "worst"} for s in ranked[:top]]
    best = [{**stats[s], "symbol": s, "rank": "best"} for s in ranked[-top:][::-1]]
    return worst + best


def format_breakdown(rows: list[dict]) -> str:
    lines = [
        f"{'rank':<6}{'symbol':<8}{'n':>5}{'hit%':>8}{'avg_ex%':>9}"
        f"{'best%':>9}{'worst%':>9}{'first':>11}{'last':>11}"
    ]
    for r in rows:
        hit = "n/a" if r["hit_rate"] is None else f"{r['hit_rate'] * 100:.0f}"
        avg = "n/a" if r["avg_excess_pct"] is None else f"{r['avg_excess_pct']:+.1f}"
        best = "n/a" if r["best_excess_pct"] is None else f"{r['best_excess_pct']:+.1f}"
        worst = "n/a" if r["worst_excess_pct"] is None else f"{r['worst_excess_pct']:+.1f}"
        rank = r.get("rank", "")
        lines.append(
            f"{rank:<6}{r['symbol']:<8}{r['n']:>5}{hit:>8}{avg:>9}"
            f"{best:>9}{worst:>9}{str(r['first']):>11}{str(r['last']):>11}"
        )
    return "\n".join(lines)


# ─────────────────────────── DB shell ───────────────────────────

def load_symbol_rows(db, source: str, direction: str | None = None,
                     symbol: str | None = None) -> list[dict]:
    """該來源(可指定方向/代號)在 HORIZON 日的最新 outcome,連結 snapshot 的代號。

    snapshot 查詢只限 source(+direction/+symbol);outcomes 以 snapshot_key 集合
    反查,再連結回代號。
    """
    snap_query: dict = {"source": source}
    if direction:
        snap_query["direction"] = direction
    if symbol:
        snap_query["symbol"] = symbol

    symbols: dict[str, str] = {}
    for d in db[COLL_RESEARCH_SIGNAL_SNAPSHOTS].find(
        snap_query, {"snapshot_key": 1, "symbol": 1, "direction": 1, "source_payload": 1}
    ):
        symbols[d["snapshot_key"]] = d["symbol"]

    rows = []
    for d in db[COLL_RESEARCH_SIGNAL_OUTCOMES].find(
        {"horizon_trading_days": HORIZON,
         "snapshot_key": {"$in": list(symbols.keys())}},
        {"snapshot_key": 1, "revision": 1, "hit": 1, "excess_mkt_pct": 1,
         "entry_date": 1, "exit_date": 1},
    ):
        sym = symbols.get(d["snapshot_key"])
        if sym is None:
            continue
        excess = d.get("excess_mkt_pct")
        if hasattr(excess, "to_decimal"):
            excess = float(excess.to_decimal())
        elif isinstance(excess, (int, float)):
            excess = float(excess)
        rows.append({
            "symbol": sym,
            "snapshot_key": d["snapshot_key"],
            "revision": d.get("revision", 0),
            "hit": d.get("hit"),
            "excess": excess,
            "entry_date": d["entry_date"].date() if hasattr(d["entry_date"], "date") else d["entry_date"],
            "exit_date": d["exit_date"].date() if hasattr(d["exit_date"], "date") else d["exit_date"],
        })
    return rows


# 每 key 只留最大 revision(append-only ledger 的語意)
def load_symbol_rows_latest(db, source: str, direction: str | None = None,
                            symbol: str | None = None) -> list[dict]:
    """同 snapshot_key 只留最大 revision 的 outcome(帳本去重語意)。"""
    rows = load_symbol_rows(db, source, direction, symbol)
    latest: dict[str, dict] = {}
    for row in rows:
        key = row["snapshot_key"]
        cur = latest.get(key)
        if cur is None or row["revision"] > cur["revision"]:
            latest[key] = row
    return list(latest.values())


# ─────────────────────────── CLI ───────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="帳本來源名(如 agan_moat)")
    parser.add_argument("--direction", choices=["long", "risk_reduce", "hold", "observe"],
                        help="只拆指定方向")
    parser.add_argument("--symbol", help="只看單一代號")
    parser.add_argument("--top", type=int, default=25, help="最爛/最好各幾檔(預設 25)")
    parser.add_argument("--csv", type=Path, default=None, help="CSV 輸出路徑")
    args = parser.parse_args(argv)

    try:
        db = get_db()
        rows = load_symbol_rows_latest(db, args.source, args.direction, args.symbol)
    except Exception as error:  # noqa: BLE001 - REPORT 契約。
        print(f"DB 讀取失敗: {error}", file=sys.stderr)
        return 1
    if not rows:
        print(f"無 {args.source} 的 {HORIZON} 日 outcome", file=sys.stderr)
        return 1

    breakdown = build_breakdown(rows, top=args.top, symbol=args.symbol)
    if not breakdown:
        print(f"無代號 {args.symbol} 的 outcome", file=sys.stderr)
        return 1
    print(f"來源={args.source} 方向={args.direction or 'ALL'} "
          f"horizon={HORIZON} 個股數={len(breakdown)} 樣本={len(rows)}")
    if args.symbol:
        print("\n===== 單一檔 =====")
        print(format_breakdown(breakdown))
    else:
        worst = [r for r in breakdown if r.get("rank") == "worst"]
        best = [r for r in breakdown if r.get("rank") == "best"]
        print("\n===== 最爛 =====")
        print(format_breakdown(worst))
        print("\n===== 最好 =====")
        print(format_breakdown(best))

    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = ["rank", "symbol", "n", "measurable", "hits", "hit_rate",
                      "avg_excess_pct", "best_excess_pct", "worst_excess_pct",
                      "first", "last"]
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in breakdown:
                writer.writerow({k: row.get(k) for k in fieldnames})
        print(f"\nCSV → {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
