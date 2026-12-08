"""TDD: 收盤彙整發 LINE 前多一道 .166 Hermes 比對確認——
verdict JSON 解析要穩、失敗不阻塞推播、驗證記錄要落地、訊息要標記狀態。"""

from datetime import datetime

import pytest

from scripts import evening_digest as d

pytestmark = pytest.mark.unit

MSG = "📮 收盤彙整 12/08\n\n加權收盤 22,345（+1.2%）\n2548 華固 收盤 152 元 +3.4%"


# ---------------------------------------------------------------- prompt
def test_build_verify_prompt_contains_report_and_contract():
    p = d.build_verify_prompt([MSG], "20261208")
    assert "20261208" in p
    assert "22,345" in p                      # 報告內容要原樣餵進去
    assert "唯讀" in p and "比對" in p
    assert '"verdict"' in p                   # JSON 輸出契約
    assert "ok" in p and "issues" in p and "fail" in p
    assert "2548" in p                        # 個股代號在比對要點範圍


# ------------------------------------------------------------ condense
def test_condense_for_verify_keeps_header_and_digit_lines():
    body = "北大四大法則 12/08\n" + "這是沒有數字的一行說明文字\n" + "\n".join(
        f"2548 華固 收盤 {100+i} 元 +{i}%" for i in range(40))
    out = d._condense_for_verify(body)
    first = out.splitlines()[0]
    assert first.startswith("北大四大法則")          # 標題保留
    assert "沒有數字的一行說明文字" not in out      # 無數字行砍掉
    assert "2548 華固 收盤 100 元" in out           # 數字行保留
    kept = [ln for ln in out.splitlines() if "華固" in ln]
    assert len(kept) == 25                          # 前 25 筆
    assert "略" in out                              # 有省略標記


def test_condense_for_verify_small_body_unchanged_content():
    out = d._condense_for_verify("A 12/08\n2548 收盤 152\n1593 收盤 88")
    assert out.count("\n") == 2
    assert "152" in out and "88" in out


def test_build_verify_prompt_condenses_report():
    body = "12/08 收盤彙整\n" + "\n".join(
        f"520{i:02d} 某股 {10+i} 元 +1.2%" for i in range(60))
    p = d.build_verify_prompt([body], "20261208")
    # 濃縮後報告段不會塞進全部 60 筆
    assert p.count("某股") <= 25
    assert "濃縮" in p
    assert "mcp__twstock__" in p                    # 提示工具家族名


# ------------------------------------------------------------ parse_verdict
def test_parse_verdict_ok_with_prose_before_json():
    answer = "我查了資料庫，大盤收盤價對得上。\n{\"verdict\":\"ok\",\"issues\":[],\"verified_items\":[\"大盤收盤\",\"2548 收盤價\"]}"
    v, issues, verified = d.parse_verdict(answer)
    assert v == "ok" and issues == []
    assert verified == ["大盤收盤", "2548 收盤價"]


def test_parse_verdict_issues_list():
    answer = '{"verdict":"issues","issues":["加權收盤價與 DB 差 0.3%","資料日為前一日"],"verified_items":["2548 收盤價"]}'
    v, issues, verified = d.parse_verdict(answer)
    assert v == "issues" and len(issues) == 2 and verified == ["2548 收盤價"]


def test_parse_verdict_fail():
    answer = '判定不符。\n{"verdict":"fail","issues":["dailypicks 2636 名稱對不上"],"verified_items":[]}'
    v, issues, _ = d.parse_verdict(answer)
    assert v == "fail" and "2636" in issues[0]


def test_parse_verdict_takes_last_json():
    answer = ('舊的 {"verdict":"ok","issues":[],"verified_items":[]}\n'
              '更正 {"verdict":"issues","issues":["法人數據量級不符"],"verified_items":[]}')
    v, issues, _ = d.parse_verdict(answer)
    assert v == "issues" and "法人數據量級不符" in issues


def test_parse_verdict_no_json_is_unknown():
    assert d.parse_verdict("我比對完了，都對") == ("unknown", [], [])


def test_parse_verdict_malformed_json_is_unknown():
    assert d.parse_verdict('{"verdict":"ok",,,}') == ("unknown", [], [])


