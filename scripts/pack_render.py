#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯本地包装渲染引擎（v4.0.0，彻底替代剪映 GUI/MCP）。

核心设计：单一数据源（Single Source of Truth）
- 读取一份 JSON 规格文件（兼容 `pack_meta.json`，可选含 `subtitle_events` / `bgm_path`）；
- 用 Pillow 渲染像素级精确的透明 RGBA PNG 叠加层（标题 0–3s、贴片 1–2s、字幕 y 1320–1470px），
  并在贴片出现时段自动暂停字幕，彻底避免“自报参数”与实际成片像素漂移；
- v2.8.0 新增：
  1. 双轨 BGM 与自动闪避（`--bgm <无版权本地音频>` `--bgm-db -22` `--bgm-fade-out 1.2`）：
     使用 FFmpeg `sidechaincompress` 由人声轨实时压低 BGM，千川投流 0 版权风险；
     自然流发布时省略 `--bgm`，导出纯人声母版后在抖音发布页挂商用热歌；
  2. 标题防挡脸：默认 `title.y_center` 从 `280` 上移至 `210`（1080×1920 基准，避开常见近景额头/眼部），
     支持逐条覆写 `title.y_center` 及 `title.style="slim_single"` 单行紧凑胶囊；
  3. 联动 `denoise_audio` 新增 `ambient` 预设与可选 `--rnnoise-model`；
- 用 FFmpeg 按源片原生帧率高码率合成（真实 1 帧探测 `h264_nvenc`，无显卡回退 `libx264` 14M CBR-like），
  严格保留 `yuv420p` + `+faststart`；
- 自动输出与实际渲染坐标 100% 一致的 `CLEANxxx_pack_meta.json`。
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_final as vf
import denoise_audio as da
import score_segments as sg

