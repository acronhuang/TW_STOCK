"""將 risk_analysis 的持倉風控合議正規化為研究訊號快照。"""

import hashlib
import json
from datetime import UTC, date, datetime, time, timedelta
from typing import Callable, Mapping

from pydantic import ValidationError

from src.research_signal_ledger.models import ResearchSignalSnapshot, SignalDirection
from src.research_signal_ledger.sources.base import (
    TAIPEI,
    SourceCollectionResult,
    as_taipei_aware,
    build_snapshot_key,
)

PriceLookup = Callable[[list[str], date], Mapping[str, float]]

# 未列入的判斷不產生快照：寧可漏記，也不憑猜測給方向。
_DIRECTIONS = {
    "減碼": SignalDirection.RISK_REDUCE,
    "出場": SignalDirection.RISK_REDUCE,
    "續抱": SignalDirection.HOLD,
}

# 12-12 逐檔拆解：risk 的 1229/2845 各 15 筆減碼訊號 0% hit。拆解其帳面損益(pnl_pct)
# 後發現兩種病灶：2845 的減碼 pnl 全在 -0.9~+6.4（獲利/輕虧，規則=「持有/留意趨勢」，
# 是趨勢警示被當真減碼、逆市反彈）；1229 則 pnl 全在 -11~-16（規則=「止損出場」，真止損）。
# 對齊 trading_rules 的 5% 無條件止損線：減碼/出場只在帳面虧損 < RISK_REDUCE_PNL_GATE 時
# 才算「真減碼」而計入命中率；獲利或輕虧的減碼仍記 RISK_REDUCE（存檔、保留方向），
# 但 evaluation_enabled=False（存檔不計入），濾掉追跌殺出的假減碼。
# 樣本 331 筆減碼 doc 全有 numeric pnl_pct，None 分支是契約防護不是實際路徑。
RISK_REDUCE_PNL_GATE = -5.0


def is_evaluable_risk_reduce(pnl_pct) -> bool:
    """減碼/出場是否算真減碼：帳面虧損已低於門檻（真止損）才計入命中率。

    純函數（不碰 DB），供 unit test。pnl_pct 為帳面損益百分數（負=虧損）。
    """
    return (
        isinstance(pnl_pct, (int, float))
        and not isinstance(pnl_pct, bool)
        and pnl_pct < RISK_REDUCE_PNL_GATE
    )


def plan_risk_risk_reduce_recompute(snapshot_docs: list[dict], pnl_by_key) -> list[dict]:
    """依 risk_analysis 的 pnl_pct 重算 risk RISK_REDUCE snapshot 的 evaluation_enabled。

    純函數（不碰 DB）。append-only 快照不會自動反映規則變更，故 recompute 腳本用它
    算出「要改哪些」，再回 DB 更新。
    snapshot_docs: 每筆含 snapshot_key / symbol / analysis_date(date) / evaluation_enabled。
    pnl_by_key: {(symbol, analysis_date): pnl_pct}，由 risk_analysis 預載。
    回 [{"snapshot_key", "evaluation_enabled", "pnl_pct"}]，僅回 evaluation_enabled
    會改變者（冪等：重複跑回空）。找不到 pnl（None）→ 視為不可評估（False）。
    """
    plan = []
    for document in snapshot_docs:
        analysis_date = document["analysis_date"]
        if hasattr(analysis_date, "date"):
            analysis_date = analysis_date.date()
        elif isinstance(analysis_date, str):
            try:
                from datetime import date as _date
                analysis_date = _date.fromisoformat(analysis_date[:10])
            except ValueError:
                pass
        pnl = pnl_by_key.get((document["symbol"], analysis_date))
        new_enabled = is_evaluable_risk_reduce(pnl)
        if new_enabled != document.get("evaluation_enabled"):
            plan.append(
                {
                    "snapshot_key": document["snapshot_key"],
                    "evaluation_enabled": new_enabled,
                    "pnl_pct": pnl,
                }
            )
    return plan


class RiskAnalysisSource:
    name = "risk"
    rule_version = "risk_deliberation_v1"

    def __init__(self, database, price_lookup: PriceLookup):
        self.collection = database["risk_analysis"]
        self.price_lookup = price_lookup

    def collect(self, as_of: date) -> SourceCollectionResult:
        start = datetime.combine(as_of, time.min)
        query = {"date": {"$gte": start, "$lt": start + timedelta(days=1)}}
        documents = [
            document
            for document in self.collection.find(query)
            if isinstance(document.get("symbol"), str) and document.get("verdict") in _DIRECTIONS
        ]
        if not documents:
            return SourceCollectionResult(self.name, [], "no_output")
        prices = self.price_lookup([document["symbol"] for document in documents], as_of)
        snapshots = []
        skipped = 0
        for document in documents:
            try:
                snapshot = self._normalize(document, prices, as_of)
            except ValidationError:
                skipped += 1  # 不符合契約(如 ETF 五碼代號)的持倉不能拖垮整批。
                continue
            if snapshot is not None:
                snapshots.append(snapshot)
        message = f"skipped={skipped}" if skipped else None
        return SourceCollectionResult(
            self.name, snapshots, "captured" if snapshots else "no_output", message
        )

    def _normalize(self, document: dict, prices: Mapping[str, float], as_of: date) -> ResearchSignalSnapshot | None:
        price = prices.get(document["symbol"])
        if not isinstance(price, (int, float)) or price <= 0:
            return None
        direction = _DIRECTIONS[document["verdict"]]
        # 注意:pnl_pct 只放進 source_payload、不進 content hash —— snapshot_key 必須保持
        # 跨重跑穩定(append-only 冪等靠 uq_snapshot_key 去重)。改動 evaluation_enabled 規則
        # 不該改變「這是哪一筆訊號」的身份,所以身份(content)不變、只改計入門檻。
        pnl_pct = document.get("pnl_pct")
        content = {
            "document_id": str(document.get("_id", "")),
            "verdict": document["verdict"],
            "tally": document.get("tally") or {},
        }
        content_hash = hashlib.sha256(
            json.dumps(content, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        source_event_id = f"mongo:{content['document_id']}:sha256:{content_hash}"
        updated_at = document.get("updated_at")
        available_at = (
            as_taipei_aware(updated_at)
            if isinstance(updated_at, datetime)
            else datetime.combine(as_of, time.min, tzinfo=TAIPEI)
        )
        return ResearchSignalSnapshot(
            snapshot_key=build_snapshot_key(
                source=self.name,
                source_event_id=source_event_id,
                symbol=document["symbol"],
                analysis_date=as_of,
                signal_kind="position_risk",
                direction=direction,
                rule_version=self.rule_version,
            ),
            source=self.name,
            source_event_id=source_event_id,
            symbol=document["symbol"],
            analysis_date=as_of,
            available_at=available_at,
            captured_at=datetime.now(UTC),
            signal_kind="position_risk",
            direction=direction,
            # RISK_REDUCE 且帳面虧損已低於門檻才算真減碼(計入命中率);獲利/輕虧的減碼
            # 記成方向但 evaluation_enabled=False(存檔不計入),濾掉 12-12 拆解的假減碼。
            evaluation_enabled=(direction is SignalDirection.RISK_REDUCE)
            and is_evaluable_risk_reduce(pnl_pct),
            rule_version=self.rule_version,
            price_at_signal=float(price),
            source_payload={
                "verdict": document["verdict"],
                "tally": content["tally"],
                "rules": document.get("rules"),
                "pnl_pct": pnl_pct,
            },
            benchmark_profile="market_equal_weight_liquid_tw_v1",
        )