def test_parse_verdict_bad_verdict_value_is_unknown():
    assert d.parse_verdict('{"verdict":"maybe","issues":[],"verified_items":[]}')[0] == "unknown"


def test_parse_verdict_case_insensitive_verdict():
    v, _, _ = d.parse_verdict('{"verdict":"OK","issues":[],"verified_items":[]}')
    assert v == "ok"


# ------------------------------------------------------------ annotate_msgs
def test_annotate_ok_adds_confirmed_head_and_keeps_body():
    out, status = d.annotate_msgs([MSG], "ok", [], ["大盤收盤", "2548 收盤價"], "")
    assert status.startswith("ok")
    assert out[0].startswith("✅ Hermes 已比對確認無誤")
    assert "22,345" in out[0] and "2548 華固" in out[0]   # 原內容不被吃掉
    assert "大盤收盤、2548 收盤價" in out[0]


def test_annotate_issues_lists_each_issue():
    out, status = d.annotate_msgs([MSG], "issues", ["收盤價差 0.3%", "資料日舊一天"], [], "")
    assert "2 項待人工核對" in out[0]
    assert "⚠️ 收盤價差 0.3%" in out[0] and "⚠️ 資料日舊一天" in out[0]
    assert "22,345" in out[0]
    assert "issues" in status


def test_annotate_fail_marks_unverified():
    out, status = d.annotate_msgs([MSG], "fail", ["2548 收盤價不符"], [], "")
    assert "❌" in out[0] and "未完全驗證" in out[0]
    assert status.startswith("fail")


def test_annotate_hermes_error_says_unverified_but_still_sends():
    out, status = d.annotate_msgs([MSG], "", [], [], "逾時（300 秒）")
    assert "⏳" in out[0] and "逾時（300 秒）" in out[0]
    assert "未經驗證" in out[0]
    assert "22,345" in out[0]                 # 原文照樣帶走
    assert "驗證未完成" in status


def test_annotate_trims_long_issues_list():
    issues = [f"問題{n}" for n in range(20)]
    out, _ = d.annotate_msgs([MSG], "issues", issues, [], "")
    assert out[0].count("⚠️ 問題") == 8


def test_annotate_caps_overlong_first_message():
    big = MSG + "\n" + "內容\n" * 1500
    out, _ = d.annotate_msgs([big], "ok", [], ["x"], "")
    assert len(out[0]) <= d.MSG_CAP


# --------------------------------------------------------- verify_with_hermes
def test_verify_with_hermes_ok_path_writes_audit_and_annotates(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "VERIFY_DIR", tmp_path)
    now = datetime(2026, 12, 8, 22, 5)
    ask = lambda q: ('{"verdict":"ok","issues":[],"verified_items":["大盤收盤"]}', "")
    new_msgs, status, answer = d.verify_with_hermes([MSG], "20261208", ask=ask, now=now)
    assert status.startswith("ok")
    assert new_msgs[0].startswith("✅ Hermes 已比對確認無誤")
    audit = tmp_path / "verify_evening_20261208.md"
    assert audit.exists()
    text = audit.read_text(encoding="utf-8")
    assert "20261208" in text and "22,345" in text   # prompt（含報告）要落地
    assert "大盤收盤" in text                          # 原始回答要落地


def test_verify_with_hermes_error_path_still_returns_msgs(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "VERIFY_DIR", tmp_path)
    now = datetime(2026, 12, 8, 22, 5)
    ask = lambda q: ("", "逾時（300 秒）")
    new_msgs, status, answer = d.verify_with_hermes([MSG], "20261208", ask=ask, now=now)
    assert status == "驗證未完成：逾時（300 秒）"
    assert "⏳" in new_msgs[0] and "22,345" in new_msgs[0]
    audit = tmp_path / "verify_evening_20261208.md"
    assert audit.exists() and "逾時（300 秒）" in audit.read_text(encoding="utf-8")


def test_verify_with_hermes_unknown_verdict_marks_unverified(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "VERIFY_DIR", tmp_path)
    ask = lambda q: ("我查完了，應該都沒問題。", "")
    new_msgs, status, _ = d.verify_with_hermes([MSG], "20261208", ask=ask,
                                               now=datetime(2026, 12, 8))
    assert status == "unknown（verdict 解析失敗）"
    assert "⏳" in new_msgs[0]


