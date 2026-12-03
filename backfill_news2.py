"""Backfill news_sentiment snapshots across the full historical window (in-process).

Imports the existing capture CLI's capture_day() and the NewsSentimentSource,
looping over every date that has news_sentiment docs. Same code path the daily
scheduler uses; idempotent via unique snapshot_key.
"""
import sys
from datetime import datetime

PROJECT_ROOT = "/home/mdsadmin/Stock/tw-stock-analysis"
sys.path.insert(0, PROJECT_ROOT)

from src.config import get_db, RESULTS_DIR
from src.research_signal_ledger.repository import ResearchSignalLedgerRepository
from src.research_signal_ledger.sources import build_default_sources
from scripts.capture_research_signals import capture_day

db = get_db()
dates = sorted(db["news_sentiment"].distinct("date"))
print(f"backfilling {len(dates)} dates: {dates[0].date()} .. {dates[-1].date()}", flush=True)

repository = ResearchSignalLedgerRepository(db)
sources = build_default_sources(db, RESULTS_DIR)
news = [s for s in sources if s.name == "news_sentiment"]
assert len(news) == 1, "news_sentiment source must be present exactly once"
news = news[0]

total_captured = 0
for d in dates:
    day = d.date() if isinstance(d, datetime) else d
    results = capture_day(db, repository, [news], day, dry_run=False)
    for r in results:
        if r.source == "news_sentiment":
            total_captured += len(r.snapshots)
            print(f"  {day} status={r.status} would_snapshots={len(r.snapshots)} msg={r.message}", flush=True)

n = db["research_signal_snapshots"].count_documents({"source": "news_sentiment"})
print(f"\nnews_sentiment snapshots now in ledger: {n}  (this-run sum: {total_captured})")
