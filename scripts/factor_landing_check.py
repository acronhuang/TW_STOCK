#!/usr/bin/env python3
"""當日 stock_factors 落地即時檢查(2026-12-16 加)。

存在的理由:2026-12-15 事件 —— parallel_factor_calculation 因被清理 commit 誤刪
FactorLibrary 而 TypeError 掛掉,但**失敗只在 log 裡**,發現時已是隔天 deploy
gate 才紅。當晚 [3/4] 就掛,資料也還在當天補得回來,卻隔天才知道。
本檢查排在今晚 evening_pipeline(20:00,通常 ~20:20 完)之後 —— 21:05 cron ——
把「隔天發現」縮短成「當晚發現」。

檢查兩件事(只比對**當日**):
  1. 筆數 —— 當日 stock_factors 筆數 vs 近期 4-5 個有資料日的中位數
     (缺 >30% → 警報;這是「pipeline 整段掛掉」的形狀)
  2. 關鍵欄位覆蓋 —— ranker FIELDS 的 8 欄,每欄當日有值筆數
     對照近期同欄中位數,跌破 ×75% → 警報(這是「五欄位事件」的形狀)

交易日判定(2026-12-16 實測 trading_dates 語意):**doc 存在 = 交易日**
(只有交易日入表,字串 YYYY-MM-DD,無 is_trading_day 欄),查不到 = 未同步。

決策表(當晚 21:05 視角,pipeline 20:00 開跑、~20:20 完成):
  當日有資料                          → 正常日,跑 1/2 檢查
  無資料 + trading_dates 明確非交易日  → 靜默
  無資料 + 有「今晚」的 pipeline log   → 🔴 跑了沒落地(落地失敗)
  無資料 + 無今晚 log + 未同步 + 週末  → 靜默(假日/排程未跑)
  無資料 + 無今晚 log + 未同步 + 平日  → 觀望(排程問題,watchdog 管)
  無資料 + 無今晚 log + 明確交易日     → 🔴 排程都沒跑

「今晚 log」= evening_pipeline_<今日>.log 的 mtime 是今天 —— 只看存在性會
被假日前一日殘留的 log 騙過。

輸出:
  --dry-run  只印不寫
  --alert    異常時寫 schedule_alerts(24h 去重)+ 有 LINE_SPOOL 走 spool
  結束碼:0=正常/觀望 / 1=警報(呼叫端 cron 用 || 續行,不擋後續)

不重複 data_freshness_audit 的工作:那支是 22:30 cron 的「全表落後盤點」
(多表、多頻率),本支是「今晚這批因子落地沒有」的即時哨兵,只讀當日與
近期對照、執行 <5 秒。
"""
import argparse
import os
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import get_db  # noqa: E402
from src.analysis.stock_ranker import StockRanker  # noqa: E402

FIELDS = StockRanker.FIELDS      # 單一真相:ranker 實際取用的 8 欄
COUNT_DROP_PCT = 0.30            # 筆數比近期中位數少 30% → 警報
FIELD_DROP_PCT = 0.75            # 欄位覆蓋跌破近期同欄中位數 × 75% → 警報
MIN_BASELINE_DOCS = 100          # 對照基線小於此(新庫)不判定
BASELINE_DAYS = 5                # 對照日數


def _recent_factor_days(db, n=6):
    """最近 n 個「有 stock_factors 資料」的日子(新→舊,YYYY-MM-DD)。"""
    return [x['d'] for x in db.stock_factors.aggregate([
        {'$group': {'_id': {'d': {'$dateToString': {'format': '%Y-%m-%d',
                                                  'date': '$date'}}}}},
        {'$sort': {'_id': -1}}, {'$limit': n},
        {'$project': {'d': {'$getField': {'field': 'd', 'input': '$_id'}}}}])]


def _coverage(db, day: datetime):
    """該日:總筆數 + ranker FIELDS 每欄有值筆數。

    stock_factors.date 存的是 datetime(00:00 午夜,見 2026-12-16 實測),
    比對前必須截到午夜 —— 傳 21:05 的 now() 會 0 筆。
    """
    day = day.replace(hour=0, minute=0, second=0, microsecond=0)
    total = db.stock_factors.count_documents({'date': day})
    cov = {f: db.stock_factors.count_documents({'date': day, f: {'$ne': None}})
           for f in FIELDS}
    return total, cov


def _trading_day(db, day_str: str):
    """True=交易日 / False=明確非交易日 / None=未同步(見檔頭語意)。

    doc 不存在時再往後看一筆:表若已同步到比今天還晚的日子,今天的缺席
    就是「明確非交易日」;表還停在今天之前 = 未同步,不敢斷言。
    """
    if db.trading_dates.find_one({'date': day_str}, {'_id': 0}):
        return True
    later = db.trading_dates.find_one({'date': {'$gt': day_str}}, {'_id': 0})
    return None if later is None else False


def _pipeline_ran_tonight(today: datetime) -> bool:
    """今晚 evening_pipeline 跑過 = log 存在**且 mtime 是今天**。"""
    p = ROOT / "logs" / f"evening_pipeline_{today.strftime('%Y%m%d')}.log"
    if not p.exists():
        return False
    return datetime.fromtimestamp(p.stat().st_mtime).date() == today.date()


