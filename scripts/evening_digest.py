#!/usr/bin/env python3
"""
收盤後通知彙整（降噪）
=====================
收盤後各分析腳本以 LINE_SPOOL 模式執行 → 不即時發，改把訊息暫存到 spool 檔。
本腳本在全部分析跑完後執行：讀 spool → 依主題分類 → 每則來源濃縮（表頭+前幾行）
→ 彙整成 2-3 則統一推播，把 ~15 則降到 2-3 則。完整明細仍在 dashboard(:8501)/CSV。

分三主題（固定順序）：
  ① 持倉/風險   北大四大法則日檢、止損清單、價格跌破、資料完整度
  ② 選股機會   團隊分析、選股推薦、存股法、存股成長、品質成長、阿甘投資法
  ③ 量價/籌碼   全市場量價掃描、主力散戶籌碼、量價×籌碼雙訊號、OBV底部背離

用法：
    LINE_SPOOL=/path/spool.jsonl python3 scripts/evening_digest.py            # 讀預設spool→驗證→發
    python3 scripts/evening_digest.py --spool /path/spool.jsonl --dry-run     # 只印不發（含驗證）
    python3 scripts/evening_digest.py --spool /path/spool.jsonl --skip-verify # 跳過 Hermes 驗證直接發

發 LINE 前多一道「.166 Hermes 比對確認」：把彙整訊息交給 .166 的 Hermes
（唯讀 MCP，走 hermes_readonly_mcp 守衛外掛）比對 DB/API 實數（收盤價、
dailypicks、法人數據、資料日），回傳 JSON 判定：
  ok     → 原樣發送
  issues → 發送，但第一則附加問題清單（⚠️ 待人工核對）
  fail   → 數據對不上，發送並標記未驗證
  Hermes 逾時/無輸出 → 照常發送，標記「驗證未完成」
原始回答落地 logs/hermes_digest/verify_evening_<YYYYMMDD>.md 供稽核。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 主題路由：命中任一關鍵字（比對訊息前 120 字）即歸入該主題。順序即輸出順序。
THEMES = [
    ("🧭 持倉/風險", [
        "北大四大法則", "持倉風控", "止損檢查", "今日警報摘要", "價格跌破", "資料完整度",
        "資料自癒", "自癒後", "自癒完成",
    ]),
    ("💡 選股機會", [
        "團隊分析", "選股推薦", "存股法", "存股成長", "品質成長", "阿甘投資法",
        "謝富旭", "護城河",
    ]),
    ("📊 量價/籌碼", [
        "量價掃描", "主力/散戶籌碼", "籌碼研判", "雙訊號", "量價×籌碼", "OBV", "底部背離",
        "VCP", "波動收縮",
    ]),
]

PER_SOURCE_LINES = 10      # 每則來源濃縮保留的內容行數（表頭另計）
MSG_CAP = 4900             # 單則 LINE 上限（保守，<5000）


def _route(body: str) -> int:
    head = body[:120]
    for i, (_, kws) in enumerate(THEMES):
        if any(k in head for k in kws):
            return i
    return -1


def _condense(body: str) -> str:
    """濃縮單則：表頭 + 前 PER_SOURCE_LINES 行內容，其餘略。"""
    lines = [ln for ln in body.splitlines() if ln.strip() != ""]
    if not lines:
        return ""
    head, rest = lines[0], lines[1:]
    kept = rest[:PER_SOURCE_LINES]
    out = [head] + kept
    if len(rest) > PER_SOURCE_LINES:
        out.append(f"  …另 {len(rest) - PER_SOURCE_LINES} 行（完整見 :8501 / CSV）")
    return "\n".join(out)


MERGE = [[0, 1], [2]]   # 持倉風險 + 選股機會 併一則；量價/籌碼 獨立（3 則→2 則降量）


def _cap(body):
    if len(body) > MSG_CAP:
        return body[:MSG_CAP - 20].rstrip() + "\n…（超出略，見 :8501）"
    return body


def build_digests(entries: list[dict]) -> list[str]:
    buckets: list[list[str]] = [[] for _ in THEMES]
    misc: list[str] = []
    for e in entries:
        body = (e.get("body") or "").strip()
        if not body:
            continue
        idx = _route(body)
        (buckets[idx] if idx >= 0 else misc).append(_condense(body))

    date_str = datetime.now().strftime("%m/%d")
    msgs = []
    for group in MERGE:
        secs = [(THEMES[i][0] + "\n" + "\u2500" * 18 + "\n" + "\n\n".join(buckets[i]))
                for i in group if buckets[i]]
        if not secs:
            continue
        if len(secs) > 1:
            combined = "\U0001f4ee 收盤彙整 " + date_str + "\n\n" + "\n\n".join(secs)
            if len(combined) <= MSG_CAP:
                msgs.append(combined)          # 正常：併成一則
            else:
                for sec in secs:               # 爆量：拆回各主題,避免截掉 dailypicks 等
                    msgs.append(_cap(date_str + " 收盤彙整\n\n" + sec))
        else:
            msgs.append(_cap(date_str + " 收盤彙整\n\n" + secs[0]))

    if misc:
        mbody = "\U0001f539 其他  " + date_str + "\n" + "\u2500" * 18 + "\n" + "\n\n".join(misc)
        if msgs and len(msgs[-1]) + len(mbody) + 2 <= MSG_CAP:
            msgs[-1] = msgs[-1] + "\n\n" + mbody
        else:
            msgs.append(_cap(mbody))
    return msgs


def build_full_sections(entries):
    """依主題分組,保留**完整未濃縮**內容(網頁用,無字數限制)。"""
    buckets = [[] for _ in THEMES]
    misc = []
    for e in entries:
        body = (e.get("body") or "").strip()
        if not body:
            continue
        idx = _route(body)
        (buckets[idx] if idx >= 0 else misc).append(body)
    sections = []
    for i, (name, _) in enumerate(THEMES):
        if buckets[i]:
            sections.append({"theme": name, "sources": buckets[i]})
    if misc:
        sections.append({"theme": "\U0001f539 其他", "sources": misc})
    return sections


def _persist(msgs, entries, sent_ok=None, verify_status=None):
    """把彙整訊息落地 digest_history,供 dashboard「每日快訊」查閱(即使 LINE 發不出去)。"""
    try:
        from pymongo import MongoClient
        now = datetime.now()
        day = datetime(now.year, now.month, now.day)
        db = MongoClient("localhost", 27017)["tw_stock_analysis"]
        doc = {
            "date": day,
            "date_str": day.strftime("%Y-%m-%d"),
            "generated_at": now,
            "entry_count": len(entries),
            "messages": [{"seq": i, "text": m, "chars": len(m)}
                         for i, m in enumerate(msgs, 1)],
            "full_sections": build_full_sections(entries),
        }
        if sent_ok is not None:
            doc["sent_ok"] = sent_ok
        if verify_status is not None:
            doc["hermes_verify"] = verify_status
        db.digest_history.update_one(
            {"date_str": day.strftime("%Y-%m-%d")},
            {"$set": doc},
            upsert=True,
        )
        print(f"📥 digest 已落地 digest_history（{day.strftime('%Y-%m-%d')}, {len(msgs)} 則）")
    except Exception as e:
        print(f"⚠️ digest 落地失敗（不影響推播）: {e}")


# --------------------------------------------------------------------------
# .166 Hermes 比對確認（發 LINE 前）
# --------------------------------------------------------------------------
HERMES = Path.home() / ".local" / "bin" / "hermes"
HERMES_WORKDIR = Path.home() / "hermes_work"   # 中性目錄，避免吃進專案 CLAUDE.md
VERIFY_TIMEOUT = 1800                         # .27 小模型每次 MCP 查詢約 4-5 分（18GB 單模型串行），5-6 項比對需要 20-30 分（與 cross digest 1800s 同預算）
VERIFY_MAX_TURNS = 8                          # 工具輪次上限：.27 每輪 3-5 分，8 輪內收不到 verdict 就標「未經驗證」照常發
VERIFY_DIR = ROOT / "logs" / "hermes_digest"


def _condense_for_verify(body: str, keep: int = 25) -> str:
    """驗證用濃縮：只留標題行（首行）+ 含數字/代號的前 keep 筆資料行。

    .27 小模型每輪要把整份 prompt 重新過一遍；12KB 報告 = 5-6K token/輪，
    8 輪就 20+ 分。濃縮成 3-4KB 後每輪省一半，才塞得進 1800s 預算。
    被砍的資料行本來就標了「完整見 :8501 / CSV」，模型不需要逐行核。
    """
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if not lines:
        return ""
    head, rest = lines[0], lines[1:]
    kept = [ln for ln in rest if any(c.isdigit() for c in ln)][:keep]
    out = [head] + kept
    if len([ln for ln in rest if any(c.isdigit() for c in ln)]) > keep:
        out.append("  …（其餘資料行略，完整見 :8501 / CSV）")
    return "\n".join(out)


def build_verify_prompt(msgs: list[str], date_str: str) -> str:
    """把彙整訊息 + 比對規則 + 輸出契約餵給 Hermes。"""
    body = "\n\n".join(_condense_for_verify(m) for m in msgs)
    return (
        f"以下是台股收盤彙整報告（資料日 {date_str}，已濃縮關鍵數字）。"
        "你可用 mcp__twstock__ 唯讀工具（stock_data/market_data/portfolio_data 等）"
        "比對報告裡的關鍵數字，確認無誤或列出問題。比對要點：\n"
        "1. 大盤收盤指數（加權/加權股價指數收盤值、漲跌）\n"
        "2. 資料日期是否為最新交易日（勿用前一日舊價）\n"
        "3. 報告點名個股的當日收盤價/漲跌幅是否與資料庫一致\n"
        "4. dailypicks/選股推薦的代號與名稱是否對得上\n"
        "5. 三大法人買賣超數字（若有）量級是否合理\n"
        "工具預算有限：每個工具最多呼叫 2 次，每項比對要點查到就引用，"
        "查不到的項目標「無法驗證」即跳過，不要反覆重試同一查詢。\n"
        "數字只引用查詢結果；查不到的項目標「無法驗證」，不要猜。\n"
        "最後一行**只**回傳一個 JSON（不要任何其他文字）："
        '{"verdict":"ok"|"issues"|"fail","issues":["問題1","問題2"],'
        '"verified_items":["已比對且正確的項目1","項目2"]}'
        "\n\n===== 收盤彙整報告（濃縮） =====\n" + body
    )


def ask_hermes_verify(prompt: str, timeout: int = VERIFY_TIMEOUT) -> tuple[str, str]:
    """回 (答案文字, 錯誤訊息)；與 hermes_cross_digest 同模式。

    .27 小模型每次 tool_call 回傳要 3-5 分，比對這類多查詢任務必須用
    --max-turns 限制輪次才收得到 verdict JSON；timeout -k 確保逾時時
    把模型 worker 一起殺掉，不留孤兒進程吃 GPU。
    """
    if not HERMES.exists():
        return "", f"找不到 Hermes：{HERMES}"
    env = {**os.environ,
           "PATH": f"{HERMES.parent}:{os.environ.get('PATH', '')}",
           "HERMES_MAX_ITERATIONS": str(VERIFY_MAX_TURNS)}  # oneshot 不支援 --max-turns flag
    try:
        done = subprocess.run(
            ["timeout", "-k", "20", str(timeout),
             str(HERMES), "-z", prompt],
            cwd=str(HERMES_WORKDIR),
            capture_output=True, text=True, timeout=timeout + 40, env=env, check=False,
        )
    except subprocess.TimeoutExpired:
        return "", f"逾時（{timeout} 秒）"
    except OSError as error:
        return "", f"無法執行 Hermes：{error}"
    text = done.stdout.strip()
    if done.returncode not in (0, 124):     # 124 = timeout 到期，stdout 可能仍有完整答案
        return "", f"Hermes 結束碼 {done.returncode}：{done.stderr.strip()[-200:]}"
    if text:
        return text, ""
    if done.returncode == 124:
        return "", f"逾時（{timeout} 秒，無輸出）"
    return "", "Hermes 沒有輸出"


def parse_verdict(answer: str) -> tuple[str, list[str], list[str]]:
    """從 Hermes 回答抽出最後一個 verdict JSON；解析不到回 ("unknown", ...)。"""
    matches = re.findall(r'\{[^{}]*"verdict"[^{}]*\}', answer, re.DOTALL)
    if not matches:
        return "unknown", [], []
    try:
        obj = json.loads(matches[-1])
    except json.JSONDecodeError:
        return "unknown", [], []
    verdict = str(obj.get("verdict", "unknown")).strip().lower()
    issues = [str(x) for x in obj.get("issues", []) if str(x).strip()]
    verified = [str(x) for x in obj.get("verified_items", []) if str(x).strip()]
    if verdict not in ("ok", "issues", "fail"):
        verdict = "unknown"
    return verdict, issues, verified


def annotate_msgs(msgs: list[str], verdict: str, issues: list[str],
                  verified: list[str], hermes_error: str) -> tuple[list[str], str]:
    """依驗證結果調整要發的訊息；回 (新訊息清單, 稽核狀態字串)。"""
    if hermes_error:
        note = (f"⏳ Hermes 比對驗證未完成（{hermes_error}），"
                f"以下數據未經驗證，請自行核對 :8501。\n\n")
        return ([_cap(note + msgs[0])] + msgs[1:], f"驗證未完成：{hermes_error}")

    head = []
    if verdict == "ok":
        v = "、".join(verified[:5])
        head.append(f"✅ Hermes 已比對確認無誤{('（' + v + '）') if v else ''}。\n\n")
        status = f"ok（已驗證 {len(verified)} 項）"
    elif verdict == "issues":
        li = "\n".join(f"  ⚠️ {x}" for x in issues[:8])
        head.append(f"⚠️ Hermes 比對發現 {len(issues)} 項待人工核對：\n{li}\n\n")
        status = f"issues（{len(issues)} 項待核對）"
    elif verdict == "fail":
        li = "\n".join(f"  ❌ {x}" for x in issues[:8])
        head.append(f"❌ Hermes 比對判定數據對不上{len(issues)} 項，本則未完全驗證：\n{li}\n\n")
        status = f"fail（{len(issues)} 項不符）"
    else:
        head.append("⏳ Hermes 回答解析不到 verdict，以下數據未經驗證，請自行核對。\n\n")
        status = "unknown（verdict 解析失敗）"
    if head:
        first = _cap(head[0] + msgs[0])
        return ([first] + msgs[1:], status)
    return msgs, status


def verify_with_hermes(msgs: list[str], date_str: str,
                       ask=ask_hermes_verify,
                       now=None) -> tuple[list[str], str, str]:
    """回 (新訊息清單, 稽核狀態, 原始 Hermes 回答)。dry-run/失敗都保留原訊息。"""
    now = now or datetime.now()
    prompt = build_verify_prompt(msgs, date_str)
    answer, error = ask(prompt)
    path = VERIFY_DIR / f"verify_evening_{now.strftime('%Y%m%d')}.md"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            f"# 收盤彙整 Hermes 比對驗證 {now.strftime('%Y-%m-%d %H:%M')}\n\n"
            f"資料日 {date_str}；Hermes 錯誤：{error or '無'}\n\n"
            f"## Prompt\n\n```\n{prompt}\n```\n\n## 回答\n\n"
            f"{answer or '（空）'}\n",
            encoding="utf-8")
        os.replace(tmp, path)
        print(f"🔎 驗證記錄已寫入 {path}")
    except OSError as e:
        print(f"⚠️ 驗證記錄寫入失敗（不影響推播）: {e}")
    if error:
        new_msgs, status = annotate_msgs(msgs, "", [], [], error)
        print(f"🔎 Hermes 比對結果：{status}")
        return new_msgs, status, answer
    verdict, issues, verified = parse_verdict(answer)
    new_msgs, status = annotate_msgs(msgs, verdict, issues, verified, "")
    print(f"🔎 Hermes 比對結果：{status}")
    return new_msgs, status, answer


def main():
    ap = argparse.ArgumentParser(description="收盤後通知彙整降噪")
    ap.add_argument("--spool", default=os.getenv("LINE_SPOOL"),
                    help="spool 檔路徑（預設讀 LINE_SPOOL 環境變數）")
    ap.add_argument("--dry-run", action="store_true", help="只印不發、不清 spool")
    ap.add_argument("--skip-verify", action="store_true",
                    help="跳過 Hermes 比對確認直接發（排錯用）")
    args = ap.parse_args()

    if not args.spool:
        print("⚠️ 未指定 --spool 或 LINE_SPOOL"); return
    sp = Path(args.spool)
    if not sp.exists():
        print(f"（spool 不存在，無事可做）: {sp}"); return

    entries = []
    for line in sp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            entries.append({"body": line})   # 容錯：非 JSON 行當純文字

    if not entries:
        print("（spool 為空）"); return

    msgs = build_digests(entries)
    print(f"讀入 {len(entries)} 則 → 彙整成 {len(msgs)} 則")
    _persist(msgs, entries)   # 先落地,LINE 發不出去也留存(含完整內容)

    # 發 LINE 前：.166 Hermes 比對確認（唯讀查 DB/API 核對關鍵數字）。
    # 失敗/逾時不阻塞推播——訊息照常發，但標記「未經驗證」。
    verify_status = ""
    date_full = datetime.now().strftime("%Y%m%d")
    if not args.skip_verify:
        msgs, verify_status, _ = verify_with_hermes(msgs, date_full)
    else:
        verify_status = "skipped（--skip-verify）"
        print(f"🔎 跳過 Hermes 比對確認（--skip-verify）")
    if verify_status:
        _persist(msgs, entries, verify_status=verify_status)

    if args.dry_run:
        for i, m in enumerate(msgs, 1):
            print(f"\n========== 彙整訊息 {i}/{len(msgs)}（{len(m)} 字）==========")
            print(m)
        return

    # 實發：務必確保自己不在 spool 模式（否則會把彙整again寫回 spool）
    os.environ.pop("LINE_SPOOL", None)
    # cron 環境不帶 .env → 沒這行 LineNotifier 拿不到 token、靜默走「未設定」不發。
    from dotenv import load_dotenv
    load_dotenv(str(ROOT / ".env"))
    from src.alerts.line_notifier import LineNotifier
    ln = LineNotifier()
    if not ln.enabled:
        print("⚠️ LINE 未設定，改印出"); [print(m, "\n---") for m in msgs]; return
    ok = sum(1 for m in msgs if ln.send(m))
    print(f"✅ 已發送 {ok}/{len(msgs)} 則")
    _persist(msgs, entries, sent_ok=ok)   # 更新發送結果

    # 歸檔 spool（保留稽核，不直接刪）
    archived = sp.with_name(sp.name + "." + datetime.now().strftime("%Y%m%d_%H%M%S") + ".done")
    try:
        sp.rename(archived)
        print(f"spool 已歸檔 → {archived.name}")
    except OSError as e:
        print(f"⚠️ spool 歸檔失敗（不影響推播）: {e}")


if __name__ == "__main__":
    main()
