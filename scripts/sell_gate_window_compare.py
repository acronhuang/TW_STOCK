#!/usr/bin/env python3
"""C: 賣出門檻前後 20 日賣出命中率對照(新窗 vs 舊 66.5% 基準)。

背景(追蹤時程 logs/2026-12-05-分析準確性追蹤時程.md):
  賣出門檻 12-03 上線;舊 66.5% 賣出命中率全部來自門檻上線【前】的分析(舊行為殘影)。
  12-23~26 第一批門檻後 verdict 的 20 日結果成熟,用本腳本對照:
    新窗賣出命中率 > 舊 66.5% = 門檻有效;持平或更低 = 門檻條件太寬,收緊。

方法(apples-to-apples,同一 hit 定義):
  複用 verdict_tracker 的 forward_return / is_hit(賣出 = 20 日報酬 < -FLAT_BAND)。
  兩窗皆以「分析日後 +horizon 日的收盤價」計算 20 日結果,故歷史窗也可重算,
  不依賴現價;未成熟(目标日後無收盤)的 verdict 自動略過。
  主判定:新窗賣出命中率 vs --baseline(預設 0.665);
  附:重算舊窗賣出命中率作為方法學 sanity(應 ≈ 66.5%)。

用法(唯讀,不寫入主資料):
    cd /home/mdsadmin/Stock/tw-stock-analysis && \\
      /home/mdsadmin/Stock/.venv/bin/python3 scripts/sell_gate_window_compare.py \\
        --gate-date 2026-12-03 --horizon-days 20 --baseline 0.665
"""
import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.audit.verdict_tracker import (  # noqa: E402
    FLAT_BAND,
    forward_return,
    is_hit,
    normalize_verdict,
)
from src.config import get_db  # noqa: E402
from src.domain.collections import COLL_STOCK_PRICE, COLL_TEAM_ANALYSIS  # noqa: E402

MIN_N = 20  # 單窗樣本少於此視為不足,不做判定


# ── 純函式核心(可測) ──────────────────────────────────────────────────────

def sell_hit_rate(evals) -> tuple[int, float | None]:
    """evals: [{ret, hit}] → (n, hit_rate)。空窗 → (0, None)。"""
    n = len(evals)
    if n == 0:
        return 0, None
    return n, sum(1 for e in evals if e.get("hit")) / n


def compare_sell_windows(old_evals, new_evals, baseline: float | None = None,
                         min_n: int = MIN_N) -> dict:
    """對照賣出門檻前後兩窗賣出命中率。純函式、可測。

    old_evals / new_evals: 各窗已評估的賣出記錄 [{ret, hit}]。
    baseline: 舊 66.5% 基準(0~1);主判定以新窗 vs 此基準。
    回傳 {
      old: {n, hit_rate}, new: {n, hit_rate},
      baseline, delta_pp(新-基準,pp), verdict, verdict_text
    }
    verdict: 'improved' / 'flat_or_worse' / 'insufficient'
    """
    old_n, old_hr = sell_hit_rate(old_evals)
    new_n, new_hr = sell_hit_rate(new_evals)

    if old_n < min_n or new_n < min_n or new_hr is None:
        decision = "insufficient"
    elif baseline is not None and new_hr is not None:
        decision = "improved" if new_hr > baseline else "flat_or_worse"
    else:  # 無基準 → 退而比較兩窗
        decision = ("improved"
                    if new_hr is not None and old_hr is not None and new_hr > old_hr
                    else "flat_or_worse")

    delta_pp = None
    if new_hr is not None and baseline is not None:
        delta_pp = (new_hr - baseline) * 100.0

    if decision == "insufficient":
        text = (f"資料不足(舊窗 n={old_n} / 新窗 n={new_n},門檻 {min_n})→ 暫緩判定,"
                f"待更多 20 日結果成熟。")
    elif decision == "improved" and baseline is not None:
        text = (f"✅ 門檻有效:新窗賣出命中率 {new_hr:.1%} > 舊基準 {baseline:.1%}"
                f"({delta_pp:+.1f}pp)。")
    elif decision == "improved":
        ref = old_hr if old_hr is not None else 0.0
        text = (f"✅ 新窗賣出命中率 {new_hr:.1%} 高於舊窗 {ref:.1%}(無外部基準,僅窗間對照)。")
    elif decision == "flat_or_worse" and baseline is not None:
        text = (f"🟠 門檻條件太寬:新窗賣出命中率 {new_hr:.1%} ≤ 舊基準 "
                f"{baseline:.1%}({delta_pp:+.1f}pp)→ 建議收緊賣出門檻。")
    else:
        ref_old = old_hr if old_hr is not None else float("nan")
        text = (f"🟠 新窗賣出命中率 {new_hr:.1%} 未高於舊窗 {ref_old:.1f}→ 收緊。")

    return {
        "old": {"n": old_n, "hit_rate": old_hr},
        "new": {"n": new_n, "hit_rate": new_hr},
        "baseline": baseline,
        "delta_pp": delta_pp,
        "verdict": decision,
        "verdict_text": text,
    }


# ── DB 薄殼 ─────────────────────────────────────────────────────────────────

