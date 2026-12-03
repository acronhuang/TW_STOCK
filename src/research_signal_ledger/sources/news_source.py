"""新聞情緒分數 → 研究訊號快照（Gap A shadow source）。

把 `news_sentiment`（每日每檔 Google News 標題的有號情緒分數 −100…+100）正規化為
append-only 帳本快照，讓既有的 evaluator 用同一套成本/基準去驗證「新聞分數是否真的
區分 hit/miss」。只發 long（score ≥ +T）與 risk_reduce（score ≤ −T），不發
hold/observe——有號分數沒有明確的 dead-band 映射到中性方向，寧可漏記。

設計見 docs/designs/2026-11-28-news-sentiment-shadow-sdd.md。
"""

import hashlib
import json
import re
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

# Symbol 型別只收四碼個股；ETF/債券（如 00679B 含字母）直接排除。
_STOCK_ID = re.compile(r"^\d{4}$")


class NewsSentimentSource:
    name = "news_sentiment"
    rule_version = "news_sentiment_shadow_v1"

    def __init__(self, database, price_lookup: PriceLookup, threshold: float = 20.0):
        self.collection = database["news_sentiment"]
        self.price_lookup = price_lookup
        self.threshold = threshold

    def collect(self, as_of: date) -> SourceCollectionResult:
        start = datetime.combine(as_of, time.min)
        query = {"date": {"$gte": start, "$lt": start + timedelta(days=1)}}
        documents = [
            document
            for document in self.collection.find(query)
            if isinstance(document.get("stock_id"), str)
            and _STOCK_ID.match(document["stock_id"])
            and isinstance(document.get("score"), (int, float))
            and abs(document["score"]) >= self.threshold
        ]
        if not documents:
            return SourceCollectionResult(self.name, [], "no_output")
        prices = self.price_lookup([document["stock_id"] for document in documents], as_of)
        snapshots = []
        skipped = 0
        for document in documents:
            try:
                snapshot = self._normalize(document, prices, as_of)
            except ValidationError:
                skipped += 1  # 不符合契約的筆數不能拖垮整批。
                continue
            if snapshot is None:
                skipped += 1  # 缺當日收盤價（停牌/資料缺口）——寧可漏記。
            else:
                snapshots.append(snapshot)
        message = f"skipped={skipped}" if skipped else None
        return SourceCollectionResult(
            self.name, snapshots, "captured" if snapshots else "no_output", message
        )

    def _normalize(
        self, document: dict, prices: Mapping[str, float], as_of: date
    ) -> ResearchSignalSnapshot | None:
        price = prices.get(document["stock_id"])
        if not isinstance(price, (int, float)) or price <= 0:
            return None
        score = float(document["score"])
        direction = (
            SignalDirection.LONG
            if score >= self.threshold
            else SignalDirection.RISK_REDUCE
        )
        # content hash 只取「穩定」欄位：標題集、數量、分數、標籤。標題排序讓同一組
        # 標題無論入庫順序都得到同一 key → 冪等；標題真的換了才產生新快照。
        content = {
            "count": document.get("count"),
            "label": document.get("label"),
            "score": document.get("score"),
            "titles": sorted(document.get("titles") or []),
        }
        content_hash = hashlib.sha256(
            json.dumps(content, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        source_event_id = f"news:{document['stock_id']}:{as_of.strftime('%Y%m%d')}:sha256:{content_hash}"
        updated_at = document.get("updated_at")
        # 分數是 updated_at 那一刻由標題算出的，用它當可用時間：進場落在次一交易日，無同日前瞻。
        available_at = (
            as_taipei_aware(updated_at)
            if isinstance(updated_at, datetime)
            else datetime.combine(as_of, time(9, 0), tzinfo=TAIPEI)
        )
        return ResearchSignalSnapshot(
            snapshot_key=build_snapshot_key(
                source=self.name,
                source_event_id=source_event_id,
                symbol=document["stock_id"],
                analysis_date=as_of,
                signal_kind="news_sentiment",
                direction=direction,
                rule_version=self.rule_version,
            ),
            source=self.name,
            source_event_id=source_event_id,
            symbol=document["stock_id"],
            analysis_date=as_of,
            available_at=available_at,
            captured_at=datetime.now(UTC),
            signal_kind="news_sentiment",
            direction=direction,
            evaluation_enabled=True,
            news_score=score,
            rule_version=self.rule_version,
            price_at_signal=float(price),
            source_payload={
                "name": document.get("name"),
                "count": document.get("count"),
                "positive": document.get("positive"),
                "negative": document.get("negative"),
                "neutral": document.get("neutral"),
                "label": document.get("label"),
            },
            benchmark_profile="market_equal_weight_liquid_tw_v1",
        )
