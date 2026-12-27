#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨账号 7 天同源/同题去重脚本（v2.6.0 新增，零第三方依赖）。

检测规则：
- 在滚动 N 天（默认 7 天）窗口内，若两条待发布/已发布成片属于**不同账号**，且满足以下任一条件：
  1) 同一 `源视频` 且时间码重叠 > overlap_ratio（默认 0.40）；
  2) `标题 + 首句` 的字符 2-gram Jaccard 相似度 ≥ sim_threshold（默认 0.55）；
  则较晚的一条标记为 `STAGGER_72H`（建议错峰 ≥72h 或换钩子），并记录命中的冲突编号。

输入 CSV 建议列：编号, 日期(YYYY-MM-DD), 账号, 标题, 首句, 源视频(可选), 入点(可选秒), 出点(可选秒)。
输出 CSV 增加列：去重状态, 冲突编号, 冲突原因, 相似度。

用法：
  python scripts/topic_dedupe.py --input plan.csv --out plan_dedupe.csv --days 7 --sim 0.55
"""
import argparse
import csv
import re
import sys
from datetime import datetime
from pathlib import Path


def _norm_text(s: str) -> str:
    return re.sub(r"[\s，。！？!?、·:：;；“”\"'（）()\-—/]+", "", (s or "").lower())


def _bigrams(s: str) -> set:
    t = _norm_text(s)
    if len(t) < 2:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def jaccard(a: str, b: str) -> float:
    sa, sb = _bigrams(a), _bigrams(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _parse_date(s: str):
    s = (s or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _parse_float(s: str):
    try:
        return float(str(s).strip())
    except (TypeError, ValueError):
        return None


def _overlap_ratio(a_in, a_out, b_in, b_out) -> float:
    if None in (a_in, a_out, b_in, b_out):
        return 0.0
    if a_out <= a_in or b_out <= b_in:
        return 0.0
    inter = max(0.0, min(a_out, b_out) - max(a_in, b_in))
    shortest = min(a_out - a_in, b_out - b_in)
    return inter / shortest if shortest > 0 else 0.0


def dedupe_rows(rows: list, days: int = 7, sim_threshold: float = 0.55, overlap_ratio: float = 0.40) -> list:
    out = []
    # 按日期升序处理，先排期的保留
    indexed = []
    for i, r in enumerate(rows):
        d = _parse_date(r.get("日期") or r.get("date") or "")
        indexed.append((d or datetime(2099, 1, 1), i, dict(r)))
    indexed.sort(key=lambda x: (x[0], x[1]))

    kept = []
    for d, _, r in indexed:
        cid = r.get("编号") or r.get("id") or ""
        acc = (r.get("账号") or r.get("account") or "").strip()
        txt = f"{r.get('标题') or r.get('title') or ''} {r.get('首句') or r.get('first_cue') or ''}".strip()
        src = (r.get("源视频") or r.get("source") or "").strip()
        tin = _parse_float(r.get("入点") or r.get("in") or "")
        tout = _parse_float(r.get("出点") or r.get("out") or "")

        hit_id, hit_reason, best_sim = "", "", 0.0
        for kd, k in kept:
            if acc and k["acc"] and acc == k["acc"]:
                continue  # 仅针对跨账号撞题
            if d.year != 2099 and kd.year != 2099 and abs((d - kd).days) > days:
                continue
            ov = _overlap_ratio(tin, tout, k["in"], k["out"]) if (src and src == k["src"]) else 0.0
            sim = jaccard(txt, k["txt"])
            if sim > best_sim:
                best_sim = sim
            if ov > overlap_ratio:
                hit_id, hit_reason = k["id"], f"同源重叠{ov:.0%}"
                break
            if sim >= sim_threshold:
                hit_id, hit_reason = k["id"], f"标题/首句相似{sim:.2f}"
                break

        r["去重状态"] = "STAGGER_72H" if hit_id else "KEEP"
        r["冲突编号"] = hit_id
        r["冲突原因"] = hit_reason
        r["相似度"] = f"{best_sim:.2f}"
        out.append(r)
        kept.append((d, {"id": cid, "acc": acc, "txt": txt, "src": src, "in": tin, "out": tout}))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="输入排期/台账 CSV（UTF-8/UTF-8-BOM）")
    ap.add_argument("--out", required=True, help="输出去重报告 CSV")
    ap.add_argument("--days", type=int, default=7, help="跨账号滚动窗口天数（默认 7）")
    ap.add_argument("--sim", type=float, default=0.55, help="标题+首句 bigram Jaccard 阈值（默认 0.55）")
    ap.add_argument("--overlap", type=float, default=0.40, help="同源时间码重叠阈值（默认 0.40）")
    args = ap.parse_args()

    src_path = Path(args.input)
    with src_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        fields = list(reader.fieldnames or [])
    for col in ("去重状态", "冲突编号", "冲突原因", "相似度"):
        if col not in fields:
            fields.append(col)

    res = dedupe_rows(rows, days=args.days, sim_threshold=args.sim, overlap_ratio=args.overlap)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(res)

    stagger = sum(1 for r in res if r["去重状态"] != "KEEP")
    print(f"topic_dedupe done: total={len(res)}, keep={len(res)-stagger}, stagger={stagger}, out={out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