def _emit(db, issues, dry_run, alert):
    """印警報 + 依旗標寫 schedule_alerts / spool。回傳 1。"""
    msg = f"⚠️ 當日 stock_factors 落地異常({datetime.now():%F}):\n  " + "\n  ".join(issues)
    print(msg)
    if alert and not dry_run:
        since = datetime.now() - timedelta(hours=24)
        dup = db.schedule_alerts.find_one({
            'source': 'factor_landing', 'resolved': {'$ne': True}, 'ts': {'$gte': since}})
        if dup:
            print("[alert] 24h 內已有未解決 factor_landing 告警,略過(去重)")
        else:
            db.schedule_alerts.create_index([('ts', -1)])
            db.schedule_alerts.insert_one({
                'ts': datetime.now(), 'level': 'warning', 'source': 'factor_landing',
                'message': msg, 'resolved': False})
            print("[alert] 已寫 schedule_alerts")
        spool = os.getenv('LINE_SPOOL')
        if spool:
            import json
            with open(spool, 'a', encoding='utf-8') as fh:
                fh.write(json.dumps({'source': 'factor_landing', 'message': msg},
                                    ensure_ascii=False) + '\n')
            print("[spool] 已進 LINE_SPOOL(evening_digest 彙整時會發)")
        else:
            try:
                from src.alerts.line_notifier import LineNotifier
                LineNotifier().send(msg)
                print("[line] 已發送")
            except Exception as e:
                print(f"[line] 發送失敗({e}),schedule_alerts 已留底")
    return 1


def check(db, dry_run=False, alert=False):
    today = datetime.now()
    day_str = today.strftime('%Y-%m-%d')
    days = _recent_factor_days(db)
    ran_tonight = _pipeline_ran_tonight(today)

    # ── 當日無資料的形狀 ─────────────────────────────────────────
    if not days or days[0] != day_str:
        td = _trading_day(db, day_str)
        if td is False:
            print(f"⏭ 非交易日(trading_dates 紀錄),無當日因子需檢查")
            return 0
        latest = days[0] if days else "—"
        if ran_tonight:
            return _emit(db, [f"當日 {day_str} 筆數 0(最新資料日 {latest});"
                              "今晚 pipeline 已跑但因子未落地(檢查 step 3 起各 log)"],
                         dry_run, alert)
        if td is True:
            return _emit(db, [f"當日 {day_str} 筆數 0(最新資料日 {latest});"
                              "今晚 pipeline log 不存在 —— 排程沒跑(watchdog 該管的事)"],
                         dry_run, alert)
        if today.weekday() >= 5:
            print("⏭ 無當日資料、trading_dates 未同步、週末 → 觀望")
            return 0
        print("⏭ 無當日資料、無今晚 pipeline log、trading_dates 未同步 → "
              "觀望(排程層問題,watchdog 管)")
        return 0

    # ── 正常日:比對筆數與欄位覆蓋 ───────────────────────────────
    baseline_days = days[1:1 + BASELINE_DAYS]
    baseline_totals, baseline_covs = [], {}
    for d in baseline_days:
        t, cov = _coverage(db, datetime.strptime(d, '%Y-%m-%d'))
        baseline_totals.append(t)
        for f in FIELDS:
            baseline_covs.setdefault(f, []).append(cov[f])
    if not baseline_totals or max(baseline_totals) < MIN_BASELINE_DOCS:
        print(f"⏭ 對照基線不足({len(baseline_totals)} 日 / "
              f"max {max(baseline_totals, default=0)} < {MIN_BASELINE_DOCS}),跳過判定")
        return 0

    total, cov = _coverage(db, today)
    base_med = statistics.median(baseline_totals)
    issues = []

    if total < base_med * (1 - COUNT_DROP_PCT):
        issues.append(f"當日筆數 {total} < 近期中位 {base_med:.0f} × "
                      f"{(1 - COUNT_DROP_PCT):.0%}（差 {(1 - total / base_med) * 100:.0f}%）")

    for f in FIELDS:
        base = statistics.median(baseline_covs[f])
        cur = cov[f]
        if base > 0 and cur < base * FIELD_DROP_PCT:
            issues.append(f"{f} 當日有值 {cur}/{total} "
                          f"({cur / total * 100:.0f}%) < 近期中位 {base:.0f} × "
                          f"{FIELD_DROP_PCT:.0%}")

    print(f"當日 {day_str}: 筆數 {total}(近期中位 {base_med:.0f})  欄位覆蓋:")
    for f in FIELDS:
        base = statistics.median(baseline_covs[f])
        flag = "🔴" if base > 0 and cov[f] < base * FIELD_DROP_PCT else "  "
        print(f"  {flag} {f:<18} {cov[f]:>5}/{total}  (近期中位 {base:.0f})")

    if not issues:
        print("✅ 當日 stock_factors 落地正常")
        return 0
    return _emit(db, issues, dry_run, alert)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--alert', action='store_true')
    a = ap.parse_args()
    db = get_db()
    sys.exit(check(db, dry_run=a.dry_run, alert=a.alert))


if __name__ == '__main__':
    main()
