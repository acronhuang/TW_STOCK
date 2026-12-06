"""主線 pipeline — 6-stage (ZenML Functional API)。

Phase 1 (資料):  etl_fetch → clean_validate → vectorize → dataset_gen
Phase 2 (模型):  train → eval

「無資料 ≠ 通過」: 任一 stage degraded 且 strict=True → run 標為 failed
(否則「4 個月沒人發現訊號斷掉」的事會重演)。

skip_ml=True 時只跑資料四段 (Phase 1 行為, 供遷移期使用)。
"""
from __future__ import annotations

from zenml import pipeline

from pipelines.components import (
    clean_validate,
    dataset_gen,
    etl_fetch,
    eval,
    train,
    vectorize,
)


@pipeline(name="mainline", enable_cache=False)
def mainline_pipeline(
    date: str | None = None,
    strict: bool = False,
    horizons: tuple[int, ...] = (5, 10, 20),
    allow_empty: bool = True,
    skip_ml: bool = False,
    horizon: int = 5,
    train_min_rows: int = 500,
    eval_start: str = "",
    eval_end: str = "",
    eval_universe: str = "",
    eval_top_n: int = 5,
):
    fetched = etl_fetch(date=date, strict=strict)
    validated = clean_validate(strict=strict)
    vectorized = vectorize(resume=True, strict=strict)
    dataset = dataset_gen(horizons=horizons, allow_empty=allow_empty, strict=strict)

    if not skip_ml:
        trained = train(horizon=horizon, min_rows=train_min_rows, strict=strict)
        # 傳 trained(train 的輸出) 給 eval, 建立真實資料依賴邊 → ZenML 依資料流把
        # eval 排在 train 之後 (否則 Functional API 推斷出錯誤順序, eval 先跑、
        # 找不到模型而降級)。
        result = eval(train_result=trained, horizon=horizon, start=eval_start,
                      end=eval_end, universe=eval_universe, top_n=eval_top_n,
                      strict=strict)
    else:
        # StepArtifact 佔位: 資料段 run 不接模型段, 回傳對齊即可。
        trained, result = dataset, dataset

    # pipeline body 在編譯期跑, step() 回傳的是 StepArtifact 佔位符,
    # 不能 subscript / .get() — 各 step 已把狀態打到自己的 zenml log。
    return fetched, validated, vectorized, dataset, trained, result