# ---------------------------------------------------------- ask_hermes_verify
def test_ask_hermes_verify_missing_hermes_returns_error(monkeypatch):
    monkeypatch.setattr(d, "HERMES", d.Path("/nonexistent/hermes"))
    answer, error = d.ask_hermes_verify("測試")
    assert answer == "" and "找不到 Hermes" in error


def test_ask_hermes_verify_bounded_by_max_iterations_and_kill_timeout(monkeypatch, tmp_path):
    """oneshot 不吃 --max-turns flag，改用 HERMES_MAX_ITERATIONS 限制輪次；
    timeout -k 確保逾時把模型 worker 殺掉。"""
    calls = {}

    class FakeCompleted:
        returncode = 0
        stdout = '{"verdict":"ok","issues":[],"verified_items":[]}'
        stderr = ""

    def fake_run(cmd, **kw):
        calls["cmd"] = cmd
        calls["env"] = kw.get("env", {})
        return FakeCompleted()

    monkeypatch.setattr(d.subprocess, "run", fake_run)
    monkeypatch.setattr(d, "HERMES", tmp_path / "hermes")
    (tmp_path / "hermes").write_text("x")
    d.ask_hermes_verify("測試")
    cmd = calls["cmd"]
    assert cmd[0] == "timeout" and cmd[1] == "-k"
    prompt_idx = cmd.index("-z")
    assert cmd[prompt_idx + 1] == "測試"
    assert "--max-turns" not in cmd                       # oneshot 會把它當成 subcommand
    assert calls["env"]["HERMES_MAX_ITERATIONS"] == str(d.VERIFY_MAX_TURNS)
    assert d.VERIFY_MAX_TURNS <= 12


def test_ask_hermes_verify_recovers_stdout_on_timeout(monkeypatch, tmp_path):
    """timeout 到期（rc=124）但 stdout 已有完整 verdict JSON → 仍算驗證成功。"""

    class FakeCompleted:
        returncode = 124
        stdout = '我查完了。\n{"verdict":"ok","issues":[],"verified_items":["大盤收盤"]}'
        stderr = ""

    monkeypatch.setattr(d.subprocess, "run", lambda *a, **kw: FakeCompleted())
    monkeypatch.setattr(d, "HERMES", tmp_path / "hermes")
    (tmp_path / "hermes").write_text("x")
    answer, error = d.ask_hermes_verify("測試")
    assert error == "" and "verdict" in answer


def test_ask_hermes_verify_timeout_no_output(monkeypatch, tmp_path):
    class FakeCompleted:
        returncode = 124
        stdout = ""
        stderr = ""

    monkeypatch.setattr(d.subprocess, "run", lambda *a, **kw: FakeCompleted())
    monkeypatch.setattr(d, "HERMES", tmp_path / "hermes")
    (tmp_path / "hermes").write_text("x")
    answer, error = d.ask_hermes_verify("測試")
    assert answer == "" and "逾時" in error


# -------------------------------------------------------------- end-to-end
def test_e2e_spool_to_verified_messages(tmp_path):
    """spool → build_digests → verify_with_hermes(ok) → 第一則帶 ✅ 頭、原文保留。"""
    spool = tmp_path / "spool.jsonl"
    spool.write_text(
        '{"body": "北大四大法則 12/08\\n2548 華固 觸發減碼條件"}\n'
        '{"body": "量價掃描 12/08\\n1593 成交量倍增"}\n',
        encoding="utf-8")
    entries = [__import__("json").loads(ln) for ln in spool.read_text(encoding="utf-8").splitlines() if ln.strip()]
    msgs = d.build_digests(entries)
    assert len(msgs) >= 1
    ask = lambda q: ('{"verdict":"ok","issues":[],"verified_items":["2548 觸發點"]}', "")
    new_msgs, status, _ = d.verify_with_hermes(msgs, "20261208", ask=ask,
                                               now=datetime(2026, 12, 8))
    assert status.startswith("ok")
    assert new_msgs[0].startswith("✅ Hermes 已比對確認無誤")
    assert "北大四大法則" in new_msgs[0]
    # 非第一則不受影響
    assert not any(m.startswith("✅") for m in new_msgs[1:])
