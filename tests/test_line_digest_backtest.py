"""scripts/line_digest_backtest.py 純核心單測(離機,不碰 DB)。"""
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "line_digest_backtest.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("line_digest_backtest", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ── wilson ──────────────────────────────────────────────

def test_wilson_known_value(mod):
    # k=48, n=100 → p=0.48;Wilson 95% CI = (0.3846, 0.5768)。
    lo, hi = mod.wilson(48, 100)
    assert abs(lo - 0.3846) < 0.001
    assert abs(hi - 0.5768) < 0.001


def test_wilson_zero_samples(mod):
    assert mod.wilson(0, 0) == (0.0, 0.0)


def test_wilson_bounds(mod):
    lo, hi = mod.wilson(100, 100)
    assert 0.0 <= lo < hi <= 1.0
    assert hi > 0.9  # 全命中 CI 上界貼近 1


# ── mann_whitney_z ──────────────────────────────────────────────

def test_mann_whitney_positive_when_hits_richer(mod):
    values = [1.0, 2.0, 3.0, 10.0, 11.0, 12.0]
    hits = [False, False, False, True, True, True]
    assert mod.mann_whitney_z(values, hits) > 0


def test_mann_whitney_negative_when_hits_poorer(mod):
    values = [10.0, 11.0, 12.0, 1.0, 2.0, 3.0]
    hits = [True, True, True, False, False, False]
    # 注意 hits 與 values 配對:前三個 hit 組 values 高 → z 應 >0;
    # 若要 z<0,讓 hit 組拿到低值:
    values2 = [1.0, 2.0, 3.0, 10.0, 11.0, 12.0]
    hits2 = [True, True, True, False, False, False]
    assert mod.mann_whitney_z(values, hits) > 0
    assert mod.mann_whitney_z(values2, hits2) < 0


def test_mann_whitney_all_same_group(mod):
    # 沒有 miss → z=0。
    assert mod.mann_whitney_z([1.0, 2.0], [True, True]) == 0.0


def test_mann_whitney_none_excess(mod):
    # excess=None 的筆被濾掉。
    assert mod.mann_whitney_z([None, None], [True, False]) == 0.0


# ── aggregate ──────────────────────────────────────────────

def test_aggregate_basic(mod):
    rows = [(True, 2.0), (True, -1.0), (False, -3.0), (None, None)]
    a = mod.aggregate(rows)
    assert a["n"] == 4
    assert a["measurable"] == 3
    assert a["hits"] == 2
    assert abs(a["hit_rate"] - 2 / 3) < 1e-9
    assert a["ci_lo"] is not None and a["ci_lo"] < a["hit_rate"] < a["ci_hi"]
    assert a["avg_excess_pct"] == pytest.approx((2.0 - 1.0 - 3.0) / 3)
    assert a["med_excess_pct"] == pytest.approx(-1.0)


def test_aggregate_empty(mod):
    a = mod.aggregate([])
    assert a["n"] == 0
    assert a["hit_rate"] is None
    assert a["avg_excess_pct"] is None


def test_aggregate_none_hits_only(mod):
    a = mod.aggregate([(None, 1.0), (None, -2.0)])
    assert a["measurable"] == 0
    assert a["hit_rate"] is None
    assert a["avg_excess_pct"] is not None  # excess 仍在


# ── build_report ──────────────────────────────────────────────

def _row(src, direction, hz, hit, excess):
    return {"source": src, "direction": direction, "horizon": hz,
            "hit": hit, "excess": excess}


