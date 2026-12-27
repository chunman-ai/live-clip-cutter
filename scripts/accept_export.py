#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从剪映/高质量原始导出做音频标准化，并按终版 TP<=-1.5 自动返工。

流程：
1. normalize_audio.py 从原始导出处理到目标 TP=-1.5；
2. 若 AAC 编码后 TP>-1.5，首版移入证据目录；
3. 从同一个原始导出按更低的 TP 逐级重跑（-2.5 → -3.5），直到 AAC 后 TP<=-1.5 或次数用尽；
4. 调用 verify_final.py 做 ffprobe、响度复测、抽帧和台账 upsert（verify 返回 2 不再抛异常）。

不要把已经 AAC 标准化过的 MP4 当作 --raw 反复处理。
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# (target_tp, target_i)：实测 CLIP001 需要比 -2.5 更严；TP 压太低会连带响度掉出 -15~-13，用提高 I 补偿
TP_LADDER = [(-1.5, -14.0), (-1.8, -13.7), (-2.5, -14.0), (-3.0, -13.5), (-3.5, -13.0), (-4.0, -12.8)]


def run(cmd, check=True):
    cp = subprocess.run([str(x) for x in cmd], text=True, encoding="utf-8",
                        errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if check and cp.returncode != 0:
        raise RuntimeError(f"命令失败({cp.returncode}): {' '.join(map(str, cmd))}\n{cp.stdout[-5000:]}")
    return cp.stdout


def parse_after(text: str) -> dict:
    matches = re.findall(r"AFTER\s+(\{.*?\})", text, flags=re.S)
    if not matches:
        raise RuntimeError("未解析到 AFTER JSON：\n" + text[-3000:])
    return json.loads(matches[-1])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True)
    ap.add_argument("--style", default="")
    ap.add_argument("--project", default="")
    ap.add_argument("--raw", required=True, help="编码前剪映高码率导出或高质量母版（未做过 AAC 终版）")
    ap.add_argument("--final", required=True)
    ap.add_argument("--evidence-dir", required=True)
    ap.add_argument("--ledger")
    ap.add_argument("--expected-fps", type=float, required=True)
    ap.add_argument("--min-video-mbps", type=float, required=True)
    ap.add_argument("--old-handling", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--no-backup", action="store_true")
    args = ap.parse_args()

    raw = Path(args.raw)
    final = Path(args.final)
    evidence = Path(args.evidence_dir)
    if not raw.exists():
        raise FileNotFoundError(raw)
    evidence.mkdir(parents=True, exist_ok=True)

    normalize = SCRIPT_DIR / "normalize_audio.py"
    verify = SCRIPT_DIR / "verify_final.py"
    python = sys.executable

    metrics, used_tp, rerun_notes = None, None, []
    first_tp_text = ""
    for idx, (tp, ti) in enumerate(TP_LADDER):
        out_path = final if idx == 0 else evidence / f"{args.id}_tp{tp}_I{ti}-corrected.mp4"
        log = evidence / f"{args.id}_loudness_tp{tp}_I{ti}.log"
        output = run([python, normalize, raw, out_path, "--target-tp", str(tp), "--target-i", str(ti)])
        log.write_text(output, encoding="utf-8")
        m = parse_after(output)
        metrics = m
        tp_ok = float(m["true_peak_dbtp"]) <= -1.5
        lufs_ok = -15.0 <= float(m["integrated_lufs"]) <= -13.0
        if tp_ok and lufs_ok:
            if idx > 0:
                if final.exists():
                    overshoot = evidence / f"{args.id}_aac-overshoot_TP{first_tp_text}.mp4"
                    shutil.move(str(final), str(overshoot))
                    rerun_notes.append(f"首版(TP={first_tp_text})移至 {overshoot.name}")
                shutil.move(str(out_path), str(final))
                rerun_notes.append(f"已从原始导出按TP={tp}/I={ti}重跑")
            break
        if idx == 0:
            first_tp_text = f"{float(m['true_peak_dbtp']):.2f}"
        if tp_ok and not lufs_ok:
            rerun_notes.append(f"TP={tp}后响度{m['integrated_lufs']}偏低，升I重试")
        else:
            rerun_notes.append(f"TP={tp}后AAC峰值{m['true_peak_dbtp']}超-1.5")
    else:
        rerun_notes.append("TP/I 档位用尽仍不达标，需人工")
    rerun_note = "；".join(rerun_notes)

    verify_cmd = [
        python, verify,
        "--id", args.id,
        "--final", final,
        "--evidence-dir", evidence,
        "--expected-fps", args.expected_fps,
        "--min-video-mbps", args.min_video_mbps,
    ]
    if args.ledger:
        verify_cmd += ["--ledger", args.ledger]
    if args.style:
        verify_cmd += ["--style", args.style]
    if args.project:
        verify_cmd += ["--project", args.project]
    if args.old_handling:
        verify_cmd += ["--old-handling", args.old_handling]
    note = " ".join(x for x in [rerun_note, args.note] if x)
    if note:
        verify_cmd += ["--note", note]
    if args.no_backup:
        verify_cmd += ["--no-backup"]

    result = run(verify_cmd, check=False)
    print(result)
    try:
        ev_json = evidence / f"{args.id}_local_verify.json"
        data = json.loads(ev_json.read_text(encoding="utf-8")) if ev_json.exists() else json.loads(result[result.rindex("{"):])
        return 0 if data.get("ok") else 2
    except Exception:
        return 2


if __name__ == "__main__":
    sys.exit(main())