FONT_CANDIDATES = [
    # Windows 中文字体
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\Dengb.ttf",
    r"C:\Windows\Fonts\Deng.ttf",
    # Linux 中文字体
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    # 兜底
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def find_font(explicit: str = "") -> str:
    if explicit and Path(explicit).exists():
        return explicit
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return p
    raise FileNotFoundError("未找到可用中文字体，请通过 --font 指定 .ttf/.ttc 路径")


def _load_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(font_path, size=size)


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


def _probe_video(ffprobe: str, path: Path) -> dict:
    r = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(r.stdout)
    vs = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    w = int(vs.get("width", 1080))
    h = int(vs.get("height", 1920))
    dur = float(info.get("format", {}).get("duration", 0.0))
    return {"width": w, "height": h, "duration": dur, "r_frame_rate": vs.get("r_frame_rate", "30/1")}


def _draw_centered_pill(
    canvas: Image.Image,
    lines: list,
    font_path: str,
    font_px: int,
    y_center: int,
    text_color=(255, 255, 255, 255),
    highlight_word: str = "",
    highlight_color=(255, 224, 70, 255),
    bg_color=(0, 0, 0, 128),
    stroke_width: int = 0,
    pad_x: int = 34,
    pad_y: int = 18,
    radius: int = 20,
    max_width: int = 840,
) -> list:
    """绘制居中圆角底衬多行文本，并返回实际 [x1, y1, x2, y2]。"""
    draw = ImageDraw.Draw(canvas)
    w, _ = canvas.size
    font = _load_font(font_path, font_px)
    line_gap = int(font_px * 0.28)

    line_boxes = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_width)
        line_boxes.append((bb[2] - bb[0], bb[3] - bb[1]))
    block_w = min(max_width, max((bw for bw, _ in line_boxes), default=0))
    block_h = sum(bh for _, bh in line_boxes) + max(0, len(lines) - 1) * line_gap

    x1 = max(16, (w - block_w) // 2 - pad_x)
    x2 = min(w - 16, (w + block_w) // 2 + pad_x)
    y1 = max(0, y_center - block_h // 2 - pad_y)
    y2 = y_center + block_h // 2 + pad_y

    if bg_color and bg_color[3] > 0:
        draw.rounded_rectangle([x1, y1, x2, y2], radius=radius, fill=bg_color)

    cur_y = y1 + pad_y
    for ln, (lw, lh) in zip(lines, line_boxes):
        lx = (w - lw) // 2
        if highlight_word and highlight_word in ln:
            idx = ln.index(highlight_word)
            parts = [
                (ln[:idx], text_color),
                (highlight_word, highlight_color),
                (ln[idx + len(highlight_word):], text_color),
            ]
            cx = lx
            for seg, col in parts:
                if not seg:
                    continue
                draw.text((cx, cur_y), seg, font=font, fill=col, stroke_width=stroke_width, stroke_fill=(0, 0, 0, 255))
                sb = draw.textbbox((0, 0), seg, font=font, stroke_width=stroke_width)
                cx += sb[2] - sb[0]
        else:
            draw.text((lx, cur_y), ln, font=font, fill=text_color, stroke_width=stroke_width, stroke_fill=(0, 0, 0, 255))
        cur_y += lh + line_gap

    return [int(x1), int(y1), int(x2), int(y2)]


def render_overlays(spec: dict, w: int, h: int, font_path: str, work_dir: Path, duration: float = 0.0, glossary: dict = None) -> tuple:
    """根据 spec 生成全部透明 PNG 叠加层，返回 (overlay_items, actual_meta_updates)。"""
    items = []
    meta_updates = {}
    gl_fixes = []
    g = glossary if glossary is not None else sg.load_asr_glossary()

    def _norm(txt: str) -> str:
        fixed, hits = sg.apply_asr_glossary(txt, g)
        gl_fixes.extend(hits)
        return fixed

    # 1. 标题（0–3s，默认 y_center=210px 防近景挡额头/眼睛，支持逐条覆写与 slim_single 单行模式）
    title = spec.get("title") or {}
    t_text = _norm(str(title.get("text", "")).strip())
    if t_text:
        t_style = str(title.get("style", "pill")).strip().lower()
        if t_style == "slim_single":
            t_lines = [" ".join(x.strip() for x in t_text.split("\n") if x.strip())]
            default_font_px = 52
            pad_x, pad_y, radius = 28, 12, 18
        else:
            t_lines = [x.strip() for x in t_text.split("\n") if x.strip()][:2]
            default_font_px = 60
            pad_x, pad_y, radius = 36, 18, 24
        t_start = float(title.get("start", 0.0))
        t_end = min(3.0, float(title.get("end", 3.0)))
        y_center_1920 = int(title.get("y_center", 210))
        y_center_px = int(h * y_center_1920 / 1920)
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bbox = _draw_centered_pill(
            im, t_lines, font_path,
            font_px=int(title.get("font_px", default_font_px)),
            y_center=y_center_px,
            highlight_word=str(title.get("highlight", "")),
            bg_color=(0, 0, 0, 105),
            stroke_width=2,
            pad_x=pad_x, pad_y=pad_y, radius=radius, max_width=int(w * 860 / 1080),
        )
        p = work_dir / "title.png"
        im.save(p)
        items.append({"path": p, "start": t_start, "end": t_end, "kind": "title"})
        meta_updates["title"] = {
            **title,
            "start": t_start,
            "end": t_end,
            "style": t_style,
            "y_center": y_center_1920,
            "bbox": bbox,
            "lines": len(t_lines),
            "chars": sum(len(x) for x in t_lines),
            "top_safe_ok": bool(bbox[1] >= int(h * 120 / 1920)),
        }

    # 2. 信息贴片（最多 1 张，1.0–2.0s，居中 y 1150–1290）
    cards = (spec.get("cards") or [])[:1]
    card_windows = []
    new_cards = []
    for i, c in enumerate(cards):
        c_text = _norm(str(c.get("text", "")).strip())
        if not c_text:
            continue
        c_lines = [x.strip() for x in c_text.split("\n") if x.strip()][:2]
        c_start = float(c.get("start", 10.0))
        c_end = min(c_start + 2.0, float(c.get("end", c_start + 1.5)))
        card_windows.append((c_start, c_end))
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bbox = _draw_centered_pill(
            im, c_lines, font_path,
            font_px=int(c.get("font_px", 42)),
            y_center=int(h * 1220 / 1920),
            text_color=(25, 25, 25, 255),
            bg_color=(255, 250, 240, 232),
            stroke_width=0,
            pad_x=30, pad_y=16, radius=18, max_width=int(w * 720 / 1080),
        )
        p = work_dir / f"card_{i}.png"
        im.save(p)
        items.append({"path": p, "start": c_start, "end": c_end, "kind": "card"})
        new_cards.append({**c, "start": round(c_start, 2), "end": round(c_end, 2), "bbox": bbox, "lines": len(c_lines)})
    meta_updates["cards"] = new_cards

    # 3. 字幕事件（y 1320–1470，x 120–960；贴片时段自动避让）
    sub_events = spec.get("subtitle_events") or []
    subs_cfg = spec.get("subtitles") or {}
    sub_font_px = int(subs_cfg.get("font_px", 60))
    sub_x_min, sub_x_max, sub_y_max = w, 0, 0
    for i, ev in enumerate(sub_events):
        s_start, s_end = float(ev["start"]), float(ev["end"])
        if any(not (s_end <= cs or s_start >= ce) for cs, ce in card_windows):
            continue
        s_text = _norm(str(ev.get("text", "")).strip())
        if not s_text:
            continue
        s_lines = [x.strip() for x in s_text.split("\n") if x.strip()][:2]
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bbox = _draw_centered_pill(
            im, s_lines, font_path,
            font_px=sub_font_px,
            y_center=int(h * 1395 / 1920),
            text_color=(255, 255, 255, 255),
            highlight_word=str(ev.get("highlight", "")),
            bg_color=(0, 0, 0, 100),
            stroke_width=4,
            pad_x=24, pad_y=12, radius=14, max_width=int(w * 790 / 1080),
        )
        p = work_dir / f"sub_{i:03d}.png"
        im.save(p)
        items.append({"path": p, "start": s_start, "end": s_end, "kind": "sub"})
        sub_x_min = min(sub_x_min, bbox[0])
        sub_x_max = max(sub_x_max, bbox[2])
        sub_y_max = max(sub_y_max, bbox[3])

    if sub_y_max > 0:
        meta_updates["subtitles"] = {
            **subs_cfg,
            "font_px": sub_font_px,
            "max_lines": int(subs_cfg.get("max_lines", 2)),
            "max_chars_per_line": int(subs_cfg.get("max_chars_per_line", 14)),
            "x_min": max(0, int(sub_x_min)),
            "x_max": min(w, int(sub_x_max)),
            "bottom_max": int(sub_y_max),
            "all_above_1470": bool(sub_y_max <= 1470),
        }

    # 4. v3.1 可选结尾转化贴片（cta_card），自动落在片尾 duration 秒（默认 2.5s）
    cta_card = spec.get("cta_card") or {}
    cta_text = _norm(str(cta_card.get("text", "")).strip())
    if cta_text and duration > 2.0:
        c_dur = min(3.5, max(1.5, float(cta_card.get("duration", 2.5))))
        c_start = max(0.0, duration - c_dur)
        c_end = duration
        c_lines = [x.strip() for x in cta_text.split("\n") if x.strip()][:2]
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bbox = _draw_centered_pill(
            im, c_lines, font_path,
            font_px=int(cta_card.get("font_px", 44)),
            y_center=int(h * 1260 / 1920),
            text_color=(255, 255, 255, 255),
            bg_color=(210, 48, 48, 232),
            stroke_width=0,
            pad_x=34, pad_y=16, radius=20, max_width=int(w * 760 / 1080),
        )
        p = work_dir / "cta_card.png"
        im.save(p)
        items.append({"path": p, "start": c_start, "end": c_end, "kind": "cta_card"})
        meta_updates["cta_card"] = {
            **cta_card,
            "text": cta_text,
            "start": round(c_start, 2),
            "end": round(c_end, 2),
            "bbox": bbox,
        }

    meta_updates["asr_glossary_fixes"] = sorted(set(gl_fixes))
    return items, meta_updates


SUPPORTED_AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac")


def pick_bgm_from_pool(pool_dir: Path, spec: dict) -> tuple:
    """从本地无版权 BGM 曲库按卖点主类/关键词选曲（优先读 config.json）。返回 (path, tag)。"""
    if not pool_dir.exists() or not pool_dir.is_dir():
        raise FileNotFoundError(f"未找到 BGM 曲库目录: {pool_dir}")
    audio_files = sorted(p for p in pool_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_AUDIO_EXTS)
    if not audio_files:
        raise FileNotFoundError(f"BGM 曲库目录中没有可用音频文件: {pool_dir}")

    cfg_path = pool_dir / "config.json"
    hay = " ".join([
        str(spec.get("category", "")),
        str(spec.get("main_selling_point", "")),
        str((spec.get("title") or {}).get("text", "")),
    ])
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for kw, rel_name in (cfg.get("category_map") or {}).items():
            if kw and kw in hay:
                cand = pool_dir / rel_name
                if cand.exists():
                    return cand, kw
        default_name = cfg.get("default")
        if default_name and (pool_dir / default_name).exists():
            return pool_dir / default_name, "default"

    idx = abs(hash(hay)) % len(audio_files)
    return audio_files[idx], "auto_round_robin"


def _mix_bgm_sidechain(
    ffmpeg: str,
    voice_mkv: Path,
    bgm_path: Path,
    out_mkv: Path,
    duration: float,
    bgm_db: float = -15.5,
    fade_out: float = 1.2,
) -> float:
    """v3.0：1200Hz 中频让位 EQ (-4dB) + 温和 sidechaincompress (ratio=2.5) 混音。

    返回实测 `bgm_to_voice_active_db`（闪避后 BGM 相对人声的 mean_volume dB 差）。
    """
    fade_start = max(0.0, duration - fade_out)
    duck_wav = out_mkv.with_name(out_mkv.stem + "_bgm_duck.wav")
    fc_duck = (
        f"[1:a]highpass=f=100,equalizer=f=1200:width_type=o:width=1.5:g=-4,lowpass=f=12000,"
        f"volume={bgm_db:.1f}dB,afade=t=in:st=0:d=0.3,afade=t=out:st={fade_start:.3f}:d={fade_out:.3f},"
        f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[bgm_pre];"
        f"[bgm_pre][0:a]sidechaincompress=threshold=0.08:ratio=2.5:attack=40:release=500:makeup=1[bgm_duck]"
    )
    subprocess.run([
        ffmpeg, "-y", "-i", str(voice_mkv), "-stream_loop", "-1", "-i", str(bgm_path),
        "-filter_complex", fc_duck, "-map", "[bgm_duck]",
        "-c:a", "pcm_s16le", "-ar", "48000", str(duck_wav),
    ], capture_output=True, text=True, check=True)

    voice_mv = da._mean_vol(ffmpeg, voice_mkv, "anull")
    bgm_mv = da._mean_vol(ffmpeg, duck_wav, "anull")
    rel_db = round(bgm_mv - voice_mv, 2)

    subprocess.run([
        ffmpeg, "-y", "-i", str(voice_mkv), "-i", str(duck_wav),
        "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=first:normalize=0[aout]",
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "pcm_s16le", "-ar", "48000", str(out_mkv),
    ], capture_output=True, text=True, check=True)
    try:
        duck_wav.unlink()
    except Exception:
        pass
    return rel_db




def derive_dual_outputs(dst: Path) -> tuple:
    """将输出路径规范化为 (纯人声_抖音挂歌.mp4, CC0混音_千川投流.mp4)。"""
    stem = dst.stem
    for suffix in ("_纯人声_抖音挂歌", "_CC0混音_千川投流"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    voice_out = dst.with_name(f"{stem}_纯人声_抖音挂歌{dst.suffix or '.mp4'}")
    cc0_out = dst.with_name(f"{stem}_CC0混音_千川投流{dst.suffix or '.mp4'}")
    return voice_out, cc0_out


def render_video(
    src: Path,
    spec: dict,
    dst: Path,
    meta_out: Path = None,
    font_path: str = "",
    denoise_preset: str = "auto",
    rnnoise_model: str = "",
    encoder: str = "auto",
    normalize: bool = True,
    bgm_path: str = "",
    bgm_pool: str = "",
    bgm_db: float = -15.5,
    bgm_fade_out: float = 1.2,
    dual_out: bool = False,
) -> dict:
    ffmpeg = vf.find_tool("ffmpeg.exe")
    ffprobe = vf.find_tool("ffprobe.exe")
    fp = find_font(font_path)
    info = _probe_video(ffprobe, src)
    w, h, dur = info["width"], info["height"], info["duration"]
    dst.parent.mkdir(parents=True, exist_ok=True)

    resolved_bgm = bgm_path or str(spec.get("bgm_path", "") or "").strip()
    bgm_tag = None
    if resolved_bgm:
        bgm_file = Path(resolved_bgm)
        if not bgm_file.exists():
            raise FileNotFoundError(f"未找到 BGM 文件: {bgm_file}")
        bgm_tag = "explicit"
    elif bgm_pool:
        bgm_file, bgm_tag = pick_bgm_from_pool(Path(bgm_pool), spec)
    else:
        bgm_file = None
        print(
            "[WARN] 未传入 --bgm 或 --bgm-pool：当前导出为纯人声母版（douyin_native_post_add），发布前需在抖音挂载商用音乐！",
            file=sys.stderr,
        )

    use_nvenc = (encoder == "nvenc") or (encoder == "auto" and _has_nvenc(ffmpeg))
    vcodec_args = (
        ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-cq", "18", "-maxrate", "16M", "-bufsize", "32M"]
        if use_nvenc
        else ["-c:v", "libx264", "-preset", "medium", "-b:v", "14M", "-minrate", "12M", "-maxrate", "18M", "-bufsize", "36M"]
    )

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        overlays, meta_updates = render_overlays(spec, w, h, fp, tdir, duration=dur)

        inputs = ["-i", str(src)]
        filter_parts = []
        last_label = "[0:v]"
        for idx, ov in enumerate(overlays, start=1):
            inputs += ["-i", str(ov["path"])]
            nxt = f"[v{idx}]"
            filter_parts.append(
                f"{last_label}[{idx}:v]overlay=0:0:enable='between(t,{ov['start']:.3f},{ov['end']:.3f})'{nxt}"
            )
            last_label = nxt

        mid_mkv = tdir / "rendered_mid.mkv"
        cmd = [ffmpeg, "-y"] + inputs
        if filter_parts:
            cmd += ["-filter_complex", ";".join(filter_parts), "-map", last_label, "-map", "0:a:0"]
        else:
            cmd += ["-map", "0:v:0", "-map", "0:a:0"]
        cmd += vcodec_args + ["-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-ar", "48000", str(mid_mkv)]
        subprocess.run(cmd, capture_output=True, text=True, check=True)

        dual_outputs_meta = None
        if dual_out:
            voice_out, cc0_out = derive_dual_outputs(dst)
            voice_dn = tdir / "voice_dn.mp4"
            dn_report = da.denoise_file(
                mid_mkv, voice_dn, preset=denoise_preset,
                normalize=False, measure=True, rnnoise_model=rnnoise_model,
            )
            # 1) 纯人声版（-c:v copy，供抖音 App 发布页挂歌）
            voice_ln = da.denoise_file(
                voice_dn, voice_out, preset="none", normalize=normalize, measure=False,
            )
            dual_outputs_meta = {
                "voice_only": {
                    "path": str(voice_out),
                    "track_mode": "douyin_native_post_add",
                    "lufs": voice_ln["lufs"],
                    "true_peak_dbtp": voice_ln["true_peak_dbtp"],
                    "loudness_ok": voice_ln["loudness_ok"],
                }
            }
            if bgm_file:
                # 2) CC0 混音版（-c:v copy，无重编画面，供千川投流/跨平台）
                mixed_mkv = tdir / "mixed_mid.mkv"
                bgm_to_voice_active_db = _mix_bgm_sidechain(
                    ffmpeg, voice_dn, bgm_file, mixed_mkv, dur, bgm_db=bgm_db, fade_out=bgm_fade_out
                )
                ln_report = da.denoise_file(
                    mixed_mkv, cc0_out, preset="none", normalize=normalize, measure=False,
                )
                dual_outputs_meta["cc0_mixed"] = {
                    "path": str(cc0_out),
                    "track_mode": "qianchuan_royalty_free",
                    "bgm_path": str(bgm_file),
                    "bgm_to_voice_active_db": bgm_to_voice_active_db,
                    "lufs": ln_report["lufs"],
                    "true_peak_dbtp": ln_report["true_peak_dbtp"],
                    "loudness_ok": ln_report["loudness_ok"],
                }
                lufs = ln_report["lufs"]
                tp = ln_report["true_peak_dbtp"]
                loudness_ok = bool(voice_ln["loudness_ok"] and ln_report["loudness_ok"])
                dst = cc0_out
            else:
                bgm_to_voice_active_db = None
                dual_outputs_meta["cc0_mixed"] = None
                lufs = voice_ln["lufs"]
                tp = voice_ln["true_peak_dbtp"]
                loudness_ok = voice_ln["loudness_ok"]
                dst = voice_out
        elif bgm_file:
            voice_dn = tdir / "voice_dn.mp4"
            dn_report = da.denoise_file(
                mid_mkv, voice_dn, preset=denoise_preset,
                normalize=False, measure=True, rnnoise_model=rnnoise_model,
            )
            mixed_mkv = tdir / "mixed_mid.mkv"
            bgm_to_voice_active_db = _mix_bgm_sidechain(ffmpeg, voice_dn, bgm_file, mixed_mkv, dur, bgm_db=bgm_db, fade_out=bgm_fade_out)
            ln_report = da.denoise_file(
                mixed_mkv, dst, preset="none", normalize=normalize, measure=False,
            )
            lufs = ln_report["lufs"]
            tp = ln_report["true_peak_dbtp"]
            loudness_ok = ln_report["loudness_ok"]
        else:
            bgm_to_voice_active_db = None
            dn_report = da.denoise_file(
                mid_mkv, dst, preset=denoise_preset,
                normalize=normalize, measure=True, rnnoise_model=rnnoise_model,
            )
            lufs = dn_report["lufs"]
            tp = dn_report["true_peak_dbtp"]
            loudness_ok = dn_report["loudness_ok"]

    bgm_missing_warning = bgm_file is None
    bgm_meta = (
        {
            "track_mode": "qianchuan_royalty_free",
            "path": str(bgm_file),
            "tag": bgm_tag,
            "bgm_db": bgm_db,
            "fade_out_s": bgm_fade_out,
            "ducking": "sidechaincompress(ratio=2.5,thr=0.08)+eq1200(-4dB)",
            "bgm_to_voice_active_db": bgm_to_voice_active_db,
            "bgm_missing_warning": False,
        }
        if bgm_file
        else {
            "track_mode": "douyin_native_post_add",
            "path": None,
            "bgm_missing_warning": True,
        }
    )

    final_meta = {
        **spec,
        **meta_updates,
        "bgm": bgm_meta,
        "bgm_missing_warning": bgm_missing_warning,
        "dual_outputs": dual_outputs_meta,
        "stage": "pack",
        "structure_version": "v4.0.0",
        "renderer": "pack_render.py (FFmpeg+Pillow, 无剪映)",
        "duration": round(dur, 2),
    }
    final_meta.pop("subtitle_events", None)
    if meta_out:
        meta_out.parent.mkdir(parents=True, exist_ok=True)
        meta_out.write_text(json.dumps(final_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "input": str(src),
        "output": str(dst),
        "meta_out": str(meta_out) if meta_out else None,
        "encoder": "h264_nvenc" if use_nvenc else "libx264",
        "overlays_count": len(overlays),
        "font": fp,
        "bgm": bgm_meta,
        "bgm_missing_warning": bgm_missing_warning,
        "dual_outputs": dual_outputs_meta,
        "denoise_selected": dn_report["selected_preset"],
        "lufs": lufs,
        "true_peak_dbtp": tp,
        "loudness_ok": loudness_ok,
        "bands_delta_pre_norm_db": dn_report["bands_delta_pre_norm_db"],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="干净母版 MP4")
    ap.add_argument("--spec", required=True, help="包装规格 JSON（兼容 pack_meta + 可选 subtitle_events）")
    ap.add_argument("--output", required=True, help="输出包装终版 MP4")
    ap.add_argument("--meta-out", default="", help="输出实际渲染回写的 pack_meta.json")
    ap.add_argument("--font", default="", help="指定中文字体 .ttf/.ttc（默认自动探测）")
    ap.add_argument("--denoise", choices=("auto", "none", "light", "ambient", "hum50", "strong"), default="auto")
    ap.add_argument("--rnnoise-model", default="", help="可选本地 RNNoise .rnnn 模型路径")
    ap.add_argument("--bgm", default="", help="可选本地无版权 BGM 音频（启用 sidechaincompress 人声闪避，千川投流用）")
    ap.add_argument("--bgm-pool", default="", help="可选本地无版权 BGM 曲库目录（按卖点主类/config.json 自动选曲并闪避）")
    ap.add_argument("--bgm-db", type=float, default=-15.5, help="BGM 基础增益 dB（v3.0 默认 -15.5，配 1200Hz 让位 EQ）")
    ap.add_argument("--bgm-fade-out", type=float, default=1.2, help="BGM 结尾淡出秒数（默认 1.2）")
    ap.add_argument("--dual-out", action="store_true", help="v3.2 一次画面编码双输出：*_纯人声_抖音挂歌.mp4 与 *_CC0混音_千川投流.mp4")
    ap.add_argument("--encoder", choices=("auto", "nvenc", "libx264"), default="auto")
    ap.add_argument("--no-normalize", action="store_true")
    args = ap.parse_args()

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    meta_out = Path(args.meta_out) if args.meta_out else None
    res = render_video(
        Path(args.input), spec, Path(args.output),
        meta_out=meta_out, font_path=args.font,
        denoise_preset=args.denoise, rnnoise_model=args.rnnoise_model,
        encoder=args.encoder, normalize=not args.no_normalize,
        bgm_path=args.bgm, bgm_pool=args.bgm_pool, bgm_db=args.bgm_db, bgm_fade_out=args.bgm_fade_out,
        dual_out=args.dual_out,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if (args.no_normalize or res["loudness_ok"]) else 2


if __name__ == "__main__":
    sys.exit(main())
