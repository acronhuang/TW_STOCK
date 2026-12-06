"""Phase 1 主線 pipeline 的 4 個 stage 組件（ZenML @step）。

每個 stage 都把既有腳本「原封不動」包成 subprocess，不重寫邏輯：
  etl_fetch      → scripts/twse_daily_update.py（當日股價，FinMind/TWSE OpenAPI）
  clean_validate → scripts/validate_data_quality.py（CLAUDE.md 地雷清單的可失敗檢查）
  vectorize      → ../stockrag/stockrag_ingest.py（bge-m3 1024 維 → MongoDB）
  dataset_gen    → scripts/generate_signal_dataset.py（訊號 + 股價 → forward return 標籤）

每個 step 回傳 {script, exit_code, output, degraded}：
  exit_code != 0 或 degraded=True 不該被下游當「通過」—— 這是 ADR-0011
  「無資料 ≠ 通過」在 pipeline 層面的落地（4 個月沒人發現訊號斷掉的根因）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from zenml import step

REPO = Path(__file__).resolve().parent.parent          # tw-stock-analysis/
BUNDLE = REPO.parent                                   # stock_windows_bundle/
PY = Path(sys.executable)


def _run(rel_script: str, args: list[str] | None = None) -> dict:
    """跑一個 repo 相對腳本，回傳結構化結果。不 raise — 讓 pipeline 看得到失敗。"""
    script = REPO / rel_script
    cmd = [str(PY), str(script), *(args or [])]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    env["LINE_SPOOL"] = os.path.join(str(REPO), "logs", "line_spool.jsonl")
    try:
        r = subprocess.run(
            cmd, cwd=str(REPO), env=env,
            capture_output=True, text=True, timeout=3600,
        )
        exit_code = r.returncode
        out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    except FileNotFoundError:
        exit_code, out = 127, f"腳本不存在: {script}"
    except subprocess.TimeoutExpired:
        exit_code, out = 124, "timeout 3600s"
    return {
        "script": str(script),
        "exit_code": exit_code,
        "output": out[-2000:],          # 只留最後 2000 字，避免 artifact 膨脹
        "degraded": exit_code != 0,
    }


def _check(r: dict, strict: bool, name: str) -> None:
    """strict 模式下 degraded 直接讓 step 失敗（無資料 ≠ 通過）。"""
    if strict and r.get("degraded"):
        raise RuntimeError(
            f"{name} degraded: exit={r.get('exit_code')} "
            f"tail={r.get('output','')[-300:]}"
        )


@step(name="etl_fetch")
def etl_fetch(date: str | None = None, strict: bool = False) -> dict:
    """當日股價抓取（twse_daily_update）。Phase 1 主線的 ETL 入口。"""
    args = [ "--date", date ] if date else []
    r = _run("scripts/twse_daily_update.py", args)
    _check(r, strict, "etl_fetch")
    return r


@step(name="clean_validate")
def clean_validate(strict: bool = False) -> dict:
    """資料品質檢查。strict=False 時失敗只警告（遷移期），True 時讓 pipeline 失敗。"""
    r = _run("scripts/validate_data_quality.py", ["--warn"] if not strict else [])
    tail = r["output"].splitlines()[-3:]
    r = {**r, "checks": " | ".join(tail)}
    _check(r, strict, "clean_validate")
    return r


@step(name="vectorize")
def vectorize(resume: bool = True, strict: bool = False) -> dict:
    """RAG ingest（bge-m3 → MongoDB）。stockrag 在 bundle 根，不在 repo 內。"""
    script = BUNDLE / "stockrag" / "stockrag_ingest.py"
    args = ["--resume"] if resume else []
    cmd = [str(PY), str(script), *args]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BUNDLE) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        r = subprocess.run(cmd, cwd=str(BUNDLE), env=env,
                           capture_output=True, text=True, timeout=3600)
        exit_code, out = r.returncode, (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    except Exception as e:
        exit_code, out = 1, f"{type(e).__name__}: {e}"
    res = {
        "script": str(script),
        "exit_code": exit_code,
        "output": out[-2000:],
        "degraded": exit_code != 0,
    }
    _check(res, strict, "vectorize")
    return res


@step(name="dataset_gen")
def dataset_gen(horizons: tuple[int, ...] = (5, 10, 20),
                allow_empty: bool = True, strict: bool = False) -> dict:
    """訊號 + 股價 → forward return 標籤資料集。Phase 1 唯一新邏輯。"""
    args = ["--horizons", *[str(h) for h in horizons]]
    if allow_empty:
        args.append("--allow-empty")
    r = _run("scripts/generate_signal_dataset.py", args)
    ds = REPO / "data" / "dataset"
    csvs = sorted(ds.glob("signal_forward_returns_*.csv")) if ds.exists() else []
    r = {**r, "dataset": str(csvs[-1]) if csvs else ""}
    _check(r, strict, "dataset_gen")
    return r


# ──────────────────────────────────────────────
#  Phase 2: train / eval
# ──────────────────────────────────────────────

@step(name="train")
def train(model_name: str = "signal_direction_rf", horizon: int = 5,
          min_rows: int = 500, strict: bool = False) -> dict:
    """跨股票 RF 方向分類訓練 → 版本化 artifact (models/ml/{name}_{ts}.json)。"""
    args = ["--model-name", model_name, "--horizon", str(horizon),
            "--min-rows", str(min_rows), "--allow-degraded"]
    r = _run("scripts/train_ml_model.py", args)
    r = {**r, "model": _latest_artifact(model_name)}
    _check(r, strict, "train")
    return r


def _latest_artifact(model_name: str) -> str:
    """讀 train 剛寫下的 latest_{name}.json 取 artifact 路徑。

    用檔案而非 stdout: _run 把輸出截到最後 2000 字, "artifact:" 行可能被切掉。
    這是 eval 要 eval 的模型路徑 — train 把它回傳, mainline 再傳進 eval, 建立
    真實資料依賴邊, 讓 ZenML Functional API 把 eval 排在 train 之後
    (否則依資料流推斷, eval 會先跑, 找不到模型而降級)。
    """
    import json
    p = REPO / "models" / "ml" / f"latest_{model_name}.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))["artifact"]
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    return ""


@step(name="eval")
def eval(train_result: dict | None = None, model: str = "", horizon: int = 5,
         start: str = "", end: str = "", universe: str = "", top_n: int = 5,
         strict: bool = False) -> dict:
    """ML 模型回測 + in-house/twquant 雙引擎對帳 → data/reports/backtest_report_*.json。

    model 優先序: train_result(剛訓練的 artifact) > 顯式 model 參數 > latest_ 指標。
    傳 train_result(train 的輸出) 建真實資料依賴邊 — ZenML Functional API 依資料流
    排定 step, eval 若不引用 train 輸出就會先跑, 找不到模型而降級。
    編譯期 train_result 是 StepArtifact 佔位符(非 dict), 用 isinstance 擋住 .get()。
    """
    tr = train_result
    if isinstance(tr, dict) and tr.get("model"):
        model_path = tr["model"]
    else:
        model_path = model or _latest_model()
    latest = REPO / "data" / "reports" / "latest_backtest_report.json"
    args = ["--model", model_path, "--horizon", str(horizon),
            "--start", start, "--end", end,
            "--top-n", str(top_n), "--allow-degraded"]
    if universe:
        args += ["--universe", universe]
    r = _run("scripts/eval_model_backtest.py", args)
    r = {**r, "report": str(latest)}
    _check(r, strict, "eval")
    return r


def _latest_model() -> str:
    """找不到 --model 時, 用 train 剛寫下的最新 artifact (同一次 run 內的慣用路徑)。"""
    import json
    for name in ("signal_direction_rf",):
        p = REPO / "models" / "ml" / f"latest_{name}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))["artifact"]
    return ""
