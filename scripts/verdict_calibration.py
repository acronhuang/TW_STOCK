#!/usr/bin/env python3
"""AI verdict calibration 最小版 —— 置信度 × 實際命中率校準表。

背景:5 日命中率曾 50.4%≈拋硬幣,問題不在「方向錯」而在「不該說的話也說了」。
若能把「該說/不該說」分開,只下高置信單,即可改善失準段。

真 LLM confidence 欄要等兩週累積;本腳本先用**票數一致性**做 confidence 代理
(合議三票全一致=高置信、2-1 分裂=中、1-1-1 三散=低),從**已有歷史** immediately
算出 calibration 表,不用等兩週。兩週後接真 confidence 欄時,只需把
`_confidence_bucket` 換成讀 doc 上的 confidence 欄,表格式不變。

用法（建議每週 cron,與 verdict_attribution 並列）:
    cd /home/mdsadmin/Stock/tw-stock-analysis && \
      /home/mdsadmin/Stock/.venv/bin/python3 scripts/verdict_calibration.py --window-days 30

唯讀主資料（team_analysis / stock_price），只寫 verdict_metrics（加 calibration 欄）。

confidence 代理:
  3-0 全票一致      → high   (implies 高置信,應該最準)
  2-1 分裂          → mid
  1-1-1 三票各異    → low
健康系統應 high>mid>low(置信越高越準)。若反轉(如實測 high 反而最低),
代表定案層背著系統性錯誤,calibration 表會直接暴露。
"""
import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.audit.verdict_tracker import (  # noqa: E402
    forward_return,
    is_hit,
    normalize_verdict,
)
from src.config import get_db  # noqa: E402
from src.domain.collections import (  # noqa: E402
    COLL_STOCK_PRICE,
    COLL_TEAM_ANALYSIS,
    COLL_VERDICT_METRICS,
)

# confidence 代理 → 序號(高→低)。序號只用於 ECE 分桶排序。
_BUCKET_ORDER = {"high": 0, "mid": 1, "low": 2}


