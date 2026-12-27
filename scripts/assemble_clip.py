#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""非线性多段重排拼接工具（v3.0.0 新增）。

用于将线性直播切片升级为“黄金钩子前置 + 证据段 + CTA 收尾”的二创结构，
自动跳过喝水、掏手机、长白板尺码表（>4s）与口癖卡顿，并在每个接缝做 30ms 音频淡入淡出防爆音。

manifest JSON 示例：
{
  "input": "raw.mp4",
  "output": "CLIP001_reordered.mp4",
  "fade_ms": 30,
  "segments": [
    {"start": 15.2, "end": 18.4, "role": "hook", "note": "前置高光痛点句"},
    {"start": 2.0, "end": 12.5, "role": "evidence", "note": "转身+背面证据"},
    {"start": 22.0, "end": 26.0, "role": "cta", "note": "结尾引导选码"}
  ]
}
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_final as vf


def _has_nvenc(ffmpeg: str) -> bool:
    try:
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
             "-frames:v", "1", "-c:v", "h264_nvenc", "-f", "null", "-"],
            capture_output=True, text=True, timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


def assemble_segments(src: Path, segments: list, dst: Path, fade_ms: int = 30, encoder: str = "auto") -> dict:
    if not segments:
        raise ValueError("segments 不能为空")
    ffmpeg = vf.find_tool("ffmpeg.exe")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fade_s = max(0.005, fade_ms / 1000.0)
    use_nvenc = (encoder == "nvenc") or (encoder == "auto" and _has_nvenc(ffmpeg))
    vcodec_args = (
        ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-cq", "18", "-maxrate", "16M", "-bufsize", "32M"]
        if use_nvenc
        else ["-c:v", "libx264", "-preset", "medium", "-b:v", "14M", "-minrate", "12M", "-maxrate", "18M", "-bufsize", "36M"]
    )

    roles = [str(s.get("role", "")) for s in segments]
    warnings = []
    if "cta" not in roles:
        warnings.append("片段清单缺少 role='cta' 结尾引导段，建议补配或贴片提示。")

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        part_files = []
        total_dur = 0.0
        for i, seg in enumerate(segments):
            s = float(seg["start"])
            e = float(seg["end"])
            dur = e - s
            if dur <= 0.1:
                raise ValueError(f"第 {i} 段时长过短: {s}–{e}")
            total_dur += dur
            f_out_st = max(0.0, dur - fade_s)
            part = tdir / f"part_{i:02d}.mkv"
            af = f"afade=t=in:st=0:d={fade_s:.3f},afade=t=out:st={f_out_st:.3f}:d={fade_s:.3f}"
            cmd = [
                ffmpeg, "-y",
                "-ss", f"{s:.3f}", "-to", f"{e:.3f}",
                "-i", str(src),
                "-af", af,
                *vcodec_args, "-pix_fmt", "yuv420p",
                "-c:a", "pcm_s16le", "-ar", "48000",
                str(part),
            ]
            subprocess.run(cmd, capture_output=True, text=True, check=True)
            part_files.append(part)

        list_txt = tdir / "concat.txt"
        list_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in part_files) + "\n", encoding="utf-8")
        cmd_cat = [
            ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_txt),
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", str(dst),
        ]
        subprocess.run(cmd_cat, capture_output=True, text=True, check=True)

    return {
        "input": str(src),
        "output": str(dst),
        "segments_count": len(segments),
        "expected_duration_s": round(total_dur, 2),
        "fade_ms": fade_ms,
        "encoder": "h264_nvenc" if use_nvenc else "libx264",
        "warnings": warnings,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="片段重排清单 JSON 路径")
    ap.add_argument("--encoder", choices=("auto", "nvenc", "libx264"), default="auto")
    args = ap.parse_args()

    cfg = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    res = assemble_segments(
        Path(cfg["input"]),
        cfg.get("segments") or [],
        Path(cfg["output"]),
        fade_ms=int(cfg.get("fade_ms", 30)),
        encoder=args.encoder,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
