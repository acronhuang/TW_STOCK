#!/usr/bin/env python3
"""一次性遷移:依 risk_analysis 的 pnl_pct 重算既有 risk RISK_REDUCE 快照的
evaluation_enabled,套用 12-12 的「減碼/出場只在帳面虧損 < -5%(真止損)才計入」門檻。

背景:capture 是 append-only(snapshot_key 去重),規則改動不會自動反映到歷史快照,
故須手動跑一次。冪等——重複跑回 0 更新。

用法(在 .166 的 Stock venv):
  python scripts/recompute_risk_reduce_evaluation.py --dry-run
  python scripts/recompute_risk_reduce_evaluation.py
"""
import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_db  # noqa: E402
from src.research_signal_ledger.repository import ResearchSignalLedgerRepository  # noqa: E402
from src.research_signal_ledger.sources.risk import plan_risk_risk_reduce_recompute  # noqa: E402


def _to_float(value):
    if value is None:
        return None
    if hasattr(value, "to_decimal"):
        try:
            return float(value.to_decimal())
        except Exception:  # noqa: BLE001
            return None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _date_of(value):
    """把 Mongo 可能回傳的 date / datetime / ISO 字串 統一轉成 date。

    research_signal_snapshots.analysis_date 在 Mongo 是 str('2026-11-05')、
    risk_analysis.date 是 datetime,兩者都須轉成同型別才能做 key 對照。"""
    if hasattr(value, "date"):
        return value.date()
    if isinstance(value, str):
        try:
            from datetime import date as _date
            return _date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value


def load_pnl_by_key(db) -> dict:
    """{(symbol, analysis_date): pnl_pct} 從 risk_analysis 全量載入(僅減碼/出場方向才關聯,
    但載入全量無妨——plan 端只對 risk RISK_REDUCE 快照查)。"""
    pnl_by_key = {}
    for doc in db["risk_analysis"].find({}, {"symbol": 1, "date": 1, "pnl_pct": 1}):
        symbol = doc.get("symbol")
        analysis_date = _date_of(doc.get("date"))
        if not (isinstance(symbol, str) and analysis_date is not None):
            continue
        pnl_by_key[(symbol, analysis_date)] = _to_float(doc.get("pnl_pct"))
    return pnl_by_key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只印會改多少筆,不寫 DB")
    args = parser.parse_args(argv)

    db = get_db()
    repository = ResearchSignalLedgerRepository(db)

    snapshot_docs = []
    for doc in db["research_signal_snapshots"].find(
        {"source": "risk", "direction": "risk_reduce"},
        {"snapshot_key": 1, "symbol": 1, "analysis_date": 1, "evaluation_enabled": 1},
    ):
        doc["analysis_date"] = _date_of(doc.get("analysis_date"))
        snapshot_docs.append(doc)

    pnl_by_key = load_pnl_by_key(db)
    plan = plan_risk_risk_reduce_recompute(snapshot_docs, pnl_by_key)

    if args.dry_run:
        print(f"dry-run: {len(snapshot_docs)} risk RISK_REDUCE 快照,需改 {len(plan)} 筆")
        for entry in plan:
            print(f"  {entry['snapshot_key'][:48]}... enabled={entry['evaluation_enabled']} pnl={entry['pnl_pct']}")
        return 0

    updated = repository.recompute_risk_reduce_evaluation(plan)
    print(f"重算完成:plan {len(plan)} 筆,實際更新 {updated} 筆(冪等,重複跑應回 0)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
