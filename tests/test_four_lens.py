# -*- coding: utf-8 -*-
"""
Tests for scripts/four_lens_analysis.py 純核心（無 DB / 無 Mongo）

四種分析 = 總經 / 基本面 / 技術面 / 籌碼面+量化。
核心把「單一標的的原始欄位 dict」→ 基本面/技術面/籌碼面三面向 0-100 分 + 綜合分；
再把「全市場 rows」→ 產業(l1/l2)四維均分排名。
純核心只吃純 dict（欄位可缺 → None-safe），故可離線跑綠。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.four_lens_analysis import (
    score_fundamental,
    score_technical,
    score_chip,
    composite,
    aggregate_industry,
    FOUR_LENSES,
)


def f(fund, tech, chip):
    """組出單檔輸入 dict。"""
    return {'fund': fund, 'tech': tech, 'chip': chip}


# ──────────────────────────────────────────────
#  基本面 0-100
# ──────────────────────────────────────────────
class TestFundamental:
    def test_strong_company_high(self):
        fund = {'roe': 22.0, 'operating_margin': 32.0, 'gross_margin': 55.0,
                'pe_ratio': 12.0, 'pb_ratio': 2.0, 'earnings_yield': 9.0,
                'debt_ratio': 30.0, 'current_ratio': 2.2, 'margin_of_safety': 40.0}
        s = score_fundamental(fund)
        assert s is not None and 80 <= s <= 100

    def test_weak_company_low(self):
        fund = {'roe': 3.0, 'operating_margin': 4.0, 'gross_margin': 15.0,
                'pe_ratio': 45.0, 'pb_ratio': 6.0, 'earnings_yield': 2.0,
                'debt_ratio': 85.0, 'current_ratio': 0.8}
        s = score_fundamental(fund)
        assert s is not None and 0 <= s <= 40

    def test_none_when_all_missing(self):
        assert score_fundamental({}) is None
        assert score_fundamental({'roe': None, 'pe_ratio': None}) is None

    def test_partial_data_scored(self):
        # 只有 ROE 也該給分（不整包 None）
        s = score_fundamental({'roe': 18.0})
        assert s is not None and 70 <= s <= 100

    def test_negative_roe_penalized(self):
        s = score_fundamental({'roe': -5.0})
        assert s is not None and s <= 30


# ──────────────────────────────────────────────
#  技術面 0-100
# ──────────────────────────────────────────────
class TestTechnical:
    def test_uptrend_high(self):
        tech = {'ma_long_trend': 1, 'ma_above_long': 1, 'rsi_14': 58.0,
                'macd_hist': 1.2, 'return_3m': 8.0, 'vp_divergence': 1,
                'obv_slope': 0.5, 'volume_ratio': 1.3}
        s = score_technical(tech)
        assert s is not None and 80 <= s <= 100

    def test_downtrend_low(self):
        tech = {'ma_long_trend': -1, 'ma_above_long': 0, 'rsi_14': 28.0,
                'macd_hist': -1.5, 'return_3m': -12.0, 'vp_divergence': -1,
                'obv_slope': -0.6, 'volume_ratio': 0.7}
        s = score_technical(tech)
        assert s is not None and 0 <= s <= 40

    def test_none_when_all_missing(self):
        assert score_technical({}) is None

    def test_overbought_not_max(self):
        # RSI 90 = 超買風險，技術分不該給滿
        tech = {'rsi_14': 90.0, 'ma_long_trend': 1, 'ma_above_long': 1,
                'macd_hist': 2.0, 'return_3m': 25.0, 'vp_divergence': 1,
                'obv_slope': 0.8, 'volume_ratio': 2.5}
        s = score_technical(tech)
        assert s is not None and s < 100


# ──────────────────────────────────────────────
#  籌碼面 0-100
# ──────────────────────────────────────────────
class TestChip:
    def test_main_accumulation_high(self):
        # 法人買超 + 外資連買 + 融資退（籌碼集中）
        chip = {'inst_net': 500, 'foreign': 300, 'trust': 150,
                'foreign_streak': 4, 'trust_streak': 2, 'margin_chg': -80}
        s = score_chip(chip)
        assert s is not None and 70 <= s <= 100

    def test_main_distribution_low(self):
        chip = {'inst_net': -500, 'foreign': -300, 'trust': -150,
                'foreign_streak': -4, 'trust_streak': -2, 'margin_chg': 80}
        s = score_chip(chip)
        assert s is not None and 0 <= s <= 35

    def test_none_when_all_missing(self):
        assert score_chip({}) is None
        assert score_chip({'inst_net': None, 'foreign_streak': None}) is None

    def test_neutral_mid(self):
        # 核心吃佔量%欄位（shell 已把原始張數換算）：全 0 → 中性
        chip = {'inst_pct': 0.0, 'foreign_streak': 0, 'trust_streak': 0,
                'margin_pct': 0.0}
        s = score_chip(chip)
        assert s is not None and 40 <= s <= 65


# ──────────────────────────────────────────────
#  綜合分 + 四維名
# ──────────────────────────────────────────────
class TestComposite:
    def test_composite_mean_of_available(self):
        c = composite(macro_score=50.0, fundamental=80.0, technical=70.0, chip=60.0)
        assert abs(c - 65.0) < 1e-6

    def test_composite_none_skips(self):
        # 缺基本面 → 只用 macro/tech/chip 三個（composite 不回傳圓整, 全精度）
        c = composite(macro_score=40.0, fundamental=None, technical=70.0, chip=60.0)
        assert abs(c - (40 + 70 + 60) / 3) < 1e-9

    def test_composite_none_when_all_none(self):
        assert composite(None, None, None, None) is None

    def test_four_lenses_names(self):
        assert FOUR_LENSES == ['macro', 'fundamental', 'technical', 'chip']


# ──────────────────────────────────────────────
#  產業四維聚合
# ──────────────────────────────────────────────
class TestAggregateIndustry:
    def _row(self, sym, name, l1, l2, fund, tech, chip):
        return {'symbol': sym, 'name': name, 'industry_l1': l1, 'industry_l2': l2,
                'fundamental': fund, 'technical': tech, 'chip': chip,
                'composite': composite(None, fund, tech, chip)}

    def test_aggregate_mean_and_rank(self):
        rows = [
            self._row('2330', 'TSMC', '電子', '半導體', 90, 85, 80),
            self._row('2454', '日月光', '電子', '半導體', 70, 60, 55),
            self._row('1216', '統一超', '零售', '便利商店', 80, 70, 75),
            self._row('1502', '全家', '零售', '便利商店', 60, 55, 50),
        ]
        out = aggregate_industry(rows, 'industry_l2')
        # 每產業 = 成員均分
        semi = next(x for x in out if x['industry'] == '半導體')
        assert abs(semi['fundamental'] - 80.0) < 1e-6
        # composite = 個股綜合均分 = (85 + 61.667)/2 = 73.3
        assert abs(semi['composite'] - 73.3) < 1e-6
        assert semi['count'] == 2
        # 依綜合分排序：半導體(75) > 便利商店(67.5)
        assert out[0]['industry'] == '半導體'

    def test_none_members_excluded_from_mean(self):
        rows = [
            self._row('1', 'A', 'X', 'Y', 80, None, 60),
            self._row('2', 'B', 'X', 'Y', None, 50, None),
        ]
        out = aggregate_industry(rows, 'industry_l1')
        x = next(z for z in out if z['industry'] == 'X')
        # fundamental 只有一支 80 → 均分 80；technical 只有 50 → 50
        assert abs(x['fundamental'] - 80.0) < 1e-6
        assert abs(x['technical'] - 50.0) < 1e-6
        assert x['count'] == 2

    def test_group_key_must_be_known(self):
        with pytest.raises(ValueError):
            aggregate_industry([], 'bogus')
