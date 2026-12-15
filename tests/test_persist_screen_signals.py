"""TDD: 基本面選股法的每日落地（謝富旭成長精選、品質成長、阿甘護城河）。"""

import json
from datetime import date

import pytest

from scripts import persist_screen_signals as module


pytestmark = pytest.mark.unit


class FakeScreens:
    """三個掃描的替身；記錄呼叫次數以證明每個掃描每次只算一次。"""

    def __init__(self):
        self.calls = []

    def hsieh_growth(self):
        self.calls.append("hsieh_growth")
        return [{"symbol": "2330", "name": "台積電", "price": 900.0, "dividend_yield": 1.5, "eps_yoy": 20.0}]

    def quality_growth(self):
        self.calls.append("quality_growth")
        return [{"symbol": "2317", "name": "鴻海", "price": 200.0, "roe": 15.5, "opm": 12.0}]

    def agan(self):
        self.calls.append("agan")
        return []


def test_each_screen_is_written_under_its_own_directory_with_the_data_day(tmp_path):
    screens = FakeScreens()

    written = module.persist_all(tmp_path, date(2026, 10, 9), screens)

    assert sorted(path.name for path in written) == [
        "agan_moat_20261009.json",
        "hsieh_growth_20261009.json",
        "quality_growth_20261009.json",
    ]
    assert (tmp_path / "hsieh_growth" / "hsieh_growth_20261009.json").exists()


def test_rows_keep_the_screen_fields_and_the_data_day(tmp_path):
    module.persist_all(tmp_path, date(2026, 10, 9), FakeScreens())

    payload = json.loads((tmp_path / "quality_growth" / "quality_growth_20261009.json").read_text(encoding="utf-8"))

    assert payload["data_date"] == "2026-10-09"
    assert payload["rows"][0]["symbol"] == "2317"
    assert payload["rows"][0]["roe"] == 15.5


def test_an_empty_screen_still_writes_a_file(tmp_path):
    module.persist_all(tmp_path, date(2026, 10, 9), FakeScreens())

    payload = json.loads((tmp_path / "agan_moat" / "agan_moat_20261009.json").read_text(encoding="utf-8"))

    assert payload["rows"] == []


def test_each_screen_runs_exactly_once(tmp_path):
    screens = FakeScreens()

    module.persist_all(tmp_path, date(2026, 10, 9), screens)

    assert sorted(screens.calls) == ["agan", "hsieh_growth", "quality_growth"]


def test_one_failing_screen_does_not_stop_the_others(tmp_path):
    class Broken(FakeScreens):
        def quality_growth(self):
            raise RuntimeError("db down")

    written = module.persist_all(tmp_path, date(2026, 10, 9), Broken())

    assert sorted(path.name for path in written) == ["agan_moat_20261009.json", "hsieh_growth_20261009.json"]
    assert not (tmp_path / "quality_growth").exists()


def test_a_failure_is_reported_through_the_exit_code(tmp_path, monkeypatch):
    class Broken(FakeScreens):
        def agan(self):
            raise RuntimeError("db down")

    monkeypatch.setattr(module, "build_screens", lambda: Broken())
    monkeypatch.setattr(module, "latest_data_day", lambda: date(2026, 10, 9))
    monkeypatch.setattr(module, "RESULTS_DIR", tmp_path)

    assert module.main([]) == 1


def test_ledger_agan_screen_runs_without_liquidity_filter(monkeypatch):
    """12-12 逐檔拆解:agan_moat 負超額是「大市值龍頭+require_liquid」大盤偏重在 2026Q4
    跑輸等權流動性基準。帳本訊號端須關掉 require_liquid(宇宙含冷門優質股、降大盤集中度);
    每日 LINE 的 line_message() 走 daily_recommendations.py 直接呼叫 .screen()(預設 True),
    不經本路徑,故 LINE 端仍保留流動性過濾。"""
    import src.strategy.agan as agan_mod

    calls = []

    class FakeAgan:
        def __init__(self, db):
            pass

        def screen(self, top=None, require_liquid=True):
            calls.append(require_liquid)
            return [{"symbol": "2330", "name": "台積電", "price": 900.0, "roe": 25.0}]

    monkeypatch.setattr(agan_mod, "AganMoatScreen", FakeAgan)

    module.Screens(object()).agan()

    assert calls == [False]


