---
status: accepted
date: 2026-12-06
---

# 主線 pipeline 擴充為六階段：train + eval 接線（Phase 2）

ADR-0024 決定以 ZenML local 模式包主線資料管線（ETL → 驗證 → 向量化 → 資料集）。
本 ADR 把「訓練」與「評估/回測」接進同一條 pipeline，讓
`zenml pipeline run` 一次跑出「資料 → 模型 → 回測對帳」完整流程。

## 現況量測

Phase 1 落地後，主線四階段已可失敗地跑（本機 smoke 全綠、exit 0），但訓練與
回測仍是獨立裸跑腳本：

| 環節 | 原執行方式 | 問題 |
|---|---|---|
| 訓練 | `src/ml/predictor.py`（單一 symbol 內嵌特徵，無跨股票訓練、無 artifact） | 模型不可版本化、不可復現 |
| 回測 | in-house `src/backtesting/backtest.py` 與 twquant `PortfolioBacktester` 各跑各的 | 兩引擎差距靠人記得，無對帳數字 |

## 決定

**主線從四階段擴充為六階段：**

```
etl_fetch → clean_validate → vectorize → dataset_gen → train → eval
```

- **train**（`scripts/train_ml_model.py`，新）：從 `stock_price` 抓訊號 ledger 出現的
  symbol 歷史 OHLCV，用共用的 `scripts/ml_feature_lib.build_features`（與
  `src/ml/predictor.py` 同樣 15 項特徵、同一公式）算特徵 + `fwd_ret_5` 標籤，
  堆成跨股票矩陣，訓 `RandomForestClassifier` 做方向分類。
  artifact 版本化：`models/ml/{model_name}_{ts}.json` + `metadata_*.json`
  （CV 分數、base rate、lift、symbol 清單、訓練窗口）。`latest_*.json` 指標檔
  供 eval 預設吃最新。
- **eval**（`scripts/eval_model_backtest.py`，新）：把模型接成每日再平衡策略
  （漲機率 top-n 等權），在同一回測窗、同一份股價上跑**兩引擎**——
  in-house `Backtest`（next_day 成交）與 twquant `PortfolioBacktester`——
  輸出 `data/reports/backtest_report_*.json` 的 `reconciliation` block：
  兩引擎 total_return 差距（pp）、trade 數、sharpe 差距。差距是結構性的
  （sizing/cost/board-lot），對帳數字化後不再靠人記得。
- **`--skip-ml`**：只跑資料四段（遷移期保持 Phase 1 行為）。
- **strict 語意不變**：任一 stage degraded 且 strict=True → run 紅
  （無資料 ≠ 通過）。train 有 `--min-rows` 門檻、eval 有 `--min-trades` 門檻。

**特徵共用（train/eval 同一份計算）**：`scripts/ml_feature_lib.py` 是 train 與
eval 唯一的特徵來源；eval 在回測窗內「重算同一批特徵」再喂模型，避免
訓練/回測兩邊特徵公式漂移。eval 抓「end 之前的全部歷史」再過濾到窗內，
因為 ma60/BB 等特徵需要 ~60 根 bar 暖身，只抓窗內資料會少於 REQUIRED_BARS。

**in-house 引擎免二次 Mongo**：`Backtest.run()` 在 `self.data is None` 才
`load_data()`，eval 把已抓的 OHLCV 直接注入 `bt.data`，兩引擎共用同一份
回測窗內股價，對帳時「同一份資料」這個前提才成立。

## 影響

- `pyproject.toml` `pipeline` extra 加 `scikit-learn>=1.4`、`joblib>=1.3`。
- `run_mainline.py` 加 `--skip-ml / --horizon / --train-min-rows /
  --eval-start / --eval-end / --eval-universe / --eval-top-n`。
- 遷移期 cron 先只跑 `--skip-ml`，等 train/eval 穩定再全量。

## 非決定（留待後續）

- 模型超參（n_estimators、max_depth、min_samples_leaf）目前寫死；
  要調就改 `train_ml_model.py` 的 argparse，不做 hyperparameter search。
- 對帳差距「大於 ~5pp 或 trade 數差 >2x 才該追」是報告內的 note，
  還沒變成 strict 門檻（避免結構性差異把每次 run 都打紅）。
- 多 horizon（10/20）標籤目前 dataset_gen 已產出，train/eval 只先用 5 日。
