#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播切片电流声/低频嗡声与环境嘈杂声降噪脚本（v2.8.0）。

v2.8.0 升级：
- 新增 `ambient` 预设：针对非 50Hz 室内混响、空调/宽带底噪与轻度环境嘈杂声（`afftdn` + `anlmdn`）；
- 新增可选 `--rnnoise-model <path.rnnn>`：挂载 FFmpeg `arnndn` 神经网络语音降噪（抑制背景人声/副播串音，不伤主播出音）；
- `measure_bands` 新增 `high_4k_8kHz` 频段，便于区分 50Hz 交流嗡声与中高频宽带/混响底噪；
- 完整保留 v2.5.4–v2.7.0 的 `auto` / `none` / `light` / `hum50` / `strong` 及全部 `pre_norm` / `rel` / `gain_db` 字段。

用法示例：
  python scripts/denoise_audio.py --input CLIP001.mp4 --output CLIP001_dn.mp4 --preset auto --report CLIP001_dn.json
  python scripts/denoise_audio.py --input CLIP001.mp4 --output CLIP001_dn.mp4 --preset ambient --rnnoise-model cb.rnnn
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_final as vf  # 复用统一的 find_tool (env -> 剪映目录 -> PATH -> raise)

PRESETS = {
    "none": "anull",
    "light": "highpass=f=80:poles=2,afftdn=nf=-28:nt=w:om=o,lowpass=f=15000",
    "ambient": (
        "highpass=f=95:poles=2,"
        "afftdn=nf=-22:nt=w:om=o,"
        "anlmdn=s=0.002:p=0.004:r=0.006,"
        "lowpass=f=13000"
    ),
    "hum50": (
        "highpass=f=90:poles=2,"
        "equalizer=f=50:width_type=h:width=8:g=-24,"
        "equalizer=f=100:width_type=h:width=10:g=-18,"
        "equalizer=f=150:width_type=h:width=12:g=-12,"
        "afftdn=nf=-24:nt=w:om=o,"
        "lowpass=f=14000"
    ),
    "strong": (
        "highpass=f=110:poles=2,"
        "equalizer=f=50:width_type=h:width=10:g=-28,"
        "equalizer=f=100:width_type=h:width=12:g=-22,"
        "equalizer=f=150:width_type=h:width=14:g=-16,"
        "equalizer=f=200:width_type=h:width=14:g=-8,"
        "afftdn=nf=-20:nt=w:om=o,"
        "lowpass=f=13500"
    ),
}

TP_I_LADDER = [
    (-1.8, -13.7),
    (-2.5, -14.0),
    (-3.0, -13.5),
    (-3.5, -13.0),
    (-4.0, -12.8),
]


def _escape_filter_path(p: Path) -> str:
    """转义 FFmpeg 滤镜参数中的路径字符（兼容 Windows 盘符与空格）。"""
    s = str(p.resolve()).replace("\\", "/")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


def build_filter_chain(preset: str, rnnoise_model: str = "") -> str:
    base = PRESETS[preset]
    if rnnoise_model:
        mp = Path(rnnoise_model)
        if not mp.exists():
            raise FileNotFoundError(f"未找到 RNNoise 模型文件: {rnnoise_model}")
        rnn = f"arnndn=m='{_escape_filter_path(mp)}'"
        if base == "anull":
            return rnn
        return f"highpass=f=85:poles=2,{rnn},lowpass=f=14000" if preset == "ambient" else f"{rnn},{base}"
    return base


