#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成片发布前盲区质检脚本（v3.1.0 新增）。

补齐常规 ffprobe 之外的 3 项实战盲区：
1. 音频 100ms RMS 分位数（p10 底噪/弱音、p50、p90 主口播、动态差 p90-p10）；
2. 首尾 0.3s 能量检测（识别在正常说话声强上被硬切断、缺呼吸/缺收口的 `TAIL_HARD_CUT`）；
3. 第 0.0s 首帧穿搭区（归一化 x=200..880, y=500..1450）明度均值检测（<55 标 `LOW_CONTRAST_HOOK`，
   提示优先选用“黑外套+浅色内搭”反差镜头，避免全黑首帧被信息流划走）。

用法示例：
  python scripts/inspect_clip_v31.py --input CLIP001.mp4
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_final as vf


def inspect_clip(path: Path, meta_path: Path = None) -> dict:
    ffmpeg = vf.find_tool("ffmpeg.exe")
    ffprobe = vf.find_tool("ffprobe.exe")
    pr = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(pr.stdout)
    vs = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    dur = float(info.get("format", {}).get("duration", 0.0))
    w = int(vs.get("width", 1080))
    h = int(vs.get("height", 1920))

    # 1. Audio 100ms RMS percentiles + head/tail 0.3s energy
    r = subprocess.run(
        [ffmpeg, "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    )
    samples = np.frombuffer(r.stdout, dtype=np.float32)
    win = 1600
    n = max(1, len(samples) // win)
    frames = samples[: n * win].reshape(n, win) if len(samples) >= win else samples.reshape(1, -1)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms)
    p10, p50, p90 = [round(float(x), 1) for x in np.percentile(db, [10, 50, 90])]
    dyn = round(p90 - p10, 1)

    seg_len = min(len(samples), int(0.3 * 16000))
    head_db = round(float(20.0 * np.log10(np.sqrt(np.mean(samples[:seg_len] ** 2) + 1e-12))), 1)
    tail_db = round(float(20.0 * np.log10(np.sqrt(np.mean(samples[-seg_len:] ** 2) + 1e-12))), 1)

    # 2. 0.0s outfit-region luminance
    with tempfile.TemporaryDirectory() as td:
        img_p = Path(td) / "f0.jpg"
        subprocess.run(
            [ffmpeg, "-y", "-ss", "0.0", "-i", str(path), "-frames:v", "1", "-q:v", "2", str(img_p)],
            capture_output=True, check=True,
        )
        arr = np.asarray(Image.open(img_p).convert("L"), dtype=np.float32)
    x1, x2 = int(w * 200 / 1080), int(w * 880 / 1080)
    y1, y2 = int(h * 500 / 1920), int(h * 1450 / 1920)
    crop = arr[y1:y2, x1:x2]
    f0_mean = round(float(np.mean(crop)), 1)
    f0_std = round(float(np.std(crop)), 1)
    p95_l, p05_l = np.percentile(crop, [95, 5])
    f0_range = round(float(p95_l - p05_l), 1)

    flags = []
    if head_db > -20.0:
        flags.append("HEAD_HIGH_ENERGY_CHECK_SENTENCE")
    if tail_db > -20.0:
        flags.append("TAIL_HARD_CUT_NO_CTA")
    if f0_mean < 55.0:
        flags.append("LOW_CONTRAST_HOOK")
    if dyn < 18.0:
        flags.append("LOW_DYNAMIC_RANGE")

    if meta_path and meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        has_cta = bool(str(meta.get("cta", "")).strip() or meta.get("cta_card"))
        if not has_cta:
            flags.append("MISSING_CTA_META")

    return {
        "input": str(path),
        "duration_s": round(dur, 2),
        "resolution": f"{w}x{h}",
        "audio_rms_100ms": {
            "p10_dbfs": p10,
            "p50_dbfs": p50,
            "p90_dbfs": p90,
            "dynamic_range_db": dyn,
        },
        "head_0_3s_db": head_db,
        "tail_0_3s_db": tail_db,
        "first_frame_outfit_luma": {
            "mean": f0_mean,
            "std": f0_std,
            "p95_p05": f0_range,
        },
        "flags": flags,
        "ok": len(flags) == 0,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="待检 MP4")
    ap.add_argument("--meta", default="", help="可选对应 pack_meta.json")
    args = ap.parse_args()

    res = inspect_clip(Path(args.input), Path(args.meta) if args.meta else None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
