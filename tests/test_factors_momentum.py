# -*- coding: utf-8 -*-
"""
Tests for src/factors/momentum_factors.py: calculate_macd / calculate_bollinger
(2026-12-11 新增技術面欄位)

The fetch is isolated via `_closes_chrono` (the only DB touch point), so we
monkeypatch it to feed deterministic closes and test the pure indicator math
against an independent pandas recomputation.
"""
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.factors.momentum_factors import MomentumFactors


def D(y, m, d):
    return datetime(y, m, d)


@pytest.fixture
def mf():
    db = MagicMock()
    return MomentumFactors(db)


def _patch_closes(mf, closes):
    """Make _closes_chrono return the given closes regardless of symbol/date/limit."""
    mf._closes_chrono = lambda symbol, date, limit: list(closes)
    return mf


class TestMACD:
    def test_keys(self, mf):
        _patch_closes(mf, list(range(1, 62)))
        r = mf.calculate_macd('0050', D(2024, 3, 10))
        assert set(r) == {'macd', 'macd_signal', 'macd_hist'}

    def test_hand_computed(self, mf):
        """40 closes -> MACD(12,26,9) matches an independent pandas recomputation."""
        closes = list(range(1, 41))
        _patch_closes(mf, closes)
        r = mf.calculate_macd('0050', D(2024, 2, 10))
        s = pd.Series(closes, dtype=float)
        macd = s.ewm(span=12, adjust=False).mean() - s.ewm(span=26, adjust=False).mean()
        sig = macd.ewm(span=9, adjust=False).mean()
        assert r['macd'] == pytest.approx(round(float(macd.iloc[-1]), 3))
        assert r['macd_signal'] == pytest.approx(round(float(sig.iloc[-1]), 3))
        assert r['macd_hist'] == pytest.approx(round(float((macd - sig).iloc[-1]), 3))
        # hist is consistent with macd - signal
        assert r['macd_hist'] == pytest.approx(r['macd'] - r['macd_signal'], abs=1e-2)

    def test_insufficient_data_returns_none_dict(self, mf):
        # < slow+signal (26+9=35) closes -> all-None dict (not bare None)
        _patch_closes(mf, list(range(1, 6)))
        r = mf.calculate_macd('0050', D(2024, 1, 10))
        assert r == {'macd': None, 'macd_signal': None, 'macd_hist': None}

    def test_date_none_returns_none_dict(self, mf):
        # monkeypatch still returns closes, but with a real (unpatched) db + None date
        # _closes_chrono would return [] -> all-None. Emulate the insufficient path.
        _patch_closes(mf, [])
        r = mf.calculate_macd('0050', None)
        assert r == {'macd': None, 'macd_signal': None, 'macd_hist': None}


class TestBollinger:
    def test_keys(self, mf):
        _patch_closes(mf, list(range(1, 62)))
        r = mf.calculate_bollinger('0050', D(2024, 3, 10))
        assert set(r) == {'bollinger_upper', 'bollinger_lower', 'bollinger_pctb'}

    def test_constant_series(self, mf):
        """30 constant closes -> std=0 -> upper=lower=price, pctb is None (guarded)."""
        _patch_closes(mf, [100.0] * 30)
        r = mf.calculate_bollinger('0050', D(2024, 2, 10))
        assert r['bollinger_upper'] == 100.0
        assert r['bollinger_lower'] == 100.0
        assert r['bollinger_pctb'] is None  # upper == lower -> guarded None

    def test_hand_computed(self, mf):
        """Steady rising series: upper>lower, and last close sits inside the bands (0<pctB<1)."""
        closes = [float(x) for x in range(1, 31)]
        _patch_closes(mf, closes)
        r = mf.calculate_bollinger('0050', D(2024, 2, 10))
        import math
        s = pd.Series(closes, dtype=float)
        mid = float(s.rolling(20).mean().iloc[-1])
        sd = float(s.rolling(20).std().iloc[-1])
        assert r['bollinger_upper'] == pytest.approx(round(mid + 2 * sd, 3))
        assert r['bollinger_lower'] == pytest.approx(round(mid - 2 * sd, 3))
        assert r['bollinger_upper'] > r['bollinger_lower']
        assert math.isfinite(r['bollinger_pctb'])
        # a steady linear uptrend keeps the last close inside the bands
        assert 0.0 < r['bollinger_pctb'] < 1.0

    def test_insufficient_data_returns_none_dict(self, mf):
        _patch_closes(mf, [10, 11, 12])  # < window 20
        r = mf.calculate_bollinger('0050', D(2024, 1, 10))
        assert r == {'bollinger_upper': None, 'bollinger_lower': None, 'bollinger_pctb': None}

    def test_date_none_returns_none_dict(self, mf):
        _patch_closes(mf, [])
        r = mf.calculate_bollinger('0050', None)
        assert r == {'bollinger_upper': None, 'bollinger_lower': None, 'bollinger_pctb': None}
