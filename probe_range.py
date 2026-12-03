from src.config import get_db

db = get_db()
ns = db["news_sentiment"]
lo = ns.find_one(sort=[("date", 1)], projection={"date": 1})
hi = ns.find_one(sort=[("date", -1)], projection={"date": 1})
print("news_sentiment range:", lo["date"].date(), "->", hi["date"].date())
print("total news docs:", ns.estimated_document_count())
nd = list(ns.aggregate([{"$group": {"_id": "$date"}}, {"$count": "n"}]))["n"]
print("distinct dates:", nd)
print("docs on last day:", ns.count_documents({"date": hi["date"]}))
