"""unit: add_lot(一鍵跟買入口)+ factor_landing_check(當日因子落地哨兵)。

add_lot:append 式單筆入口(ADR-0014 輔助判準 (c) 的「照做」樣本路徑)。
與 replace_lots 的 delete_many({}) 全刪重寫相對:add_lot 只 insert_one +
只重算該代號,不碰其他持倉 —— 測試用 mock db 直接驗證這個隔離性。

factor_landing_check:純決策邏輯測試。db 用假物件(magic mock 回傳預設值),
不碰 mongo、不碰 network;決策表的每個分支都走一遍。
"""
import datetime
import types
from unittest import mock

import pytest

from src.portfolio import lots as L


# ---------- add_lot ----------

class _FakeColl:
    def __init__(self):
        self.inserted = []
        self.deleted = []

    def insert_one(self, doc):
        self.inserted.append(doc)

    def delete_many(self, filter):
        self.deleted.append(filter)


class _FakeDB:
    def __init__(self):
        self.colls = {}
        self.recomputed = []

    def __getitem__(self, name):
        if name not in self.colls:
            self.colls[name] = _FakeColl()
        return self.colls[name]


def _patch_lots(db):
    """把 recompute_position 也擋掉(它會再寫 portfolio_positions)。"""
    return mock.patch.multiple(L, recompute_position=lambda db_, sym: db_.recomputed.append(sym))


def test_add_lot_appends_single_doc():
    db = _FakeDB()
    with _patch_lots(db):
        d = L.add_lot(db, "2330", 100, 250.5, datetime.datetime(2026, 12, 16),
                      from_system=True, note="一鍵跟買")
    lots = db.colls[L.COLL_PORTFOLIO_LOTS]
    assert len(lots.inserted) == 1
    assert lots.deleted == []                      # append:不整表重寫
    assert db.recomputed == ["2330"]               # 只重算該代號
    assert d["from_system"] is True
    assert d["kind"] == "trade"
    assert d["sell_date"] is None


def test_add_lot_validates():
    db = _FakeDB()
    with _patch_lots(db), pytest.raises(ValueError):
        L.add_lot(db, "  ", 100, 10.0, datetime.datetime(2026, 12, 16))
    with _patch_lots(db), pytest.raises(ValueError):
        L.add_lot(db, "2330", 0, 10.0, datetime.datetime(2026, 12, 16))


def test_add_lot_from_system_only_for_trade():
    db = _FakeDB()
    with _patch_lots(db):
        d = L.add_lot(db, "2330", 100, 10.0, datetime.datetime(2026, 12, 16),
                      kind="allocation", from_system=True)
    assert d["from_system"] is None                # allocation 沒有「人的判斷」
    with _patch_lots(db):
        d2 = L.add_lot(db, "2330", 100, 10.0, datetime.datetime(2026, 12, 16))
    assert d2["from_system"] is False              # 預設=手動買進


# ---------- factor_landing_check ----------

FL = pytest.importorskip("scripts.factor_landing_check")


class _FakeFactors:
    def __init__(self, day_counts):
        self.day_counts = day_counts    # {date: total}
        self.cov = {}                   # {date: {field: n}}(測試可事後填)

    def aggregate(self, stages):
        # _recent_factor_days 的 group/sort/limit/project(含當日)
        limit = stages[2]["$limit"]
        for d in sorted(self.day_counts, reverse=True)[:limit]:
            yield {"d": d}

    def count_documents(self, f):
        d = f["date"]
        if hasattr(d, "strftime"):
            d = d.strftime("%Y-%m-%d")
        field = next((k for k in f if k not in ("date",) and f[k] == {"$ne": None}), None)
        if field:
            return self.cov.get(d, {}).get(field, 0)
        return self.day_counts.get(d, 0)


class _FakeDates:
    def __init__(self, trading):
        self.trading = set(trading)

    def find_one(self, f, proj=None):
        if '$gt' in f.get('date', {}):
            after = f['date']['$gt']
            later = [d for d in self.trading if d > after]
            return {"date": min(later)} if later else None
        return {"date": f["date"]} if f["date"] in self.trading else None


class _FakeFactorDB:
    def __init__(self, factors, trading):
        self.stock_factors = _FakeFactors(factors)
        self.trading_dates = _FakeDates(trading)
        self.alerts = []

    # 讓 factor_landing_check 的 db[COLL] 取法也能走(getattr 找不到時)
    def __getattr__(self, name):
        if name == "schedule_alerts":
            class _A:
                inserted = []

                def find_one(self, f):
                    return None

                def create_index(self, *a, **k):
                    pass

                def insert_one(self, d):
                    self.inserted.append(d)
            self._alerts = _A()
            return self._alerts
        raise AttributeError(name)


TODAY = datetime.datetime(2026, 12, 17, 21, 5)


