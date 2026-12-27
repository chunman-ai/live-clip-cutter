#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""源片级干声母带工具（v3.0.0 新增）。

用于解决直播源片中“同频段室内混响 / 副播串音 / 宽带底噪”：
- `--mode extract`：从直播原片无损抽出 48kHz PCM WAV，供本地离线 DeepFilterNet3 / UVR5 / RNNoise 处理；
- `--mode remux`：将处理后的干净干声 WAV 零损回填（`-c:v copy`）到原视频，输出干净母版 MP4。

用法示例：
  python scripts/prep_source_audio.py --mode extract --input raw.mp4 --output raw_48k.wav
  python scripts/prep_source_audio.py --mode remux --input raw.mp4 --vocal raw_clean.wav --output raw_vocal_clean.mp4
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_final as vf


def extract_wav(src: Path, dst: Path) -> dict:
    ffmpeg = vf.find_tool("ffmpeg.exe")
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-i", str(src),
        "-vn", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
        str(dst),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return {"mode": "extract", "input": str(src), "output": str(dst), "sample_rate": 48000}


def remux_vocal(video_src: Path, vocal_wav: Path, dst: Path) -> dict:
    ffmpeg = vf.find_tool("ffmpeg.exe")
    if not vocal_wav.exists():
        raise FileNotFoundError(f"未找到干声 WAV 文件: {vocal_wav}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y",
        "-i", str(video_src),
        "-i", str(vocal_wav),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-shortest", "-movflags", "+faststart",
        str(dst),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return {"mode": "remux", "video": str(video_src), "vocal": str(vocal_wav), "output": str(dst)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=("extract", "remux"), required=True)
    ap.add_argument("--input", required=True, help="源视频 MP4")
    ap.add_argument("--vocal", default="", help="remux 模式必填：处理后的干净干声 WAV")
    ap.add_argument("--output", required=True, help="输出 WAV（extract）或 MP4（remux）")
    args = ap.parse_args()

    if args.mode == "extract":
        res = extract_wav(Path(args.input), Path(args.output))
    else:
        if not args.vocal:
            ap.error("--mode remux 必须指定 --vocal <clean.wav>")
        res = remux_vocal(Path(args.input), Path(args.vocal), Path(args.output))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
