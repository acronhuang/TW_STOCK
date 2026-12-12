#!/usr/bin/env python3
"""LINE 每日收盤彙整資料回測(研究訊號帳本)。

資料源:每日推播 LINE 的收盤彙整底層 = research_signal_snapshots(每個策略區塊
是一個 source)× research_signal_outcomes(5/10/20 交易日 hit 與超額,同
snapshot 每 horizon 只取最新 revision)。回測方法與夜間評估器一致:可用後首個
交易日進場、N 個交易日出場、扣成本、對等權流動性基準算超額。

純核心(wilson / mann_whitney_z / aggregate / build_report / format_report)
不吃 DB,可離機單測;DB shell 讀帳本;main() 處理 argparse、CSV 與 --weekly
週快照(寫 research_signal_backtest_weekly 並印出對上一輪的漂移)。

base rate = 同 horizon 其他所有來源的 hit-rate(帳本先驗),判斷的是
「有沒有優於全市場先驗」,不是「優於 50%」。

Exit-code 契約(REPORT):成功印出報告即回 0;DB 掛掉或完全無 outcome 才回非 0。
"""

import argparse
import csv
import math
import sys
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_db  # noqa: E402
from src.domain.collections import (  # noqa: E402
    COLL_RESEARCH_SIGNAL_OUTCOMES,
    COLL_RESEARCH_SIGNAL_SNAPSHOTS,
)

HORIZONS = (5, 10, 20)
WEEKLY_COLL = "research_signal_backtest_weekly"