def _f(c):
    """Decimal128 / float / None → float。"""
    return float(c.to_decimal()) if hasattr(c, "to_decimal") else (float(c) if c is not None else None)


def _as_date(d) -> datetime | None:
    """team_analysis.date 可能是 datetime 或 ISO 字串;統一為 date。"""
    if d is None:
        return None
    if isinstance(d, datetime):
        return d
    try:
        return datetime.fromisoformat(str(d))
    except ValueError:
        return None


def _close_on_or_after(db, sym: str, date: datetime) -> float | None:
    """sym 在 date(含)之後的最近收盤價;無 → None(用於判 20 日是否成熟)。"""
    doc = db[COLL_STOCK_PRICE].find_one(
        {"symbol": sym, "date": {"$gte": date}}, {"close": 1}, sort=[("date", 1)])
    return _f(doc.get("close")) if doc else None


def _window_sell_evals(db, start: datetime, end: datetime, horizon_days: int) -> list[dict]:
    """[start, end] 內的『賣出』verdict,算 20 日結果(未成熟略過)。回 [{ret, hit}]。"""
    recs = db[COLL_TEAM_ANALYSIS].find(
        {"date": {"$gte": start, "$lte": end},
         "final_verdict": {"$exists": True},
         "price_at_analysis": {"$ne": None}},
        {"symbol": 1, "final_verdict": 1, "price_at_analysis": 1, "date": 1})
    out = []
    for r in recs:
        if normalize_verdict(r.get("final_verdict")) != "賣出":
            continue
        entry = _f(r.get("price_at_analysis"))
        d = _as_date(r.get("date"))
        if d is None:
            continue
        later = _close_on_or_after(db, r["symbol"], d + timedelta(days=horizon_days))
        ret = forward_return(entry, later)
        if ret is None:  # 進場價無效,或目标日後尚無收盤(未成熟)
            continue
        out.append({"ret": ret, "hit": is_hit("賣出", ret)})
    return out


def _fmt_rate(hr) -> str:
    """hit_rate 顯示:None(該窗未成熟 n=0)→ 'n/a',避免 {x:.1%} format 炸裂。"""
    return "n/a" if hr is None else f"{hr:.1%}"


def main() -> int:
    ap = argparse.ArgumentParser(description="C: 賣出門檻前後 20 日賣出命中率對照")
    ap.add_argument("--gate-date", default="2026-12-03",
                    help="賣出門檻上線日(預設 2026-12-03)")
    ap.add_argument("--horizon-days", type=int, default=20,
                    help="20 日結果的前瞻日曆天(預設 20,與 verdict_attribution 一致)")
    ap.add_argument("--baseline", type=float, default=0.665,
                    help="舊 66.5%% 賣出命中率基準(小數,如 0.665)")
    ap.add_argument("--old-start", default=None,
                    help="舊窗起(預設 gate-date 前 30 日)")
    ap.add_argument("--new-end", default=None,
                    help="新窗迄(預設今日;未成熟者自動略過)")
    ap.add_argument("--min-n", type=int, default=MIN_N,
                    help="單窗樣本下限(預設 20)")
    args = ap.parse_args()

    gate = datetime.fromisoformat(args.gate_date)
    now = datetime.now()
    old_start = (datetime.fromisoformat(args.old_start) if args.old_start
                 else gate - timedelta(days=30))
    old_end = gate - timedelta(days=1)          # 門檻上線前
    new_start = gate                            # 門檻上線起
    new_end = datetime.fromisoformat(args.new_end) if args.new_end else now

    print(f"C: 賣出門檻前後 20 日賣出命中率對照  (hit 定義: 20 日報酬 < -{FLAT_BAND:.0%})")
    print(f"  舊窗(門檻前): {old_start:%Y-%m-%d} ~ {old_end:%Y-%m-%d}")
    print(f"  新窗(門檻後): {new_start:%Y-%m-%d} ~ {new_end:%Y-%m-%d}(未成熟略過)")
    print(f"  基準: {args.baseline:.1%}  前瞻: {args.horizon_days} 日曆天")
    print("-" * 72)

    db = get_db()
    old_evals = _window_sell_evals(db, old_start, old_end, args.horizon_days)
    new_evals = _window_sell_evals(db, new_start, new_end, args.horizon_days)

    res = compare_sell_windows(old_evals, new_evals, baseline=args.baseline,
                               min_n=args.min_n)

    oh = res["old"]["hit_rate"]
    nh = res["new"]["hit_rate"]
    print(f"  舊窗賣出命中率: {_fmt_rate(oh)}(n={res['old']['n']})  ← 方法學 sanity,應 ≈ 基準 66.5%")
    print(f"  新窗賣出命中率: {_fmt_rate(nh)}(n={res['new']['n']})")
    if res["delta_pp"] is not None:
        print(f"  新窗 vs 基準: {res['delta_pp']:+.1f}pp")
    print("-" * 72)
    print(f"  {res['verdict_text']}")

    return 0 if res["verdict"] != "insufficient" else 1


if __name__ == "__main__":
    raise SystemExit(main())
