from src.config import get_db

db = get_db()
ns = db["news_sentiment"]

# What fields exist? Sample one doc fully.
doc = ns.find_one({"date": {"$gte": "2026-11-01"}})
print("=== sample doc keys ===")
for k, v in doc.items():
    sv = repr(v)
    if len(sv) > 80:
        sv = sv[:80] + "..."
    print(f"  {k}: {sv}")

# Is there a version/method/model field, and does it vary across days?
print("=== candidate version fields, distinct values across all docs ===")
for field in ("method", "version", "model", "score_version", "scoring_version", "api_version", "source"):
    distinct = list(ns.distinct(field))
    print(f"  {field}: {distinct[:10]}")

# score distribution by month-ish bucket (stability check)
print("=== score |magnitude|>=20 counts per day (trading days) ===")
rows = list(ns.aggregate([
    {"$match": {"score": {"$ne": None}}},
    {"$group": {"_id": "$date", "n": {"$sum": 1}}},
    {"$sort": {"_id": 1}},
]))
for r in rows[:5]:
    print("  first:", r["_id"].date(), r["n"])
print("  ...")
for r in rows[-5:]:
    print("  last:", r["_id"].date(), r["n"])
