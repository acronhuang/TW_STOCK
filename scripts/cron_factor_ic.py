#!/usr/bin/env python3
"""月度因子 IC 驗收(cron 包裝):跑 factor_ic_analysis.py → 解析 ic_verdict.txt → 寫 schedule_alerts。
2026-12-03 新增:此前 factor_ic_analysis 只手工跑,verdict 可爛幾個月(見 healthcheck pitfall 16)。
每月 1 日 07:30 跑(月初資料齊全);GATE_FAILED/WEAK 因子寫 warning,全過寫 info。
source=factor_ic,同一 source upsert(與 resolve_stale_alerts 的「最新一筆」語義一致)。"""
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pymongo import MongoClient  # noqa: E402

ROOT = Path("/home/mdsadmin/Stock/tw-stock-analysis")
OUT = ROOT / "ic_verdict.txt"
PASS_LINES = re.compile(r"^\s{2,}(\S+)\s{2,}(PASS|GATE_FAILED|WEAK|EXTREME_ONLY)\s*$", re.M)


def main():
    ts = datetime.now()
    tag = ts.strftime("%Y%m%d")
    log = ROOT / "logs" / ("cron_factor_ic_" + tag + ".log")
    rc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "factor_ic_analysis.py")],
        cwd=str(ROOT), stdout=open(log, "a", encoding="utf-8"),
    ).returncode
    verdict = OUT.read_text(encoding="utf-8")
    header = verdict.splitlines()[0] if verdict else "(empty)"
    results = dict(PASS_LINES.findall(verdict))
    print("rc=%d | %s | %d factors: %s" % (rc, header, len(results), results))

    failed = ["%s(%s)" % (k, v) for k, v in results.items() if v in ("GATE_FAILED", "WEAK")]
    al = MongoClient("mongodb://localhost:27017/")["tw_stock_analysis"]["schedule_alerts"]
    doc = {"ts": ts, "level": "warning" if failed else "info",
           "source": "factor_ic", "resolved": False, "resolved_at": None,
           "resolved_reason": None,
           "message": "📉 因子 IC 驗收 %s: %d 因子, 未達標 %d: %s(詳見 ic_verdict.txt)" % (
               ts.strftime("%Y-%m-%d"), len(results), len(failed),
               ", ".join(failed) if failed else "無")}
    al.replace_one({"source": "factor_ic"}, doc, upsert=True)
    print("schedule_alerts 已寫: %s %s" % (doc["level"], doc["message"]))


if __name__ == "__main__":
    main()
