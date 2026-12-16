#!/usr/bin/env python3
"""每日選股推薦頁面：4 大選股法(因子/蔡森/謝富旭/北大) + 多策略交叉推薦。
資料來源：results/daily_picks/picks_*.json（daily_recommendations.py 每日 17:30 產生）。"""
import glob
import json
import os

import pandas as pd
import streamlit as st

PICKS_DIR = "/home/mdsadmin/Stock/tw-stock-analysis/results/daily_picks"


def _files_by_date():
    """{YYYY-MM-DD: 最新一份該日檔案}，日期新→舊。"""
    out = {}
    for f in sorted(glob.glob(f"{PICKS_DIR}/picks_*.json")):
        base = os.path.basename(f)          # picks_20260710_012453.json
        ymd = base.split("_")[1]
        d = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        out[d] = f                          # 後者覆蓋，保留當日最新
    return dict(sorted(out.items(), reverse=True))


def _df(rows, cols):
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    keep = [c for c in cols if c in df.columns]
    return df[keep].rename(columns=cols)


def _follow_buy_form(sym, pick_date, info):
    """📌 一鍵跟買:買進當日推薦的檔 → 直接入 portfolio_lots。

    存在的理由:ADR-0014 輔助判準 (c)「照做系統 vs 自己找的」需要樣本,
    而樣本要靠**低摩擦路徑**累積 —— 買完自己再回風控頁勾「來自系統建議」
    的人太少,判準就永遠算不出來。此處預填:
      - 買進日 = 推薦日(選單上的 sel,即這批推薦的產出日)
      - 價格 = 該日收盤價(從 pick 資料取,取不到再問手動輸入)
      - from_system = True、kind = trade
    股數必填、可改;分類的預設是波段。
    寫入走 lots.add_lot(append 單筆),不碰其他持倉。
    """
    from datetime import datetime

    # 推薦資料若帶 price 就預填(各法輸出結構不同,逐鍵找)
    hint_px = None
    for det in (info.get("details") or {}).values():
        v = det.get("price")
        if v is not None:
            try:
                hint_px = float(v)
            except (TypeError, ValueError):
                pass
            if hint_px:
                break

    with st.expander("📌 我買了這檔(一鍵入持倉)"):
        try:
            bd = datetime.strptime(pick_date, "%Y-%m-%d")
        except ValueError:
            bd = datetime.now()
        row = st.columns([1, 1, 1, 2])
        shares = row[0].number_input("股數", min_value=1, step=100, value=100)
        price = row[1].number_input("成交價", min_value=0.0, step=1.0,
                                    value=round(hint_px, 2) if hint_px else 0.0,
                                    help="預填推薦日收盤價,可改成實際成交價")
        cat = row[2].selectbox("分類", ["波段", "債券ETF", "長期存股", "零成本", "零股"])
        note = row[3].text_input("備註", value="")
        if st.button(f"✔️ 入帳 {sym}", key=f"fb_{sym}_{pick_date}"):
            if shares < 1:
                st.error("股數需 ≥ 1")
            elif not price or price <= 0:
                st.error("成交價需 > 0")
            else:
                import sys
                from pathlib import Path
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
                from src.portfolio import lots as _L
                doc = _L.add_lot(_L.db_conn(), sym, int(shares), price, bd,
                                 category=cat, kind="trade",
                                 from_system=True,
                                 note=f"{note}（一鍵跟買 {pick_date} 推薦）".strip())
                st.success(f"已入帳 {sym} ×{int(shares)} @{doc['price']} — "
                           f"標記「來自系統建議」,會計入「照做 vs 自己找的」統計。"
                           f"（風控頁可再調整股數/價格/分類）")
                st.rerun()


def show():
    st.title("🏛️ 每日選股推薦")
    st.caption("4 大選股法整合：因子排行 · 蔡森型態 · 謝富旭存股 · 北大風控 → 交叉比對")

    fmap = _files_by_date()
    if not fmap:
        st.warning("尚無選股結果。daily_recommendations.py 每日 17:30 產生於 results/daily_picks/。")
        return

    sel = st.selectbox("日期", list(fmap.keys()))
    data = json.load(open(fmap[sel], encoding="utf-8"))

    # ── 市場週期（北大法則）──
    pku = (data.get("pku") or {}).get("cycle") or {}
    if pku:
        st.info(f"📅 **市場週期**：{pku.get('description', '')}　"
                f"建議持股水位 **{pku.get('suggested_position', '-')}**")

    # ── 🏆 多策略共同推薦 ──
    st.subheader("🏆 多策略共同推薦")
    cr = data.get("cross_reference") or []
    if not cr:
        st.write("今日無多策略共同確認的標的。")
    else:
        for sym, info in cr:
            srcs = "、".join(info.get("sources", []))
            with st.container(border=True):
                st.markdown(f"### {sym} {info.get('name', '')}　`{srcs}` 同時選中")
                cols = st.columns(len(info.get("details", {})) or 1)
                for c, (method, det) in zip(cols, info.get("details", {}).items()):
                    with c:
                        st.caption(det.get("source", method))
                        for k, label in [("price", "股價"), ("pe", "本益比"), ("upside", "上漲空間%"),
                                         ("dy", "殖利率%"), ("fs_grade", "財報"), ("pattern", "型態"),
                                         ("tf", "週期"), ("pat_score", "型態分"), ("debt_ratio", "負債率"),
                                         ("payout_years", "連配年")]:
                            if det.get(k) is not None:
                                st.write(f"{label}：{det[k]}")
                _follow_buy_form(sym, sel, info)

    st.markdown("---")

    # ── 三法各自清單 ──
    t1, t2, t3 = st.tabs([
        f"📊 因子排行 ({len(data.get('factor') or [])})",
        f"📈 蔡森型態 ({len(data.get('senvision') or [])})",
        f"💎 謝富旭存股 ({len(data.get('hsieh') or [])})",
    ])
    with t1:
        st.caption("綜合評分≥70、有上漲空間、財報健康的因子強勢股")
        st.dataframe(_df(data.get("factor"), {
            "sym": "代號", "name": "名稱", "price": "股價", "pe": "本益比",
            "upside": "上漲空間%", "dy": "殖利率%", "sharpe": "夏普", "fs_grade": "財報"}),
            width="stretch", hide_index=True)
    with t2:
        st.caption("技術型態突破（W底、頸線突破等），依型態分排序")
        st.dataframe(_df(data.get("senvision"), {
            "sym": "代號", "name": "名稱", "price": "股價", "pattern": "型態",
            "tf": "週期", "pat_score": "型態分", "vp_state": "量價", "sharpe": "夏普"}),
            width="stretch", hide_index=True)
    with t3:
        st.caption("深度價值存股：高殖利率、低負債、獲利穩定、連續配息")
        st.dataframe(_df(data.get("hsieh"), {
            "sym": "代號", "name": "名稱", "price": "股價", "dy": "殖利率%",
            "debt_ratio": "負債率", "current_ratio": "流動比", "payout_years": "連配年"}),
            width="stretch", hide_index=True)