def test_build_report_structure(mod):
    rows = [
        _row("team_analysis", "long", 20, True, 1.0),
        _row("team_analysis", "long", 20, True, 3.0),
        _row("team_analysis", "risk_reduce", 20, False, -2.0),
        _row("agan_moat", "long", 20, False, -1.5),
        _row("agan_moat", "long", 20, True, 0.5),
        _row("agan_moat", "long", 20, False, -4.0),
    ]
    report = mod.build_report(rows, (20,))
    # ALL 列:每來源一筆;agan_moat 樣本大 → 排在前面。
    alls = {r["source"]: r for r in report if r["dir"] == "ALL"}
    assert set(alls) == {"team_analysis", "agan_moat"}
    assert alls["team_analysis"]["n"] == 3
    assert alls["agan_moat"]["n"] == 3
    # base rate = 同 horizon 所有來源的 measurable hit。
    expected_base = (2 + 1) / 6  # 3 hits / 6 measurable
    assert alls["team_analysis"]["base_rate"] == pytest.approx(expected_base)
    # team ALL hit = 2/2 = 100% > base → beats_base_pp > 0。
    assert alls["team_analysis"]["beats_base_pp"] > 0
    # 方向列存在。
    dirs = {(r["source"], r["dir"]) for r in report}
    assert ("team_analysis", "risk_reduce") in dirs
    assert ("agan_moat", "long") in dirs
    # 排序:agan_moat 與 team_analysis 樣本同,穩定排序即可,只檢查順序一致。
    order = [r["source"] for r in report if r["dir"] == "ALL" and r["horizon"] == 20]
    assert len(order) == 2


def test_build_report_no_beats_base_for_direction_rows(mod):
    rows = [_row("a", "long", 20, True, 1.0)]
    report = mod.build_report(rows, (20,))
    for r in report:
        if r["dir"] != "ALL":
            assert r["beats_base_pp"] is None


def test_build_report_sorts_by_total_sample_desc(mod):
    rows = [_row("big", "long", 20, True, 1.0) for _ in range(5)]
    rows.append(_row("small", "long", 20, False, -1.0))
    report = mod.build_report(rows, (20,))
    alls = [r for r in report if r["dir"] == "ALL"]
    assert [r["source"] for r in alls] == ["big", "small"]


# ── weekly / drift ──────────────────────────────────────────────

def test_weekly_payload_only_all_rows(mod):
    from datetime import UTC, date, datetime
    rows = [
        _row("a", "long", 20, True, 1.0),
        _row("a", "long", 5, True, 0.5),
        _row("b", "long", 20, False, -1.0),
    ]
    report = mod.build_report(rows, (5, 20))
    payload = mod.weekly_payload(report, date(2026, 12, 12), datetime(2026, 12, 12, tzinfo=UTC))
    assert {p["source"] for p in payload} == {"a", "b"}
    assert {p["horizon"] for p in payload} == {5, 20}
    assert all("dir" not in p for p in payload)
    assert payload[0]["as_of"] == "2026-12-12"


def test_format_drift_orders_by_abs_change(mod):
    from datetime import UTC, datetime
    ts = datetime(2026, 12, 12, tzinfo=UTC)
    current = [
        {"source": "x", "horizon": 20, "hit_rate": 0.60},
        {"source": "y", "horizon": 20, "hit_rate": 0.45},
        {"source": "z", "horizon": 20, "hit_rate": 0.50},
        {"source": "w", "horizon": 5, "hit_rate": 0.99},
    ]
    previous = [
        {"source": "x", "horizon": 20, "hit_rate": 0.55},
        {"source": "y", "horizon": 20, "hit_rate": 0.65},
        {"source": "z", "horizon": 20, "hit_rate": 0.50},
        {"source": "w", "horizon": 5, "hit_rate": 0.10},
    ]
    out = mod.format_drift(current, previous, 20)
    lines = [l for l in out.splitlines() if l.strip()]
    # header + 3 個 20 日 source;w(5 日)不在內。
    assert len(lines) == 4
    body = lines[1:]
    names = [l.split()[0] for l in body]
    assert names[0] == "y"  # -20pp 最大
    assert names[1] == "x"  # +5pp
    assert names[2] == "z"  # 0pp


def test_format_drift_no_previous(mod):
    assert mod.format_drift([{"source": "a", "horizon": 20, "hit_rate": 0.5}], [], 20) == "(無上一輪快照可比)"


# ── format_report ──────────────────────────────────────────────

def test_format_report_renders(mod):
    rows = [_row("team_analysis", "long", 20, True, 1.0),
            _row("team_analysis", "long", 20, True, 2.0)]
    out = mod.format_report(mod.build_report(rows, (20,)))
    assert "team_analysis" in out
    assert "ALL" in out