def _as_float(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        try:
            return float(str(v))
        except (TypeError, ValueError):
            return None


def _next_close(db, symbol: str, on_or_after):
    """on_or_after 當天起第一個有 close 的收盤價。"""
    doc = db[COLL_STOCK_PRICE].find_one(
        {"symbol": symbol, "date": {"$gte": on_or_after}},
        {"close": 1}, sort=[("date", 1)])
    if not doc or doc.get("close") is None:
        return None
    return _as_float(doc["close"])


def _confidence_bucket(votes_by_model: dict, committee: list) -> str:
    """從三票算 confidence 代理桶。缺票/無票→ low(資訊最少)。"""
    vals = [votes_by_model.get(m) for m in committee]
    vals = [v for v in vals if v]
    if len(vals) < 3:
        return "low"
    dist = Counter(vals)
    top = max(dist.values())
    if top == 3:
        return "high"
    if top == 2:
        return "mid"
    return "low"


def _implied_conf(bucket: str) -> float:
    """桶 → 一個代表性『置信度』,供 ECE 計算(3-0 當最自信)。"""
    return {"high": 0.85, "mid": 0.55, "low": 0.35}.get(bucket, 0.5)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-days", type=int, default=30,
                    help="往前看 N 日曆天的 verdict(預設 30,≈一個週報窗)")
    ap.add_argument("--horizon-days", type=int, default=20,
                    help="forward 報酬 horizon(日曆天,預設 20)")
    ap.add_argument("--committee", type=str, default="",
                    help="委員模型清單(逗號分隔);預設讀 doc 上出現的三席")
    ap.add_argument("--no-write", action="store_true", help="只印表不寫庫")
    args = ap.parse_args()

    db = get_db()
    now = datetime.now()
    lo = now - timedelta(days=args.window_days)

    # 先用 doc 上的 votes 推出當期委員(避免寫死,委員換席也自動跟)
    committee = [m.strip() for m in args.committee.split(",") if m.strip()]
    if not committee:
        sample = db[COLL_TEAM_ANALYSIS].find_one(
            {"date": {"$gte": lo}, "consensus.votes": {"$ne": []}},
            {"consensus.votes": 1})
        if sample:
            committee = [v["model"] for v in sample["consensus"]["votes"]
                         if v.get("vote")]
    if len(committee) < 2:
        print(f"⚠️ 無法確定委員清單(取得 {committee}),calibration 跳過")
        return 0

    acc = Counter()                # bucket -> n
    acc_hit = Counter()            # bucket -> hits
    acc_ret = {}                   # bucket -> [ret]
    matrix = Counter()             # (bucket, verdict) -> n
    matrix_hit = Counter()         # (bucket, verdict) -> hits
    selective = {}                 # {bucket: {n, hit}} for 只下該置信單

    for doc in db[COLL_TEAM_ANALYSIS].find(
        {"date": {"$gte": lo},
         "consensus.votes": {"$exists": True},
         "price_at_analysis": {"$ne": None}},
        {"symbol": 1, "date": 1, "consensus": 1,
         "price_at_analysis": 1, "final_verdict": 1}):
        votes = {v["model"]: v.get("vote") for v in (doc.get("consensus") or {}).get("votes", [])}
        bucket = _confidence_bucket(votes, committee)
        entry = _as_float(doc.get("price_at_analysis"))
        if not entry or entry <= 0:
            continue
        later = _next_close(db, doc["symbol"], doc["date"])
        if later is None:
            continue
        ret = forward_return(entry, later)
        if ret is None:
            continue
        final = (doc.get("consensus") or {}).get("final") or doc.get("final_verdict") or "持有"
        verdict = normalize_verdict(final)
        h = is_hit(verdict, ret)
        if h is None:
            continue

        acc[bucket] += 1
        acc_hit[bucket] += 1 if h else 0
        acc_ret.setdefault(bucket, []).append(ret)
        matrix[(bucket, verdict)] += 1
        matrix_hit[(bucket, verdict)] += 1 if h else 0
        selective.setdefault(bucket, {"n": 0, "hit": 0})
        selective[bucket]["n"] += 1
        selective[bucket]["hit"] += 1 if h else 0

    # ECE:Σ_b |implied(b) - actual(b)| * (n_b / N)
    n_total = sum(acc.values())
    ece = 0.0
    rows = []
    for b in ("high", "mid", "low"):
        if acc[b]:
            actual = acc_hit[b] / acc[b]
            ece += abs(_implied_conf(b) - actual) * (acc[b] / n_total)
            rows.append({"bucket": b, "n": acc[b], "hit_rate": round(actual, 4),
                         "avg_return": round(sum(acc_ret[b]) / len(acc_ret[b]), 5)})
        else:
            rows.append({"bucket": b, "n": 0, "hit_rate": None, "avg_return": None})

    # (bucket, verdict) 命中矩陣
    matrix_out = {}
    for (b, v), n in sorted(matrix.items(), key=lambda x: (_BUCKET_ORDER[x[0][0]], x[0][1])):
        matrix_out[f"{b}/{v}"] = {
            "n": n,
            "hit_rate": round(matrix_hit[(b, v)] / n, 4) if n else None,
        }

    # 選下單:只下某置信桶的單,命中率 vs 全下
    selective_out = {b: {"n": d["n"], "hit_rate": round(d["hit"] / d["n"], 4) if d["n"] else None}
                     for b, d in selective.items()}
    overall_hit = round(sum(acc_hit.values()) / n_total, 4) if n_total else None

    calib = {
        "ts": now,
        "window_days": args.window_days,
        "horizon_days": args.horizon_days,
        "committee": committee,
        "confidence_proxy": "vote_consistency",
        "n": n_total,
        "overall_hit_rate": overall_hit,
        "ece": round(ece, 4),
        "by_confidence": rows,
        "by_confidence_x_verdict": matrix_out,
        "selective": selective_out,
        "monotonic": rows[0]["hit_rate"] is not None and rows[0]["hit_rate"] >= rows[2]["hit_rate"]
                     if rows[2]["hit_rate"] is not None else None,
    }

    # 印表
    print(f"[{now:%Y-%m-%d}] verdict calibration 最小版 window={args.window_days}d "
          f"horizon={args.horizon_days}d  committee={'/'.join(m.split(':')[0] for m in committee)}")
    print(f"  overall n={n_total}  hit={overall_hit if overall_hit is not None else 'N/A'}  "
          f"ECE={calib['ece']}  monotonic(high>=low)={calib['monotonic']}")
    print("  confidence桶    n      hit%   avg_ret")
    for r in rows:
        hr = f"{r['hit_rate']:.1%}" if r["hit_rate"] is not None else "  N/A"
        ar = f"{r['avg_return']:+.2%}" if r["avg_return"] is not None else "   N/A"
        print(f"  {r['bucket']:8s}  {r['n']:6d}  {hr:7s} {ar}")
    print("  confidence×verdict  hit%:")
    for k, v in matrix_out.items():
        hr = f"{v['hit_rate']:.1%}" if v["hit_rate"] is not None else "  N/A"
        print(f"    {k:14s} n={v['n']:6d}  {hr}")
    if not calib["monotonic"]:
        print("  🔴 反轉:高置信桶命中不勝低置信桶 → 定案層有系統性錯誤(見委員異質性記錄)")

    if not args.no_write and n_total:
        try:
            db[COLL_VERDICT_METRICS].insert_one({"kind": "calibration", **calib})
            print(f"  ✅ 已寫入 {COLL_VERDICT_METRICS}(kind=calibration)")
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠️ 寫入 {COLL_VERDICT_METRICS} 失敗:{e}")
    elif args.no_write:
        print("  (no-write) 未寫庫")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
