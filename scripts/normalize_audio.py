#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Two-pass loudnorm for live-commerce exports.

Video stream is copied; audio is re-encoded to AAC 192k/48k.
Run from the pre-AAC high-bitrate export when possible. If AAC true peak still
exceeds the target, rerun from the original source with a lower --target-tp;
do not repeatedly process an already AAC-normalized file.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def find_ffmpeg() -> str:
    env = os.environ.get("JIANYING_FFMPEG") or os.environ.get("FFMPEG")
    if env and Path(env).exists():
        return env
    root = Path(os.environ.get("JIANYING_ROOT", ""))
    candidates = sorted(root.glob(r"*\ffmpeg.exe"), reverse=True) if root.exists() else []
    if candidates:
        return str(candidates[0])
    return "ffmpeg"


def run(cmd):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def first_pass(ffmpeg: str, src: Path, target_tp: float, target_i: float = -14.0) -> dict:
    cmd = [
        ffmpeg, "-hide_banner", "-nostats", "-i", str(src),
        "-map", "0:a:0",
        "-af", f"loudnorm=I={target_i}:TP={target_tp}:LRA=11:print_format=json",
        "-f", "null", os.devnull,
    ]
    cp = run(cmd)
    text = cp.stderr.decode("utf-8", "replace")
    blocks = re.findall(r"\{[^{}]*\}", text, flags=re.S)
    for block in reversed(blocks):
        try:
            data = json.loads(block)
            if "input_i" in data:
                return data
        except json.JSONDecodeError:
            pass
    raise RuntimeError("未能解析 loudnorm 测量结果：\n" + text[-3000:])


def normalize(ffmpeg: str, src: Path, dst: Path, measured: dict, target_tp: float, target_i: float = -14.0) -> None:
    af = (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA=11:linear=false:"
        f"measured_I={measured['input_i']}:"
        f"measured_TP={measured['input_tp']}:"
        f"measured_LRA={measured['input_lra']}:"
        f"measured_thresh={measured['input_thresh']}:"
        f"offset={measured['target_offset']}:"
        "print_format=summary"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-af", af,
        "-movflags", "+faststart",
        str(dst),
    ]
    cp = run(cmd)
    if cp.returncode != 0 or not dst.exists():
        raise RuntimeError(cp.stderr.decode("utf-8", "replace")[-4000:])


def measure(ffmpeg: str, path: Path) -> dict:
    cmd = [
        ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
        "-map", "0:a:0",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", os.devnull,
    ]
    cp = run(cmd)
    text = cp.stderr.decode("utf-8", "replace")
    blocks = re.findall(r"\{[^{}]*\}", text, flags=re.S)
    for block in reversed(blocks):
        try:
            data = json.loads(block)
            if "input_i" in data:
                return {
                    "integrated_lufs": float(data["input_i"]),
                    "true_peak_dbtp": float(data["input_tp"]),
                    "lra_lu": float(data.get("input_lra", 0)),
                }
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    raise RuntimeError("未能解析编码后响度结果：\n" + text[-3000:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("output", nargs="?")
    ap.add_argument("--target-tp", type=float, default=-1.5)
    ap.add_argument("--target-i", type=float, default=-14.0, help="目标积分响度（默认 -14；TP 压得很低时可用 -13.x 补偿响度损失）")
    args = ap.parse_args()

    src = Path(args.input)
    if not src.exists():
        raise FileNotFoundError(src)
    dst = Path(args.output) if args.output else src.with_name(src.stem + "_音频-14LUFS.mp4")
    ffmpeg = find_ffmpeg()

    before = first_pass(ffmpeg, src, args.target_tp, args.target_i)
    print("BEFORE", json.dumps(before, ensure_ascii=False))
    normalize(ffmpeg, src, dst, before, args.target_tp, args.target_i)
    after = measure(ffmpeg, dst)
    print("AFTER", json.dumps(after, ensure_ascii=False))
    print(f"OUTPUT={dst}")

    if abs(after["integrated_lufs"] + 14) > 1.0:
        print("WARN: 输出积分响度偏离 -14 LUFS 超过 1 LU", file=sys.stderr)
    if after["true_peak_dbtp"] > -1.5:
        print("WARN: AAC 编码后真峰值高于 -1.5 dBTP；请从编码前原始导出用 --target-tp -2.5 重跑", file=sys.stderr)


if __name__ == "__main__":
    main()
