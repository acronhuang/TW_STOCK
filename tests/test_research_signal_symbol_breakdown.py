"""scripts/research_signal_symbol_breakdown.py 純核心單測(離機,不碰 DB)。"""
import importlib.util
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "research_signal_symbol_breakdown.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("research_signal_symbol_breakdown", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _row(sym, hit, excess, d):
    return {"symbol": sym, "hit": hit, "excess": excess,
            "entry_date": date.fromisoformat(d), "exit_date": date.fromisoformat(d)}


# ── aggregate_symbol ──────────────────────────────────────

def test_aggregate_symbol_basic(mod):
    rows = [_row("1234", True, 2.0, "2026-10-01"),
            _row("1234", False, -3.0, "2026-10-15"),
            _row("1234", None, None, "2026-11-01")]
    a = mod.aggregate_symbol(rows)
    assert a["n"] == 3
    assert a["measurable"] == 2
    assert a["hits"] == 1
    assert abs(a["hit_rate"] - 0.5) < 1e-9
    assert a["avg_excess_pct"] == pytest.approx(-0.5)
    assert a["best_excess_pct"] == pytest.approx(2.0)
    assert a["worst_excess_pct"] == pytest.approx(-3.0)
    assert a["first"] == date(2026, 10, 1)
    assert a["last"] == date(2026, 11, 1)


def test_aggregate_symbol_all_none(mod):
    a = mod.aggregate_symbol([_row("1", None, None, "2026-10-01")])
    assert a["measurable"] == 0
    assert a["hit_rate"] is None
    assert a["avg_excess_pct"] is None
    assert a["best_excess_pct"] is None


# ── build_breakdown ──────────────────────────────────────────────

def test_build_breakdown_worst_first_best_last(mod):
    rows = (
        [_row("AAA", True, 5.0, "2026-10-01"), _row("AAA", True, 4.0, "2026-10-10")]
        + [_row("BBB", False, -1.0, "2026-10-01"), _row("BBB", False, -2.0, "2026-10-10")]
        + [_row("CCC", False, -8.0, "2026-10-01")]
        + [_row("DDD", True, 1.0, "2026-10-01")]
    )
    bd = mod.build_breakdown(rows, top=2)
    # 依 avg_excess 升序排:CCC(-8) < BBB(-1.5) < DDD(1) < AAA(4.5)。
    # worst top2 = CCC, BBB;best top2(逆序)= AAA, DDD。
    assert [r["symbol"] for r in bd if r.get("rank") == "worst"] == ["CCC", "BBB"]
    assert [r["symbol"] for r in bd if r.get("rank") == "best"] == ["AAA", "DDD"]
    assert all(r["rank"] in ("worst", "best") for r in bd)


def test_build_breakdown_symbol_filter(mod):
    rows = [_row("AAA", True, 5.0, "2026-10-01"), _row("BBB", False, -1.0, "2026-10-01")]
    bd = mod.build_breakdown(rows, symbol="AAA")
    assert len(bd) == 1
    assert bd[0]["symbol"] == "AAA"
    assert "rank" not in bd[0]
    assert mod.build_breakdown(rows, symbol="ZZZ") == []


def test_build_breakdown_top_larger_than_universe(mod):
    rows = [_row(f"S{i}", True if i % 2 else False, float(i - 2), "2026-10-01") for i in range(3)]
    bd = mod.build_breakdown(rows, top=10)
    ranked = {r["symbol"] for r in bd}
    assert len(ranked) == 3  # 不重複、不爆掉


# ── format_breakdown ──────────────────────────────────────────────

def test_format_breakdown_renders(mod):
    rows = [_row("AAA", True, 5.0, "2026-10-01")]
    bd = mod.build_breakdown(rows, symbol="AAA")
    out = mod.format_breakdown(bd)
    assert "AAA" in out
    assert "100" in out  # hit% = 100


def test_format_breakdown_none_values(mod):
    rows = [_row("AAA", None, None, "2026-10-01")]
    bd = mod.build_breakdown(rows, symbol="AAA")
    out = mod.format_breakdown(bd)
    assert "n/a" in out
