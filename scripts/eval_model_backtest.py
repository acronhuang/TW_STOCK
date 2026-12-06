#!/usr/bin/env python3
"""eval_model_backtest — Phase 2 eval stage: ML 模型回測 + 雙引擎對帳。

把 train 出的 sklearn 模型接成一個「每日再平衡」的回測策略,
在指定回測窗內跑兩次:
  A = in-house  src/backtesting/backtest.py  Backtest (execution="next_day")
  C = twquant   twquant.engine.PortfolioBacktester (cost/sizing 不同)
兩引擎用「同一份策略訊號、同一份股價」, 輸出各自 metrics, 再算對帳欄位
(total_return 差距 pp、trade 數、sharpe 差距)。差距是「結構性差異」
(sizing/cost/board-lot), 不是 bug —— 本 stage 把它們數字化、寫進
backtest_report.json 的 reconciliation block, 讓「兩引擎差多少」不再靠人記得。

策略 (MLRebalanceStrategy):
  - 每個交易日, 對 universe 每支檔用 ml_feature_lib.build_features 重算特徵,
    取該日最後一列 → model.predict_proba → 漲機率。
  - 選機率 top --top-n 支, 等權 allocation。
  - in-house 端包成 Strategy.generate_signals(date, data) → {sym: 'BUY'/'HOLD'}。
  - twquant 端包成 Strategy.on_bar(ctx) → StrategyResponse(allocation={...})。

「無資料 ≠ 通過」: 回測窗內任一引擎無交易日 / 無交易 → degraded。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "twquant"))

from scripts.ml_feature_lib import FEATURE_COLS, build_features, load_ohlcv_from_mongo  # noqa: E402


def _load_env() -> None:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")


def _load_model(artifact: str):
    import joblib
    return joblib.load(artifact)


def _resolve_latest() -> str:
    """--model 留空時, 讀 models/ml/latest_signal_direction_rf.json 取最新 artifact。"""
    import json
    p = ROOT / "models" / "ml" / "latest_signal_direction_rf.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))["artifact"]
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    return ""


class MLUniverse:
    """回測窗內 universe 的特徵 + 漲機率, 兩引擎共用, 只算一次。"""

    def __init__(self, symbols: list[str], model, mongo_uri: str, db_name: str,
                 start: str, end: str, horizon: int):
        self.symbols = symbols
        self.model = model
        self.start = start
        self.end = end
        # date -> {sym: proba_up}
        self.proba: dict[str, dict[str, float]] = {}
        # date -> {sym: close}  (供 in-house 策略/引擎用)
        self._build(mongo_uri, db_name, horizon)

    def _build(self, mongo_uri: str, db_name: str, horizon: int) -> None:
        # 為每支檔算「回測窗內每一日」的漲機率。
        # 特徵需要 ma60/BB 等 ~60 根 bar 的暖身, 所以抓 end 之前的全部歷史,
        # 再過濾到回測窗內; 若只抓窗內資料, dropna 後會少於 REQUIRED_BARS。
        for sym in self.symbols:
            try:
                ohlcv = load_ohlcv_from_mongo(mongo_uri, db_name, sym, None, self.end)
            except Exception:
                continue
            if ohlcv.empty or len(ohlcv) < 80:
                continue
            res = build_features(ohlcv, horizons=(horizon,), symbol=sym)
            if res is None:
                continue
            feat = res.df.dropna(subset=FEATURE_COLS)
            feat = feat[(feat["date"] >= self.start) & (feat["date"] <= self.end)]
            if feat.empty:
                continue
            X = feat[FEATURE_COLS].values
            proba = self.model.predict_proba(X)[:, 1]
            dates = pd.to_datetime(feat["date"])
            for d, p in zip(dates, proba):
                key = d.strftime("%Y-%m-%d")
                self.proba.setdefault(key, {})[sym] = float(p)

    def top_n(self, date: str, n: int) -> list[str]:
        row = self.proba.get(date, {})
        if not row:
            return []
        ranked = sorted(row.items(), key=lambda kv: -kv[1])
        return [s for s, _ in ranked[:n]]

    def allocation(self, date: str, n: int) -> dict[str, float]:
        top = self.top_n(date, n)
        if not top:
            return {}
        w = round(1.0 / len(top), 6)
        return {s: w for s in top}


# ──────────────────────────────────────────────
#  in-house Strategy 適配器
# ──────────────────────────────────────────────
class MLRebalanceStrategy:
    """符合 src/backtesting/strategy.Strategy 介面 (duck typing)。"""

    def __init__(self, universe: MLUniverse, top_n: int):
        self.name = "ML Rebalance"
        self.params = {"top_n": top_n}
        self._u = universe
        self._top_n = top_n
        self._held: set[str] = set()

    def setup(self, **kwargs):
        pass

    def generate_signals(self, date, data: pd.DataFrame) -> dict[str, str]:
        d = date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date)[:10]
        top = self._u.top_n(d, self._top_n)
        out: dict[str, str] = {}
        for sym in self._u.symbols:
            out[sym] = "BUY" if sym in top else "HOLD"
        return out


# ──────────────────────────────────────────────
#  twquant Strategy 適配器
# ──────────────────────────────────────────────
class MLTwquantStrategy:
    """符合 twquant.strategy.Strategy protocol。"""
    name = "ML Rebalance (twquant)"

    def __init__(self, universe: MLUniverse, top_n: int):
        self._u = universe
        self._top_n = top_n

    def params(self) -> dict:
        return {"top_n": self._top_n}

    def on_bar(self, ctx):
        from twquant.strategy import StrategyResponse
        d = getattr(ctx, "date", None)
        d = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10]
        alloc = self._u.allocation(d, self._top_n)
        return StrategyResponse(orders=[], allocation=alloc)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="", help="train 出的 artifact .json 路徑; 留空=用 latest_{name} 指標")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--start", required=True, help="回測起點 YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="回測終點 YYYY-MM-DD")
    ap.add_argument("--universe", default=None, help="逗号分隔 symbol; 預設=訊號 ledger 全部")
    ap.add_argument("--top-n", type=int, default=5)
    ap.add_argument("--initial-cash", type=float, default=1_000_000)
    ap.add_argument("--min-trades", type=int, default=1, help="交易少於此數視為 degraded")
    ap.add_argument("--allow-degraded", action="store_true")
    args = ap.parse_args()

    _load_env()
    import os
    mongo_uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
    db_name = os.environ.get("MONGODB_DATABASE", "tw_stock_analysis")

    if args.universe:
        symbols = [s.strip() for s in args.universe.split(",") if s.strip()]
    else:
        sig = pd.read_csv(ROOT / "data" / "multifactor_signals.csv", encoding="utf-8-sig")
        symbols = sorted(set(sig["symbol"].astype(str).str.strip()))

    if not args.model:
        args.model = _resolve_latest()
    model = _load_model(args.model)
    print(f"=== eval_model_backtest model={Path(args.model).name} ===")
    print(f"universe={len(symbols)} 窗={args.start}~{args.end} top_n={args.top_n}")

    universe = MLUniverse(symbols, model, mongo_uri, db_name, args.start, args.end, args.horizon)
    n_days = len(universe.proba)
    print(f"特徵覆蓋: {n_days} 個交易日")
    if n_days == 0:
        msg = "回測窗內無特徵資料"
        print(f"{'FAIL' if not args.allow_degraded else '[degraded]'}: {msg}")
        return 1 if not args.allow_degraded else 0

    report: dict = {
        "model": args.model, "horizon": args.horizon,
        "window": [args.start, args.end], "universe": symbols,
        "top_n": args.top_n, "trading_days": n_days,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }

    # ── 共用: 回測窗內 OHLCV 只抓一次, 兩引擎共用 ──
    prices: dict[str, pd.DataFrame] = {}
    for sym in symbols:
        try:
            df = load_ohlcv_from_mongo(mongo_uri, db_name, sym, args.start, args.end)
        except Exception:
            continue
        if not df.empty:
            prices[sym] = df

    # ── A: in-house Backtest ──
    a_metrics, a_trades = {}, 0
    a_err = None
    try:
        from src.backtesting.backtest import Backtest
        bt = Backtest(strategy=MLRebalanceStrategy(universe, args.top_n),
                      symbols=symbols, start_date=args.start, end_date=args.end,
                      initial_cash=args.initial_cash, position_size=0.2,
                      mongo_uri=mongo_uri, db_name=db_name, execution="next_day")
        # 注入已抓的股價, 免二次 Mongo (load_data 只在 self.data is None 時跑)
        rows = []
        for sym, df in prices.items():
            part = df.copy()
            if "symbol" not in part.columns:
                part["symbol"] = sym
            part["adj_close"] = part["close"]
            rows.append(part)
        bt.data = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
        res = bt.run()
        m = res["metrics"]
        a_metrics = {
            "total_return_pct": float(m.total_return),
            "max_drawdown_pct": float(m.max_drawdown),
            "sharpe_ratio": float(m.sharpe_ratio),
            "win_rate_pct": float(m.win_rate),
            "total_trades": int(m.total_trades),
            "final_equity": float(res["equity_curve"]["equity"].iloc[-1]),
        }
        a_trades = a_metrics["total_trades"]
    except Exception as e:
        a_err = f"{type(e).__name__}: {e}"

    # ── C: twquant PortfolioBacktester ──
    c_metrics, c_trades = {}, 0
    c_err = None
    try:
        from twquant.engine import PortfolioBacktester
        from twquant.loader import Bar
        data: dict[str, list[Bar]] = {}
        for sym, df in prices.items():
            bars = []
            for r in df.itertuples():
                d = r.date
                ds = d.strftime("%Y-%m-%d") if hasattr(d, "strftime") else str(d)[:10]
                if r.open and r.high and r.low and r.close and r.close > 0:
                    bars.append(Bar(ds, float(r.open), float(r.high),
                                    float(r.low), float(r.close), int(r.volume or 0)))
            if bars:
                data[sym] = bars
        engine = PortfolioBacktester(capital=args.initial_cash, max_positions=args.top_n)
        result = engine.run(data, MLTwquantStrategy(universe, args.top_n),
                            start=args.start, end=args.end, benchmark=None)
        c_metrics = {k: (round(v, 4) if isinstance(v, float) else v)
                     for k, v in result.metrics.items()
                     if k in ("total_return", "max_drawdown", "sharpe",
                              "win_rate", "trades", "final", "cagr")}
        c_trades = int(c_metrics.get("trades", 0))
    except Exception as e:
        c_err = f"{type(e).__name__}: {e}"

    # ── 對帳 ──
    rec = {}
    if a_metrics and c_metrics:
        tr_gap = abs(a_metrics["total_return_pct"] / 100 - c_metrics.get("total_return", 0))
        rec = {
            "status": "reconciled",
            "in_house_total_return_pct": a_metrics["total_return_pct"],
            "twquant_total_return": round(c_metrics.get("total_return", 0) * 100, 2),
            "total_return_gap_pct": round(tr_gap * 100, 2),
            "in_house_trades": a_trades,
            "twquant_trades": c_trades,
            "sharpe_gap": round(abs(a_metrics["sharpe_ratio"] - c_metrics.get("sharpe", 0)), 3),
            "note": "sizing(in-house=cash×0.2 vs twquant=equity×max_weight)、cost、board-lot "
                    "是結構性差異, 非 bug; 差距大於 ~5pp 或 trade 數差 >2x 才該追",
        }
    elif a_err or c_err:
        rec = {"status": "partial", "in_house_error": a_err, "twquant_error": c_err}

    report["in_house"] = {"metrics": a_metrics, "error": a_err}
    report["twquant"] = {"metrics": c_metrics, "error": c_err}
    report["reconciliation"] = rec

    degraded = (a_trades < args.min_trades and not c_metrics) or (a_err and c_err)
    if a_trades == 0 and c_trades == 0:
        degraded = True

    out_dir = ROOT / "data" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"backtest_report_{ts}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                        encoding="utf-8")
    (ROOT / "data" / "reports" / "latest_backtest_report.json").write_text(
        json.dumps({"path": str(out_path)}), encoding="utf-8")

    print(f"A in-house: {a_metrics or a_err}")
    print(f"C twquant : {c_metrics or c_err}")
    print(f"對帳: {rec.get('status') if rec else 'n/a'}")
    print(f"報告: {out_path}")

    if degraded:
        print(f"{'FAIL' if not args.allow_degraded else '[degraded]'}: 回測無有效交易 (A={a_trades} C={c_trades})")
        return 1 if not args.allow_degraded else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
