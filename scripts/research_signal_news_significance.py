#!/usr/bin/env python3
"""驗證新聞分數是否真的區分 hit/miss（Gap A shadow 的決策閘門）。

把 `research_signal_snapshots`(source=news_sentiment) 連上 `research_signal_outcomes`
(每個 horizon 的最新 revision)，針對 5/10/20 交易日各報告：
  1. 依「方向簽名分數」分桶的 hit-rate + Wilson 95% CI
  2. Mann-Whitney U：hit 組 vs miss 組的方向簽名分數（H0: hit 分數不更高）
  3. Spearman ρ：方向簽名分數 vs excess_mkt_pct（bootstrap 95% CI）
  4. 預先登記決策：PASS 才值得做 Gap B/C。

「方向簽名分數」= news_score（long）或 -news_score（risk_reduce），兩者都落在 [T,100]，
代表「對該方向愈強」。base rate = 同 horizon 上其他所有來源的 hit-rate（帳本先驗），
所以測試的是「新聞是否贏過帳本先驗」，不是「是否贏過 50%」。

只讀帳本；--apply 才把結果寫入 research_signal_news_significance。
"""

import argparse
import math
import sys
from datetime import UTC, datetime, date
from pathlib import Path

import numpy as np
from scipy.stats import mannwhitneyu

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import get_db  # noqa: E402
from src.domain.collections import (  # noqa: E402
    COLL_RESEARCH_SIGNAL_OUTCOMES,
    COLL_RESEARCH_SIGNAL_SNAPSHOTS,
)

NEWSSOURCE = "news_sentiment"
COLL_RESULT = "research_signal_news_significance"

BUCKET_EDGES = (20.0, 40.0, 60.0, 80.0, 100.1)


