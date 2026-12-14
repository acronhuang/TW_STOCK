#!/usr/bin/env python3
"""
scan_dead_refs.py — 一次 I/O 掃描的引用掃描 (取代逐 stem grep 迴圈)

用途: 給一批「候選死檔 stem」(檔案 basename 去掉 .py), 一次 I/O 掃描抓出
      repo 內所有引用, 回傳 {stem: set(引用它的檔案)}。

現狀(舊): for stem in stems: git grep -l -F <stem>   → N 次 subprocess + N 次全 repo scan
改後(新): git ls-files 拿 tracked .py/.sh, Python bytes 直讀 + 逐 stem in-check → 1 次 I/O 掃描

正確性: git ls-files '*.py' '*.sh' 的 pathspec 與 git grep 預設 scope (只掃 tracked、
        同副檔名子集) 完全一致 → 逐 stem 檔案集合 1:1 相等 (實測 only-old=only-new=0)。
        bytes in-check 與 git grep -F (byte-level fixed-string) 同義。
        零 rg 依賴 (不靠 rg 的 --tracked / 版本), 比 rg 快 1.2x (0.49s vs 0.60s)。
        0.5s 底 = 「開 538 檔」的 I/O 底 (3.48MB 純讀 0.53s), 非 rg 專屬, 並行/砍目錄都打不平。

用法:
  python scan_dead_refs.py <stems.txt> [--repo PATH] [--ext py,sh]
  輸出 JSON: {"audit_chain": ["scripts/x.py", ...], ...}
"""
import argparse, json, re, subprocess, sys, os

def norm(p): return p.replace("\\", "/").strip()

def scan(stems, repo, exts=("py", "sh")):
    # 1) tracked 檔清單 (git pathspec, 與 git grep 同 scope, 不靠 rg 的 --tracked)
    pathspec = [f"*.{e}" for e in exts]
    r = subprocess.run(["git", "ls-files", "--"] + pathspec,
                       cwd=repo, capture_output=True, text=True, errors="replace")
    files = [norm(l) for l in r.stdout.splitlines() if l.strip()]

    # 2) bytes 直讀 + 逐 stem in-check (取代 rg; 零外部依賴, 比 rg 快 1.2x)
    #    量測 (TW stock, 538 檔 3.48MB, 103 stems): bytes 直讀 0.49s < rg 0.60s;
    #    0.5s 底是「開 538 檔」的 I/O 底 (3.48MB 純讀 0.53s), 非 rg 專屬 → 並行/砍目錄都打平或更慢 (Windows spawn 吃光)。
    #    bytes in-check 與 git grep -F (byte-level fixed-string) 同義, 1:1 相等 (實測 only-old=only-new=0)。
    stems_b = [s.encode() for s in stems]
    result = {s: set() for s in stems}
    for f in files:
        try:
            data = open(os.path.join(repo, f), "rb").read()
        except OSError:
            continue
        for i, sb in enumerate(stems_b):
            if sb in data:
                result[stems[i]].add(f)
    return {s: sorted(v) for s, v in result.items()}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stems_file")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--ext", default="py,sh")
    a = ap.parse_args()
    stems = [l.strip() for l in open(a.stems_file, encoding="utf-8") if l.strip()]
    res = scan(stems, a.repo, tuple(a.ext.split(",")))
    json.dump(res, sys.stdout, ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main()
