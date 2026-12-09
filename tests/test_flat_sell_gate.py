"""TDD:B flat 市場三票全賣降級 gate (CONSENSUS_FLAT_SELL_GATE, 預設關)。

SELL_GATE 只抓「有持有異議的賣出」; flat 市裡 10,544 筆「三票全賣」(無異議)
照樣賣出、命中率極差 → 第二道門檻: regime=盤整 且 定案=賣出 且 無『持有』異議
(即全票賣出) → 降級持有。regime 由 classify_regime 算(.166 週跑同日只算一次、
快取後傳入)。旗標關或 regime=None(資料不足) → live 一字不變。@unit。
"""
import datetime
import pytest

from src.moe import consensus as C
from src.moe import model_nodes as MN

A = MN.DEFAULT_RISK
B = MN.DEFAULT_MEMBER_GOOGLE
G = MN.DEFAULT_MEMBER_IBM


def _v(model, vote, reason="動能衰減、籌碼轉弱、估值偏高,建議出場。"):
    return {"model": model, "vote": vote, "reason": reason}


def _all_sell():
    return [_v(A, "賣出"), _v(B, "賣出"), _v(G, "賣出")]


@pytest.mark.unit
def test_flag_off_identity(monkeypatch):
    monkeypatch.delenv("CONSENSUS_FLAT_SELL_GATE", raising=False)
    votes = _all_sell()
    assert C._flat_sell_gate_enabled() is False
    assert C._apply_flat_sell_gate("賣出", votes, regime="盤整") == ("賣出", False)


@pytest.mark.unit
def test_flag_on_flat_unanimous_sell_downgrades(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = _all_sell()
    # flat 市 + 全票賣出 + 草案=賣出 → 降級持有(flat gate 在 sell gate 之後)
    assert C._apply_flat_sell_gate("賣出", votes, regime="盤整") == ("持有", True)


@pytest.mark.unit
def test_flag_on_bull_market_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = _all_sell()
    assert C._apply_flat_sell_gate("賣出", votes, regime="多頭") == ("賣出", False)


@pytest.mark.unit
def test_flag_on_bear_market_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = _all_sell()
    assert C._apply_flat_sell_gate("賣出", votes, regime="空頭") == ("賣出", False)


@pytest.mark.unit
def test_flag_on_regime_none_safe(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = _all_sell()
    # regime=None(資料不足) → 不介入,不改變 live
    assert C._apply_flat_sell_gate("賣出", votes, regime=None) == ("賣出", False)


@pytest.mark.unit
def test_flag_on_non_sell_final_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = _all_sell()
    assert C._apply_flat_sell_gate("持有", votes, regime="盤整") == ("持有", False)


@pytest.mark.unit
def test_flag_on_hold_dissent_already_gate1(monkeypatch):
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    votes = [_v(A, "賣出"), _v(B, "賣出"), _v(G, "持有")]
    # 有持有異議 → SELL_GATE 已降級; 若 final 仍=賣出(假設 gate1 關) → flat gate 只抓「無異議」
    assert C._apply_flat_sell_gate("賣出", votes, regime="盤整") == ("賣出", False)


# ── 整合:_finalize(三旗標顯式控制) ────────────────────────────────────

@pytest.mark.unit
def test_finalize_flags_off_bit_identical(monkeypatch):
    monkeypatch.delenv("CONSENSUS_DISSENT_WEIGHT", raising=False)
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "0")
    monkeypatch.delenv("CONSENSUS_FLAT_SELL_GATE", raising=False)
    final, _t, _n = C._finalize(_all_sell(), "評級：賣出", regime="盤整")
    assert final == "賣出"


@pytest.mark.unit
def test_finalize_flat_on_unanimous_sell_downgrades(monkeypatch):
    monkeypatch.delenv("CONSENSUS_DISSENT_WEIGHT", raising=False)
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "1")   # .166 現況
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    final, _t, _n = C._finalize(_all_sell(), "評級：賣出", regime="盤整")
    assert final == "持有"


@pytest.mark.unit
def test_finalize_flat_on_bull_keeps_sell(monkeypatch):
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "1")
    monkeypatch.setenv("CONSENSUS_FLAT_SELL_GATE", "1")
    final, _t, _n = C._finalize(_all_sell(), "評級：賣出", regime="多頭")
    assert final == "賣出"


# ── 呼叫端:deliberate/discuss/regime_for ──────────────────────────────

class _FakeColl:
    def __init__(self, docs):
        self._docs = docs

    def find(self, *a, **k):
        class _C:
            def __init__(self, docs):
                self._docs = docs

            def sort(self, *a, **k):
                return self

            def limit(self, *a, **k):
                return self

            def __iter__(self):
                return iter(self._docs)
        return _C(self._docs)


def _taix_db(prices):
    """假 db['stock_price']，TAIEX 收盤序列(prices 從新到舊,含 date/symbol 欄)。"""
    docs = [{'close': p, 'date': datetime.datetime(2026, 12, 26 - i).isoformat(),
             'symbol': 'TAIEX'} for i, p in enumerate(prices)]
    return {'stock_price': _FakeColl(docs)}


@pytest.fixture(autouse=True)
def _reset_regime_cache():
    C._REGIME_CACHE['date'] = None
    C._REGIME_CACHE['value'] = None
    yield


@pytest.mark.unit
def test_regime_for_classifies(monkeypatch):
    # 21 點:最新(2026-12-26)低於 20 日前 → 跌 ~9% → 空頭; 近 20 日持平 → 盤整
    down = [100 + i * 0.5 for i in range(21)]          # newest=100, oldest=110 → 下跌
    flat = [110.0 for _ in range(21)]
    assert C.regime_for(_taix_db(down)) == "空頭"
    C._REGIME_CACHE['date'] = None                     # 換一套資料再測
    assert C.regime_for(_taix_db(flat)) == "盤整"


@pytest.mark.unit
def test_regime_for_cached(monkeypatch):
    calls = {"n": 0}

    class _CountingColl(_FakeColl):
        def find(self, *a, **k):
            calls["n"] += 1
            return super().find(*a, **k)

    def _docs(prices):
        return [{'close': p, 'date': datetime.datetime(2026, 12, 26 - i).isoformat(),
                 'symbol': 'TAIEX'} for i, p in enumerate(prices)]

    db = {"stock_price": _CountingColl(_docs([110.0] * 21))}
    C.regime_for(db)
    C.regime_for(db)
    assert calls["n"] == 1, "同一日第二次應命中快取、不再查 DB"


@pytest.mark.unit
def test_regime_for_insufficient_data_none(monkeypatch):
    db = _taix_db([110, 109, 108])   # 只有 3 點 < 21
    assert C.regime_for(db) is None
