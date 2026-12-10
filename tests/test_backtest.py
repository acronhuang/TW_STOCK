# -*- coding: utf-8 -*-
"""
Tests for src/backtesting:
  - PerformanceCalculator.calculate  (pure: total return / max drawdown / win rate)
  - Backtest.log_backtest_run        (item 4: 回測結果入庫 backtest_runs)

PerformanceCalculator is pure. log_backtest_run is tested with a mocked db so
no live MongoDB is needed (MongoClient is lazy).
"""
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtesting.performance import PerformanceCalculator
from src.backtesting.backtest import Backtest
from src.backtesting.portfolio import Trade
from src.domain.collections import COLL_BACKTEST_RUNS


def _equity_curve(equities, start=(2024, 1, 1)):
    base = datetime(*start)
    return [
        {'date': base + pd.Timedelta(days=i), 'equity': e}
        for i, e in enumerate(equities)
    ]


class TestPerformanceCalculator:
    def test_total_return(self):
        m = PerformanceCalculator.calculate(_equity_curve([100000, 110000, 120000]), [], 100000)
        assert m.total_return == pytest.approx(20.0)
        assert m.max_drawdown == 0.0  # monotonically up
        assert m.total_trades == 0

    def test_max_drawdown(self):
        # peak 110000 -> trough 88000 = -20%
        m = PerformanceCalculator.calculate(_equity_curve([100000, 110000, 88000, 99000]), [], 100000)
        assert m.max_drawdown == pytest.approx(-20.0)
        assert m.max_drawdown_duration == 2  # two consecutive negative-dd days

    def test_win_rate_all_wins(self):
        # one BUY at 100 -> SELL at 120: a winning trade, no losses.
        buy = Trade(date=datetime(2024, 1, 2), symbol='2330', action='BUY', shares=1000, price=100)
        sell = Trade(date=datetime(2024, 2, 2), symbol='2330', action='SELL', shares=1000, price=120)
        m = PerformanceCalculator.calculate(_equity_curve([100000, 120000]), [buy, sell], 100000)
        assert m.total_trades == 1
        assert m.winning_trades == 1
        assert m.losing_trades == 0
        assert m.win_rate == pytest.approx(100.0)
        # no losing trades -> profit_factor is 0.0 by design (no denominator)
        assert m.profit_factor == 0.0

    def test_win_rate_mixed(self):
        # win: BUY 100 -> SELL 120 (+20000); loss: BUY 100 -> SELL 90 (-10000)
        buy1 = Trade(date=datetime(2024, 1, 2), symbol='A', action='BUY', shares=1000, price=100)
        sell1 = Trade(date=datetime(2024, 1, 30), symbol='A', action='SELL', shares=1000, price=120)
        buy2 = Trade(date=datetime(2024, 2, 1), symbol='B', action='BUY', shares=1000, price=100)
        sell2 = Trade(date=datetime(2024, 2, 20), symbol='B', action='SELL', shares=1000, price=90)
        m = PerformanceCalculator.calculate(
            _equity_curve([100000, 105000, 110000]),
            [buy1, sell1, buy2, sell2], 100000)
        assert m.total_trades == 2
        assert m.win_rate == pytest.approx(50.0)
        # profit_factor = total_profit / |total_loss| = 20000/10000 = 2.0
        assert m.profit_factor == pytest.approx(2.0)

    def test_empty_equity_raises(self):
        with pytest.raises(ValueError):
            PerformanceCalculator.calculate([], [], 100000)

    def test_to_dict_keys(self):
        m = PerformanceCalculator.calculate(_equity_curve([100000, 105000]), [], 100000)
        d = m.to_dict()
        for k in ('total_return', 'max_drawdown', 'win_rate', 'sharpe_ratio',
                  'profit_factor', 'start_date', 'end_date', 'trading_days'):
            assert k in d


def _make_backtest():
    strategy = MagicMock()
    strategy.name = 'TEST_STRAT'
    strategy.params = {'short': 5, 'long': 20}
    bt = Backtest(strategy=strategy, symbols=['2330'],
                  start_date='2024-01-01', end_date='2024-03-01',
                  initial_cash=100000)
    bt.db = MagicMock()
    return bt


class TestLogBacktestRun:
    def test_inserts_and_returns_run_id(self):
        bt = _make_backtest()
        metrics = PerformanceCalculator.calculate(_equity_curve([100000, 110000]), [], 100000)
        run_id = bt.log_backtest_run(metrics)
        assert bt.db[COLL_BACKTEST_RUNS].insert_one.called
        doc = bt.db[COLL_BACKTEST_RUNS].insert_one.call_args[0][0]
        assert doc['strategy'] == 'TEST_STRAT'
        assert doc['params'] == {'short': 5, 'long': 20}
        assert doc['symbols'] == ['2330']
        assert doc['metrics'] == metrics.to_dict()
        assert isinstance(run_id, str)

    def test_failure_returns_none_not_raise(self):
        bt = _make_backtest()
        metrics = PerformanceCalculator.calculate(_equity_curve([100000, 110000]), [], 100000)
        bt.db[COLL_BACKTEST_RUNS].insert_one.side_effect = RuntimeError('db down')
        run_id = bt.log_backtest_run(metrics)
        assert run_id is None
