from pathlib import Path
p = Path("/home/mdsadmin/Stock/tw-stock-analysis/src/research_signal_ledger/sources/__init__.py")
s = p.read_text()
before = s

if "NewsSentimentSource" in s:
    print("already wired; skipping")
else:
    imp_anchor = "from src.research_signal_ledger.sources.on_demand import OnDemandSource\n"
    imp_add = imp_anchor + "from src.research_signal_ledger.sources.news_source import NewsSentimentSource\n"
    assert imp_anchor in s, "import anchor not found"
    s = s.replace(imp_anchor, imp_add, 1)

    list_anchor = "        *build_upstream_sources(results_dir, close_price_lookup),\n        OnDemandSource(),\n"
    list_add = "        *build_upstream_sources(results_dir, close_price_lookup),\n        NewsSentimentSource(database, close_price_lookup),\n        OnDemandSource(),\n"
    assert list_anchor in s, "list anchor not found"
    s = s.replace(list_anchor, list_add, 1)

    p.write_text(s)
    print("wired NewsSentimentSource into build_default_sources")
    # show the result
    for line in s.splitlines():
        if "news_source" in line or "NewsSentimentSource" in line:
            print("  ", line)