def _wilson(k: int, n: int, z: float = 1.96):
    """Wilson score 95% CI of a binomial proportion."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _bucket_index(signed: float) -> int:
    for i in range(len(BUCKET_EDGES) - 1):
        if BUCKET_EDGES[i] <= signed < BUCKET_EDGES[i + 1]:
            return i
    return len(BUCKET_EDGES) - 2


def _bucket_label(i: int) -> str:
    hi = BUCKET_EDGES[i + 1] if i + 1 < len(BUCKET_EDGES) else 100.0
    return f"[{BUCKET_EDGES[i]:g},{hi:g})"


def _spearman(x, y):
    """Spearman rho (rank then Pearson). Returns (rho, n_valid)."""
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 3 or np.all(x == x[0]) or np.all(y == y[0]):
        return (float("nan"), int(len(x)))
    rx = x.argsort().argsort().astype(float)
    ry = y.argsort().argsort().astype(float)
    if rx.std() == 0 or ry.std() == 0:
        return (float("nan"), int(len(x)))
    return (float(np.corrcoef(rx, ry)[0, 1]), int(len(x)))


def _bootstrap_rho_ci(x, y, iters: int = 2000, seed: int = 20261128):
    """Bootstrap 95% CI of Spearman rho. Returns (lo, hi) or (nan, nan)."""
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if len(x) < 30:
        return (float("nan"), float("nan"))
    if len(x) > 4000:
        rng0 = np.random.default_rng(seed)
        keep = rng0.choice(len(x), size=4000, replace=False)
        x, y = x[keep], y[keep]
    n = len(x)
    rng = np.random.default_rng(seed)
    rhos = np.empty(iters)
    for i in range(iters):
        idx = rng.integers(0, n, size=n)
        rhos[i] = _spearman(x[idx], y[idx])[0]
    rhos = rhos[np.isfinite(rhos)]
    if len(rhos) < 100:
        return (float("nan"), float("nan"))
    return (float(np.percentile(rhos, 2.5)), float(np.percentile(rhos, 97.5)))


def _mann_whitney_u(hit_scores, miss_scores):
    """One-sided (hit scores higher than miss scores). Returns (U, p) or (nan, nan)."""
    hit_scores = [s for s in hit_scores if s is not None]
    miss_scores = [s for s in miss_scores if s is not None]
    if len(hit_scores) < 5 or len(miss_scores) < 5:
        return (float("nan"), float("nan"))
    if (
        len(set(hit_scores)) == 1
        and len(set(miss_scores)) == 1
        and hit_scores[0] == miss_scores[0]
    ):
        return (float("nan"), float("nan"))
    u, p = mannwhitneyu(hit_scores, miss_scores, alternative="greater")
    return (float(u), float(p))


def latest_outcomes_by_snapshot(db, horizon: int) -> dict:
    """snapshot_key -> latest-revision outcome doc {hit, excess} for one horizon (all sources)."""
    pipeline = [
        {"$match": {"horizon_trading_days": horizon}},
        {"$sort": {"revision": -1}},
        {
            "$group": {
                "_id": "$snapshot_key",
                "hit": {"$first": "$hit"},
                "excess": {"$first": "$excess_mkt_pct"},
            }
        },
    ]
    result = {}
    for doc in db[COLL_RESEARCH_SIGNAL_OUTCOMES].aggregate(pipeline):
        result[doc["_id"]] = {"hit": doc["hit"], "excess": doc["excess"]}
    return result


def load_news_snapshots(db, threshold: float) -> dict:
    """snapshot_key -> (direction, news_score) for the news source above threshold."""
    snaps = {}
    query = {"source": NEWSSOURCE, "news_score": {"$ne": None}}
    for doc in db[COLL_RESEARCH_SIGNAL_SNAPSHOTS].find(
        query, {"snapshot_key": 1, "direction": 1, "news_score": 1}
    ):
        score = doc.get("news_score")
        if isinstance(score, (int, float)) and abs(score) >= threshold:
            snaps[doc["snapshot_key"]] = (doc["direction"], float(score))
    return snaps


def evaluate_horizon(db, horizon: int, news: dict, threshold: float) -> dict:
    outcomes = latest_outcomes_by_snapshot(db, horizon)

    # rows: (signed_score, hit, excess) for every news snapshot with a decided outcome.
    rows = []
    for key, (direction, score) in news.items():
        oc = outcomes.get(key)
        if oc is None or oc["hit"] is None:
            continue
        signed = score if direction == "long" else -score
        rows.append((signed, bool(oc["hit"]), oc["excess"]))
    n = len(rows)

    # base rate = hit-rate of every other source at this horizon (latest outcome).
    base_hits = base_n = 0
    news_keys = set(news)
    for key, oc in outcomes.items():
        if key in news_keys or oc["hit"] is None:
            continue
        base_n += 1
        base_hits += 1 if oc["hit"] else 0
    base_rate = base_hits / base_n if base_n else float("nan")

    # bucket by direction-signed score.
    buckets: dict[int, list[int]] = {}
    for signed, hit, _excess in rows:
        b = buckets.setdefault(_bucket_index(signed), [0, 0])
        b[0] += 1
        b[1] += 1 if hit else 0
    bucket_report = []
    for b in sorted(buckets):
        n_b, hits_b = buckets[b]
        lo, hi = _wilson(hits_b, n_b)
        bucket_report.append(
            {
                "bucket": _bucket_label(b),
                "n": n_b,
                "hit_rate": round(hits_b / n_b, 4),
                "ci_lo": round(lo, 4),
                "ci_hi": round(hi, 4),
            }
        )

    hit_scores = [r[0] for r in rows if r[1]]
    miss_scores = [r[0] for r in rows if not r[1]]
    signed_arr = np.asarray([r[0] for r in rows], dtype=float)
    excess_arr = np.asarray(
        [r[2] if r[2] is not None else float("nan") for r in rows], dtype=float
    )

    u_stat, u_p = _mann_whitney_u(hit_scores, miss_scores)
    rho, _ = _spearman(signed_arr, excess_arr)
    rho_lo, rho_hi = _bootstrap_rho_ci(signed_arr, excess_arr)

    hit_rate = len(hit_scores) / n if n else float("nan")

    # top bucket = highest signed-score bucket with n>=30.
    top_hit_rate = top_ci_lo = None
    top_n = 0
    for b in sorted(buckets, reverse=True):
        n_b, hits_b = buckets[b]
        if n_b >= 30:
            top_hit_rate = hits_b / n_b
            top_ci_lo = _wilson(hits_b, n_b)[0]
            top_n = n_b
            break

    # Pre-registered PASS rule (all must hold).
    pass_ = (
        n >= 200
        and u_p == u_p
        and u_p < 0.05
        and rho == rho
        and rho > 0
        and base_rate == base_rate
        and top_hit_rate is not None
        and (top_hit_rate - base_rate) >= 0.03
        and top_ci_lo > base_rate
    )

    return {
        "horizon": horizon,
        "n": n,
        "hit_rate": round(hit_rate, 4) if hit_rate == hit_rate else None,
        "base_rate": round(base_rate, 4) if base_rate == base_rate else None,
        "base_n": base_n,
        "buckets": bucket_report,
        "mann_whitney_u": round(u_stat, 2) if u_stat == u_stat else None,
        "mann_whitney_p": round(u_p, 6) if u_p == u_p else None,
        "spearman_rho": round(rho, 4) if rho == rho else None,
        "spearman_rho_ci": [round(rho_lo, 4), round(rho_hi, 4)] if rho_lo == rho_lo else None,
        "top_bucket_n": top_n,
        "top_bucket_hit_rate": round(top_hit_rate, 4) if top_hit_rate is not None else None,
        "top_bucket_ci_lo": round(top_ci_lo, 4) if top_ci_lo is not None else None,
        "verdict": "PASS" if pass_ else "FAIL",
    }


def render_report(results, as_of, threshold) -> str:
    lines = []
    lines.append(f"# 新聞分數 hit/miss 顯著性 — as_of={as_of}  threshold=±{threshold:g}")
    lines.append("")
    lines.append("方向簽名分數 = news_score（long）/ -news_score（risk_reduce），兩者皆 ∈ [T,100]。")
    lines.append("PASS = n≥200 AND U-test p<0.05 AND ρ>0 AND 頂桶 hit-rate 比帳本先驗高 ≥3pp 且 CI 下界 > 先驗。")
    lines.append("")
    all_pass = bool(results) and all(r["verdict"] == "PASS" for r in results)
    lines.append(f"**整體判定（5/10/20 皆須 PASS）: {'PASS' if all_pass else 'FAIL'}**")
    for r in results:
        lines.append(f"\n## horizon {r['horizon']}d  —  {r['verdict']}")
        base = f"{r['base_rate']}" if r["base_rate"] is not None else "n/a"
        lines.append(f"n={r['n']}  hit_rate={r['hit_rate']}  base_rate(其他來源)={base} (base_n={r['base_n']})")
        lines.append(f"Mann-Whitney U={r['mann_whitney_u']}  p={r['mann_whitney_p']}")
        ci = f"{r['spearman_rho_ci']}" if r["spearman_rho_ci"] else "n/a"
        lines.append(f"Spearman ρ(score vs excess)={r['spearman_rho']}  CI={ci}")
        lines.append(f"頂桶(≥60) n={r['top_bucket_n']} hit_rate={r['top_bucket_hit_rate']} CI_lo={r['top_bucket_ci_lo']}")
        lines.append("\n| bucket | n | hit-rate | 95% CI |")
        lines.append("|--------|---|----------|--------|")
        for b in r["buckets"]:
            lines.append(f"| {b['bucket']} | {b['n']} | {b['hit_rate']:.3f} | [{b['ci_lo']:.3f}, {b['ci_hi']:.3f}] |")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="新聞分數 hit/miss 顯著性驗證（Gap A shadow）。")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--horizons", default="5,10,20")
    parser.add_argument("--threshold", type=float, default=20.0)
    parser.add_argument("--apply", action="store_true", help="寫入 " + COLL_RESULT)
    args = parser.parse_args(argv)

    horizons = tuple(int(x) for x in args.horizons.split(","))
    if any(h not in (5, 10, 20) for h in horizons):
        parser.error("horizons 必須是 5,10,20 的子集")

    db = get_db()
    news = load_news_snapshots(db, args.threshold)
    if not news:
        print("帳本還沒有 news_sentiment 快照 — 先跑 capture/backfill。")
        return 1
    results = [evaluate_horizon(db, h, news, args.threshold) for h in horizons]
    print(render_report(results, args.as_of.isoformat(), args.threshold))

    if args.apply:
        db[COLL_RESULT].create_index([("as_of", 1), ("threshold", 1)], name="uq_asof_threshold")
        db[COLL_RESULT].update_one(
            {"as_of": args.as_of, "threshold": args.threshold},
            {
                "$set": {
                    "computed_at": datetime.now(UTC),
                    "results": results,
                    "verdict": results[0]["verdict"] if results else "FAIL",
                }
            },
            upsert=True,
        )
        print(f"\n寫入 {COLL_RESULT} (as_of={args.as_of}, threshold=±{args.threshold:g})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
