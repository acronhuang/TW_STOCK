"""TDD: 回測執行時機（look-ahead）修正。

Bug: 策略用「當日收盤」偵測交叉 → 再用「當日收盤」成交 = 用還沒收盤的價格
下單（look-ahead）。twquant 是「隔日開盤」成交。本測試用一筆合成 3 日行情
把兩種成交時點分開，鎖住：

- 預設 execution="next_day"：信號日 D1 的單，成交價 = D2 開盤（無預知）。
- execution="current_bar"：重現舊行為，成交價 = D1 收盤（look-ahead）。
"""

from datetime import datetime

import pandas as pd
import pytest

from src.backtesting.backtest import Backtest
from src.backtesting.strategy import Strategy

pytestmark = pytest.mark.unit

# 3 日合成行情：D1 收盤 100，但 D2 開盤 110（隔夜跳空，刻意放大差距）
D1 = datetime(2023, 1, 2)
D2 = datetime(2023, 1, 3)
D3 = datetime(2023, 1, 4)

BARS = {
    D1: {"open": 10.0, "high": 11.0, "low": 9.0, "adj_close": 100.0, "close": 100.0},
    D2: {"open": 110.0, "high": 115.0, "low": 105.0, "adj_close": 112.0, "close": 112.0},
    D3: {"open": 113.0, "high": 118.0, "low": 110.0, "adj_close": 114.0, "close": 114.0},
}
SYMBOL = "0001"


def _price_frame() -> pd.DataFrame:
    rows = []
    for d, p in BARS.items():
        rows.append({
            "date": d, "symbol": SYMBOL, "open": p["open"],
            "high": p["high"], "low": p["low"], "close": p["close"],
            "volume": 100000, "adj_close": p["adj_close"],
        })
    return pd.DataFrame(rows)


class BuyOnFirstDay(Strategy):
    """只在第一天回傳 BUY，其餘 HOLD——把「成交時點」與「訊號邏輯」徹底解耦。"""

    def __init__(self):
        super().__init__(name="BuyOnFirstDay")
        self.fire_date = D1

    def setup(self, **_):
        self.params = {}

    def generate_signals(self, date, data):
        if pd.Timestamp(date) == pd.Timestamp(self.fire_date):
            return {SYMBOL: "BUY"}
        return {SYMBOL: "HOLD"}


def _run(execution):
    strategy = BuyOnFirstDay()
    strategy.setup()
    bt = Backtest(strategy=strategy, symbols=[SYMBOL],
                  start_date="2023-01-02", end_date="2023-01-04",
                  initial_cash=1_000_000, position_size=0.2,
                  commission_rate=0.0, tax_rate=0.0, slippage_bps=0.0,
                  execution=execution)
    bt.data = _price_frame()  # 預載，不碰 Mongo
    results = bt.run()
    return results


def test_default_execution_is_next_day_open_no_lookahead():
    results = _run("next_day")
    assert len(results["trades"]) == 1
    trade = results["trades"][0]
    # 無預知：D1 的單必須用 D2 開盤 110 成交，而不是 D1 收盤 100
    assert trade.price == pytest.approx(110.0)


def test_backtest_default_execution_value_is_next_day():
    strategy = BuyOnFirstDay()
    strategy.setup()
    bt = Backtest(strategy=strategy, symbols=[SYMBOL],
                  start_date="2023-01-02", end_date="2023-01-04")
    assert bt.execution == "next_day"


def test_current_bar_reproduces_legacy_lookahead():
    results = _run("current_bar")
    assert len(results["trades"]) == 1
    # 舊行為：用 D1 收盤 100 成交（look-ahead）
    assert results["trades"][0].price == pytest.approx(100.0)


def test_next_day_fill_differs_from_signal_day_close():
    nxt = _run("next_day")["trades"][0].price
    cur = _run("current_bar")["trades"][0].price
    # 兩種時點必須不同——若相同就代表 look-ahead 還沒修掉
    assert nxt != pytest.approx(cur)
    assert nxt == pytest.approx(BARS[D2]["open"])
    assert cur == pytest.approx(BARS[D1]["adj_close"])
