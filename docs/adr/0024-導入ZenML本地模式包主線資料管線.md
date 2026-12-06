---
status: accepted
date: 2026-12-06
---

# 導入 ZenML local 模式包主線資料管線（Phase 1：ETL → 驗證 → 向量化 → 資料集）

本 ADR 決定主線資料管線的四個階段以 ZenML `@pipeline`（local orchestrator）串成
可失敗的執行流程，取代原本各 cron 裸跑腳本、失敗靠人目測的方式。訓練與評估
（Phase 2）、`.27` MoE 合議與剩餘 cron 遷移（Phase 3）不在本 ADR 範圍。

## 現況量測

主線四個環節在導入前各自獨立執行，無統一抽象：

| 環節 | 原執行方式 | 問題 |
|---|---|---|
| ETL 抓取 | `scripts/twse_daily_update.py`（FinMind/TWSE OpenAPI 當日收盤） | 裸跑，寫入失敗無信號 |
| 資料驗證 | `scripts/validate_data_quality.py`（CLAUDE.md 地雷清單的檢查） | 失敗只警告，不阻斷下游 |
| 向量化 | `../stockrag/stockrag_ingest.py`（bge-m3 → MongoDB） | 無版本、無失敗信號 |
| 資料集生成 | 缺（訊號 + 股價散在 `data/*.csv` 與 Mongo，無「訊號→forward return」標準產出） | ML 訓練無標註資料 |

實證失敗案例：`data/multifactor_signals.csv` 曾 4 個月無人發現停止寫入，根因是
「無資料 ≠ 通過」沒有程式化檢查——腳本回傳 0 不代表有資料落地。

## 決定

**以 ZenML `@pipeline`（local orchestrator，不引入外部 server）包主線四階段：**

```
etl_fetch → clean_validate → vectorize → dataset_gen
```

- `pipelines/components.py`：四個 `@step`，各把既有腳本「原封不動」subprocess 包入，
  不重寫抓取/驗證/ingest 邏輯（降低遷移風險）。`dataset_gen` 是唯一新邏輯
  （`scripts/generate_signal_dataset.py`，訊號 ledger + 股價 → forward 5/10/20 日報酬標籤）。
- `pipelines/mainline.py`：`@pipeline(name="mainline_data", enable_cache=False)` 串四步。
- `pipelines/run_mainline.py`：cron / Python 觸發入口，`--strict` 切換遷移期/嚴格模式。

**「無資料 ≠ 通過」落地**：每個 step 回傳 `{script, exit_code, output, degraded}`；
`--strict` 下任一 step `degraded=True` 即 raise → pipeline run 標 `failed`。遷移期
（預設）失敗只警告、degraded 仍寫進 zenml log，避免一開始就紅太多。

**依賴**：`zenml==0.99.0` 進 `pyproject.toml` 的 `pipeline` optional extra
（不強迫所有使用者安裝；.venv 已 `uv pip install zenml==0.99.0`）。

## Windows 環境踩到的坑（必留，重現代價高）

1. **local orchestrator 的 step 子程序會解析出不同 home 路徑**，導致 step 找不到
   local stores、報 `outside of artifact store bounds`。解法：設 env
   `ZENML_LOCAL_STORES_PATH` 固定路徑（`run_mainline.py:_fix_local_stores_path()`）。
2. **該 env 必須用反斜杠格式**（`C:\Users\...\zenml-local`）。用正斜杠
   `C:/Users/...` 會觸發 `_validate_path` 的字串比較判定「outside store bounds」
   ——subprocess 實際寫檔用 `\`、env 用 `/`，字串不等。
3. **`@pipeline` 的 `__call__` 已同步執行並回 `PipelineRunResponse`**，不要再 `.run()`；
   狀態看 `response.status`（`zenml.enums.ExecutionStatus`，成功為 `COMPLETED`）。
4. **pipeline body 在編譯期跑**，step 回傳值是 `StepArtifact` 佔位符，不可
   subscript / `.get()`——要讀 step 結果得在 step 內 log，或改用 Functional API 的
   artifact 機制。

## 還原方式

- 未動任何既有腳本邏輯；回退 = cron 改指回原腳本、`pip uninstall zenml`。
- 移除 `pipelines/`、`pyproject.toml` 的 `pipeline` extra、`scripts/generate_signal_dataset.py`
  （新增檔）即完全還原。

## Consequences

- cron 由裸跑腳本改指 `pipelines/run_mainline.py`；遷移期預設非嚴格，穩定後轉 `--strict`。
- 本機跑 pipeline 時 dataset 標籤可能全 NaN（本機 Mongo 無 `stock_price`，正式資料在
  `.166` 的 Mongo）——這正是 `degraded` 信號要抓的活範例；上 `.166` 後標籤即有值。
- `enable_cache=False`：主線要每次真跑、看得到當次的寫入與失敗，不吃快取。
- Phase 2（train/eval）與 Phase 3（MoE、剩餘 cron）沿用同一套 `@pipeline` + local
  orchestrator 模式，不另引入 server。
