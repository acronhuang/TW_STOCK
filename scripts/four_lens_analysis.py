# -*- coding: utf-8 -*-
"""
四種分析全市場掃描（每日）
==========================
把「總經 / 基本面 / 技術面 / 籌碼面+量化」四種分析一次套到全市場 + 全產業別：

  一、總經面：MacroAnalyzer.market_signal() 的 score（-100~100 → 0~100 正規化），
              全市場同一個分（大環境），並把逐項訊號寫進報告頭。
  二、基本面：ROE / 營業利益率 / 毛利率 / 本益比 / 現金折價率(earnings_yield) /
              負債比率 / 流動比率 / 安全邊際 → 0-100（由 stock_factors 欄位）。
  三、技術面：多頭排列(ma_long_trend/ma_above_long) / RSI / MACD 柱 / 3m 動能 /
              量價背離(vp_divergence) / OBV 斜率 / 量比 → 0-100。
  四、籌碼面+量化：三大法人淨買超 / 外資·投信連買天數 / 融資變化（籌碼集中判定）
              → 0-100。

composite = 四面向可用者均分（缺的面不計入，全缺 → None）。

輸出：
  1. CSV   results/four_lens/four_lens_YYYYMMDD.csv（全市場逐檔四面向分數）
  2. MD    results/four_lens/four_lens_YYYYMMDD.md（總經環境 + 產業四維排名 l1/l2 + 榜單）
  3. 入庫  four_lens_analysis（事件型快照，EXEMPT）

純核心（無 DB）：score_fundamental / score_technical / score_chip / composite /
aggregate_industry —— 單測見 tests/test_four_lens.py。

用法：
    python3 scripts/four_lens_analysis.py
    python3 scripts/four_lens_analysis.py --min-volume 300 --top 20
    python3 scripts/four_lens_analysis.py --no-db        # 只印不寫库
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bson import Decimal128  # noqa: E402
from src.domain.collections import (  # noqa: E402
    COLL_MACRO_INDICATORS,
    COLL_STOCK_FACTORS,
    COLL_STOCK_PRICE,
    COLL_TAIWAN_STOCK_INFO,
)

FOUR_LENSES = ['macro', 'fundamental', 'technical', 'chip']

COLL_FOUR_LENS = 'four_lens_analysis'

# 籌碼研判門檻（與 chip_score_scan 同一量級：張）
CHIP_INST_FLOOR = 100


# ══════════════════════════════════════════════
#  純核心（無 DB）
# ══════════════════════════════════════════════

def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _blend(parts: list[tuple[float, float | None]]) -> float | None:
    """parts: [(weight, score_or_None)] → 可用者權重均分（0-100）；全缺 → None。"""
    ws, ss = [], []
    for w, s in parts:
        if s is not None:
            ws.append(w)
            ss.append(s)
    if not ws:
        return None
    return round(sum(w * s for w, s in zip(ws, ss)) / sum(ws), 1)


def score_fundamental(d: dict) -> float | None:
    """基本面 0-100。各指標 0-1 分後加權；缺欄不計入。

    權重依據：ROE/獲利是「找好公司」核心 → 最高；估值(PE 折價率)是「貴不貴」核心。
    """
    f = _blend([
        (0.25, _roe_score(d.get('roe'))),
        (0.20, _margin_score(d.get('operating_margin'))),
        (0.10, _margin_score(d.get('gross_margin'))),
        (0.15, _earnings_yield_score(d.get('earnings_yield'))),
        (0.05, _pe_score(d.get('pe_ratio'))),
        (0.10, _debt_score(d.get('debt_ratio'))),
        (0.05, _current_ratio_score(d.get('current_ratio'))),
        (0.10, _mos_score(d.get('margin_of_safety'))),
    ])
    return f


def _roe_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # ROE 15%+ 滿分區，<0 重懲
    return _clip01((v + 10) / 30) * 100


def _margin_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    return _clip01((v + 5) / 40) * 100


def _earnings_yield_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # EY 8%+ 滿分區（≈ PE 12.5）；負 EPS 重懲
    return _clip01((v + 5) / 15) * 100


def _pe_score(v) -> float | None:
    if v is None or v <= 0:
        return None
    v = float(v)
    # PE 10 以下滿分，>40 接近 0
    return _clip01((50 - v) / 40) * 100


def _debt_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # 負債 30% 滿分，>90% 接近 0
    return _clip01((90 - v) / 60) * 100


def _current_ratio_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # 流動比率 2.0 滿分（stock_factors 存 100% 制則已換算，見欄位契約）
    return _clip01(v / 2.0) * 100


def _mos_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # 安全邊際 40% 滿分；負邊際 0
    return _clip01((v + 10) / 50) * 100


def score_technical(d: dict) -> float | None:
    """技術面 0-100。趨勢/動能/量價交叉，超買超賣降權（不給滿分）。"""
    trend = None
    mlt = d.get('ma_long_trend')
    mal = d.get('ma_above_long')
    if mlt is not None or mal is not None:
        trend = _clip01(((mlt or 0) * 0.7 + (mal or 0) * 0.3) / 1.0) * 100

    rsi = _rsi_score(d.get('rsi_14'))
    macd = _macd_score(d.get('macd_hist'))
    mom = _momentum_score(d.get('return_3m'))
    vp = _vp_score(d.get('vp_divergence'))
    obv = _obv_score(d.get('obv_slope'))

    return _blend([
        (0.25, trend),
        (0.15, rsi),
        (0.20, macd),
        (0.15, mom),
        (0.10, vp),
        (0.15, obv),
    ])


def _rsi_score(v) -> float | None:
    """RSI 中線偏強最佳；>75 超買 / <25 超賣 降權。"""
    if v is None:
        return None
    v = float(v)
    if 45 <= v <= 70:
        s = 85 + (v - 45) / 25 * 15          # 55-70 健康偏強 → 85~100
    elif v < 45:
        s = _clip01(v / 45) * 85
    else:                                    # 70-100 超買遞減
        s = 100 - (v - 70) / 30 * 35
    return round(s, 1)


def _macd_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    return _clip01((v + 3) / 6) * 100


def _momentum_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    return _clip01((v + 15) / 35) * 100


def _vp_score(v) -> float | None:
    if v is None:
        return None
    v = int(v)
    return {1: 80.0, 0: 50.0, -1: 20.0}.get(v)


def _obv_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    return _clip01((v + 1) / 2) * 100


def score_chip(d: dict) -> float | None:
    """籌碼面 0-100。法人淨買(張, 已除以量能見 shell) + 連買天數 + 融資背離。

    shell 已把 inst_net/foreign/trust/margin_chg 換算成「佔量%」（=原始張/vol_lots*100），
    故核心只看相對量，與 chip_score_scan 的 score 同量綱。
    """
    inst = _chip_net_score(d.get('inst_pct'))
    f_streak = _streak_score(d.get('foreign_streak'), kind='foreign')
    t_streak = _streak_score(d.get('trust_streak'), kind='trust')
    margin = _margin_diverge_score(d.get('margin_pct'))
    return _blend([
        (0.40, inst),
        (0.20, f_streak),
        (0.15, t_streak),
        (0.25, margin),
    ])


def _chip_net_score(v) -> float | None:
    if v is None:
        return None
    v = float(v)
    # 法人佔量 ±5% 即滿/零區（大檔量能大，5% 已很強）
    return _clip01((v + 5) / 10) * 100


def _streak_score(v, kind: str) -> float | None:
    """連買 +N 天 → 偏多；外資連買滿分區 5 天，投信 3 天（季底作帳爆發力強但週期短）。
    0 天 = 中性 50（不該被當 0 分 —— 無連買連賣不是空頭訊號）。"""
    if v is None:
        return None
    v = int(v)
    cap = 5 if kind == 'foreign' else 3
    # 0→50, +cap→100, -cap→0
    return _clip01(0.5 + v / cap * 0.5) * 100


def _margin_diverge_score(v) -> float | None:
    """融資佔量%：散戶追高(+)扣分、融資退(-)加分（籌碼集中）。"""
    if v is None:
        return None
    v = float(v)
    return _clip01((5 - v) / 10) * 100


def composite(macro_score: float | None, fundamental: float | None,
              technical: float | None, chip: float | None) -> float | None:
    """四面向可用者均分（0-100）；全缺 → None。

    不回傳 round —— 保留全精度供聚合（產業均分直接吃原始分，不二次圓整漂移）。
    顯示層（CSV/MD）再 f"{v:.0f}" 圓整。
    """
    scores = [s for s in (macro_score, fundamental, technical, chip) if s is not None]
    if not scores:
        return None
    return sum(scores) / len(scores)


def macro_norm(market_score: float | None) -> float | None:
    """market_signal() 的 score(-100~100) → 0-100。"""
    if market_score is None:
        return None
    return _clip01((float(market_score) + 100) / 200) * 100


def aggregate_industry(rows: list[dict], group_key: str) -> list[dict]:
    """按產業群組，每群組四面向均分（None 成員不計入），依綜合分降冪。

    產業 composite = 該產業各成員「個股綜合分」(基本面/技術/籌碼三面向) 的均分，
    直接從原始分數算（不做二次圓整，避免產業均分漂移）。
    group_key 必須是 'industry_l1' 或 'industry_l2'。
    """
    if group_key not in ('industry_l1', 'industry_l2'):
        raise ValueError(f"group_key 必須是 industry_l1/industry_l2, 得到 {group_key!r}")
    groups: dict[str, list[dict]] = {}
    for r in rows:
        ind = r.get(group_key) or '未分類'
        groups.setdefault(ind, []).append(r)

    def _raw_mean(vals: list) -> float | None:
        vs = [v for v in vals if v is not None]
        return sum(vs) / len(vs) if vs else None

    out = []
    for ind, members in groups.items():
        fund = _raw_mean([m.get('fundamental') for m in members])
        tech = _raw_mean([m.get('technical') for m in members])
        chip = _raw_mean([m.get('chip') for m in members])
        comps = [m.get('composite') for m in members]
        comp = _raw_mean([c for c in comps if c is not None])
        out.append({
            'industry': ind,
            'count': len(members),
            'fundamental': round(fund, 1) if fund is not None else None,
            'technical': round(tech, 1) if tech is not None else None,
            'chip': round(chip, 1) if chip is not None else None,
            'composite': round(comp, 1) if comp is not None else None,
        })
    out.sort(key=lambda x: (x['composite'] is None, -(x['composite'] or 0)))
    return out


# ══════════════════════════════════════════════
#  DB shell
# ══════════════════════════════════════════════

def _tof(v):
    if v is None:
        return None
    if isinstance(v, Decimal128):
        return float(v.to_decimal())
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _is_etf(sym: str) -> bool:
    return sym.startswith('00')


def _last_factor_date(db):
    doc = db[COLL_STOCK_FACTORS].find_one(sort=[('date', -1)])
    return doc['date'] if doc else None


def load(db, factor_date, min_volume_lots=200, min_price=1.0,
         include_etf=False, inst_ref=None):
    """彙整單日的四面向原始欄位。回傳 (rows, info, inst_ref)。

    rows: [{symbol, name, industry_l1, industry_l2, 基本面/技術面欄位, 籌碼欄位(佔量%)}]
    """
    # 股票名稱 + 產業
    info = {x['stock_id']: x for x in db[COLL_TAIWAN_STOCK_INFO].find(
        {}, {'stock_id': 1, 'stock_name': 1, 'industry_l1': 1, 'industry_l2': 1})}

    # 股價（當日，供量能換算與最低量過濾）
    prices = {}
    for p in db[COLL_STOCK_PRICE].find({'date': factor_date},
                                       {'symbol': 1, 'close': 1, 'volume': 1}):
        prices[p['symbol']] = {'close': _tof(p.get('close')), 'vol': _tof(p.get('volume'))}

    # 籌碼：法人最後完整日 + 融資
    from scripts.chip_score_scan import _last_complete_date, read_institutional, read_margin
    if inst_ref is None:
        inst_ref = _last_complete_date(db, 'institutional_flow')
    inst = read_institutional(db, inst_ref) if inst_ref else {}
    mdoc = db.margin_purchase_short_sale.find_one({'date': inst_ref}) if inst_ref else None
    m_date = inst_ref if mdoc else (db.margin_purchase_short_sale.find_one(
        {}, sort=[('date', -1)]) or {}).get('date')
    margin = read_margin(db, m_date) if m_date else {}

    rows = []
    for f in db[COLL_STOCK_FACTORS].find({'date': factor_date}):
        sym = f.get('symbol')
        if not sym:
            continue
        if not include_etf and _is_etf(sym):
            continue
        pr = prices.get(sym, {})
        close, vol = pr.get('close'), pr.get('vol')
        if close is None or vol is None or close < min_price or vol < min_volume_lots * 1000:
            continue
        vol_lots = round(vol / 1000) or 1
        ins = inst.get(sym, {})
        mg = margin.get(sym, {'margin_chg': 0})

        def pct(v):
            # v 為「張」，vol_lots 亦為「張」→ 佔量%（= 張數/量張*100），
            # 與 chip_score_scan.judge() 的 score 同量綱（±5% 即強/弱區）
            v = _tof(v)
            return round(v / vol_lots * 100, 3) if v is not None else None

        base = {
            'symbol': sym,
            'name': info.get(sym, {}).get('stock_name', ''),
            'industry_l1': info.get(sym, {}).get('industry_l1'),
            'industry_l2': info.get(sym, {}).get('industry_l2'),
            'close': close,
            'vol_lots': vol_lots,
            # 基本面欄位
            'roe': _tof(f.get('roe')),
            'operating_margin': _tof(f.get('operating_margin')),
            'gross_margin': _tof(f.get('gross_margin')),
            'pe_ratio': _tof(f.get('pe_ratio')),
            'pb_ratio': _tof(f.get('pb_ratio')),
            'earnings_yield': _tof(f.get('earnings_yield')),
            'debt_ratio': _tof(f.get('debt_ratio')),
            'current_ratio': _tof(f.get('current_ratio')),
            'margin_of_safety': _tof(f.get('margin_of_safety')),
            # 技術面欄位
            'ma_long_trend': f.get('ma_long_trend'),
            'ma_above_long': f.get('ma_above_long'),
            'rsi_14': _tof(f.get('rsi_14')),
            'macd_hist': _tof(f.get('macd_hist')),
            'return_3m': _tof(f.get('return_3m')),
            'vp_divergence': f.get('vp_divergence'),
            'obv_slope': _tof(f.get('obv_slope')),
            'volume_ratio': _tof(f.get('volume_ratio')),
            # 籌碼面欄位（佔量%）
            'inst_pct': pct(ins.get('total')) if ins else None,
            'foreign_streak': f.get('foreign_streak'),
            'trust_streak': f.get('trust_streak'),
            'margin_pct': pct(mg.get('margin_chg')) if mg else None,
        }
        rows.append(base)
    return rows, info, inst_ref


def score_all(rows: list[dict], macro_score: float | None) -> list[dict]:
    """rows → 附四面向分數。回傳 scored rows（不改原 dict 以外新增欄位）。"""
    for r in rows:
        r['fundamental'] = score_fundamental(r)
        r['technical'] = score_technical(r)
        r['chip'] = score_chip(r)
        r['macro'] = macro_norm(macro_score)
        r['composite'] = composite(r['macro'], r['fundamental'], r['technical'], r['chip'])
    return rows


def write_csv(rows: list[dict], out_dir: Path, date_str: str,
              industry_l1: list[dict] | None = None,
              industry_l2: list[dict] | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"four_lens_{date_str}.csv"
    cols = ['symbol', 'name', 'industry_l1', 'industry_l2', 'close', 'vol_lots',
            'macro', 'fundamental', 'technical', 'chip', 'composite',
            'roe', 'operating_margin', 'gross_margin', 'pe_ratio', 'earnings_yield',
            'debt_ratio', 'current_ratio', 'margin_of_safety',
            'ma_long_trend', 'ma_above_long', 'rsi_14', 'macd_hist', 'return_3m',
            'vp_divergence', 'obv_slope', 'volume_ratio',
            'inst_pct', 'foreign_streak', 'trust_streak', 'margin_pct']
    with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in sorted(rows, key=lambda x: (x['composite'] is None, -(x['composite'] or 0))):
            w.writerow(r)
        # 產業彙總（MD 只列 l2 Top10+Bottom5，完整排名在 CSV）
        if industry_l1 is not None:
            fh.write('\n')
            fh.write('# 產業彙總 l1\n')
            w = csv.DictWriter(fh, fieldnames=['industry', 'count', 'fundamental',
                                               'technical', 'chip', 'composite'])
            w.writeheader()
            w.writerows(industry_l1)
        if industry_l2 is not None:
            fh.write('\n')
            fh.write('# 產業彙總 l2\n')
            w = csv.DictWriter(fh, fieldnames=['industry', 'count', 'fundamental',
                                               'technical', 'chip', 'composite'])
            w.writeheader()
            w.writerows(industry_l2)
    return path


def build_report(rows, industry_l1, industry_l2, market_signal, macro_score,
                 date_str, inst_ref, factor_date) -> str:
    lines = []
    ap = lines.append
    ap(f"# 四種分析全市場掃描 {date_str}")
    ap("")
    inst_ref_str = inst_ref.strftime('%Y-%m-%d') if hasattr(inst_ref, 'strftime') else str(inst_ref)
    ap(f"（factor 日 {factor_date.strftime('%Y-%m-%d')} / 法人日 {inst_ref_str}）")
    ap("")
    # ── 一、總經環境 ──
    ap("## 一、總經環境（大盤方向）")
    if market_signal:
        ap(f"綜合評分 **{market_signal.get('score')}**（正規化 {macro_norm(macro_score):.0f}/100）"
           f" — {market_signal.get('verdict')}")
        for s in market_signal.get('signals', []):
            mark = {'bullish': '🟢', 'bearish': '🔴', 'neutral': '⚪'}[s['direction']]
            ap(f"  {mark} {s['name']}：{s['detail']}")
    else:
        ap("  （macro_indicators 無資料）")
    ap("")
    # ── 二、產業四維排名 ──
    for title, data, key in (("### 產業別（l1）四維排名", industry_l1, 'industry_l1'),
                             ("### 產業別（l2 細類）四維排名 Top/Bottom", industry_l2, 'industry_l2')):
        ap(title)
        ap("")
        ap("| 產業 | 檔數 | 基本面 | 技術面 | 籌碼面 | 綜合 |")
        ap("|---|---|---|---|---|---|")
        show = data if key == 'industry_l1' else (data[:10] + (data[-5:] if len(data) > 15 else []))
        for x in show:
            def fmt(v):
                return f"{v:.1f}" if v is not None else "n/a"
            ap(f"| {x['industry']} | {x['count']} | {fmt(x['fundamental'])} | "
               f"{fmt(x['technical'])} | {fmt(x['chip'])} | {fmt(x['composite'])} |")
        if key == 'industry_l2':
            n = len(data)
            ap("")
            ap(f"（l2 只列 Top 10 + Bottom 5；完整 {n} 類見 CSV 彙總）")
        ap("")
    # ── 三、個股榜單 ──
    ranked = sorted(rows, key=lambda x: (x['composite'] is None, -(x['composite'] or 0)))
    ap("## 三、個股綜合分 Top 20")
    ap("")
    ap("| 代號 | 名稱 | 產業l1 | 總經 | 基本 | 技術 | 籌碼 | 綜合 |")
    ap("|---|---|---|---|---|---|---|---|")
    for r in ranked[:20]:
        def fmt(v):
            return f"{v:.0f}" if v is not None else "n/a"
        ap(f"| {r['symbol']} | {r['name']} | {r.get('industry_l1') or '-'} | "
           f"{fmt(r['macro'])} | {fmt(r['fundamental'])} | {fmt(r['technical'])} | "
           f"{fmt(r['chip'])} | **{fmt(r['composite'])}** |")
    ap("")
    ap(f"全市場共 {len(rows)} 檔入表（ETF/低量已排除）。")
    return "\n".join(lines)


def store(db, rows, industry_l1, industry_l2, market_signal, macro_score, factor_date):
    """入庫 four_lens_analysis（事件型快照，按日替換）。"""
    now = datetime.now().isoformat()
    doc = {
        'date': factor_date,
        'updated_at': now,
        'n_stocks': len(rows),
        'macro': {
            'score_raw': market_signal.get('score') if market_signal else None,
            'score_norm': macro_norm(macro_score),
            'verdict': market_signal.get('verdict') if market_signal else None,
            'signals': market_signal.get('signals', []) if market_signal else [],
        },
        'industry_l1': industry_l1,
        'industry_l2': industry_l2,
        'stocks': [{k: r.get(k) for k in
                    ('symbol', 'name', 'industry_l1', 'industry_l2',
                     'macro', 'fundamental', 'technical', 'chip', 'composite')}
                   for r in rows],
    }
    db[COLL_FOUR_LENS].replace_one({'date': factor_date}, doc, upsert=True)
    return doc['date']


# ══════════════════════════════════════════════
#  main
# ══════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser(description="四種分析全市場掃描")
    ap.add_argument('--db-uri', default='mongodb://localhost:27017/')
    ap.add_argument('--db-name', default='tw_stock_analysis')
    ap.add_argument('--min-volume', type=int, default=200, help='最低成交量(張)')
    ap.add_argument('--min-price', type=float, default=1.0, help='最低價')
    ap.add_argument('--include-etf', action='store_true')
    ap.add_argument('--top', type=int, default=20, help='個股榜單長度')
    ap.add_argument('--no-db', action='store_true', help='不寫 four_lens_analysis 入庫')
    args = ap.parse_args()

    from pymongo import MongoClient
    db = MongoClient(args.db_uri)[args.db_name]

    factor_date = _last_factor_date(db)
    if not factor_date:
        print("⚠️  stock_factors 無資料")
        return 1

    # 總經面
    from src.analysis.macro_indicators import MacroAnalyzer
    ma = MacroAnalyzer(args.db_uri, args.db_name)
    market_signal = ma.market_signal()
    macro_score = market_signal.get('score')

    rows, info, inst_ref = load(db, factor_date, args.min_volume, args.min_price,
                                args.include_etf)
    rows = score_all(rows, macro_score)
    ind_l1 = aggregate_industry(rows, 'industry_l1')
    ind_l2 = aggregate_industry(rows, 'industry_l2')

    date_str = factor_date.strftime('%Y%m%d')
    out_dir = ROOT / 'results' / 'four_lens'
    csv_path = write_csv(rows, out_dir, date_str, ind_l1, ind_l2)
    report = build_report(rows, ind_l1, ind_l2, market_signal, macro_score,
                          factor_date.strftime('%Y-%m-%d'), inst_ref, factor_date)
    md_path = out_dir / f"four_lens_{date_str}.md"
    md_path.write_text(report, encoding='utf-8')

    if not args.no_db:
        store(db, rows, ind_l1, ind_l2, market_signal, macro_score, factor_date)

    print(f"✅ 四種分析 {len(rows)} 檔 | factor={date_str} | 法人={inst_ref}")
    print(f"   總經: {market_signal.get('verdict')} (score {macro_score})")
    # 產業 Top3 排除未分類（無產業歸屬）與小樣本（<5 檔均分易被單檔極值扭曲）
    solid = [x for x in ind_l1 if x['industry'] != '未分類' and x['count'] >= 5]
    top3 = [f"{x['industry']}({x['composite']:.0f})" for x in solid[:3]]
    print(f"   產業Top3(l1): {', '.join(top3)}")
    print(f"   CSV: {csv_path}")
    print(f"   MD : {md_path}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
