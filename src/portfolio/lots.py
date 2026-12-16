#!/usr/bin/env python3
"""持倉分批(lot/tranche)資料層。

同股多次買進 → 每筆一個 doc 存 portfolio_lots(含買進日/價/股數)。
portfolio_positions(Phase2 風控在用的單一真相)由 lots **自動彙總**寫回,
所以 daily_alert_check / risk_deliberation 完全不用改。

集合 portfolio_lots 欄位:
  symbol, buy_date(datetime|None), shares(int), price(float),
  category, portfolio, note, created_at,
  kind, from_system,
  sell_date(datetime|None), sell_price(float|None)

賣出**不刪列**,只填 sell_date/sell_price(ADR-0014)。已賣出的 lot 不計入
portfolio_positions,但永久留在 portfolio_lots 供事後表現對照 —— 刪列會造成
存活者偏誤,而且是看不出來的那種:剩下的每一筆數字都還是對的。
部分賣出的記法:拆成兩列(賣掉的那列填賣出,留著的那列不填)。
"""
from datetime import datetime

from bson.decimal128 import Decimal128

from src.config import get_db
from src.domain.collections import (
    COLL_PORTFOLIO_LOTS,
    COLL_PORTFOLIO_POSITIONS,
    COLL_STOCK_PRICE,
)

CATS = ["波段", "債券ETF", "長期存股", "零成本", "零股"]
NO_STOP_CATS = {"債券ETF", "長期存股", "零成本", "零股"}


def db_conn():
    return get_db()


def _f(v):
    if isinstance(v, Decimal128):
        return float(v.to_decimal())
    return float(v) if isinstance(v, (int, float)) else None


# ---------- 彙總:lots → portfolio_positions ----------
def recompute_position(db, sym):
    """把某代號所有 lot 彙總,寫回 portfolio_positions(無 lot 則刪該部位)。"""
    # 已賣出的 lot 留在表裡(事後表現對照要用),但**不算持倉**。
    # 漏了這個過濾,賣掉的股數會繼續出現在風控頁與每日警示裡。
    lots = [l for l in db[COLL_PORTFOLIO_LOTS].find({"symbol": sym})
            if not l.get("sell_date")]
    if not lots:
        db[COLL_PORTFOLIO_POSITIONS].delete_one({"symbol": sym})
        return None
    tot_sh = sum(int(_f(l.get("shares")) or 0) for l in lots)
    tot_cost = sum((_f(l.get("shares")) or 0) * (_f(l.get("price")) or 0) for l in lots)
    avg = (tot_cost / tot_sh) if tot_sh else 0.0
    cats = [l.get("category") for l in lots if l.get("category")]
    cat = max(set(cats), key=cats.count) if cats else "波段"   # 取最常見分類
    doc = {
        "symbol": sym, "shares": int(tot_sh), "avg_cost": round(avg, 4),
        "total_cost": round(tot_cost, 2), "category": cat,
        "no_stop_loss": cat in NO_STOP_CATS, "long_hold": cat == "長期存股",
        "portfolio": "main", "updated_at": datetime.now(),
    }
    db[COLL_PORTFOLIO_POSITIONS].update_one({"symbol": sym}, {"$set": doc}, upsert=True)
    return doc


def recompute_all(db):
    syms = set(db[COLL_PORTFOLIO_LOTS].distinct("symbol"))
    for s in syms:
        recompute_position(db, s)
    # 刪掉已無 lot 的殘留部位
    for s in set(db[COLL_PORTFOLIO_POSITIONS].distinct("symbol")) - syms:
        db[COLL_PORTFOLIO_POSITIONS].delete_one({"symbol": s})
    return len(syms)


# ---------- migration:從既有 positions 種一批 lot ----------
def seed_lots_from_positions(db, force=False):
    """既有 portfolio_positions 每檔轉一個 lot(買進日未知,待使用者補)。"""
    if not force and db[COLL_PORTFOLIO_LOTS].count_documents({}) > 0:
        return 0
    n = 0
    for d in db[COLL_PORTFOLIO_POSITIONS].find({}):
        db[COLL_PORTFOLIO_LOTS].insert_one({
            "symbol": d["symbol"], "buy_date": None,
            "shares": int(_f(d.get("shares")) or 0),
            "price": _f(d.get("avg_cost")) or 0.0,
            "category": d.get("category") or "波段",
            "portfolio": d.get("portfolio", "main"),
            "note": "自既有持倉轉入(買進日未知,請補)",
            "created_at": datetime.now(),
        })
        n += 1
    return n