def _mk(factors, trading, monkeypatch, log=None):
    """log: None=無 log / 'tonight'=今晚跑過。now 固定 2026-12-17 21:05(週四)。"""
    db = _FakeFactorDB(factors, trading)
    real_dt = datetime.datetime

    class _DT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 17, 21, 5)

    monkeypatch.setattr(FL, "datetime", _DT)
    monkeypatch.setattr(FL, "_pipeline_ran_tonight", lambda t: log == "tonight")
    return db


# 近期 5 個對照日:12/11~12/15(週五),12/16 是週六無資料
BASE = {
    "2026-12-15": 9500, "2026-12-14": 9480, "2026-12-11": 9470,
    "2026-12-10": 9465, "2026-12-09": 9460,
}


def test_ok_day(monkeypatch, capsys):
    factors = {**BASE, "2026-12-17": 9490}
    # 每欄覆蓋率 = 100%(count_documents 回總數)
    db = _mk(factors, {"2026-12-17"}, monkeypatch)
    db.stock_factors.cov = {d: {f: n for f in FL.FIELDS} for d, n in factors.items()}
    rc = FL.check(db, dry_run=True)
    assert rc == 0
    assert "✅" in capsys.readouterr().out


def test_field_coverage_drop(monkeypatch, capsys):
    """五欄位事件形狀:當日某些欄全缺 → 警報。"""
    factors = {**BASE, "2026-12-17": 9490}
    cov = {d: {f: n for f in FL.FIELDS} for d, n in factors.items()}
    # 當日 5 欄歸零
    bad = list(FL.FIELDS[:5])
    cov["2026-12-17"] = {f: (n if f in FL.FIELDS[5:] else 0)
                         for f, n in cov["2026-12-17"].items()}
    db = _mk(factors, {"2026-12-17"}, monkeypatch)
    db.stock_factors.cov = cov
    rc = FL.check(db, dry_run=True)
    assert rc == 1
    out = capsys.readouterr().out
    assert "落地異常" in out
    for f in bad:
        assert f in out


def test_count_drop(monkeypatch, capsys):
    """pipeline 整段掛一半:筆數少 40%。"""
    factors = {**BASE, "2026-12-17": 5500}
    db = _mk(factors, {"2026-12-17"}, monkeypatch)
    db.stock_factors.cov = {d: {f: n for f in FL.FIELDS} for d, n in factors.items()}
    rc = FL.check(db, dry_run=True)
    assert rc == 1
    assert "筆數" in capsys.readouterr().out


def test_non_trading_day_silent(monkeypatch, capsys):
    """12/17 缺、但表已同步到 12/21 → 明確非交易日,靜默。"""
    db = _mk(BASE, {"2026-12-21"}, monkeypatch)
    assert FL.check(db) == 0
    assert "非交易日" in capsys.readouterr().out


def test_ran_tonight_but_no_data(monkeypatch, capsys):
    """落地失敗:今晚 pipeline log 有、當日資料沒有。"""
    db = _mk(BASE, {"2026-12-17"}, monkeypatch, log="tonight")
    assert FL.check(db) == 1
    assert "已跑但因子未落地" in capsys.readouterr().out


def test_no_log_no_data_trading_day(monkeypatch, capsys):
    """排程都沒跑:trading_dates 明確交易日、無今晚 log。"""
    db = _mk(BASE, {"2026-12-17"}, monkeypatch)
    assert FL.check(db) == 1
    assert "排程沒跑" in capsys.readouterr().out


def test_no_data_weekend_watch(monkeypatch, capsys):
    """週日、無資料、trading_dates 未同步 → 觀望 rc=0。"""
    db = _mk(BASE, set(), monkeypatch)
    real_dt = datetime.datetime

    class _DT(real_dt):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 20, 21, 5)    # 週日
    monkeypatch.setattr(FL, "datetime", _DT)
    assert FL.check(db) == 0
    assert "觀望" in capsys.readouterr().out


def test_baseline_too_small(monkeypatch, capsys):
    """對照基線 <100 筆(新庫)→ 跳過判定。"""
    small = {d: 30 for d in list(BASE)[:4]}    # 對照日各 30 筆 → max 30 < 100
    factors = {**small, "2026-12-17": 9490}
    db = _mk(factors, {"2026-12-17"}, monkeypatch)
    db.stock_factors.cov = {d: {f: n for f in FL.FIELDS} for d, n in factors.items()}
    assert FL.check(db, dry_run=True) == 0
    assert "基線不足" in capsys.readouterr().out


def test_alert_writes_schedule_alerts(monkeypatch, capsys):
    factors = {**BASE, "2026-12-17": 5500}
    db = _mk(factors, {"2026-12-17"}, monkeypatch)
    db.stock_factors.cov = {d: {f: n for f in FL.FIELDS} for d, n in factors.items()}
    monkeypatch.setenv("LINE_SPOOL", "/tmp/nonexistent_spool_for_test.jsonl")
    rc = FL.check(db, dry_run=False, alert=True)
    assert rc == 1
    assert len(db._alerts.inserted) == 1
    assert db._alerts.inserted[0]["source"] == "factor_landing"
