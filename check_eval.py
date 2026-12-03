import sys
PROJECT_ROOT = "/home/mdsadmin/Stock/tw-stock-analysis"
sys.path.insert(0, PROJECT_ROOT)
from src.config import get_db
db = get_db()
ns = db["research_signal_snapshots"]
n = ns.count_documents({"source": "news_sentiment"})
w = ns.count_documents({"source": "news_sentiment", "outcome_5": {"$ne": None}})
print(f"news total={n} with_outcome_5={w}")
# sample one to see outcome fields
doc = ns.find_one({"source": "news_sentiment", "outcome_5": {"$ne": None}})
if doc:
    print("sample evaluated doc fields:")
    for k in ("snapshot_key", "symbol", "analysis_date", "news_score",
              "outcome_5", "outcome_10", "outcome_20"):
        if k in doc:
            v = doc[k]
            print(f"  {k} = {v if not isinstance(v, dict) else {kk: vv for kk, vv in list(v.items())[:6]}}")
