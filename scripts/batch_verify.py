#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按粗切清单批量调用 verify_final.py 做验收，并汇总成 批量验收结果.json / .csv。

输入清单列：编号, 输出文件（相对 --root 或绝对路径）, 款式代码, 款式, 备注（可选）
每条证据目录：<evidence-root>\\<编号>证据
用法：
  python batch_verify.py --manifest 粗切清单_20261224.csv --root E:\\...\\粗剪_20261224 ^
    --evidence-root E:\\...\\新证据_20261224 --ledger E:\\...\\累计验收台账.csv ^
    --expected-fps 30 --min-video-mbps 12 --style-prefix "示例_冬季加厚外套" --project "本地脚本粗切（无剪映工程）" --note "干净母版，未包装"
"""
import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
STYLE_MAP = {"HE": "示例_冬季加厚外套", "ZL": "示例_针织连衣裙", "HB": "示例_短款羽绒外套",
             "FG": "FG浮光金新中式羽绒服", "WR": "WR温柔盛宴羽绒外套", "MIX": "MIX多品搭配"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--root", default="")
    ap.add_argument("--evidence-root", required=True)
    ap.add_argument("--ledger")
    ap.add_argument("--expected-fps", type=float, default=30)
    ap.add_argument("--min-video-mbps", type=float, default=12)
    ap.add_argument("--project", default="本地脚本粗切（无剪映工程）")
    ap.add_argument("--note", default="")
    ap.add_argument("--old-handling", default="无旧最终导出")
    ap.add_argument("--extra-frames", default="")
    ap.add_argument("--summary-tag", default="", help="汇总文件名后缀，如 P2_20261224 → 批量验收结果_P2_20261224.json；不覆盖上一批汇总")
    ap.add_argument("--stage", choices=("clean", "pack"), default="clean", help="clean=技术验收；pack=技术+包装验收")
    ap.add_argument("--pack-meta-dir", default="", help="pack 阶段：<dir>/<编号>_pack_meta.json")
    ap.add_argument("--content-ledger", default="", help="pack 阶段写 17 列内容验收台账")
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.manifest, encoding="utf-8-sig")))
    verify = SCRIPT_DIR / "verify_final.py"
    results, fails = [], []
    for i, r in enumerate(rows, 1):
        cid = r["编号"].strip()
        f = Path(r["输出文件"])
        if not f.is_absolute():
            f = Path(args.root) / r["输出文件"]
        style = STYLE_MAP.get(r.get("款式代码", "").strip(), r.get("款式", "") or "未命名")
        ev = Path(args.evidence_root) / f"{cid}证据"
        cmd = [sys.executable, str(verify), "--id", cid, "--final", str(f), "--evidence-dir", str(ev),
               "--expected-fps", str(args.expected_fps), "--min-video-mbps", str(args.min_video_mbps),
               "--style", style, "--project", args.project, "--old-handling", args.old_handling]
        if args.ledger:
            cmd += ["--ledger", args.ledger]
        note = " ".join(x for x in [args.note, r.get("备注", "")] if x)
        if note:
            cmd += ["--note", note]
        if args.extra_frames:
            cmd += ["--extra-frames", args.extra_frames]
        if args.stage == "pack":
            cmd += ["--stage", "pack"]
            if args.pack_meta_dir:
                cmd += ["--pack-meta", str(Path(args.pack_meta_dir) / f"{cid}_pack_meta.json")]
            if args.content_ledger:
                cmd += ["--content-ledger", args.content_ledger]
        cp = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        # 优先读证据目录里的 JSON：verify 的 stdout 可能混入子进程/宿主的噪声（如 safe-delete 策略提示）
        ev_json = ev / f"{cid}_local_verify.json"
        try:
            if ev_json.exists():
                data = json.loads(ev_json.read_text(encoding="utf-8"))
            else:
                data = json.loads(cp.stdout[cp.stdout.rindex("{"):])
        except Exception:
            data = {"ok": False, "id": cid, "checks": ["verify 输出无法解析: " + cp.stdout[-300:]]}
        results.append(data)
        icon = "OK " if data.get("ok") else "FAIL"
        print(f"[{i}/{len(rows)}] {icon} {cid} {data.get('fps','')}fps {data.get('video_mbps','')}M "
              f"{data.get('lufs','')}LUFS TP{data.get('true_peak_dbtp','')} {('; '.join(data.get('checks', [])))[:120]}", flush=True)
        if not data.get("ok"):
            fails.append(cid)

    out_dir = Path(args.evidence_root)
    tag = f"_{args.summary_tag}" if args.summary_tag else ""
    (out_dir / f"批量验收结果{tag}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(out_dir / f"批量验收结果{tag}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f); w.writerow(["编号", "通过", "帧率", "码率Mbps", "响度LUFS", "真峰值dBTP", "时长秒", "问题", "包装问题"])
        for d in results:
            w.writerow([d.get("id"), "是" if d.get("ok") else "否", d.get("fps"), d.get("video_mbps"),
                        d.get("lufs"), d.get("true_peak_dbtp"), d.get("duration_sec"),
                        "；".join(d.get("checks", [])), "；".join(d.get("pack_checks", []))])
    pack_fail = [d.get("id") for d in results if d.get("pack_checks")]
    print(json.dumps({"total": len(results), "ok": len(results) - len(fails), "fail": fails,
                      "pack_fail": pack_fail if args.stage == "pack" else []}, ensure_ascii=False))
    return 0 if not fails else 2


if __name__ == "__main__":
    sys.exit(main())
