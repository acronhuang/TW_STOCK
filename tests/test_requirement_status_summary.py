"""TDD:requirement_status --summary 週摘要的 exit-code 語意(12-08 #5 假陽性 timer 告警)。

ADR-0016:週摘要是「報告」不是「檢查」——成功印出即任務成功。需求健康度由
record()/alert_transition 在狀態板(requirement_status)管;summary 的 exit code
只該回答「摘要印得出嗎」。但若有任何需求非 pass 就回 1,service 的 OnFailure 會把
「需求紅」誤讀成「排程失敗」→ 每週插一條新 schedule_alerts(12-07 09:13 那條)。
故:有資料可印=0,無資料(狀態板未跑過)=2。
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import scripts.requirement_status as RS  # noqa: E402


class _FakeCol:
    def __init__(self, rows):
        self._rows = rows

    def find(self, q=None):
        return iter(self._rows)


class _FakeDB:
    def __init__(self, rows):
        self.requirement_status = _FakeCol(rows)


def _bad_rows():
    return [
        {"_id": "NFR-QUAL-002", "name": "中期", "status": "fail",
         "since": datetime(2026, 9, 1), "detail": "1/1 未達標"},
        {"_id": "NFR-QUAL-001", "name": "短線", "status": "fail",
         "since": datetime(2026, 9, 1), "detail": "1/1 未達標"},
        {"_id": "FR-OUT-001", "name": "產出", "status": "pass",
         "since": datetime(2026, 12, 1), "detail": ""},
    ]


def test_summary_with_bad_requirements_still_returns_zero(capfd, monkeypatch):
    """需求紅≠排程失敗:摘要印得出就回 0,別讓 OnFailure 每週重開告警。"""
    monkeypatch.setattr(RS, "DB", _FakeDB(_bad_rows()))
    assert RS.summary(datetime(2026, 12, 7, 9, 13)) == 0
    out = capfd.readouterr().out
    assert "3" in out  # 3 條未通過仍被印出


def test_summary_all_pass_returns_zero(capfd, monkeypatch):
    monkeypatch.setattr(RS, "DB", _FakeDB(
        [{"_id": "FR-OUT-001", "name": "產出", "status": "pass",
          "since": datetime(2026, 12, 1), "detail": ""}]))
    assert RS.summary(datetime(2026, 12, 7, 9, 13)) == 0


def test_summary_no_data_returns_two(capfd, monkeypatch):
    """狀態板還沒跑過=真無資料可印,回 2 讓 OnFailure 抓到。"""
    monkeypatch.setattr(RS, "DB", _FakeDB([]))
    assert RS.summary(datetime(2026, 12, 7, 9, 13)) == 2
