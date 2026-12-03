#!/usr/bin/env python3
"""回填 stock_factors.roe / operating_margin(2013-01-02 ~ 2026-03-31),來源 quarterly_earnings。

根因(2026-12-03 查明,見 logs/2026-12-02-因子IC驗收與準確率優先序.md):
  - sf.roe/opm 來源是 qe(FinMind 季報),經 quality_factors.get_latest_financial_report(),
    該函數 before_date 被忽略 → 永遠拿最新一期(輕度前視)。
  - 2020~2025 只有固定 184 檔有值(2026-02-23 批次,前視常數);
    2013~2019 的高覆蓋值(07-28 批次)也是常數(2015/2016 兩日 roe 100% 相同);
    2026-03-27~07-09 是 07-19 批次(可用期「quarter_end <= date,無公告落後」)。

本腳本統一規則(與 07-19 批次主流行為一致,全市場實測 2026-06-30/09-30/12-01
現值吻合 90.7/98.6/98.5%):
  對 date=d,取該檔 qe 中 quarter_end 嚴格小於 d 的最近一期(無法定公告落後);
  該期欄位為空時往前找最近有值期(step function)。
  2013~2026-03 全部覆蓋(含既有值),使整段歷史只用同一 PIT 規則。

只處理 4 碼 symbol;$set roe/operating_margin/updated_at,不加新欄位(不擾 field_contract_audit)。
正式跑前先備份範圍內現值到 sf_roe_opm_backup_20261203。

用法:
  python3 backfill_sf_roe_qe.py --check                      # 抽 4 個 2026 期對照現值(不寫)
  python3 backfill_sf_roe_qe.py --dry-run                    # 全範圍乾跑
  python3 backfill_sf_roe_qe.py --dry-run --symbols 2330 --start 2023-06-01 --end 2023-06-30
  python3 backfill_sf_roe_qe.py                              # 實際回填(含備份)
"""
import argparse
import bisect
import sys
from datetime import datetime

from pymongo import MongoClient, UpdateOne

DB = MongoClient("mongodb://localhost:27017/")["tw_stock_analysis"]
SF = DB["stock_factors"]
QE = DB["quarterly_earnings"]
BACKUP = DB["sf_roe_opm_backup_" + __import__("datetime").datetime.now().strftime("%Y%m%d")]
SQE = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}


def load_qe():
    """{symbol: [(quarter_end_dt, roe, opm), ...] 按 quarter_end 升序}"""
    data = {}
    n = 0
    for r in QE.find({}, {"_id": 0, "symbol": 1, "year": 1, "season": 1,
                          "balance.roe": 1, "income.operating_margin": 1}):
        qe_d = datetime(r["year"], *SQE[r["season"]])
        data.setdefault(r["symbol"], []).append(
            (qe_d, (r.get("balance") or {}).get("roe"),
                     (r.get("income") or {}).get("operating_margin")))
        n += 1
    for s in data:
        data[s].sort(key=lambda x: x[0])
    print(f"qe 載入 {n:,} 行 / {len(data)} 檔")
    return data


def pit(rows, d):
    """quarter_end < d 的最近一期;欄位空則往前找(step function)。回傳 (roe, opm)。"""
    if not rows:
        return None, None
    qes = [r[0] for r in rows]
    i = bisect.bisect_left(qes, d)
    roe = opm = None
    while i > 0:
        if roe is None and rows[i - 1][1] is not None:
            roe = rows[i - 1][1]
        if opm is None and rows[i - 1][2] is not None:
            opm = rows[i - 1][2]
        if roe is not None and opm is not None:
            break
        i -= 1
    return roe, opm


