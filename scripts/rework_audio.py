#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单条母版音频返工：视频流不动（-c:v copy），从源片重取该段 PCM 音轨，按指定 (TP, I) 重做两遍 loudnorm + AAC 192k。

适用：cut_clean.py 产出后复验发现 TP 或响度不合格（例如 TP=-3.5 档把响度压到 -15 以下），
      又不想整条重切时使用。旧终版会移入证据目录，不删除。

用法（绝对路径启动）：
  python scripts/rework_audio.py --manifest "./output/cut_manifest.csv" --id CLIP001 --tp -3.5 --i -13.0
执行完再跑 verify_final.py --id CLIP001 复验并 upsert 台账。
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def find_tool(name: str) -> str:
    envs = ("JIANYING_FFMPEG", "FFMPEG") if name.startswith("ffmpeg") else ("JIANYING_FFPROBE", "FFPROBE")
    for key in envs:
        val = os.environ.get(key)
        if val and Path(val).exists():
            return val
    root = Path(os.environ.get("JIANYING_ROOT", ""))
    if root.exists():
        cands = sorted(root.glob(f"*/{name}"), reverse=True)
        if cands:
            return str(cands[0])
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"未找到 {name}")


def run(cmd, check=True):
    cp = subprocess.run([str(x) for x in cmd], text=True, encoding="utf-8", errors="replace",
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败({cp.returncode}): {' '.join(map(str, cmd))}\n{cp.stdout[-3000:]}")
    return cp.stdout


def parse_tc(v) -> float:
    v = str(v).strip()
    if re.fullmatch(r"\d+(\.\d+)?", v):
        return float(v)
    parts = v.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    raise ValueError(f"无法解析时间码: {v}")


def parse_after(text: str) -> dict:
    m = re.findall(r"AFTER\s+(\{.*?\})", text, flags=re.S)
    if not m:
        raise RuntimeError("normalize_audio 未输出 AFTER JSON：\n" + text[-1500:])
    return json.loads(m[-1])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="粗切清单 CSV（cut_clean.py 产出）")
    ap.add_argument("--id", required=True, help="编号，如 CLIP001")
    ap.add_argument("--tp", type=float, default=-3.5, help="loudnorm 目标真峰值")
    ap.add_argument("--i", dest="target_i", type=float, default=-13.0, help="loudnorm 目标积分响度")
    ap.add_argument("--source", default="", help="源视频路径（默认用清单里的 源视频）")
    ap.add_argument("--out-root", default="", help="输出根目录（默认清单所在目录）")
    ap.add_argument("--evidence-dir", default="", help="旧终版移入目录（默认 <root>/验收证据/<编号>证据）")
    ap.add_argument("--keep-tmp", action="store_true")
    args = ap.parse_args()

    manifest = Path(args.manifest)
    root = Path(args.out_root) if args.out_root else manifest.parent
    with open(manifest, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
        fieldnames = list(rows[0].keys()) if rows else []
    row = next((r for r in rows if r.get("编号", "").strip() == args.id), None)
    if row is None:
        raise SystemExit(f"清单里没有编号 {args.id}")

    final = root / row["输出文件"]
    if not final.exists():
        cands = list(root.rglob(f"{args.id}_*.mp4"))
        if not cands:
            raise SystemExit(f"找不到终版：{final}")
        final = cands[0]
    src = Path(args.source) if args.source else Path(row.get("源视频", ""))
    if not src.exists():
        alt = Path(os.environ.get("RAW_VIDEO_DIR", "./input/raw_videos")) / Path(row.get("源视频", "")).name
        if alt.exists():
            src = alt
    if not src.exists():
        raise SystemExit(f"找不到源片：{src}；可用 --source 指定")
    a, b = parse_tc(row["入点"]), parse_tc(row["出点"])
    dur = round(b - a, 3)

    evidence = Path(args.evidence_dir) if args.evidence_dir else root / "验收证据" / f"{args.id}证据"
    evidence.mkdir(parents=True, exist_ok=True)
    tmp = root / "_中间文件"
    tmp.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_tool("ffmpeg.exe")
    normalize = SCRIPT_DIR / "normalize_audio.py"
    seg_wav = tmp / f"seg_{args.id}.wav"
    raw = tmp / f"raw2_{args.id}.mkv"
    new = tmp / f"fix_{args.id}_i{args.target_i}.mp4"

    # 1) 从源片重取该段 PCM
    run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
         "-vn", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(seg_wav)])
    # 2) 现终版视频流 copy + 新 PCM 进中间 mkv
    run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-i", str(final), "-i", str(seg_wav),
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "pcm_s16le", str(raw)])
    # 3) 两遍 loudnorm + AAC 192k
    txt = run([sys.executable, str(normalize), str(raw), str(new),
               "--target-tp", str(args.tp), "--target-i", str(args.target_i)])
    m = parse_after(txt)
    lufs, tp = float(m["integrated_lufs"]), float(m["true_peak_dbtp"])
    ok = tp <= -1.5 and -15.0 <= lufs <= -13.0
    print(json.dumps({"id": args.id, "lufs": lufs, "tp": tp, "ok": ok,
                      "target_tp": args.tp, "target_i": args.target_i}, ensure_ascii=False))
    if not ok:
        raise SystemExit(f"未达标：LUFS={lufs} TP={tp}；可换档重试（如 --tp -4.0 --i -12.8）")

    # 4) 旧终版移入证据目录（不删）
    old_name = f"{args.id}_初版_重跑前_TP{args.tp}_I{args.target_i}.mp4"
    old_dst = evidence / old_name
    if old_dst.exists():
        old_dst = evidence / f"{args.id}_初版_重跑前_{time.strftime('%H%M%S')}.mp4"
    try:
        shutil.move(str(final), str(old_dst))
    except Exception:
        old_dst = evidence / f"{args.id}_初版_重跑前_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
        shutil.copy2(final, old_dst)
    # 5) 新终版落位
    shutil.move(str(new), str(final))

    # 6) 清单与切制记录回写
    note = f"返工:TP={args.tp}/I={args.target_i}重跑（初版→证据目录）"
    row["TP重跑"] = note
    with open(manifest, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    info_dir = root / "_切制记录"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / f"{args.id}.json").write_text(json.dumps({
        "编号": args.id, "输出文件": row["输出文件"], "TP重跑": note,
        "目标TP": args.tp, "目标I": args.target_i, "时间": time.strftime("%Y-%m-%d %H:%M:%S")},
        ensure_ascii=False, indent=1), encoding="utf-8")

    for p in (seg_wav, raw):
        if not args.keep_tmp:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    print(json.dumps({"final": str(final), "old_moved_to": str(old_dst), "note": note}, ensure_ascii=False))
    print(f"下一步：python {SCRIPT_DIR / 'verify_final.py'} --id {args.id} --final \"{final}\" --evidence-dir \"{evidence}\" ...")
    return 0


if __name__ == "__main__":
    sys.exit(main())
