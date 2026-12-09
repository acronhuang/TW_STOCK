"""TDD:A1 granite 異議加權(旗標,預設關)。

2:1 分裂且 granite(唯一跨架構獨立委員)落單 → 多數決作廢,改「平手定案」
(回退顧問草案評級;草案未落於平手選項 → 保守持有)。
旗標關 → live 行為一字不變(與 CONSENSUS_SELL_GATE 正交、可獨立 ablation)。@unit。

注意:CONSENSUS_SELL_GATE 預設開(1),會在 A1 之後把「有持有異議的賣出」降級持有;
整合測試顯式控制兩旗標,單元測試直接打 _dissent_defer 隔開。
"""
import pytest

from src.moe import consensus as C
from src.moe import model_nodes as MN

G = MN.DEFAULT_MEMBER_IBM      # granite4.2:8b-q4_K_M
A = MN.DEFAULT_RISK            # qwen3.8:27b(與 gemma4 同源近親,同意率 86.3%)
B = MN.DEFAULT_MEMBER_GOOGLE   # gemma4:12b


def _v(model, vote, reason="估值偏高、動能衰減、籌碼轉弱,建議出場。"):
    return {"model": model, "vote": vote, "reason": reason}


def _votes_21_granite_hold():
    """A+B 賣出,granite 持有(落單)。"""
    return [_v(A, "賣出"), _v(B, "賣出"), _v(G, "持有")]


# ── 單元:_dissent_defer 直接測(不受 SELL_GATE 干擾) ──────────────────

@pytest.mark.unit
def test_defer_flag_off_identity(monkeypatch):
    monkeypatch.delenv("CONSENSUS_DISSENT_WEIGHT", raising=False)
    votes = _votes_21_granite_hold()
    assert C._dissent_defer_enabled() is False
    assert C._dissent_defer("賣出", votes, "買進") == ("賣出", False)


@pytest.mark.unit
def test_defer_granite_dissent_to_draft(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = _votes_21_granite_hold()
    # granite 落單 + 草案=賣出(平手選項內) → 回退草案
    assert C._dissent_defer("賣出", votes, "賣出") == ("賣出", True)
    # 草案=買進(不在平手選項 {賣出,持有} 內) → 保守持有
    assert C._dissent_defer("賣出", votes, "買進") == ("持有", True)


@pytest.mark.unit
def test_defer_granite_dissent_draft_hold(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = _votes_21_granite_hold()
    # 草案=持有(平手選項內,granite 同票) → 持有
    assert C._dissent_defer("賣出", votes, "持有") == ("持有", True)


@pytest.mark.unit
def test_defer_granite_dissent_draft_none(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = _votes_21_granite_hold()
    # 無草案 → 保守持有
    assert C._dissent_defer("賣出", votes, None) == ("持有", True)


@pytest.mark.unit
def test_defer_granite_majority_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = [_v(A, "賣出"), _v(B, "賣出"), _v(G, "賣出")]
    # 三票一致,granite 非異議 → 不介入
    assert C._dissent_defer("賣出", votes, "買進") == ("賣出", False)


@pytest.mark.unit
def test_defer_granite_abstain_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = [_v(A, "賣出"), _v(B, "賣出"), _v(G, None, reason="ERR:timeout")]
    # granite 棄權 → 2:0 不是 2:1 → 不介入
    assert C._dissent_defer("賣出", votes, "買進") == ("賣出", False)


@pytest.mark.unit
def test_defer_non_granite_dissent_no_change(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = [_v(A, "賣出"), _v(B, "持有"), _v(G, "賣出")]
    # 2:1 但異議票是 gemma(非 granite) → 不介入
    assert C._dissent_defer("賣出", votes, "買進") == ("賣出", False)


@pytest.mark.unit
def test_defer_three_way_no_majority(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = [_v(A, "賣出"), _v(B, "買進"), _v(G, "持有")]
    # 1:1:1 無 2:1 → 不介入
    assert C._dissent_defer("持有", votes, "持有") == ("持有", False)


@pytest.mark.unit
def test_defer_buy_split_granite_hold(monkeypatch):
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    votes = [_v(A, "買進"), _v(B, "買進"), _v(G, "持有")]
    # 買進 2:1,granite 持有落單 → 作廢;草案=持有 → 持有
    assert C._dissent_defer("買進", votes, "持有") == ("持有", True)
    # 草案=買進 → 買進
    assert C._dissent_defer("買進", votes, "買進") == ("買進", True)


# ── 整合:_finalize(兩旗標顯式控制) ────────────────────────────────────

@pytest.mark.unit
def test_finalize_flag_off_bit_identical(monkeypatch):
    """A1 關 + SELL_GATE 關 → 無兩層守門時 2:1 多數決照舊賣出。"""
    monkeypatch.delenv("CONSENSUS_DISSENT_WEIGHT", raising=False)
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "0")
    final, tally, n = C._finalize(_votes_21_granite_hold(), "評級：買進")
    assert final == "賣出" and tally == {"買進": 0, "持有": 1, "賣出": 2} and n == 3


@pytest.mark.unit
def test_finalize_a1_on_gate_off_defers(monkeypatch):
    """A1 開、SELL_GATE 關 → granite 落單的賣出改走平手定案(草案=買進)。"""
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "0")
    # 草案=賣出(平手選項內) → 回退草案
    final, _tally, _n = C._finalize(_votes_21_granite_hold(), "評級：賣出")
    assert final == "賣出"
    # 草案=買進(不在平手選項) → 保守持有
    final, _tally, _n = C._finalize(_votes_21_granite_hold(), "評級：買進")
    assert final == "持有"


@pytest.mark.unit
def test_finalize_both_on_sell_downgrades(monkeypatch):
    """A1 開 + SELL_GATE 開(=.166 現況)→ 同場景最終仍降級持有(兩層同向)。"""
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "1")
    final, _tally, _n = C._finalize(_votes_21_granite_hold(), "評級：買進")
    assert final == "持有"


@pytest.mark.unit
def test_finalize_a1_only_catches_buy_split(monkeypatch):
    """A1 獨有价值:買進 2:1 + granite 持有異議(SELL_GATE 抓不到)→ 改平手定案。"""
    monkeypatch.setenv("CONSENSUS_DISSENT_WEIGHT", "1")
    monkeypatch.setenv("CONSENSUS_SELL_GATE", "0")
    votes = [_v(A, "買進"), _v(B, "買進"), _v(G, "持有")]
    final, _t, _n = C._finalize(votes, "評級：持有")
    assert final == "持有"


@pytest.mark.unit
def test_dissent_defer_env_default_off():
    import os
    os.environ.pop("CONSENSUS_DISSENT_WEIGHT", None)
    assert C._dissent_defer_enabled() is False