def check(data):
    """對照 2026 已回填行(07-19 批次 + 每日管線)vs 本規則,確認吻合率。"""
    for dt in ["2026-03-31", "2026-06-30", "2026-09-30", "2026-12-01"]:
        d = datetime.fromisoformat(dt)
        tot = match_roe = match_opm = 0
        for doc in SF.find({"date": d}, {"_id": 0, "symbol": 1, "roe": 1, "operating_margin": 1}):
            sym = doc.get("symbol") or ""
            rows = data.get(sym)
            if not rows:
                continue
            w_roe, w_opm = pit(rows, d)
            if doc.get("roe") is not None and w_roe is not None:
                tot += 1
                if abs(float(w_roe) - float(doc["roe"])) <= max(1e-6, abs(doc["roe"]) * 1e-4):
                    match_roe += 1
            if doc.get("operating_margin") is not None and w_opm is not None:
                if abs(float(w_opm) - float(doc["operating_margin"])) <= max(1e-6, abs(doc["operating_margin"]) * 1e-4):
                    match_opm += 1
        print(f"  {dt}: roe 現值 vs 本規則 吻合 {match_roe}/{tot} "
              f"({match_roe / max(tot, 1) * 100:.1f}%)  opm 吻合 {match_opm} 筆")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2013-01-02")
    ap.add_argument("--end", default="2026-03-31", help="含 end")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--symbols", nargs="*", help="只處理這些 symbol")
    ap.add_argument("--check", action="store_true", help="只對照 2026 現值,不寫")
    ap.add_argument("--no-backup", action="store_true", help="跳過備份(已有)")
    args = ap.parse_args()

    start = datetime.strptime(args.start, "%Y-%m-%d")
    end = datetime.strptime(args.end, "%Y-%m-%d")

    data = load_qe()

    if args.check:
        print("對照 2026 已回填行 vs 本規則(quarter_end < date):")
        check(data)
        return

    dates = sorted(SF.distinct("date", {"date": {"$gte": start, "$lte": end}}))
    print(f"stock_factors 日期: {len(dates)} 天 ({dates[0].date()} ~ {dates[-1].date()})")

    if not args.dry_run and not args.no_backup:
        n_b = BACKUP.count_documents({"date": {"$gte": start, "$lte": end}})
        if n_b == 0:
            buf = []
            for d in dates:
                for x in SF.find({"date": d}, {"_id": 0, "symbol": 1, "date": 1,
                                               "roe": 1, "operating_margin": 1}):
                    buf.append(x)
                    if len(buf) >= 50000:
                        BACKUP.insert_many(buf)
                        buf = []
                print(f"  備份 … {d.date()}")
            if buf:
                BACKUP.insert_many(buf)
            print(f"備份完成: {BACKUP.count_documents({})} 行 → {BACKUP.name}")

    scanned = ops_n = 0
    n_days = len(dates)
    for i, d in enumerate(dates):
        q = {"date": d}
        if args.symbols:
            q["symbol"] = {"$in": args.symbols}
        ops = []
        for doc in SF.find(q, {"_id": 0, "symbol": 1, "roe": 1, "operating_margin": 1}):
            scanned += 1
            sym = doc.get("symbol") or ""
            if len(sym) != 4:
                continue
            rows = data.get(sym)
            if not rows:
                continue
            roe, opm = pit(rows, d)
            if roe is None and opm is None:
                continue
            sets = {}
            if roe is not None and doc.get("roe") != roe:
                sets["roe"] = roe
            if opm is not None and doc.get("operating_margin") != opm:
                sets["operating_margin"] = opm
            if not sets:
                continue
            sets["updated_at"] = datetime.now()
            ops.append(UpdateOne({"date": d, "symbol": sym}, {"$set": sets}))
        if ops and not args.dry_run:
            SF.bulk_write(ops, ordered=False)
        ops_n += len(ops)
        if (i + 1) % 50 == 0 or (i + 1) == n_days:
            print(f"  … {i + 1}/{n_days} 天  掃描 {scanned:,} 列  更新 {ops_n:,} ops")

    print(f"\n{'[DRY-RUN] ' if args.dry_run else ''}完成: 掃描 {scanned:,} 列 → {ops_n:,} 個更新")
    for label, rng in (("回填後(範圍內)", {"$gte": start, "$lte": end}),
                       ("對照 2026-06(07-19 批次)", {"$gte": datetime(2026, 6, 1), "$lte": datetime(2026, 6, 30)})):
        tot = SF.count_documents({"date": rng})
        roe = SF.count_documents({"date": rng, "roe": {"$ne": None}})
        opm = SF.count_documents({"date": rng, "operating_margin": {"$ne": None}})
        if tot:
            print(f"  {label}: roe {roe / tot * 100:.1f}%  opm {opm / tot * 100:.1f}%  ({tot:,} 列)")
    print("  逐年 roe 覆蓋率(抽 2020-06-30/2023-06-30/2025-06-30):")
    for dt in ["2020-06-30", "2023-06-30", "2025-06-30"]:
        d2 = datetime.fromisoformat(dt)
        tot = SF.count_documents({"date": d2})
        roe = SF.count_documents({"date": d2, "roe": {"$ne": None}})
        print(f"    {dt}: {roe / max(tot, 1) * 100:.1f}%")


if __name__ == "__main__":
    main()
