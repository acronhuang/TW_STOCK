from src.config import get_db

db = get_db()
ns = db["news_sentiment"]

# Sample a doc with no filter, show exact types.
doc = ns.find_one()
print("=== sample doc (field : type : value) ===")
for k, v in doc.items():
    sv = repr(v)
    if len(sv) > 90:
        sv = sv[:90] + "..."
    print(f"  {k}: {type(v).__name__}  {sv}")

# date field type
print("=== date field types across a sample ===")
from collections import Counter
types = Counter()
vals = []
for d in ns.find({}, {"date": 1}).limit(5):
    types[type(d.get("date")).__name__] += 1
    vals.append(repr(d.get("date")))
print("types:", dict(types))
print("sample date values:", vals)

# candidate version fields distinct
print("=== version-ish fields distinct ===")
for field in ("method", "version", "model", "score_version", "scoring_version", "api_version", "source", "scorer"):
    try:
        distinct = list(ns.distinct(field))
        if distinct:
            print(f"  {field}: {distinct[:8]}")
    except Exception as e:
        print(f"  {field}: ERR {e}")
