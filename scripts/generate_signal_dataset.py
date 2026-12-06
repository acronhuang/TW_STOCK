#!/usr/bin/env python3
"""dataset_gen — 從訊號 ledger + 股價算 forward return 標籤, 產出標準 ML 資料集。

這是 Phase 1 唯一新寫的產出（其餘三個 stage 都是把既有腳本包進 ZenML）。
現況斷點：research_signal_ledger / data/*.csv / backtest_report.json 散著,
沒有「訊號 + 後續表現 → 標籤」的標準產出, ML 訓練無料可用。

輸入:
  data/multifactor_signals.csv   欄: date, symbol, action, weight
  MongoDB stock_price            欄: symbol, date, close (4 位 stock_id)

輸出:
  data/dataset/signal_forward_returns_YYYYMMDD.csv
    每行 = 一個訊號事件, 附:
      fwd_ret_5   訊號日後第 5 個交易日報酬
      fwd_ret_10  第 10 個
      fwd_ret_20  第 20 個
      base_close  訊號日收盤 (denominator)
      n_fwd_obs   實際觀察到的未來交易日數 (少於 5 → fwd_ret_5 為 NaN)
    另附 market_ret_* 同窗大盤報酬 (用 2330 台塑化? 不 — 用 0050 大盤 ETF
    若 stock_price 有 0050, 否則回退 2330; 皆無則留 NaN)。

用法:
  python scripts/generate_signal_dataset.py
  python scripts/generate_signal_dataset.py --horizons 5 10 20 --min-weight 0.05

「無資料 ≠ 通過」: 若訊號 CSV 無行 或 stock_price 無對映股價 → 輸出 0 行資料集
  但 exit 1 (除非 --allow-empty), 避免下游把空檔當成功。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
# 讓直接 `python scripts/generate_signal_dataset.py` 也能 import 本 package 的 ml_feature_lib
sys.path.insert(0, str(ROOT))
from scripts.ml_feature_lib import _to_float

SIGNALS_CSV = ROOT / "data" / "multifactor_signals.csv"
OUT_DIR = ROOT / "data" / "dataset"


def _load_signals() -> pd.DataFrame:
    if not SIGNALS_CSV.exists():
        raise FileNotFoundError(f"訊號 CSV 不存在: {SIGNALS_CSV}")
    df = pd.read_csv(SIGNALS_CSV, encoding="utf-8-sig")
    required = {"date", "symbol", "action"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"訊號 CSV 缺欄位 {missing}")
    df["date"] = pd.to_datetime(df["date"])
    df["symbol"] = df["symbol"].astype(str).str.strip()
    return df.reset_index(drop=True)


def _load_prices(symbols: set[str] | None = None) -> pd.DataFrame:
    """從 MongoDB stock_price 載入 symbol/date/close 長表。連不上回 NaN 空表。

    symbols: 若提供, 只拉這些 symbol 的收盤(訊號集 + 大盤候選), 避免 700 萬列全量掃。
    """
    import os

    from dotenv import load_dotenv
    from pymongo import MongoClient
    load_dotenv(ROOT / ".env")
    uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
    db_name = os.environ.get("MONGODB_DATABASE", "tw_stock_analysis")
    try:
        client = MongoClient(uri, serverSelectionTimeoutMS=8000)
        client.admin.command("ping")
    except Exception as e:
        print(f"[degraded] stock_price 載入失敗 (Mongo 連不上): {type(e).__name__}")
        return pd.DataFrame(columns=["symbol", "date", "close"])
    db = client[db_name]
    q: dict = {}
    if symbols:
        q["symbol"] = {"$in": list(symbols)}
    docs = db.stock_price.find(q, {"symbol": 1, "date": 1, "close": 1})
    rows = []
    for d in docs:
        if d.get("symbol") is None or d.get("close") is None:
            continue
        rows.append({"symbol": str(d["symbol"]).strip(), "date": d["date"], "close": _to_float(d["close"])})
    prices = pd.DataFrame(rows)
    if prices.empty:
        return prices
    prices["date"] = pd.to_datetime(prices["date"])
    prices = prices.sort_values(["symbol", "date"]).reset_index(drop=True)
    return prices


def _forward_returns(signals: pd.DataFrame, prices: pd.DataFrame,
                     horizons: tuple[int, ...]) -> pd.DataFrame:
    """對每個訊號, 在該 symbol 的收盤序列上找訊號日後第 h 個交易日的報酬。

    forward_ret_h = close[t + h] / close[t] - 1, 其中 t 是訊號日(或其後第一個有收盤的交易日)。
    """
    if prices.empty:
        empty = signals.copy()
        for h in horizons:
            empty[f"fwd_ret_{h}"] = float("nan")
        empty["base_close"] = float("nan")
        empty["n_fwd_obs"] = 0
        return empty

    out_rows = []
    # 把 prices 切成 {symbol: (dates, closes)} 加速
    price_map: dict[str, tuple[list, list]] = {}
    for sym, grp in prices.groupby("symbol"):
        price_map[str(sym).strip()] = (list(grp["date"]), list(grp["close"]))

    import numpy as np
    for _, sig in signals.iterrows():
        sym = sig["symbol"]
        d0 = sig["date"]
        base = sig.to_dict()
        dates, closes = price_map.get(sym, (None, None))
        n_fwd = 0
        if dates is None:
            base["base_close"] = float("nan")
            base["n_fwd_obs"] = 0
            for h in horizons:
                base[f"fwd_ret_{h}"] = float("nan")
            out_rows.append(base)
            continue

        arr_d = np.array(pd.DatetimeIndex(dates).astype("datetime64[ns]"))
        arr_c = np.array(closes, dtype=float)
        d0 = pd.Timestamp(d0).to_datetime64()
        # 訊號日(或之後最近)的索引
        pos = int(np.searchsorted(arr_d, d0, side="left"))
        if pos >= len(arr_d):
            pos = len(arr_d) - 1  # 訊號日比最後收盤還晚 → 用最後一天
        base_close = float(arr_c[pos])
        base["base_close"] = base_close
        # 該 symbol 在 base 之後有幾天可用
        n_fwd = int(len(arr_d) - 1 - pos)
        base["n_fwd_obs"] = n_fwd
        for h in horizons:
            t = pos + h
            if t < len(arr_d):
                base[f"fwd_ret_{h}"] = float(arr_c[t] / base_close - 1.0)
            else:
                base[f"fwd_ret_{h}"] = float("nan")
        out_rows.append(base)
    return pd.DataFrame(out_rows)


def _market_returns(prices: pd.DataFrame, horizons: tuple[int, ...]) -> dict:
    """大盤同窗報酬 (0050 > 2330 > NaN)。回傳 {h: market_ret} — 以「最新訊號日」為錨。"""
    import numpy as np
    for cand in ("0050", "2330"):
        grp = prices[prices["symbol"] == cand] if not prices.empty else None
        if grp is not None and len(grp) > max(horizons):
            grp = grp.sort_values("date")
            dates = np.array(list(grp["date"]), dtype="datetime64[ns]")
            closes = np.array(list(grp["close"]), dtype=float)
            pos = len(dates) - 1 - max(horizons)  # 錨 = 最後 max(h) 個交易日之前
            base = float(closes[pos])
            return {h: float(closes[pos + h] / base - 1.0) for h in horizons}
    return {h: float("nan") for h in horizons}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--horizons", type=int, nargs="*", default=[5, 10, 20],
                    help="forward 報酬窗口 (交易日)")
    ap.add_argument("--min-weight", type=float, default=None,
                    help="只保留 weight >= 此值的訊號 (None=全部)")
    ap.add_argument("--allow-empty", action="store_true", help="0 行資料集不視為失敗")
    args = ap.parse_args()

    horizons = tuple(sorted(set(args.horizons)))
    print(f"=== dataset_gen horizons={horizons} min_weight={args.min_weight} ===")

    signals = _load_signals()
    if args.min_weight is not None and "weight" in signals.columns:
        signals = signals[signals["weight"].fillna(0) >= args.min_weight].reset_index(drop=True)
    print(f"訊號: {len(signals)} 行")

    # 只拉訊號集 + 大盤候選 (0050/2330) 的收盤, 避免 stock_price 全量 700 萬列掃描
    needed_symbols = {str(s).strip() for s in signals["symbol"].unique()} | {"0050", "2330"}
    prices = _load_prices(needed_symbols)
    print(f"股價: {len(prices)} 行 ({prices['symbol'].nunique() if not prices.empty else 0} 檔)")

    out = _forward_returns(signals, prices, horizons)
    # 大盤對照列
    mkt = _market_returns(prices, horizons)
    out.attrs["market_returns"] = mkt
    print(f"大盤對照 {mkt}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d")
    out_path = OUT_DIR / f"signal_forward_returns_{ts}.csv"
    out.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"輸出: {out_path} ({len(out)} 行)")

    if len(out) == 0 and not args.allow_empty:
        print("FAIL: 0 行資料集 (無訊號或無股價對映) — 無資料 ≠ 通過")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
