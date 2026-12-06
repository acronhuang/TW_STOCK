#!/usr/bin/env python3
"""train_ml_model — Phase 2 train stage: 訓練跨股票方向分類模型。

從 stock_price 抓「訊號 ledger 出現過的 symbol」的歷史 OHLCV,
用 ml_feature_lib.build_features 算特徵 + fwd 標籤, 堆成單一
跨股票矩陣 (每行 = 某檔某日), 訓一個 RandomForestClassifier
預測 label_5 (5 日漲/跌)。

模型 artifact 版本化: models/ml/{model_name}_{YYYYMMDD_HHMMSS}.json
+ 同資料夾 metadata_{ts}.json (訓練日期、樣本數、feature_cols、
cv 分數、symbol 清單、horizon)。eval stage 吃 artifact 路徑。

「無資料 ≠ 通過」: Mongo 連不上 / 樣本 < --min-rows → exit 1
(除非 --allow-degraded)。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.ml_feature_lib import FEATURE_COLS, build_features, load_ohlcv_from_mongo  # noqa: E402

SIGNALS_CSV = ROOT / "data" / "multifactor_signals.csv"
MODEL_DIR = ROOT / "models" / "ml"


def _load_env() -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")


def _symbols_from_signals() -> list[str]:
    df = pd.read_csv(SIGNALS_CSV, encoding="utf-8-sig")
    return sorted(set(df["symbol"].astype(str).str.strip()))


def _collect_dataset(symbols: list[str], mongo_uri: str, db_name: str,
                     horizon: int, start: str | None, end: str | None) -> pd.DataFrame:
    """每支股票 build_features → 取其 x + label + date/symbol, 疊接成跨股票矩陣。"""
    frames = []
    ok, skip = 0, []
    for sym in symbols:
        try:
            ohlcv = load_ohlcv_from_mongo(mongo_uri, db_name, sym, start, end)
            res = build_features(ohlcv, horizons=(horizon,), symbol=sym)
        except Exception as e:  # 單檔失敗不拖垮整批
            skip.append((sym, f"{type(e).__name__}: {e}"))
            continue
        if res is None:
            skip.append((sym, "資料不足"))
            continue
        part = res.x.copy()
        part["label"] = res.labels[horizon].values
        frames.append(part)
        ok += 1
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out.attrs["skip"] = skip
    out.attrs["n_symbols_ok"] = ok
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model-name", default="signal_direction_rf")
    ap.add_argument("--horizon", type=int, default=5, help="標籤窗口 (交易日)")
    ap.add_argument("--start", default=None, help="訓練資料起點 YYYY-MM-DD")
    ap.add_argument("--end", default=None)
    ap.add_argument("--max-symbols", type=int, default=0, help="0=全部訊號 symbol")
    ap.add_argument("--min-rows", type=int, default=500, help="樣本低於此數視為不足")
    ap.add_argument("--allow-degraded", action="store_true")
    args = ap.parse_args()

    _load_env()
    import os
    mongo_uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
    db_name = os.environ.get("MONGODB_DATABASE", "tw_stock_analysis")

    symbols = _symbols_from_signals()
    if args.max_symbols:
        symbols = symbols[:args.max_symbols]
    print(f"=== train_ml_model horizon={args.horizon} symbols={len(symbols)} ===")

    data = _collect_dataset(symbols, mongo_uri, db_name, args.horizon, args.start, args.end)
    if data.empty:
        msg = "無可用訓練資料 (Mongo 連不上或全部 symbol 不足)"
        print(f"{'FAIL' if not args.allow_degraded else '[degraded]'}: {msg}")
        return 1 if not args.allow_degraded else 0

    X = data[FEATURE_COLS].values
    y = data["label"].values
    dates = pd.to_datetime(data["date"])
    idx = np.argsort(dates.values)          # 時間序 → TimeSeriesSplit 不吃洗牌
    X, y = X[idx], y[idx]

    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import accuracy_score
    from sklearn.model_selection import TimeSeriesSplit

    tscv = TimeSeriesSplit(n_splits=5)
    scores = []
    for tr, te in tscv.split(X):
        m = RandomForestClassifier(n_estimators=300, max_depth=5, min_samples_leaf=20,
                                   n_jobs=-1, random_state=42)
        m.fit(X[tr], y[tr])
        scores.append(accuracy_score(y[te], m.predict(X[te])))

    model = RandomForestClassifier(n_estimators=500, max_depth=5, min_samples_leaf=20,
                                   n_jobs=-1, random_state=42)
    model.fit(X, y)
    base_acc = float((y == 1).mean())

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    artifact = MODEL_DIR / f"{args.model_name}_{ts}.json"
    import joblib
    joblib.dump(model, artifact)

    metadata = {
        "model_name": args.model_name,
        "model_path": str(artifact),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "horizon": args.horizon,
        "train_window": [str(dates[idx[0]]), str(dates[idx[-1]])],
        "n_symbols": int(data["symbol"].nunique()),
        "symbols": sorted(data["symbol"].unique().tolist()),
        "n_rows": len(X),
        "feature_cols": FEATURE_COLS,
        "cv_accuracy": [round(s, 4) for s in scores],
        "cv_accuracy_mean": round(float(np.mean(scores)), 4),
        "base_rate": round(base_acc, 4),
        "lift_over_base": round(float(np.mean(scores) - base_acc), 4),
        "skipped": data.attrs.get("skip", [])[:20],
    }
    meta_path = MODEL_DIR / f"metadata_{args.model_name}_{ts}.json"
    meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    # 固定指標: eval 預設吃最新的
    (MODEL_DIR / f"latest_{args.model_name}.json").write_text(
        json.dumps({"artifact": str(artifact), "metadata": str(meta_path)}),
        encoding="utf-8")

    print(f"訓練完成: {len(X)} 行 / {data['symbol'].nunique()} 檔")
    print(
        f"CV 準確率 {metadata['cv_accuracy_mean']:.1%} "
        f"(baseline {base_acc:.1%}, lift {metadata['lift_over_base']:+.1%})"
    )
    print(f"artifact: {artifact}")
    print(f"metadata: {meta_path}")
    if len(X) < args.min_rows:
        print(f"{'FAIL' if not args.allow_degraded else '[degraded]'}: 樣本 {len(X)} < min-rows {args.min_rows}")
        return 1 if not args.allow_degraded else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
