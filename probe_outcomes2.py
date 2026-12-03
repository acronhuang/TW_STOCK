from src.config import get_db
from src.domain.collections import (
    COLL_RESEARCH_SIGNAL_OUTCOMES,
    COLL_RESEARCH_SIGNAL_SNAPSHOTS,
)

db = get_db()
o = db[COLL_RESEARCH_SIGNAL_OUTCOMES]
print("outcome count:", o.estimated_document_count())
print("distinct outcome snapshot_keys:", len(list(o.distinct("snapshot_key"))))
s = db[COLL_RESEARCH_SIGNAL_SNAPSHOTS]
print("total snapshots:", s.estimated_document_count())
print("evaluation_enabled=True:", s.count_documents({"evaluation_enabled": True}))
hi = o.find_one(sort=[("evaluated_at", -1)], projection={"evaluated_at": 1})
print("latest outcome evaluated_at:", hi.get("evaluated_at") if hi else None)
print("news_sentiment snapshots now:", s.count_documents({"source": "news_sentiment"}))
# price window span for a 20-day horizon
from src.domain.collections import COLL_STOCK_PRICE
sp = db[COLL_STOCK_PRICE]
print("stock_price docs:", sp.estimated_document_count())
