#!/usr/bin/env python3
"""盤後自動對「多策略交叉命中」檔請 Hermes 主動分析。

來源：results/daily_picks/picks_<date>_*.json 的 cross_reference
（≥2 個策略同時點名的檔）。動態名單，不需要手工維護。

輸出：logs/hermes_digest/cross_digest_<YYYYMMDD>.md
只讀：Hermes 走已部署的唯讀工具與守衛外掛；這裡不連資料庫、不推播。
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PICKS_DIR = ROOT / "results" / "daily_picks"
OUT_DIR = ROOT / "logs" / "hermes_digest"
HERMES = Path.home() / ".local" / "bin" / "hermes"
WORKDIR = Path.home() / "hermes_work"  # 中性目錄，避免 Hermes 吃進專案的 CLAUDE.md
MAX_SYMBOLS = 10
CALL_TIMEOUT = 300      # .27 小模型冷啟動+重查詢偏慢,240 秒常卡邊界
TOTAL_BUDGET = 1800
FLAG = "⚠️"


def latest_picks(date_str):
    """取該日最新的 picks_*.json；找不到回 None。"""
    matches = sorted(glob.glob(str(PICKS_DIR / f"picks_{date_str}_*.json")))
    return Path(matches[-1]) if matches else None


def cross_symbols(picks_path):
    """回 [(sym, name, sources)]；只取 ≥2 策略命中的檔，去重、限量。"""
    data = json.loads(picks_path.read_text(encoding="utf-8"))
    seen, out = set(), []
    for entry in data.get("cross_reference", []):
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        sym, detail = str(entry[0]), entry[1]
        sources = detail.get("sources", [])
        if sym in seen or len(sources) < 2:
            continue
        seen.add(sym)
        out.append((sym, detail.get("name", ""), "/".join(sources)))
    return out[:MAX_SYMBOLS]


def build_question(symbol, name, sources):
    return (
        f"{symbol} {name}（{sources} 交叉命中）。"
        "請主動查該股：(1)估值判定（DCF、本益比區間、綜合）"
        "(2)最新一天三大法人買賣超（幾張，分項）"
        "(3)技術面一句話（均線/型態方向）"
        "(4)最後給一句話研判（含風險提示）。"
        "數字只引用資料中的值；欄位一律用中文名稱，不要寫英文欄位名。"
    )


def ask_hermes(question, timeout=CALL_TIMEOUT):
    """回 (答案文字, 錯誤訊息)；Hermes 逾時、非零結束或沒有輸出都算錯誤。"""
    env = {**os.environ, "PATH": f"{HERMES.parent}:{os.environ.get('PATH', '')}"}
    try:
        done = subprocess.run(
            [str(HERMES), "-z", question], cwd=WORKDIR, capture_output=True,
            text=True, timeout=timeout, env=env, check=False,
        )
    except subprocess.TimeoutExpired:
        return "", f"逾時（{timeout} 秒）"
    except OSError as error:
        return "", f"無法執行 Hermes：{error}"
    text = done.stdout.strip()
    if done.returncode != 0:
        return "", f"Hermes 結束碼 {done.returncode}：{done.stderr.strip()[-200:]}"
    return (text, "") if text else ("", "Hermes 沒有輸出")


def collect(items, ask, budget=TOTAL_BUDGET, clock=time.monotonic):
    deadline = clock() + budget
    results = []
    for sym, name, sources in items:
        if clock() > deadline:
            results.append({"symbol": sym, "name": name, "sources": sources,
                            "answer": "", "error": "未執行（超過時間預算）"})
            continue
        answer, error = ask(build_question(sym, name, sources))
        results.append({"symbol": sym, "name": name, "sources": sources,
                        "answer": answer, "error": error})
    return results


def render(stamp, date_str, results):
    failed = [r for r in results if r["error"]]
    lines = [
        f"# Hermes 交叉命中主動分析 {stamp}",
        "",
        f"資料日 {date_str}；共 {len(results)} 檔；失敗 {len(failed)} 檔。"
        "回答由小模型整理，數字與單位請對照分析頁面；附 ⚠️ 的請特別核對。",
    ]
    for r in results:
        lines += ["", f"## {r['symbol']} {r['name']}（{r['sources']}）", ""]
        lines.append(f"【失敗】{r['error']}" if r["error"] else r["answer"])
    return "\n".join(lines) + "\n"


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None, ask=ask_hermes, now=datetime.now):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", default=None, help="picks 資料日 YYYYMMDD（預設今天）")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    args = parser.parse_args(argv)

    moment = now()
    date_str = args.date or f"{moment:%Y%m%d}"
    picks_path = latest_picks(date_str)
    if picks_path is None:
        print(f"找不到 {date_str} 的 picks 檔（{PICKS_DIR}）", file=sys.stderr)
        return 2
    items = cross_symbols(picks_path)
    if not items:
        print(f"{date_str} 無多策略交叉命中檔（picks={picks_path.name}），略過", file=sys.stderr)
        return 0
    print(f"交叉命中 {len(items)} 檔：{','.join(s for s, _, _ in items)}（picks={picks_path.name}）")

    results = collect(items, ask)
    path = args.out_dir / f"cross_digest_{f'{moment:%Y%m%d}'}.md"
    write_atomic(path, render(f"{moment:%Y-%m-%d %H:%M}", date_str, results))
    failed = [r["symbol"] for r in results if r["error"]]
    print(f"已寫入 {path}；{len(results)} 檔，失敗 {len(failed)} 檔" + (f"：{','.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