# ---------- 讀 lots 供編輯 ----------
def list_lots(db):
    out = []
    for l in db[COLL_PORTFOLIO_LOTS].find({}).sort([("symbol", 1), ("buy_date", 1)]):
        bd = l.get("buy_date")
        out.append({
            "id": str(l["_id"]),
            "symbol": l.get("symbol", ""),
            "buy_date": bd,
            "shares": int(_f(l.get("shares")) or 0),
            "price": _f(l.get("price")) or 0.0,
            "category": l.get("category") or "波段",
            # kind / from_system 必須一併帶出 —— 本函式是白名單投影,
            # 漏帶等於欄位在 UI 上永遠是預設值,而寫入端與 DB 都正確,極難察覺。
            # 2026-08-16 實測踩過:DB 裡 17 筆都是 opening_balance,
            # 網頁上的「期初持倉」卻全部沒勾。
            "kind": l.get("kind") or "trade",
            "from_system": l.get("from_system"),
            "sell_date": l.get("sell_date"),
            "sell_price": _f(l.get("sell_price")),
            "note": l.get("note") or "",
        })
    return out


def replace_lots(db, lots):
    """整批取代 portfolio_lots(小資料集,全刪重寫最單純),再彙總 positions。
    lots: list of dict(symbol, buy_date(datetime|None), shares, price, category, note)。"""
    clean = []
    for l in lots:
        sym = str(l.get("symbol") or "").strip()
        sh = int(_f(l.get("shares")) or 0)
        if not sym or sh <= 0:
            continue
        clean.append({
            "symbol": sym,
            "buy_date": l.get("buy_date"),
            "shares": sh,
            "price": _f(l.get("price")) or 0.0,
            "category": l.get("category") or "波段",
            "portfolio": "main",
            # kind:這一筆部位反映了**誰的判斷**（ADR-0020,2026-08-17 擴為三態）。
            #   trade            —— 我做的買進決策,from_system 才有意義
            #   opening_balance  —— 系統開始記錄之前就持有,反映系統存在前的我
            #   allocation       —— 公司配股/員工認股/配息再投資等,**沒有人的判斷**
            # allocation 必須與 trade 分開:它的報酬與選股能力無關,
            # 混進「自己找的」那組會污染 ADR-0014 輔助判準的對照基準。
            # 為什麼不用 from_system 的三態表達:那會讓「不適用」與「還沒填」都是 None,
            # 而 ADR-0002 的精神正是「無資料」必須與「已判定」區分開。
            "kind": l.get("kind") or "trade",
            # from_system:這筆是不是因系統建議而買（ADR-0014 的輔助判準）。
            # 只對 kind=trade 有意義;opening_balance 一律 None。
            # from_system 只對 trade 有意義;opening_balance 與 allocation 一律 None
            "from_system": (bool(l.get("from_system"))
                            if (l.get("kind") or "trade") == "trade" else None),
            # 賣出:填了 sell_date 這筆就算了結,不再計入持倉。
            # sell_price 沒有 sell_date 是無意義的,一律丟棄,避免半填狀態
            # 被下游當成「已賣出」或「還持有」各解讀一次。
            "sell_date": l.get("sell_date"),
            "sell_price": (_f(l.get("sell_price")) if l.get("sell_date") else None),
            "note": str(l.get("note") or ""),
            "created_at": datetime.now(),
        })
    db[COLL_PORTFOLIO_LOTS].delete_many({})
    if clean:
        db[COLL_PORTFOLIO_LOTS].insert_many(clean)
    recompute_all(db)
    return len(clean)


def add_lot(db, symbol, shares, price, buy_date, category="波段",
            kind="trade", from_system=False, note="", portfolio="main"):
    """追加**單筆** lot 並只重算該代號部位 —— 供「一鍵跟買」等單筆入口用。

    為什麼獨立於 replace_lots:replace_lots 是 delete_many({}) 全刪重寫,
    適合風控頁「整表編輯後存檔」;但 picks 頁只新增一筆,若也走全刪重寫,
    會把使用者在風控頁手填的備註/取得方式等欄位(未進 picks 表單的欄位)
    整個丟掉。append 式只加一列、只 recompute 該代號,不碰其他筆。

    from_system 預設由呼叫端決定:跟買系統推薦傳 True(ADR-0014 輔助判準
    (c) 的「照做」樣本就靠它),純手動買進傳 False。kind=trade 以外一律 None。
    """
    sym = str(symbol or "").strip()
    sh = int(_f(shares) or 0)
    if not sym:
        raise ValueError("代號不能為空")
    if sh <= 0:
        raise ValueError(f"股數需 > 0（收到 {sh}）")
    doc = {
        "symbol": sym,
        "buy_date": buy_date,
        "shares": sh,
        "price": _f(price) or 0.0,
        "category": category or "波段",
        "portfolio": portfolio or "main",
        "kind": kind or "trade",
        # 與 replace_lots 同語意:from_system 只對 trade 有意義
        "from_system": (bool(from_system) if (kind or "trade") == "trade" else None),
        "sell_date": None,
        "sell_price": None,
        "note": str(note or ""),
        "created_at": datetime.now(),
    }
    db[COLL_PORTFOLIO_LOTS].insert_one(doc)
    recompute_position(db, sym)      # 只重算這支,不碰其他
    return doc


