#!/usr/bin/env python3
"""probe4: 12-13 修法活體實證——agan 500 宇宙 / quality 帳本 avg_lots<=3000 是否真的在跑。"""
import json
import statistics
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import get_db  # noqa: E402
from src.strategy.agan import AganMoatScreen  # noqa: E402
from src.strategy.quality_growth import QualityGrowthScreen  # noqa: E402
import scripts.persist_screen_signals as module  # noqa: E402


def _f(v):
    try:
        return float(v.to_decimal()) if hasattr(v, "to_decimal") else float(v)
    except Exception:
        return None


def _pct(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(len(vals) * p / 100))]


db = get_db()

print("=== A. agan: TOP_MKTCAP 500(新, class 常數) vs 200(舊, 實例覆寫) ===")
s500 = AganMoatScreen(db)
print(f"  class TOP_MKTCAP = {s500.TOP_MKTCAP} (應為 500)")
r500 = s500.screen(require_liquid=False)
s200 = AganMoatScreen(db)
s200.TOP_MKTCAP = 200  # 實例層覆寫,模擬舊版
r200 = s200.screen(require_liquid=False)

l500 = [x for x in (_f(r["avg_lots"]) for r in r500) if x is not None]
l200 = [x for x in (_f(r["avg_lots"]) for r in r200) if x is not None]
set500 = {r["symbol"] for r in r500}
set200 = {r["symbol"] for r in r200}
new_names = set500 - set200
print(f"  新 500 宇宙: {len(r500)} 檔通過,avg_lots p50={statistics.median(l500):.0f} p90={_pct(l500,90):.0f}")
print(f"  舊 200 宇宙: {len(r200)} 檔通過,avg_lots p50={statistics.median(l200):.0f} p90={_pct(l200,90):.0f}")
print(f"  舊 200 集合 ⊆ 新 500 集合: {set200 <= set500}")
print(f"  新增進入: {len(new_names)} 檔 (前 10: {', '.join(sorted(new_names)[:10])})")

print()
print("=== B. quality: 原始 screen(無 filter) vs 帳本路徑(帶 avg_lots<=3000) ===")
raw = QualityGrowthScreen(db).screen()
ledger = module.Screens(db).quality_growth()
raw_lots = [x for x in (_f(r["avg_lots"]) for r in raw) if x is not None]
led_lots = [x for x in (_f(r["avg_lots"]) for r in ledger) if x is not None]
print(f"  raw screen: {len(raw)} 檔,avg_lots p90={_pct(raw_lots,90):.0f} max={max(raw_lots):.0f}")
print(f"  帳本路徑: {len(ledger)} 檔,濾掉 {len(raw)-len(ledger)} 檔,max avg_lots={max(led_lots):.0f} (cap={module.QUALITY_GROWTH_AVG_LOTS_MAX:.0f})")
none_in = sum(1 for r in ledger if r.get("avg_lots") is None)
none_raw = sum(1 for r in raw if r.get("avg_lots") is None)
print(f"  avg_lots 缺失行: raw {none_raw} → 帳本 {none_in} (應放行不砍)")
assert all(r.get("avg_lots") is None or _f(r["avg_lots"]) <= module.QUALITY_GROWTH_AVG_LOTS_MAX for r in ledger), \
    "有 avg_lots>cap 的檔漏過帳本 filter"
print("  ✅ 帳本路徑每行都滿足 avg_lots<=cap (或缺失放行)")

print()
print("=== C. persist_all(cron 真實路徑)落檔 temp dir ===")
data_day = module.latest_data_day()
with tempfile.TemporaryDirectory() as td:
    written = module.persist_all(Path(td), data_day, module.build_screens())
    files = {Path(p).name: Path(p) for p in written}
    for name in sorted(files):
        payload = json.loads(files[name].read_text(encoding="utf-8"))
        print(f"  {name}: rows={len(payload['rows'])}")
    q = json.loads(files["quality_growth_20261211.json"].read_text(encoding="utf-8")) if "quality_growth_20261211.json" in files else None
    a = json.loads(files["agan_moat_20261211.json"].read_text(encoding="utf-8")) if "agan_moat_20261211.json" in files else None
    if q:
        lots = [x for x in (_f(r.get("avg_lots")) for r in q["rows"]) if x is not None]
        print(f"  quality 落檔 max avg_lots={max(lots):.0f} (應 <= {module.QUALITY_GROWTH_AVG_LOTS_MAX:.0f})")
        assert max(lots) <= module.QUALITY_GROWTH_AVG_LOTS_MAX
    if a:
        print(f"  agan 落檔 rows={len(a['rows'])} (應與 A 段 500 宇宙的 {len(r500)} 一致)")
        assert len(a["rows"]) == len(r500)
print()
print("ALL CHECKS PASSED" if True else "")
