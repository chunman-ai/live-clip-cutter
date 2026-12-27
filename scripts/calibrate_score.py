#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史投放数据回测与评分相关性校准工具（v2.6.0 新增，零第三方依赖）。

原则：只输出实测相关性、分档均值（P0/P1/P2）与权重调整建议报告，**绝不自动修改线上冻结阈值**。

输入 CSV 建议列（按实际列名自动匹配）：
- 编号 / id
- 评分v25 / score_v25
- 优先级v25 / priority_v25
- 目标指标列（可选一个或多个）：3s留存 / 5s留存 / CTR / GPM / 退货率

用法：
  python scripts/calibrate_score.py --input merged_perf.csv --out-json backtest_report.json
"""
import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path


def _ranks(vals: list) -> list:
    """平均秩（处理并列值），用于 Spearman 相关系数。"""
    n = len(vals)
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: list, ys: list) -> float:
    n = len(xs)
    if n < 3 or n != len(ys):
        return 0.0
    rx, ry = _ranks(xs), _ranks(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return 0.0
    return round(num / (dx * dy), 4)


def _to_float(val):
    s = str(val or "").strip().replace("%", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def analyze_backtest(rows: list, score_col: str = "评分v25", pri_col: str = "优先级v25", metrics: list = None) -> dict:
    metrics = metrics or ["3s留存", "5s留存", "CTR", "GPM", "退货率"]
    present_metrics = [m for m in metrics if any(_to_float(r.get(m)) is not None for r in rows)]
    report = {
        "n_rows": len(rows),
        "score_col": score_col,
        "priority_col": pri_col,
        "metrics_found": present_metrics,
        "spearman": {},
        "group_means": {},
        "notes": [],
    }
    if len(rows) < 20:
        report["notes"].append(f"样本量仅 {len(rows)} 条（<20），统计波动大，暂勿冻结新阈值。")

    for m in present_metrics:
        xs, ys = [], []
        groups = defaultdict(list)
        for r in rows:
            sv = _to_float(r.get(score_col))
            mv = _to_float(r.get(m))
            if sv is None or mv is None:
                continue
            xs.append(sv)
            ys.append(mv)
            p = (r.get(pri_col) or "UNKNOWN").strip()
            groups[p].append(mv)
        report["spearman"][m] = {
            "n": len(xs),
            "rho": spearman(xs, ys),
        }
        report["group_means"][m] = {
            p: {"n": len(vs), "mean": round(sum(vs) / len(vs), 3)}
            for p, vs in sorted(groups.items())
        }
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="合并评分与投放表现后的 CSV")
    ap.add_argument("--score-col", default="评分v25")
    ap.add_argument("--pri-col", default="优先级v25")
    ap.add_argument("--metrics", default="3s留存,5s留存,CTR,GPM,退货率")
    ap.add_argument("--out-json", default="", help="输出 JSON 报告路径")
    args = ap.parse_args()

    with Path(args.input).open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    metrics = [x.strip() for x in args.metrics.split(",") if x.strip()]
    rep = analyze_backtest(rows, score_col=args.score_col, pri_col=args.pri_col, metrics=metrics)
    txt = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.out_json:
        Path(args.out_json).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