def _mean_vol(ffmpeg: str, path: Path, af: str) -> float:
    cmd = [ffmpeg, "-i", str(path), "-af", f"{af},volumedetect", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", r.stderr)
    return round(float(m.group(1)), 2) if m else -99.0


def measure_bands(ffmpeg: str, path: Path) -> dict:
    bands = {
        "low_0_120Hz": "lowpass=f=120",
        "hum_45_55Hz": "bandpass=f=50:width_type=h:w=10",
        "hum_95_105Hz": "bandpass=f=100:width_type=h:w=10",
        "hum_145_155Hz": "bandpass=f=150:width_type=h:w=10",
        "voice_300_3kHz": "highpass=f=300,lowpass=f=3000",
        "high_4k_8kHz": "highpass=f=4000,lowpass=f=8000",
        "full": "anull",
    }
    return {k: _mean_vol(ffmpeg, path, af) for k, af in bands.items()}


def _recommend_preset(before_bands: dict) -> tuple:
    """v3.0 联合分诊：50Hz 电流声占比 + 4k–8kHz 高频底噪/混响占比。"""
    if not before_bands or "hum_45_55Hz" not in before_bands or "voice_300_3kHz" not in before_bands:
        return None, None, "hum50"
    voice = before_bands["voice_300_3kHz"]
    hum_ratio = round(before_bands["hum_45_55Hz"] - voice, 2)
    hf_ratio = round(before_bands["high_4k_8kHz"] - voice, 2) if "high_4k_8kHz" in before_bands else None
    if hum_ratio > -18.0:
        return hum_ratio, hf_ratio, "hum50"
    if hf_ratio is not None and hf_ratio > -19.0:
        return hum_ratio, hf_ratio, "ambient"
    if hum_ratio > -28.0:
        return hum_ratio, hf_ratio, "light"
    return hum_ratio, hf_ratio, "none"


def _measure_ebur128(ffmpeg: str, path: Path) -> tuple:
    cmd = [ffmpeg, "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    i_m = re.findall(r"I:\s*([-\d.]+)\s*LUFS", r.stderr)
    tp_m = re.findall(r"Peak:\s*([-\d.]+)\s*dBFS", r.stderr)
    lufs = float(i_m[-1]) if i_m else -99.0
    tp = float(tp_m[-1]) if tp_m else 0.0
    return round(lufs, 2), round(tp, 2)


def _loudnorm_two_pass(ffmpeg: str, src: Path, dst: Path, target_tp: float, target_i: float, lra: float = 11.0, is_audio_only: bool = False) -> None:
    p1 = subprocess.run(
        [ffmpeg, "-y", "-i", str(src), "-af",
         f"loudnorm=I={target_i}:TP={target_tp}:LRA={lra}:print_format=json",
         "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    js = p1.stderr[p1.stderr.rfind("{"):p1.stderr.rfind("}") + 1]
    stats = json.loads(js)
    af = (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={lra}:"
        f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
        f"measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}:"
        f"offset={stats['target_offset']}:linear=true"
    )
    cmd = [ffmpeg, "-y", "-i", str(src)]
    if not is_audio_only:
        cmd += ["-c:v", "copy"]
    cmd += ["-af", af, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(dst)]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def denoise_file(
    src: Path,
    dst: Path,
    preset: str = "auto",
    normalize: bool = True,
    measure: bool = True,
    is_audio_only: bool = False,
    rnnoise_model: str = "",
) -> dict:
    if preset != "auto" and preset not in PRESETS:
        raise ValueError(f"未知降噪预设: {preset}（可选: auto, {', '.join(PRESETS)}）")
    ffmpeg = vf.find_tool("ffmpeg.exe")
    dst.parent.mkdir(parents=True, exist_ok=True)

    need_measure_before = measure or (preset == "auto")
    before_bands = measure_bands(ffmpeg, src) if need_measure_before else {}
    hum50_to_voice, hf_to_voice, suggest_preset = _recommend_preset(before_bands)
    recommend_stem_enhance = bool(hf_to_voice is not None and hf_to_voice > -15.0)
    selected_preset = suggest_preset if preset == "auto" else preset
    af = build_filter_chain(selected_preset, rnnoise_model=rnnoise_model)

    tmp_ext = ".mka" if is_audio_only else ".mkv"
    tmp_mkv = dst.with_name(f"__dn_tmp_{os.getpid()}{tmp_ext}")
    pre_norm_bands = {}
    try:
        cmd = [ffmpeg, "-y", "-i", str(src)]
        if not is_audio_only:
            cmd += ["-c:v", "copy"]
        cmd += ["-af", af, "-c:a", "pcm_s16le", "-ar", "48000", str(tmp_mkv)]
        subprocess.run(cmd, capture_output=True, text=True, check=True)

        if measure:
            pre_norm_bands = measure_bands(ffmpeg, tmp_mkv)
        chosen_tier = None
        lufs, tp = None, None
        if normalize:
            for t_tp, t_i in TP_I_LADDER:
                _loudnorm_two_pass(ffmpeg, tmp_mkv, dst, t_tp, t_i, is_audio_only=is_audio_only)
                lufs, tp = _measure_ebur128(ffmpeg, dst)
                chosen_tier = (t_tp, t_i)
                if tp <= -1.5 and -15.0 <= lufs <= -13.0:
                    break
        else:
            cmd2 = [ffmpeg, "-y", "-i", str(tmp_mkv)]
            if not is_audio_only:
                cmd2 += ["-c:v", "copy"]
            cmd2 += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(dst)]
            subprocess.run(cmd2, capture_output=True, text=True, check=True)
            lufs, tp = _measure_ebur128(ffmpeg, dst)
    finally:
        try:
            if tmp_mkv.exists():
                tmp_mkv.unlink()
        except Exception:
            pass

    after_final_bands = measure_bands(ffmpeg, dst) if measure else {}
    delta_pre_norm = {}
    delta_rel = {}
    gain_db = None
    if before_bands and pre_norm_bands:
        for k in before_bands:
            delta_pre_norm[k] = round(pre_norm_bands[k] - before_bands[k], 2)
    if before_bands and after_final_bands:
        b_full = before_bands.get("full", 0.0)
        a_full = after_final_bands.get("full", 0.0)
        gain_db = round(a_full - b_full, 2)
        for k in before_bands:
            delta_rel[k] = round((after_final_bands[k] - a_full) - (before_bands[k] - b_full), 2)

    return {
        "input": str(src),
        "output": str(dst),
        "requested_preset": preset,
        "selected_preset": selected_preset,
        "suggest_preset": suggest_preset,
        "rnnoise_model": rnnoise_model or None,
        "filter_chain": af,
        "normalize": normalize,
        "tier_tp_i": chosen_tier,
        "lufs": lufs,
        "true_peak_dbtp": tp,
        "loudness_ok": (tp is not None and tp <= -1.5 and lufs is not None and -15.0 <= lufs <= -13.0),
        "gain_db": gain_db,
        "hum50_to_voice_before_db": hum50_to_voice,
        "hf_to_voice_before_db": hf_to_voice,
        "recommend_stem_enhance": recommend_stem_enhance,
        "bands_before_db": before_bands,
        "bands_after_denoise_pre_norm_db": pre_norm_bands,
        "bands_delta_pre_norm_db": delta_pre_norm,
        "bands_after_final_db": after_final_bands,
        "bands_delta_rel_db": delta_rel,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="输入 MP4/MKV/WAV")
    ap.add_argument("--output", required=True, help="输出降噪后 MP4")
    ap.add_argument("--preset", choices=("auto", "none", "light", "ambient", "hum50", "strong"), default="auto",
                    help="默认 auto：自动识别 50Hz 电流声；非 50Hz 混响/嘈杂声可用 ambient")
    ap.add_argument("--rnnoise-model", default="", help="可选本地 RNNoise .rnnn 模型路径（启用 FFmpeg arnndn）")
    ap.add_argument("--no-normalize", action="store_true", help="只降噪，不重跑两遍 loudnorm")
    ap.add_argument("--no-measure", action="store_true", help="跳过频段前后对比测量（更快）")
    ap.add_argument("--audio-only", action="store_true", help="输入为纯音频文件（如 WAV）")
    ap.add_argument("--report", default="", help="可选输出 JSON 报告路径")
    args = ap.parse_args()

    res = denoise_file(
        Path(args.input),
        Path(args.output),
        preset=args.preset,
        normalize=not args.no_normalize,
        measure=not args.no_measure,
        is_audio_only=args.audio_only,
        rnnoise_model=args.rnnoise_model,
    )
    if args.report:
        Path(args.report).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.no_normalize or res["loudness_ok"]) else 2


if __name__ == "__main__":
    sys.exit(main())
