import os
# -*- coding: utf-8 -*-
"""评级表（v2.5 评分 CSV / 16 表 / 14 表）→ cut_clean.py 的分段 CSV。

v2.5 变更：
- --min-sec 默认 20（主池只收 >=20s）；--allow-short 时短条写入 --support-out 的 SUPPORT 表；
- --skip-flag 跳过 硬门槛=FAIL 或 首句完整=否 的行；
- --priorities 默认 P0,P1；输出新增“池”列（MAIN/SUPPORT）。

用法：
  python make_cut_segments.py --rating "16_1215解锁_104条_评级.csv" --priorities P0,P1 \
      --start 113 --exclude-root "./output/raw_clips" --out logs/cut_1215_main_segments.csv
"""
import argparse
import csv
from pathlib import Path

STYLE = {"HE": "赫本", "ZL": "钻领", "HB": "花苞", "FG": "浮光金", "WR": "温柔盛宴", "MIX": "搭配"}

ALIAS = {
    "优先级": ("优先级", "新优先级"),
    "日期": ("日期", "直播日期"),
    "入点": ("入点", "净段入点"),
    "出点": ("出点", "净段出点"),
    "时长秒": ("时长秒", "净段时长"),
    "款式": ("款式", "商品"),
}
FIELDS = ["编号", "素材ID", "池", "优先级", "评分", "款式代码", "款式", "主类",
          "日期", "源视频", "入点", "出点", "时长秒", "净段文本"]


def pick(row, key, default=""):
    for name in ALIAS.get(key, (key,)):
        v = (row.get(name) or "").strip()
        if v:
            return v
    return default


def to_row(r, cid, pool, a):
    code = r["款式代码"].strip()
    p = Path(r["源视频"].strip())
    if not p.is_absolute() or not p.exists():
        cand = Path(os.environ.get("RAW_VIDEO_DIR", "./input/raw_videos")) / p.name
        if cand.exists():
            p = cand
    return {
        "编号": cid, "素材ID": r["素材ID"].strip(), "池": pool, "优先级": pick(r, "优先级"),
        "评分": r.get("评分", ""), "款式代码": code, "款式": STYLE.get(code, pick(r, "款式")),
        "主类": r["主类"].strip(), "日期": a.date or pick(r, "日期"),
        "源视频": str(a.video) if a.video else str(p),
        "入点": pick(r, "入点"), "出点": pick(r, "出点"),
        "时长秒": pick(r, "时长秒"), "净段文本": r["净段文本"].replace("\n", " ").strip(),
    }


def write_rows(path, rows):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rating", required=True)
    ap.add_argument("--priorities", default="P0,P1", help="逗号分隔，默认 P0,P1")
    ap.add_argument("--pool", default="", help="只取该 pool（如 12-17深挖）；多点用逗号分隔")
    ap.add_argument("--start", type=int, required=True, help="起始编号数字，如 1 → CLIP001")
    ap.add_argument("--out", required=True)
    ap.add_argument("--exclude-root", default="")
    ap.add_argument("--min-sec", type=float, default=20.0, help="主池最短净段秒数，默认 20")
    ap.add_argument("--allow-short", action="store_true", help="短于 --min-sec 的条写入 SUPPORT 表，不进主池")
    ap.add_argument("--support-out", default="", help="SUPPORT 表输出路径（--allow-short 时必填）")
    ap.add_argument("--skip-flag", action="store_true", help="跳过 硬门槛=FAIL 或 首句完整=否 的行")
    ap.add_argument("--sort", choices=("order", "score"), default="order",
                    help="order=按包装顺序(缺列则按评分)，score=按评分从高到低")
    ap.add_argument("--date", default="", help="覆盖直播日期（默认用评级表）")
    ap.add_argument("--video", default="", help="覆盖源视频路径（默认用评级表）")
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.rating, encoding="utf-8-sig")))
    prios = {p.strip() for p in a.priorities.split(",") if p.strip()}
    pools = {p.strip() for p in a.pool.split(",") if p.strip()}

    done = set()
    if a.exclude_root:
        for mf in Path(a.exclude_root).glob("粗切清单*.csv"):
            for r in csv.DictReader(open(mf, encoding="utf-8-sig")):
                if r.get("素材ID"):
                    done.add(r["素材ID"].strip())

    main_rows, support_rows = [], []
    for r in rows:
        if pick(r, "优先级") not in prios:
            continue
        if pools and (r.get("pool") or "").strip() not in pools:
            continue
        if r["素材ID"].strip() in done:
            continue
        dur = float(pick(r, "时长秒", "0") or 0)
        if dur < a.min_sec:
            if a.allow_short:
                support_rows.append(r)
            continue
        if a.skip_flag:
            flag = (r.get("硬门槛") or "").strip()
            first_ok = (r.get("首句完整") or "").strip()
            if flag.startswith("FAIL") or first_ok == "否":
                continue
        main_rows.append(r)

    def order_key(r):
        if a.sort == "score":
            return -float(r.get("评分") or 0)
        o = str(r.get("包装顺序", "")).strip()
        return (0, int(o)) if o.isdigit() else (1, -float(r.get("评分") or 0))

    main_rows.sort(key=order_key)
    support_rows.sort(key=order_key)

    out_rows, n = [], a.start
    for r in main_rows:
        out_rows.append(to_row(r, f"CLEAN{n:03d}", "MAIN", a))
        n += 1

    write_rows(a.out, out_rows)
    tot = sum(float(x["时长秒"]) for x in out_rows)
    print(f"picked {len(out_rows)} ({'/'.join(sorted(prios))}), skipped_done={len(done & {r['素材ID'].strip() for r in rows})}, "
          f"total {tot:.1f}s, ids CLEAN{out_rows[0]['编号'][-3:] if out_rows else '-'}..CLEAN{out_rows[-1]['编号'][-3:] if out_rows else '-'}")

    if a.allow_short and support_rows:
        if not a.support_out:
            raise SystemExit("--allow-short 需要同时给 --support-out")
        sup_rows, sn = [], a.start
        for r in support_rows:
            sup_rows.append(to_row(r, f"CLEAN{sn:03d}S", "SUPPORT", a))
            sn += 1
        write_rows(a.support_out, sup_rows)
        print(f"support {len(sup_rows)} 条（<{a.min_sec:g}s）→ {a.support_out}")

    if out_rows:
        print("first:", out_rows[0]["编号"], out_rows[0]["素材ID"], out_rows[0]["主类"], out_rows[0]["时长秒"], out_rows[0]["净段文本"][:40])


if __name__ == "__main__":
    main()
