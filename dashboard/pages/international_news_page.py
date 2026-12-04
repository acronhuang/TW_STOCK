#!/usr/bin/env python3
"""國際新聞主題情緒:fed/china/japan/oil/us_tw 主題 → Google News RSS → 詞表打分 → 影響分析 prompt。

由 tw-quant(2026-12-04 併回)的 dashboard/app.py 新聞區塊演化而來:
- 保留:主題詞表、build_prompt 四節分析框架
- 改用:stock 的 SentimentAnalyzer._score_text 詞表打分(比 tw-quant 自訂小詞表更完整)
- RSS 解析沿用 stock 慣例:regex 抽 <item>,不進 XML parser → 避開 XXE/billion-laughs
"""
import re
import sys
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import streamlit as st

project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from src.sentiment.analyzer import SentimentAnalyzer  # noqa: E402

TOPICS = {
    "全部": "all",
    "Fed/利率": "fed",
    "中國": "china",
    "日本/日圓": "japan",
    "原油/OPEC": "oil",
    "美台/晶片": "us_tw",
}
QUERIES = {
    "fed": "Fed rate cut rate hike",
    "china": "China A-share economy",
    "japan": "yen BOJ Japan",
    "oil": "crude oil OPEC",
    "us_tw": "US Taiwan chip export",
}

_analyzer = SentimentAnalyzer()  # 只用其詞表打分,不觸 DB 連線


def _fetch_rss(query: str, max_items: int = 10) -> list[dict]:
    """Google News RSS → [{title, url, published, source}]。fail-open:任何錯誤回空。
    regex 抽 <item> 內的欄位,不進 XML parser(避開 XXE/billion-laughs)。"""
    import requests
    url = (f"https://news.google.com/rss/search?q={quote(query)}"
           f"&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
    try:
        r = requests.get(url, timeout=8,
                         headers={"User-Agent": "Mozilla/5.0 (X11; Linux) Chrome/120"})
        if r.status_code in (429, 403):
            return []
        r.raise_for_status()
    except Exception:
        return []
    out = []
    for it in re.findall(r"<item>(.*?)</item>", r.text, re.DOTALL):
        def _tag(name):
            m = re.search(rf"<{name}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{name}>", it, re.DOTALL)
            return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        title = _tag("title")
        if not title:
            continue
        out.append({
            "title": title,
            "url": _tag("link"),
            "published": _tag("pubDate"),
            "source": _tag("source"),
        })
        if len(out) >= max_items:
            break
    return out


def build_prompt(rows: list[dict], target: str = "TW market overall") -> str:
    lines = [
        f"- [{r.get('topic','')}] {r.get('title','')} (sentiment: {r.get('sentiment',0):+.2f})"
        for r in rows
    ]
    block = "\n".join(lines) if lines else "(no news)"
    return (
        "You are a TW stock quant analyst.\n"
        f"Recent international news:\n\n{block}\n\n"
        f"Analyze impact on {target}:\n"
        "1. Direction (bullish/bearish/neutral)\n"
        "2. Magnitude (high/medium/low)\n"
        "3. Suggested action (add/hold/reduce)\n"
        "4. Risk notes\n\n"
        "Reply in Traditional Chinese, concise."
    )


def show():
    st.title("🌏 國際新聞主題")
    st.caption("主題詞表 × Google News RSS × 詞表情緒打分;K 線/回測請用「📊 策略研究 → 回測視覺化」。")

    c1, c2 = st.columns([2, 1])
    topic_label = c1.radio("主題", list(TOPICS.keys()), horizontal=True)
    max_items = c2.selectbox("每主題筆數", [5, 10, 20], index=1)
    if st.button("📡 抓取新聞", type="primary", width='stretch'):
        with st.spinner("Fetching Google News RSS..."):
            keys = (list(QUERIES.keys()) if topic_label == "全部" else [TOPICS[topic_label]])
            frames = []
            for k in keys:
                items = _fetch_rss(QUERIES[k], max_items=max_items)
                if not items:
                    continue
                for it in items:
                    it["topic"] = k
                    it["sentiment"] = _analyzer._score_text(it["title"] + " " + it.get("source", ""))
                frames.append(pd.DataFrame(items))
            df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            st.session_state["intl_news"] = df
    df = st.session_state.get("intl_news")

    if df is not None:
        if df.empty:
            st.warning("No news found(可能被限流,稍後再試)")
            return
        overall = df["sentiment"].mean()
        pos = int((df["sentiment"] > 0).sum())
        neg = int((df["sentiment"] < 0).sum())
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("平均情緒", f"{overall:+.2f}", delta=f"{_analyzer._score_to_label(overall)}")
        m2.metric("正面標題", pos)
        m3.metric("負面標題", neg)
        m4.metric("總筆數", len(df))

        show = df.copy()
        show["sentiment"] = show["sentiment"].map(lambda s: round(float(s), 2))
        st.dataframe(show[["topic", "title", "sentiment", "published", "source", "url"]],
                     width='stretch', hide_index=True, height=380)

        with st.expander("🤖 產生 LLM 影響分析 prompt(複製貼到任意模型)"):
            target = st.session_state.get("intl_news_target", "")
            st.code(build_prompt(df.to_dict("records"),
                                 f"TW stock {target}" if target else "TW market overall"),
                    language="text")