# ---------- 實倉回放:用 adj_close 畫組合報酬 vs 大盤 ----------
def _fix_splits(s):
    """即時修正『未還原的分割/減資跳空』。

    後復權價本該連續(除權息已由 adjustment_factor 處理)。若相鄰交易日出現
    腰斬級跳空(比例 <0.55 或 >1.8,遠超台股 ±10% 日限),代表分割/減資未被
    係數處理(資料源需付費,見 build_adjustment_factors 只讀 dividend_detail)。
    以最新值為基準,把跳空之前的值乘上比例使其連續(後復權語意)。
    """
    v = list(s.values)
    n = len(v)
    if n < 2:
        return s
    factor = [1.0] * n
    cum = 1.0
    for i in range(n - 1, 0, -1):
        factor[i] = cum
        prev = v[i - 1]
        r = (v[i] / prev) if prev else 1.0
        if r < 0.55 or r > 1.8:          # 未還原的分割/減資跳空
            cum *= r
    factor[0] = cum
    import pandas as pd
    return pd.Series([v[i] * factor[i] for i in range(n)], index=s.index)


def _adj_series(db, sym, start):
    import pandas as pd
    cur = db[COLL_STOCK_PRICE].find(
        {"symbol": sym, "date": {"$gte": start}},
        {"_id": 0, "date": 1, "adj_close": 1, "close": 1}
    ).sort("date", 1)
    data = {}
    for r in cur:
        p = _f(r.get("adj_close")) or _f(r.get("close"))
        if p:
            data[r["date"]] = p
    if not data:
        return None
    return _fix_splits(pd.Series(data).sort_index())


def _freeze_after(ratio, cut):
    """把 cut 之後的值全部凍結為 cut 當日的值(部位已了結 → 轉現金)。"""
    upto = ratio[ratio.index <= cut]
    if upto.empty:
        return ratio
    return ratio.where(ratio.index <= cut, upto.iloc[-1])


def equity_replay(db, benchmark="0050"):
    """從各批實際進場日,用還原價畫『持倉市值 vs 同資金買0050 vs 投入成本』。
    回傳 DataFrame(index=日期),或 None(無可用 lot)。"""
    import pandas as pd
    lots = [l for l in db[COLL_PORTFOLIO_LOTS].find({}) if l.get("buy_date")]
    if not lots:
        return None
    start = min(l["buy_date"] for l in lots)
    bench = _adj_series(db, benchmark, start)
    if bench is None or bench.empty:
        return None
    idx = bench.index                       # 以 0050 交易日為共用日曆
    port = pd.Series(0.0, index=idx)
    bnch = pd.Series(0.0, index=idx)
    cost = pd.Series(0.0, index=idx)
    used = 0
    for l in lots:
        bd = l["buy_date"]
        sh = _f(l.get("shares")) or 0
        pr = _f(l.get("price")) or 0
        invested = sh * pr
        if invested <= 0:
            continue
        s = _adj_series(db, l["symbol"], bd)
        if s is None or s.empty:
            continue
        s = s.reindex(idx).ffill()
        after = s[s.index >= bd].dropna()
        b_after = bench[bench.index >= bd].dropna()
        if after.empty or b_after.empty:
            continue
        base, bbase = after.iloc[0], b_after.iloc[0]
        mask = idx >= bd
        p_ratio = (s / base).fillna(1.0)
        b_ratio = (bench / bbase).fillna(1.0)
        sd = l.get("sell_date")
        if sd is not None:
            # 已賣出 → 出場後兩條線都凍結(賣了股票,對照組的 0050 也該同時賣掉,
            # 否則等於拿「已了結的部位」跟「還在跑的大盤」比,對照組會被灌水)。
            # 凍結值取**還原價**在賣出日的水準,不用使用者填的 sell_price ——
            # 後者是原始價,與 adj_close 基準不同,混用會失真。
            p_ratio = _freeze_after(p_ratio, sd)
            b_ratio = _freeze_after(b_ratio, sd)
        port.loc[mask] = port.loc[mask] + invested * p_ratio[mask]
        bnch.loc[mask] = bnch.loc[mask] + invested * b_ratio[mask]
        cost.loc[mask] = cost.loc[mask] + invested
        used += 1
    if used == 0:
        return None
    df = pd.DataFrame({"持倉市值": port, "同資金買0050": bnch, "投入成本": cost})
    return df[df["投入成本"] > 0]