# ─────────────────────────── 純核心(無 DB) ───────────────────────────

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score 95% CI of a binomial proportion; n=0 回 (0,0)。"""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def mann_whitney_z(values: list[float], hits: list[bool]) -> float:
    """U-test z:hit 組的 excess 是否顯著高於 miss 組;樣本不足回 0.0。"""
    pairs = [(v, h) for v, h in zip(values, hits) if v is not None]
    n_pos = sum(1 for _, h in pairs if h)
    n_neg = len(pairs) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.0
    order = sorted(range(len(pairs)), key=lambda i: pairs[i][0])
    ranks = [0.0] * len(pairs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and pairs[order[j + 1]][0] == pairs[order[i]][0]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    rank_sum_pos = sum(ranks[k] for k in range(len(pairs)) if pairs[k][1])
    U = rank_sum_pos - n_pos * (n_pos + 1) / 2.0
    mu = n_pos * n_neg / 2.0
    sigma = (n_pos * n_neg * (len(pairs) + 1) / 12.0) ** 0.5
    return (U - mu) / sigma if sigma else 0.0


def aggregate(rows: list[tuple[object, object]]) -> dict:
    """rows: [(hit: bool|None, excess: float|None)]。hit=None(hold/observe)不計入命中率分母。"""
    measurable = [h for h, _ in rows if h is not None]
    n = len(rows)
    k = sum(1 for h in measurable if h)
    lo, hi = wilson(k, len(measurable))
    excesses = sorted(e for _, e in rows if e is not None)
    return {
        "n": n,
        "measurable": len(measurable),
        "hits": k,
        "hit_rate": (k / len(measurable)) if measurable else None,
        "ci_lo": lo if measurable else None,
        "ci_hi": hi if measurable else None,
        "avg_excess_pct": (sum(excesses) / len(excesses)) if excesses else None,
        "med_excess_pct": (excesses[len(excesses) // 2]) if excesses else None,
        "u_z": mann_whitney_z([e for _, e in rows], measurable),
    }


def build_report(rows: list[dict], horizons: tuple[int, ...] = HORIZONS) -> list[dict]:
    """rows: [{source, direction, horizon, hit, excess}]。

    回傳每 source × horizon 的 ALL 列 + 各方向列,含 base rate(同 horizon
    其他所有來源的 measurable hit-rate)。source 依全 horizon 總樣本降序。
    """
    by_source_dir_hz: dict[tuple[str, str, int], list] = defaultdict(list)
    by_source_hz: dict[tuple[str, int], list] = defaultdict(list)
    for row in rows:
        src, direction, hz = row["source"], row["direction"], row["horizon"]
        by_source_dir_hz[(src, direction, hz)].append((row["hit"], row["excess"]))
        by_source_hz[(src, hz)].append((row["hit"], row["excess"]))

    source_totals = {
        src: sum(len(by_source_hz.get((src, hz), [])) for hz in horizons)
        for src in {s for s, _ in by_source_hz}
    }
    sources = sorted(source_totals, key=lambda s: -source_totals[s])

    # base rate:同 horizon 所有來源的 measurable hit(含自己以外的全部)
    base: dict[int, list] = {hz: [] for hz in horizons}
    for (src, hz), items in by_source_hz.items():
        for hit, _ in items:
            if hit is not None:
                base[hz].append(hit)
    base_rate = {
        hz: (sum(base[hz]) / len(base[hz])) if base[hz] else None for hz in horizons
    }

    report: list[dict] = []
    for src in sources:
        for hz in horizons:
            items_all = by_source_hz.get((src, hz), [])
            if not items_all:
                continue
            agg = aggregate(items_all)
            br = base_rate[hz]
            report.append({
                "source": src, "dir": "ALL", "horizon": hz, **agg,
                "base_rate": br,
                "beats_base_pp": (100 * (agg["hit_rate"] - br))
                if (agg["hit_rate"] is not None and br is not None) else None,
            })
            for direction in ("long", "risk_reduce", "hold", "observe"):
                items = by_source_dir_hz.get((src, direction, hz), [])
                if not items:
                    continue
                report.append({
                    "source": src, "dir": direction, "horizon": hz,
                    **aggregate(items), "base_rate": br, "beats_base_pp": None,
                })
    return report


def _fmt_rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.2f}"


def format_report(report: list[dict]) -> str:
    lines = [
        f"{'source':<18}{'dir':<14}{'hz':>4}{'n':>7}{'hit%':>8}"
        f"{'CI_lo':>8}{'CI_hi':>8}{'avg_ex%':>9}{'med_ex%':>9}{'U_z':>7}{'base%':>8}{'Δpp':>7}",
        "-" * 100,
    ]
    for r in report:
        ci_lo = f"{r['ci_lo'] * 100:.1f}" if r.get("ci_lo") is not None else "n/a"
        ci_hi = f"{r['ci_hi'] * 100:.1f}" if r.get("ci_hi") is not None else "n/a"
        base = _fmt_rate(r.get("base_rate"))
        delta = f"{r['beats_base_pp']:+.1f}" if r.get("beats_base_pp") is not None else ""
        lines.append(
            f"{r['source']:<18}{r['dir']:<14}{r['horizon']:>4}{r['n']:>7}"
            f"{_fmt_rate(r['hit_rate']):>8}{ci_lo:>8}{ci_hi:>8}"
            f"{_fmt_pct(r['avg_excess_pct']):>9}{_fmt_pct(r['med_excess_pct']):>9}"
            f"{r['u_z']:>7.2f}{base:>8}{delta:>7}"
        )
    return "\n".join(lines)


def weekly_payload(report: list[dict], as_of: date, ts: datetime) -> list[dict]:
    """只取 ALL 列,產出週快照文件(每 source × horizon 一筆)。"""
    return [
        {
            "ts": ts, "as_of": as_of.isoformat(),
            "source": r["source"], "horizon": r["horizon"],
            "n": r["n"], "hit_rate": r["hit_rate"],
            "ci_lo": r["ci_lo"], "ci_hi": r["ci_hi"],
            "avg_excess_pct": r["avg_excess_pct"],
        }
        for r in report
        if r["dir"] == "ALL"
    ]


def format_drift(current: list[dict], previous: list[dict], horizon: int) -> str:
    """current/previous:weekly_payload 形狀。回傳依 |Δpp| 降序的漂移表。"""
    prev = {d["source"]: d for d in previous if d["horizon"] == horizon}
    movers = []
    for doc in current:
        if doc["horizon"] != horizon or doc["hit_rate"] is None:
            continue
        p = prev.get(doc["source"])
        if not p or p["hit_rate"] is None:
            continue
        movers.append((doc["source"], p["hit_rate"], doc["hit_rate"],
                       100 * (doc["hit_rate"] - p["hit_rate"])))
    movers.sort(key=lambda m: -abs(m[3]))
    if not movers:
        return "(無上一輪快照可比)"
    lines = [
        f"{'source':<18}{'prev%':>8}{'now%':>8}{'Δpp':>8}"
    ]
    for src, p, c, d in movers:
        lines.append(f"{src:<18}{p * 100:>7.1f}%{c * 100:>7.1f}%{d:>+8.1f}")
    return "\n".join(lines)


# ─────────────────────────── DB shell ───────────────────────────

def load_latest_outcomes(db) -> dict:
    """{(snapshot_key, horizon): (hit, excess)} 每 key 只留最大 revision。"""
    outcomes: dict[tuple[str, int], tuple] = {}
    for d in db[COLL_RESEARCH_SIGNAL_OUTCOMES].find(
        {}, {"snapshot_key": 1, "horizon_trading_days": 1, "revision": 1,
             "hit": 1, "excess_mkt_pct": 1}
    ):
        key = (d["snapshot_key"], d["horizon_trading_days"])
        rev = d.get("revision", 0)
        if key not in outcomes or rev > outcomes[key][0]:
            excess = d.get("excess_mkt_pct")
            if hasattr(excess, "to_decimal"):
                excess = float(excess.to_decimal())
            elif isinstance(excess, (int, float)):
                excess = float(excess)
            else:
                excess = None
            outcomes[key] = (rev, d.get("hit"), excess)
    return {k: (v[1], v[2]) for k, v in outcomes.items()}


def load_records(db, horizons: tuple[int, ...] = HORIZONS) -> list[dict]:
    """snapshots × outcomes 連結後的回測行(每 source × 每 horizon × 每筆訊號一筆)。"""
    outcomes = load_latest_outcomes(db)
    records = []
    for d in db[COLL_RESEARCH_SIGNAL_SNAPSHOTS].find(
        {}, {"source": 1, "direction": 1, "snapshot_key": 1}
    ):
        src, direction, key = d["source"], d.get("direction"), d["snapshot_key"]
        for hz in horizons:
            o = outcomes.get((key, hz))
            if o is None:
                continue
            records.append({
                "source": src, "direction": direction, "horizon": hz,
                "hit": o[0], "excess": o[1],
            })
    return records


def write_weekly(db, payload: list[dict]) -> None:
    if payload:
        db[WEEKLY_COLL].insert_many(payload)


def latest_previous_weekly(db, before_ts: datetime) -> list[dict]:
    docs = list(db[WEEKLY_COLL].find({"ts": {"$lt": before_ts}}).sort("ts", -1))
    if not docs:
        return []
    newest = max(d["ts"] for d in docs)
    return [d for d in docs if d["ts"] == newest]


# ─────────────────────────── CLI ───────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(),
                        help="報告日(週快照的 as_of;預設今天)")
    parser.add_argument("--horizons", default="5,10,20",
                        help="horizon 子集,逗號分隔(預設 5,10,20)")
    parser.add_argument("--csv", type=Path, default=None,
                        help="CSV 輸出路徑(預設 data/line_digest_backtest_YYYYMMDD.csv)")
    parser.add_argument("--weekly", action="store_true",
                        help="寫週快照並印出對上一輪的 hit-rate 漂移(20 日)")
    parser.add_argument("--quiet", action="store_true", help="只印 SUMMARY,不印全表")
    args = parser.parse_args(argv)

    horizons = tuple(int(p) for p in args.horizons.split(","))
    if not horizons or any(h not in HORIZONS for h in horizons):
        parser.error("horizons 必須是 5,10,20 的子集")

    try:
        db = get_db()
        records = load_records(db, horizons)
    except Exception as error:  # noqa: BLE001 - REPORT 契約:DB 掛掉才回非 0。
        print(f"DB 讀取失敗: {error}", file=sys.stderr)
        return 1
    if not records:
        print("無 outcome 資料", file=sys.stderr)
        return 1

    report = build_report(records, horizons)
    if args.quiet:
        # 只印 20 日 ALL 列(週報場景):漂移細節由 --weekly 負責。
        slim = [
            f"{r['source']:<18}{r['horizon']:>4}{r['n']:>7}{_fmt_rate(r['hit_rate']):>8}"
            f"{_fmt_pct(r['avg_excess_pct']):>9}"
            for r in report
            if r["dir"] == "ALL" and r["horizon"] == 20
        ]
        print("\n".join(slim))
    else:
        print(format_report(report))

    csv_path = args.csv or Path(
        f"data/line_digest_backtest_{datetime.now().strftime('%Y%m%d')}.csv"
    )
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["source", "dir", "horizon", "n", "measurable", "hits",
                  "hit_rate", "ci_lo", "ci_hi", "avg_excess_pct", "med_excess_pct",
                  "u_z", "base_rate", "beats_base_pp"]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in report:
            writer.writerow({k: row.get(k) for k in fieldnames})
    print(f"\nCSV → {csv_path}")

    if args.weekly:
        ts = datetime.now(UTC)
        payload = weekly_payload(report, args.as_of, ts)
        previous = latest_previous_weekly(db, ts)
        write_weekly(db, payload)
        print(f"\n週快照已寫入 {WEEKLY_COLL}({len(payload)} 筆)")
        print("\n===== hit-rate 漂移(20 日,對上一輪)=====")
        print(format_drift(payload, previous, 20))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
