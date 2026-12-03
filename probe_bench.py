from src.config import get_db
from src.domain.collections import (
    COLL_RESEARCH_BENCHMARK_SNAPSHOTS,
    COLL_RESEARCH_SIGNAL_SNAPSHOTS,
)

db = get_db()
b = db[COLL_RESEARCH_BENCHMARK_SNAPSHOTS]
print("benchmark count:", b.estimated_document_count())
lo = b.find_one(sort=[("analysis_date", 1)], projection={"analysis_date": 1})
hi = b.find_one(sort=[("analysis_date", -1)], projection={"analysis_date": 1})
if lo:
    print("benchmark range:", lo["analysis_date"], "->", hi["analysis_date"])
# how many benchmark dates in the news window
n = b.count_documents({"analysis_date": {"$gte": "2026-10-11", "$lt": "2026-11-28"}})
print("benchmark dates in 2026-10-11..2026-11-27:", n)
s = db[COLL_RESEARCH_SIGNAL_SNAPSHOTS]
print("existing news_sentiment snapshots:", s.count_documents({"source": "news_sentiment"}))
print("total snapshots by source (top):")
for d in s.aggregate([{"$group": {"_id": "$source", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}]):
    print("  ", d["_id"], d["n"])
