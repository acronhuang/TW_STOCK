"""TDD: Hermes 交叉命中主動分析——名單解析、逾時與失敗要看得見、摘要檔不能寫一半。"""

import json
from datetime import datetime

import pytest

from scripts import hermes_cross_digest as d

pytestmark = pytest.mark.unit


def _picks(tmp_path, date_str="20261207", cross=None):
    path = tmp_path / "results" / "daily_picks" / f"picks_{date_str}_203859.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"cross_reference": cross or []}, ensure_ascii=False), encoding="utf-8")
    return path


def test_cross_symbols_keeps_only_multi_strategy_and_dedupes(tmp_path):
    cross = [
        ["2548", {"name": "華固", "sources": ["因子", "蔡森"]}],
        ["1593", {"name": "祺驊", "sources": ["因子"]}],          # 單策略
        ["2548", {"name": "華固", "sources": ["因子", "蔡森"]}],   # 重複
        ["bad_entry", {"sources": ["a"]}],
        "wrong_shape",
    ]
    out = d.cross_symbols(_picks(tmp_path, cross=cross))
    assert out == [("2548", "華固", "因子/蔡森")]


def test_cross_symbols_caps_at_max(tmp_path):
    cross = [[f"{1000 + n}", {"name": f"N{n}", "sources": ["a", "b"]}] for n in range(30)]
    out = d.cross_symbols(_picks(tmp_path, cross=cross))
    assert len(out) == d.MAX_SYMBOLS


def test_latest_picks_none_when_empty_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "PICKS_DIR", tmp_path)
    assert d.latest_picks("20261207") is None


def test_latest_picks_returns_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "PICKS_DIR", tmp_path)
    (tmp_path / "picks_20261207_203000.json").write_text("{}", encoding="utf-8")
    (tmp_path / "picks_20261207_203859.json").write_text("{}", encoding="utf-8")
    p = d.latest_picks("20261207")
    assert p is not None and p.name == "picks_20261207_203859.json"


def test_question_names_symbol_sources_and_forbids_english_fields():
    q = d.build_question("2548", "華固", "因子/蔡森")
    assert q.startswith("2548 華固")
    assert "估值" in q and "法人" in q and "研判" in q
    assert "中文名稱" in q


def _fake_ask(answers):
    calls = []

    def ask(question):
        calls.append(question)
        return answers[len(calls) - 1]

    ask.calls = calls
    return ask


def test_collect_keeps_errors_per_symbol():
    ask = _fake_ask([("答一", ""), ("", "逾時（240 秒）")])
    items = [("2548", "華固", "因子/蔡森"), ("2636", "台驊", "因子/謝富旭")]
    results = d.collect(items, ask)
    assert [r["symbol"] for r in results] == ["2548", "2636"]
    assert results[0]["answer"] == "答一" and results[0]["error"] == ""
    assert results[1]["error"] == "逾時（240 秒）"
    assert "2548" in ask.calls[0] and "2636" in ask.calls[1]


def test_collect_marks_rest_not_run_when_budget_exhausted():
    ticks = iter([0, 0, 100, 100, 100])
    items = [("a", "A", "x/y"), ("b", "B", "x/y"), ("c", "C", "x/y")]
    results = d.collect(items, _fake_ask([("1", ""), ("2", "")]), budget=50, clock=lambda: next(ticks))
    assert [r["error"] for r in results] == ["", "未執行（超過時間預算）", "未執行（超過時間預算）"]


def test_render_shows_each_symbol_and_counts_failures():
    results = [
        {"symbol": "2548", "name": "華固", "sources": "因子/蔡森", "answer": "研判文字", "error": ""},
        {"symbol": "2636", "name": "台驊", "sources": "因子/謝富旭", "answer": "", "error": "逾時"},
    ]
    text = d.render("2026-12-07 22:00", "20261207", results)
    assert "## 2548 華固" in text and "## 2636 台驊" in text
    assert "失敗 1 檔" in text and "【失敗】逾時" in text


def test_write_atomic_replaces_not_appends(tmp_path):
    p = tmp_path / "out.md"
    d.write_atomic(p, "v1")
    d.write_atomic(p, "v2")
    assert p.read_text(encoding="utf-8") == "v2"
