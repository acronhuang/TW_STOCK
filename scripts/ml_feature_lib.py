#!/usr/bin/env python3
"""ml_feature_lib — Phase 2 train/eval 共用的特徵工程。

從「單一 symbol 的 OHLCV 長表」算技術特徵 + forward return 標籤。
放在 scripts/ 而不是 src/ml/ 是為了讓 train 與 eval 兩個 pipeline stage
「同一份特徵計算」—— 訓練時怎麼算, 回測時就怎麼算, 避免兩邊漂移。

既有 src/ml/predictor.py 的 FEATURE_COLS / 指標公式原封保留, 這裡只是
把「從 Mongo 抓」抽掉、改成吃傳入的 DataFrame, 讓 train 能吃 dataset_gen
的產出、eval 能在回測窗內重算同一批特徵。

欄位定義與 predictor.py 完全一致 (15 項):
  ma5_ratio, ma20_ratio, ma60_ratio, rsi_14, macd_hist,
  volume_ratio, volume_ma5_ratio, return_1d, return_5d, return_20d,
  volatility_10d, volatility_20d, high_low_range, close_open_range, bb_position

標籤 (train 用, 前視已用 dropna 擋住):
  fwd_ret_<h>   訊號日後第 h 個交易日報酬 (h ∈ horizons, 預設 5)
  label_h       fwd_ret_h > 0 → 1, 否則 0
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd

FEATURE_COLS = [
    "ma5_ratio", "ma20_ratio", "ma60_ratio",
    "rsi_14", "macd_hist",
    "volume_ratio", "volume_ma5_ratio",
    "return_1d", "return_5d", "return_20d",
    "volatility_10d", "volatility_20d",
    "high_low_range", "close_open_range",
    "bb_position",
]
REQUIRED_BARS = 120  # 與 predictor._build_features 一致: 少於此數回 None


def _to_float(v: Any) -> float:
    """stock_price 在 .166 存成 bson Decimal128, pd.to_numeric/float() 都轉不動; 統一轉 float。

    相容多種 bson/pymongo 版本: 有 to_decimal() 用之, 否則 float(str(v))。
    None → NaN (下游 dropna/fillna 會接住)。
    """
    if v is None:
        return float("nan")
    if isinstance(v, (int, float)):
        return float(v)
    to_dec = getattr(v, "to_decimal", None)
    if callable(to_dec):
        return float(to_dec())  # type: ignore[arg-type]
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(str(v))


def _add_technicals(df: pd.DataFrame) -> pd.DataFrame:
    """對 OHLCV 長表補技術特徵欄。df 需已按 date 升序、单一 symbol。"""
    c = df["close"]
    v = df["volume"].fillna(0)
    h = df["high"].fillna(c)
    low_f = df["low"].fillna(c)
    o = df["open"].fillna(c)

    df["ma5_ratio"] = c / c.rolling(5).mean() - 1
    df["ma20_ratio"] = c / c.rolling(20).mean() - 1
    df["ma60_ratio"] = c / c.rolling(60).mean() - 1

    delta = c.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, 1e-10)
    df["rsi_14"] = 100 - 100 / (1 + rs)

    ema12 = c.ewm(span=12).mean()
    ema26 = c.ewm(span=26).mean()
    macd_line = ema12 - ema26
    signal = macd_line.ewm(span=9).mean()
    df["macd_hist"] = (macd_line - signal) / c * 100

    df["volume_ratio"] = v / v.rolling(20).mean().replace(0, 1)
    df["volume_ma5_ratio"] = v / v.rolling(5).mean().replace(0, 1)

    df["return_1d"] = c.pct_change(1) * 100
    df["return_5d"] = c.pct_change(5) * 100
    df["return_20d"] = c.pct_change(20) * 100

    df["volatility_10d"] = c.pct_change().rolling(10).std() * 100
    df["volatility_20d"] = c.pct_change().rolling(20).std() * 100

    df["high_low_range"] = (h - low_f) / c * 100
    df["close_open_range"] = (c - o) / c * 100

    bb_mid = c.rolling(20).mean()
    bb_std = c.rolling(20).std()
    df["bb_position"] = (c - bb_mid) / bb_std.replace(0, 1)
    return df


def _add_forward_labels(df: pd.DataFrame, horizons: tuple[int, ...]) -> pd.DataFrame:
    """補 fwd_ret_<h> 與 label_h。h 超出序列末尾 → NaN (train 端 dropna 掉)。"""
    c = df["close"]
    for h in horizons:
        df[f"fwd_ret_{h}"] = c.shift(-h) / c - 1
        df[f"label_{h}"] = (df[f"fwd_ret_{h}"] > 0).astype("Int64")
    return df


@dataclass
class FeatureResult:
    """build_features 的結構化回傳, 讓 train/eval 能拿到特徵矩陣與元資料。"""
    df: pd.DataFrame                 # 含特徵 + 標籤的完整表 (未 dropna)
    x: pd.DataFrame                  # FEATURE_COLS 矩陣 (已 dropna)
    labels: dict[int, pd.Series]     # h → label_h Series (與 x 對齊)
    n_rows: int
    n_features: int = len(FEATURE_COLS)
    positive_ratio: dict[int, float] = field(default_factory=dict)

    def to_metadata(self) -> dict:
        return {
            "n_rows": self.n_rows,
            "n_features": self.n_features,
            "feature_cols": FEATURE_COLS,
            "positive_ratio": {str(k): round(v, 4) for k, v in self.positive_ratio.items()},
        }


def build_features(ohlcv: pd.DataFrame, horizons: tuple[int, ...] = (5,),
                   symbol: str = "") -> FeatureResult | None:
    """從單一 symbol 的 OHLCV 長表算特徵 + 標籤。

    Args:
        ohlcv: columns 需含 date, open, high, low, close, volume; 已按 date 升序。
        horizons: forward 報酬窗口 (交易日)。
        symbol: 寫進 x 的 symbol 欄 (跨股票訓練時標記來源)。

    Returns:
        FeatureResult, 或 None (資料不足 / 少於 REQUIRED_BARS 筆可用)。
    """
    df = ohlcv.copy()
    df = df.dropna(subset=["close"])
    df = df[df["close"] > 0]
    if df.empty:
        return None
    df = _add_technicals(df.reset_index(drop=True))
    df = _add_forward_labels(df, horizons)

    # train 用矩陣: 特徵 + 該 horizon 的標籤都要非 NaN
    usable = df.dropna(subset=FEATURE_COLS + [f"label_{h}" for h in horizons])
    if len(usable) < REQUIRED_BARS:
        return None

    x = usable[FEATURE_COLS].reset_index(drop=True)
    x["date"] = usable["date"].values
    x["symbol"] = symbol
    labels = {h: usable[f"label_{h}"].astype(int).reset_index(drop=True) for h in horizons}
    pos = {h: float((labels[h] == 1).mean()) for h in horizons}
    return FeatureResult(
        df=df,
        x=x,
        labels=labels,
        n_rows=len(x),
        positive_ratio=pos,
    )


def load_ohlcv_from_mongo(mongo_uri: str, db_name: str, symbol: str,
                          start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """從 stock_price 抓單一 symbol 的 OHLCV 長表。連不上/無資料回空表。

    與 generate_signal_dataset._load_prices 同樣吃 MONGODB_URI 環境變數,
    這裡直接吃參數, 讓 train/eval 腳本各自決定要不要 dotenv。
    """
    from pymongo import MongoClient

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=8000)
    client.admin.command("ping")
    db = client[db_name]
    q: dict = {"symbol": symbol}
    date_q: dict = {}
    from datetime import datetime
    if start:
        date_q["$gte"] = datetime.fromisoformat(start)
    if end:
        date_q["$lte"] = datetime.fromisoformat(end)
    if date_q:
        q["date"] = date_q
    docs = list(db.stock_price.find(q).sort("date", 1))
    rows = [{
        "date": d["date"],
        "open": _to_float(d.get("open")), "high": _to_float(d.get("high")),
        "low": _to_float(d.get("low")), "close": _to_float(d.get("close")),
        "volume": _to_float(d.get("volume", 0)),
    } for d in docs if d.get("close") is not None]
    df = pd.DataFrame(rows)
    if not df.empty:
        for col in ("open", "high", "low", "close"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        df["date"] = pd.to_datetime(df["date"])
        df = df.sort_values("date").reset_index(drop=True)
    return df
