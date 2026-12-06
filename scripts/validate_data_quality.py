#!/usr/bin/env python3
"""資料品質檢查 — 把 CLAUDE.md / ADR 的「地雷清單」變成可失敗的檢查。

起源（ADR-0024）：multifactor_signals.csv 斷了 4 個月（最後一行 2024-12-31、
檔修改 2026-08-12），零散 cron 沒有「上次成功時間戳」，所以壞了沒人知道。
本腳本是 clean_validate stage 的核心，可獨立執行：

    python scripts/validate_data_quality.py                 # 預設: 失敗→exit 1
    python scripts/validate_data_quality.py --warn          # 失敗只警告（遷移期用）
    python scripts/validate_data_quality.py --check signals # 只跑特定檢查

檢查項目（對應 CLAUDE.md / ADR 地雷）：
  signals    訊號 CSV 鮮度 + 行數非零 + 欄位完整性
             「無資料 ≠ 通過」：0 行且檔很舊 → FAIL（ADR-0011 valid_empty 陷阱）
  finreport  財報累計差分：同檔多筆同一季 → 累計值應一致或更新（非倒退）
  symbol     symbol/stock_id 欄位名一致性 + 4~5 位數字格式（CLAUDE.md 地雷 4）
  price      股價行數非零（當日無資料 = FAIL，不靜默沿用舊值）
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SIGNALS_CSV = ROOT / "data" / "multifactor_signals.csv"

# ── 檢查結果 ─────────────────────────────────────────────────────────────
class CheckResult:
    def __init__(self, name: str, ok: bool, detail: str):
        self.name = name
        self.ok = ok
        self.detail = detail

    def __str__(self):
        mark = "PASS" if self.ok else "FAIL"
        return f"[{mark}] {self.name}: {self.detail}"


# ── signals: 訊號 CSV ────────────────────────────────────────────────────
def check_signals(max_stale_days: int = 45) -> CheckResult:
    """訊號 CSV 鮮度 + 行數 + 欄位。

    為什麼 45 天：多因子策略每月調倉（rebalance_freq='M'），最長約 31 天一期。
    45 天 = 一個完整調倉週期 + 緩衝。超過 = 管線斷了（2026-12 事件就是斷了 4 個月）。
    """
    if not SIGNALS_CSV.exists():
        return CheckResult("signals", False, f"檔案不存在: {SIGNALS_CSV}")

    lines = SIGNALS_CSV.read_text(encoding="utf-8-sig").strip().splitlines()
    if len(lines) < 2:
        return CheckResult("signals", False, "只有表頭、無資料行（0 行 = 無資料 ≠ 通過）")

    header = lines[0].strip()
    missing_cols = [c for c in ("date", "symbol", "action", "weight") if c not in header]
    if missing_cols:
        return CheckResult("signals", False, f"缺欄位 {missing_cols}（表頭: {header}）")

    # 解析最後一行的日期（date 是第一欄）
    last_date = None
    for line in reversed(lines[1:]):
        d = line.split(",")[0].strip()
        try:
            last_date = datetime.strptime(d, "%Y-%m-%d")
            break
        except ValueError:
            continue

    if last_date is None:
        return CheckResult("signals", False, "找不到可解析的日期行")

    age_days = (datetime.now() - last_date).days
    mtime = datetime.fromtimestamp(SIGNALS_CSV.stat().st_mtime)
    detail = (f"{len(lines) - 1} 行, 最後訊號 {last_date.date()}（{age_days} 天前）, "
              f"檔修改 {mtime.strftime('%Y-%m-%d')}")
    ok = age_days <= max_stale_days
    if not ok:
        detail += f" ← 超過 {max_stale_days} 天, 訊號管線疑似斷掉"
    return CheckResult("signals", ok, detail)


# ── symbol: 欄位名一致性 + 格式 ─────────────────────────────────────────
SYMBOL_RE = re.compile(r"^\d{4,5}$")


def check_symbol(sample_rows: int = 200) -> CheckResult:
    """訊號 CSV 的 symbol 必須是 4~5 位數字（CLAUDE.md 地雷: 欄位名不統一）。"""
    if not SIGNALS_CSV.exists():
        return CheckResult("symbol", False, "訊號 CSV 不存在")
    lines = SIGNALS_CSV.read_text(encoding="utf-8-sig").strip().splitlines()
    if len(lines) < 2:
        return CheckResult("symbol", False, "無資料行可驗")

    header = lines[0].strip()
    if "symbol" not in header:
        return CheckResult("symbol", False, f"表頭缺 'symbol' 欄（{header}）")
    sym_idx = header.split(",").index("symbol")

    bad = 0
    checked = 0
    for line in lines[1:sample_rows + 1]:
        parts = line.split(",")
        if len(parts) <= sym_idx:
            continue
        checked += 1
        if not SYMBOL_RE.match(parts[sym_idx].strip()):
            bad += 1
    if bad:
        return CheckResult("symbol", False, f"{bad}/{checked} 個 symbol 非 4~5 位數字")
    return CheckResult("symbol", True, f"{checked} 個 symbol 格式正確")


# ── price / finreport: 需要 MongoDB ──────────────────────────────────────
def _get_db():
    from dotenv import load_dotenv
    from pymongo import MongoClient
    load_dotenv(ROOT / ".env")
    import os
    uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
    db_name = os.environ.get("MONGODB_DATABASE", "tw_stock_analysis")
    client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    client.admin.command("ping")
    return client[db_name]


def check_price() -> CheckResult:
    """當日股價行數非零（無資料 = FAIL, 不靜默沿用舊值 — evening_pipeline 的教訓）。"""
    try:
        db = _get_db()
    except Exception as e:
        return CheckResult("price", False, f"MongoDB 連不上: {type(e).__name__}")
    from datetime import date
    today = date.today()
    # stock_price 的 date 欄 — 先探測欄位名（date 或 trade_date）
    sample = list(db.stock_price.find().sort("_id", -1).limit(1))
    if not sample:
        return CheckResult("price", False, "stock_price 集合為空")
    doc = sample[0]
    date_field = "date" if "date" in doc else ("trade_date" if "trade_date" in doc else None)
    if date_field is None:
        return CheckResult("price", False, f"找不到日期欄 (欄位: {list(doc.keys())[:8]})")

    latest = doc.get(date_field)
    if isinstance(latest, datetime):
        latest = latest.date()
    detail = f"stock_price 最新 {latest}"
    age = (today - latest).days if isinstance(latest, date) else None
    if age is None:
        return CheckResult("price", False, f"最新日期格式不明: {latest!r}")
    ok = age <= 3  # 週六/週日收盤是週五 → 3 天緩衝
    if not ok:
        detail += f" ← 比今天舊 {age} 天"
    return CheckResult("price", ok, detail)


def check_finreport() -> CheckResult:
    """財報累計差分（CLAUDE.md 地雷: 累計值差分陷阱）。

    同一 stock_id 的同一季，若有超過 1 個 rev 版本，累計值（累計營收等）
    不該倒退（後版 < 前版 = 用累計差分當單季）。只檢查最近有衝突的樣本。
    """
    try:
        db = _get_db()
    except Exception as e:
        return CheckResult("finreport", False, f"MongoDB 連不上: {type(e).__name__}")

    if not db.financial_reports.count_documents({}) and not db.finmind_financials.count_documents({}):
        return CheckResult("finreport", True, "財報集合皆空（跳過）")

    coll = db.financial_reports
    # 找同一 stock_id+季有多個 rev 的
    pipe = [
        {"$group": {"_id": {"sid": "$stock_id", "q": "$report_quarter"}, "revs": {"$push": "$rev"}}},
        {"$match": {"revs.0": {"$ne": None}}},
        {"$project": {"rev_count": {"$size": "$revs"}}},
        {"$match": {"rev_count": {"$gte": 2}}},
        {"$limit": 50},
    ]
    dupes = list(coll.aggregate(pipe))
    if not dupes:
        return CheckResult("finreport", True, "無同季多版本（無差分衝突可查）")
    # 對這些檢查: 最大 rev 的累計值應 >= 最小 rev 的累計值（累計不該倒退）
    regressions = 0
    for d in dupes:
        sid, q = d["_id"]["sid"], d["_id"]["q"]
        docs = list(coll.find({"stock_id": sid, "report_quarter": q}).sort("rev", 1))
        if len(docs) < 2:
            continue
        for field in ("total_revenue", "net_income"):
            vals = [x.get(field) for x in docs if x.get(field) is not None]
            if len(vals) >= 2 and vals[-1] < vals[0]:
                regressions += 1
                break
    if regressions:
        return CheckResult("finreport", False, f"{regressions} 筆同季多版本累計值倒退")
    return CheckResult("finreport", True, f"{len(dupes)} 筆同季多版本, 累計值無倒退")


# ── 執行 ─────────────────────────────────────────────────────────────────
CHECKS = {
    "signals": check_signals,
    "symbol": check_symbol,
    "price": check_price,
    "finreport": check_finreport,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--warn", action="store_true", help="失敗只警告、不 exit 1（遷移期用）")
    ap.add_argument("--check", nargs="*", default=None, help="只跑指定檢查 (預設全部)")
    args = ap.parse_args()

    names = args.check or list(CHECKS.keys())
    results = []
    for name in names:
        if name not in CHECKS:
            print(f"[WARN] 未知檢查: {name}")
            continue
        try:
            results.append(CHECKS[name]())
        except Exception as e:
            results.append(CheckResult(name, False, f"例外: {e}"))

    failed = [r for r in results if not r.ok]
    for r in results:
        print(r)
    print(f"\n=== {len(results) - len(failed)}/{len(results)} 通過 ===")

    if failed and not args.warn:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
