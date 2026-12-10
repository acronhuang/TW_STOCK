# -*- coding: utf-8 -*-
"""
Tests for src/factors/quality_factors.py::calculate_gross_margin (2026-12-11 新增)

PIT-safe walk-back: from the latest season whose quarter_end < date, step back
year/season until a financial_statements row with a non-null grossMargin is found.
The only DB touch is self.db[COLL_FINANCIAL_STATEMENTS].find_one(query, projection),
so we key a MagicMock side_effect on (query['year'], query['season']).
"""
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.factors.quality_factors import QualityFactors
from src.domain.collections import COLL_FINANCIAL_STATEMENTS


def D(y, m, d):
    return datetime(y, m, d)


def _doc(gm):
    return {'ratios': {'grossMargin': gm}}


@pytest.fixture
def qf():
    db = MagicMock()
    return QualityFactors(db), db


def _wire(db, table):
    """table: {(year, season): grossMargin|None}. find_one returns _doc or None."""
    def side_effect(query, projection=None):
        return _doc(table.get((query['year'], query['season'])))
    db[COLL_FINANCIAL_STATEMENTS].find_one.side_effect = side_effect
    return side_effect


class TestGrossMargin:
    def test_returns_latest_available(self, qf):
        qf, db = qf
        _wire(db, {(2024, 3): 53.21})
        # 2024-10-01: latest available settled season = 2024Q3
        assert qf.calculate_gross_margin('0050', D(2024, 10, 1)) == 53.21

    def test_pit_walkback_skips_unsettled(self, qf):
        """2024-03-15: 2024Q1 quarter_end 3/31 >= 3/15 (unsettled) -> skip to 2023Q4."""
        qf, db = qf
        # 2024Q1 present but must be skipped (unsettled); 2023Q4 returned
        _wire(db, {(2024, 1): 55.0, (2023, 4): 21.43})
        assert qf.calculate_gross_margin('0050', D(2024, 3, 15)) == 21.43

    def test_stale_walkback(self, qf):
        """fs stale: no 2026 rows -> walks back to latest available 2025Q3 = 59.45."""
        qf, db = qf
        _wire(db, {(2025, 3): 59.45})
        assert qf.calculate_gross_margin('2330', D(2026, 12, 10)) == 59.45

    def test_walks_past_null_gm(self, qf):
        """A row exists but grossMargin is null -> keep walking back to next available."""
        qf, db = qf
        _wire(db, {(2024, 3): None, (2024, 2): 40.5})
        # 2024Q3 settled but null -> skip to 2024Q2
        assert qf.calculate_gross_margin('0050', D(2024, 10, 1)) == 40.5

    def test_none_when_no_data(self, qf):
        qf, db = qf
        _wire(db, {})
        assert qf.calculate_gross_margin('0050', D(2024, 10, 1)) is None

    def test_none_when_date_none(self, qf):
        qf, db = qf
        assert qf.calculate_gross_margin('0050', None) is None

    def test_settled_boundary_inclusive(self, qf):
        """date=2026-01-15: 2025Q4 quarter_end 12/31 < 1/15 -> settled, usable."""
        qf, db = qf
        _wire(db, {(2025, 4): 60.0})
        assert qf.calculate_gross_margin('0050', D(2026, 1, 15)) == 60.0
