"""run_mainline.py — 從 Python / cron 觸發主線 pipeline (6 stage)。

Phase 1 資料段: etl_fetch → clean_validate → vectorize → dataset_gen
Phase 2 模型段: train → eval (--skip-ml 可關掉)

cron 改指這裡（取代裸跑 evening_pipeline.sh 的部分）。Windows 注意：
local orchestrator 的 step 子程序會解析出不同 home，必須設
ZENML_LOCAL_STORES_PATH 且用【反斜杠】格式（正斜杠會觸發 _validate_path
的字串比較判定「outside artifact store bounds」）。

用法:
  python pipelines/run_mainline.py                     # 遷移期: 失敗只警告, 6 stage
  python pipelines/run_mainline.py --strict            # 嚴格: 失敗讓 pipeline 紅
  python pipelines/run_mainline.py --skip-ml           # 只跑資料四段
  python pipelines/run_mainline.py --date 2026-12-05   # 指定 ETL 日期
  python pipelines/run_mainline.py --eval-start 2025-01-01 --eval-end 2025-12-31
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))


def _fix_local_stores_path() -> None:
    """固定 local stores 路徑（Windows 正斜杠坑的解法）。"""
    if "ZENML_LOCAL_STORES_PATH" in os.environ:
        return
    home = Path.home()
    p = home / "AppData" / "Local" / "zenml-local"
    if os.name == "nt":
        p.mkdir(parents=True, exist_ok=True)
        os.environ["ZENML_LOCAL_STORES_PATH"] = str(p).replace("/", "\\")
    else:
        p.mkdir(parents=True, exist_ok=True)
        os.environ["ZENML_LOCAL_STORES_PATH"] = str(p)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", type=str, default=None, help="指定 ETL 日期 YYYY-MM-DD")
    ap.add_argument("--strict", action="store_true", help="嚴格模式: 檢查失敗讓 pipeline 紅")
    ap.add_argument("--horizons", type=int, nargs="*", default=[5, 10, 20])
    ap.add_argument("--allow-empty", action="store_true", default=True)
    ap.add_argument("--skip-ml", action="store_true", help="只跑資料四段 (不訓練/回測)")
    ap.add_argument("--horizon", type=int, default=5, help="訓練/回測的 forward 窗口")
    ap.add_argument("--train-min-rows", type=int, default=500)
    ap.add_argument("--eval-start", type=str, default="", help="回測起點 YYYY-MM-DD")
    ap.add_argument("--eval-end", type=str, default="", help="回測終點 YYYY-MM-DD")
    ap.add_argument("--eval-universe", type=str, default="", help="回測 symbol 清單 (逗號)")
    ap.add_argument("--eval-top-n", type=int, default=5)
    args = ap.parse_args()

    _fix_local_stores_path()

    from pipelines.mainline import mainline_pipeline

    # @pipeline 的 __call__ 已同步執行並回 PipelineRunResponse — 不要再 .run()
    run_resp = mainline_pipeline(
        date=args.date,
        strict=args.strict,
        horizons=tuple(sorted(set(args.horizons))),
        allow_empty=args.allow_empty,
        skip_ml=args.skip_ml,
        horizon=args.horizon,
        train_min_rows=args.train_min_rows,
        eval_start=args.eval_start,
        eval_end=args.eval_end,
        eval_universe=args.eval_universe,
        eval_top_n=args.eval_top_n,
    )
    status = run_resp.status
    print(f"PIPELINE status={status.value if status else status}")
    from zenml.enums import ExecutionStatus
    ok = {ExecutionStatus.COMPLETED, ExecutionStatus.CACHED}
    return 0 if status in ok else 1


if __name__ == "__main__":
    sys.exit(main())
