"""TDD:C 賣出門檻前後 20 日賣出命中率對照 (scripts/sell_gate_window_compare.py)。

追蹤時程 12-05:新窗賣出命中率 > 舊 66.5% = 門檻有效;持平或更低 = 收緊。
核心 compare_sell_windows 純函式可測;DB 薄殼(_window_sell_evals)另 e2e。@unit。
"""
import pytest

from scripts.sell_gate_window_compare import (
    _fmt_rate,
    compare_sell_windows,
    sell_hit_rate,
)


def _mk(n, hr):
    """n 筆、命中率 hr 的假評估記錄 [{ret, hit}]。"""
    out = []
    for i in range(n):
        hit = i < round(n * hr)
        out.append({"ret": -0.05 if hit else 0.02, "hit": hit})
    return out


def test_sell_hit_rate_empty():
    assert sell_hit_rate([]) == (0, None)


def test_sell_hit_rate_computes():
    n, hr = sell_hit_rate(_mk(40, 0.65))
    assert n == 40
    assert hr is not None
    assert abs(hr - 0.65) < 1e-9


def test_improved_when_new_above_baseline():
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=_mk(50, 0.72),
                               baseline=0.665)
    assert res["verdict"] == "improved"
    assert res["delta_pp"] is not None
    assert res["delta_pp"] > 0


def test_flat_or_worse_when_new_below_baseline():
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=_mk(50, 0.50),
                               baseline=0.665)
    assert res["verdict"] == "flat_or_worse"
    assert res["delta_pp"] < 0


def test_delta_pp_sign_and_scale():
    # 新 0.70 vs 基準 0.665 → +3.5pp
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=_mk(50, 0.70),
                               baseline=0.665)
    assert abs(res["delta_pp"] - 3.5) < 1e-9


def test_insufficient_when_new_window_small():
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=_mk(5, 0.80),
                               baseline=0.665, min_n=20)
    assert res["verdict"] == "insufficient"


def test_insufficient_when_old_window_small():
    res = compare_sell_windows(old_evals=_mk(3, 0.66), new_evals=_mk(50, 0.72),
                               baseline=0.665, min_n=20)
    assert res["verdict"] == "insufficient"


def test_no_baseline_falls_back_to_window_compare():
    # 無基準 → 新 > 舊 才 improved
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=_mk(50, 0.72),
                               baseline=None)
    assert res["verdict"] == "improved"
    assert res["delta_pp"] is None

    res2 = compare_sell_windows(old_evals=_mk(50, 0.72), new_evals=_mk(50, 0.66),
                                baseline=None)
    assert res2["verdict"] == "flat_or_worse"


def test_boundary_new_equals_baseline_is_not_improved():
    # 持平 → flat_or_worse(> 基準才算有效);n=200 讓命中率可精確等於 0.665
    exact = [{"ret": -0.05, "hit": True}] * 133 + [{"ret": 0.02, "hit": False}] * 67
    res = compare_sell_windows(old_evals=_mk(50, 0.66), new_evals=exact,
                               baseline=0.665)
    assert res["new"]["hit_rate"] == pytest.approx(0.665)
    assert res["verdict"] == "flat_or_worse"


def test_fmt_rate_handles_none_and_float():
    """新窗未成熟時 hit_rate=None;main 顯示用 _fmt_rate 防 None 炸裂(e2e 踩到)。"""
    assert _fmt_rate(None) == "n/a"
    assert _fmt_rate(0.665) == "66.5%"
    assert _fmt_rate(0.7) == "70.0%"