def strategy_replay(db, stop_loss=None, take_profit=None, trailing=None,
                    max_days=None, benchmark="0050"):
    """以各批**真實進場點**為基礎,套用可調出場規則做互動式回測。

    規則(擇最早觸發者出場,出場後該筆轉現金、報酬凍結):
      stop_loss   現價 <= 進場價×(1-sl)      例 0.08
      take_profit 現價 >= 進場價×(1+tp)
      trailing    現價 <= 進場後最高×(1-tr)   移動停損
      max_days    持有天數 >= N

    回傳 (equity_df, trades):
      equity_df: index=日期, 欄=[策略市值, 買抱市值, 同資金買0050, 投入成本]
      trades:    每筆 dict(symbol,name?,buy_date,buy_price,shares,exit_date,exit_price,reason,ret_pct)
    """
    import pandas as pd
    rows = [l for l in db[COLL_PORTFOLIO_LOTS].find({}) if l.get("buy_date")]
    if not rows:
        return None, []
    start = min(l["buy_date"] for l in rows)
    bench = _adj_series(db, benchmark, start)
    if bench is None or bench.empty:
        return None, []
    idx = bench.index
    strat = pd.Series(0.0, index=idx)
    hold = pd.Series(0.0, index=idx)
    bnch = pd.Series(0.0, index=idx)
    cost = pd.Series(0.0, index=idx)
    trades = []
    used = 0
    for l in rows:
        bd = l["buy_date"]
        sh = _f(l.get("shares")) or 0
        pr = _f(l.get("price")) or 0
        invested = sh * pr
        if invested <= 0:
            continue
        s = _adj_series(db, l["symbol"], bd)
        if s is None or s.empty:
            continue
        s = s.reindex(idx).ffill()
        after = s[s.index >= bd].dropna()
        b_after = bench[bench.index >= bd].dropna()
        if after.empty or b_after.empty:
            continue
        entry = after.iloc[0]
        bbase = b_after.iloc[0]
        # 真實賣出是既成事實,規則只能在它**之前**觸發,不能蓋過它。
        # 不截斷的話,已賣出的部位會被假設性規則一路模擬到今天。
        sd = l.get("sell_date")
        if sd is not None:
            after = after[after.index <= sd]
            if after.empty:
                continue
        # 逐日套用出場規則
        peak = entry
        ex_dt, ex_px, reason = (after.index[-1], after.iloc[-1],
                                "實際賣出" if sd is not None else "續持")
        for dt, px in after.items():
            peak = max(peak, px)
            if stop_loss and px <= entry * (1 - stop_loss):
                ex_dt, ex_px, reason = dt, entry * (1 - stop_loss), "停損"
                break
            if take_profit and px >= entry * (1 + take_profit):
                ex_dt, ex_px, reason = dt, entry * (1 + take_profit), "停利"
                break
            if trailing and px <= peak * (1 - trailing):
                ex_dt, ex_px, reason = dt, px, "移動停損"
                break
            if max_days and (dt - bd).days >= max_days:
                ex_dt, ex_px, reason = dt, px, "到期"
                break
        ret = (ex_px / entry - 1)
        # 曲線:進場~出場走市值,出場後凍結為現金(=進場資金×(1+報酬))
        mask_hold = idx >= bd
        held_val = invested * (s / entry)                    # 買抱:全程持有
        strat_val = pd.Series(0.0, index=idx)
        live = (idx >= bd) & (idx <= ex_dt)
        after_ex = idx > ex_dt
        strat_val[live] = invested * (s[live] / entry)
        strat_val[after_ex] = invested * (1 + ret)           # 出場後凍結
        strat = strat.add(strat_val.where(mask_hold, 0.0), fill_value=0)
        hold = hold.add(held_val.where(mask_hold, 0.0).fillna(0.0), fill_value=0)
        bnch.loc[mask_hold] = bnch.loc[mask_hold] + invested * (bench[mask_hold] / bbase).fillna(1.0)
        cost.loc[mask_hold] = cost.loc[mask_hold] + invested
        trades.append({
            "symbol": l["symbol"], "buy_date": bd, "buy_price": round(pr, 2),
            "shares": int(sh), "exit_date": ex_dt, "exit_price": round(float(ex_px), 2),
            "reason": reason, "ret_pct": round(ret * 100, 1),
        })
        used += 1
    if used == 0:
        return None, []
    eq = pd.DataFrame({"策略市值": strat, "買抱市值": hold,
                       "同資金買0050": bnch, "投入成本": cost})
    eq = eq[eq["投入成本"] > 0]
    return eq, trades