def test_ledger_quality_growth_drops_oversized_avg_lots(monkeypatch):
    """12-15 逐檔拆解:quality_growth 帳本訊號端排除 avg_lots>2000 的大盤股
    (全史 5794 筆 cap 掃描:≤2000 h20 excess +0.96% 優於 ≤3000 的 -0.04%,
    大市值風格因子);缺 avg_lots 的行情行放行。
    只擋帳本,LINE 榜(line_message)直接呼叫 .screen(),不受影響。"""
    import src.strategy.quality_growth as qg_mod

    rows = [
        {"symbol": "2330", "name": "台積電", "price": 900.0, "roe": 25.0, "avg_lots": 9000.0},
        {"symbol": "6205", "name": "中盤", "price": 50.0, "roe": 20.0, "avg_lots": 2500.0},
        {"symbol": "6196", "name": "小中盤", "price": 60.0, "roe": 20.0, "avg_lots": 1800.0},
        {"symbol": "6605", "name": "無成交量", "price": 30.0, "roe": 18.0, "avg_lots": None},
    ]

    class FakeQG:
        def __init__(self, db):
            pass

        def screen(self, top=None):
            return rows

    monkeypatch.setattr(qg_mod, "QualityGrowthScreen", FakeQG)

    kept = module.Screens(object()).quality_growth()

    # cap 由 3000 收到 2000:2500 那批也切掉,只留 ≤2000(6196)與缺 avg_lots(6605)。
    assert [r["symbol"] for r in kept] == ["6196", "6605"]


def test_ledger_agan_universe_is_top_500():
    """12-13:agan_moat 市值宇宙由前 200 放寬到前 500(前 200 尾端大市值群
    2026Q4 跑輸等權基準 h20≈-9%,放寬納入中盤優質股降大盤集中度)。"""
    import src.strategy.agan as agan_mod

    assert agan_mod.AganMoatScreen.TOP_MKTCAP == 500


def test_agan_screen_drops_oversized_avg_lots(monkeypatch):
    """12-15:agan_moat 帳本全史 cap 掃描(1735 筆 long)——avg_lots≤2000 是唯一
    讓 h5/h10/h20 三 horizon 超額全正的 cap(+0.13/+0.20/+0.23%),2500/3000 的
    h20 轉負(-0.19/-0.48%)。cap 放 class 常數 AVG_LOTS_MAX→LINE 榜與帳本一起
    生效(降大盤集中度);>2000 的超大龍頭被切,≤2000 保留。"""
    import src.strategy.agan as agan_mod

    # 宇宙:{sym: 市值資料};avg_volume_lots 依 symbol 回固定值。
    universe = {
        "2330": {"name": "台積電", "price": 900.0, "mktcap": 8e12},
        "6196": {"name": "小中盤", "price": 60.0, "mktcap": 2e11},
        "6205": {"name": "中盤", "price": 50.0, "mktcap": 1.5e11},
    }
    lots_by_sym = {"2330": 9000.0, "6196": 1800.0, "6205": 2500.0}

    class FakeAgan(agan_mod.AganMoatScreen):
        def __init__(self, db):  # 不觸 Mongo
            self.db = db
            self._latest = "2026-12-14"

        def _large_caps(self):
            return universe

        def _latest_roe_debt(self, symbol):
            return 25.0, 30.0

        def _payout_years(self, symbol):
            return 10

    import src.strategy.screen_liquidity as liq
    monkeypatch.setattr(liq, "avg_volume_lots", lambda db, sym, days=20: lots_by_sym.get(sym, 0.0))

    kept = [r["symbol"] for r in FakeAgan(object()).screen()]

    # 2330(9000)、6205(2500)超 cap 被切;6196(1800)保留。
    assert kept == ["6196"]
    assert agan_mod.AganMoatScreen.AVG_LOTS_MAX == 2000.0
