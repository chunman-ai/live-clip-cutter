#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成片像素级安全区与 UI 遮罩诊断工具（v2.5.2，只读、零 numpy 依赖）。

变更（v2.5.2）：
- heuristic_check() 移除 numpy 依赖，改用纯 Pillow 统计（可在任意装有 Pillow 的 Windows Python 直接跑）；
- OCR 判定坐标按实际分辨率归一化至 1080×1920 基准后再比对，避免非 1080p 素材误判；
- RapidOCR 引擎改为模块级懒加载单例，避免抽帧循环内重复初始化。

用法示例：
  python audit_pack_pixels.py --video CLIP001.mp4 --out-dir ./pixel_audit
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None
    ImageDraw = None

_OCR_ENGINE = None
_OCR_TRIED = False
_OCR_STATUS = "not_initialized"


def _get_ocr_engine():
    """模块级懒加载 RapidOCR 单例。"""
    global _OCR_ENGINE, _OCR_TRIED, _OCR_STATUS
    if _OCR_TRIED:
        return _OCR_ENGINE, _OCR_STATUS
    _OCR_TRIED = True
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        _OCR_ENGINE = RapidOCR()
        _OCR_STATUS = "ok"
    except ImportError:
        _OCR_ENGINE = None
        _OCR_STATUS = "skipped (rapidocr_onnxruntime 未安装)"
    return _OCR_ENGINE, _OCR_STATUS


def _find_tool(exe_name: str) -> str:
    """复用 verify_final.find_tool()：env -> 剪映目录 -> PATH -> raise（绝不返回裸命令名）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import verify_final as _vf
        return _vf.find_tool(exe_name)
    except Exception:
        env_keys = ("JIANYING_FFMPEG", "FFMPEG") if exe_name.startswith("ffmpeg") else ("JIANYING_FFPROBE", "FFPROBE")
        for env in env_keys:
            val = os.environ.get(env)
            if val and Path(val).exists():
                return val
        for root in (os.environ.get("JIANYING_ROOT"), ""):
            if root and Path(root).exists():
                matches = sorted(Path(root).rglob(exe_name), reverse=True)
                if matches:
                    return str(matches[0])
        hit = shutil.which(exe_name) or shutil.which(exe_name.replace(".exe", ""))
        if hit:
            return hit
        raise RuntimeError(f"未找到 {exe_name}：请设置 {env_keys[0]} / JIANYING_ROOT 或加入 PATH")


def find_ffmpeg() -> str:
    return _find_tool("ffmpeg.exe")


def find_ffprobe() -> str:
    return _find_tool("ffprobe.exe")


def get_duration(ffprobe: str, video: Path) -> float:
    cmd = [ffprobe, "-v", "error", "-print_format", "json", "-show_format", str(video)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {r.stderr.strip()}")
    return float(json.loads(r.stdout).get("format", {}).get("duration", 0.0))


def extract_frame(ffmpeg: str, video: Path, sec: float, dst: Path) -> None:
    cmd = [ffmpeg, "-y", "-ss", f"{sec:.3f}", "-i", str(video), "-frames:v", "1", str(dst)]
    subprocess.run(cmd, capture_output=True, check=False)


def draw_safezone_overlay(src_png: Path, dst_png: Path) -> None:
    """在抽帧上叠加抖音 9:16 底部黑条、右侧互动区及 20:9 左右收缩安全线。"""
    if Image is None:
        return
    im = Image.open(src_png).convert("RGBA")
    w, h = im.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 底部禁放区: y > 78% (1498px @ 1920)
    bot_y = int(h * 0.78)
    draw.rectangle([0, bot_y, w, h], fill=(255, 50, 50, 65))
    draw.line([0, bot_y, w, bot_y], fill=(255, 60, 60, 220), width=4)

    # 右侧互动区: x > 85% (918px @ 1080), y 55%..82%
    rx = int(w * 0.85)
    ry1, ry2 = int(h * 0.55), int(h * 0.82)
    draw.rectangle([rx, ry1, w, ry2], fill=(255, 165, 0, 75))
    draw.rectangle([rx, ry1, w, ry2], outline=(255, 165, 0, 230), width=3)

    # v2.5.1/v2.5.2 标题安全框: x 110..970, y 200..360 (按比例缩放)
    tx1, ty1, tx2, ty2 = int(w * 110 / 1080), int(h * 200 / 1920), int(w * 970 / 1080), int(h * 360 / 1920)
    draw.rectangle([tx1, ty1, tx2, ty2], outline=(0, 220, 120, 220), width=3)

    # v2.5.1/v2.5.2 字幕安全框: x 120..960, y 1320..1470 (兼容 20:9)
    sx1, sy1, sx2, sy2 = int(w * 120 / 1080), int(h * 1320 / 1920), int(w * 960 / 1080), int(h * 1470 / 1920)
    draw.rectangle([sx1, sy1, sx2, sy2], outline=(0, 180, 255, 220), width=3)

    # v2.5.1/v2.5.2 贴片安全框: x 160..900, y 1150..1290
    cx1, cy1, cx2, cy2 = int(w * 160 / 1080), int(h * 1150 / 1920), int(w * 900 / 1080), int(h * 1290 / 1920)
    draw.rectangle([cx1, cy1, cx2, cy2], outline=(255, 230, 0, 220), width=3)

    merged = Image.alpha_composite(im, overlay).convert("RGB")
    merged.save(dst_png)


def try_ocr_scan(png_path: Path):
    """可选 OCR 扫描（单例引擎 + 返回原图尺寸用于归一化）。"""
    engine, status = _get_ocr_engine()
    if engine is None:
        return status, [], (1080, 1920)
    size = (1080, 1920)
    if Image is not None:
        with Image.open(png_path) as im:
            size = im.size
    res, _ = engine(str(png_path))
    boxes = []
    if res:
        for pts, text, score in res:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            boxes.append({
                "text": text,
                "score": round(float(score), 3),
                "bbox": [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))],
            })
    return "ok", boxes, size


def _normalize_bbox(bbox: list, w: int, h: int) -> list:
    """将任意分辨率下的 bbox 归一化到 1080×1920 基准。"""
    if w <= 0 or h <= 0:
        return bbox
    sx, sy = 1080.0 / w, 1920.0 / h
    return [bbox[0] * sx, bbox[1] * sy, bbox[2] * sx, bbox[3] * sy]


def heuristic_check(png_path: Path) -> dict:
    """无 OCR 时的纯 Pillow 亮块启发式提示（零 numpy 依赖）。"""
    if Image is None:
        return {"heuristic": "skipped (PIL/Pillow 未安装)"}
    im = Image.open(png_path).convert("RGB")
    w, h = im.size
    # 缩放至宽 270px 以加速纯 Python 统计，再按面积比例折算回原图口径
    tw = 270
    th = max(1, int(round(h * tw / w)))
    small = im.resize((tw, th), Image.Resampling.NEAREST)
    px = small.load()

    # 底部亮白/亮黄字幕像素（y: 78%..92%, x: 10%..90%）
    by1, by2 = int(th * 0.78), int(th * 0.92)
    bx1, bx2 = int(tw * 0.10), int(tw * 0.90)
    bot_bright = 0
    for y in range(by1, by2):
        for x in range(bx1, bx2):
            r, g, b = px[x, y]
            if (r > 220 and g > 180 and b < 120) or (r > 240 and g > 240 and b > 240):
                bot_bright += 1
    scale_area = (w / tw) * (h / th)
    bot_text_px = int(round(bot_bright * scale_area))

    # 右侧白色贴片比例（x: 85%..98%, y: 25%..80%）
    ry1, ry2 = int(th * 0.25), int(th * 0.80)
    rx1, rx2 = int(tw * 0.85), int(tw * 0.98)
    right_total = max(1, (ry2 - ry1) * (rx2 - rx1))
    right_white = 0
    for y in range(ry1, ry2):
        for x in range(rx1, rx2):
            r, g, b = px[x, y]
            if r > 235 and g > 235 and b > 225:
                right_white += 1
    right_white_ratio = right_white / right_total

    return {
        "resolution": f"{w}x{h}",
        "bottom_78_92_bright_px": bot_text_px,
        "bottom_ui_warning": bot_text_px > 250,
        "right_85_98_white_ratio": round(right_white_ratio, 3),
        "right_card_warning": right_white_ratio > 0.12,
        "engine": "pillow_only",
    }


def audit_video(video: Path, out_dir: Path, times: list, overlay: bool = True, ffmpeg: str = "", ffprobe: str = "") -> dict:
    ffmpeg = ffmpeg or find_ffmpeg()
    ffprobe = ffprobe or find_ffprobe()
    dur = get_duration(ffprobe, video)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = video.stem
    frames = []
    ocr_status = "skipped"
    ocr_violations = []
    for t in times:
        if t >= dur:
            continue
        raw_png = out_dir / f"{stem}_{t:.1f}s.png"
        extract_frame(ffmpeg, video, t, raw_png)
        if not raw_png.exists():
            continue
        item = {"time_sec": t, "frame": str(raw_png), "heuristic": heuristic_check(raw_png)}
        if overlay:
            ov_png = out_dir / f"{stem}_{t:.1f}s_safezone.png"
            draw_safezone_overlay(raw_png, ov_png)
            if ov_png.exists():
                item["overlay"] = str(ov_png)
        st, boxes, (w, h) = try_ocr_scan(raw_png)
        ocr_status = st
        if boxes:
            item["ocr_boxes"] = boxes
            for b in boxes:
                nx1, ny1, nx2, ny2 = _normalize_bbox(b["bbox"], w, h)
                if ny2 > 1498:
                    ocr_violations.append({"time_sec": t, "rule": "bottom_ui", "text": b["text"], "bbox": b["bbox"], "norm_bbox": [round(v, 1) for v in (nx1, ny1, nx2, ny2)]})
                if nx2 > 918 and ny2 > 1056 and ny1 < 1574:
                    ocr_violations.append({"time_sec": t, "rule": "right_ui", "text": b["text"], "bbox": b["bbox"], "norm_bbox": [round(v, 1) for v in (nx1, ny1, nx2, ny2)]})
                if t >= 3.2 and ny2 <= 380 and nx1 < 970 and nx2 > 110:
                    ocr_violations.append({"time_sec": t, "rule": "title_linger_after_3.2s", "text": b["text"], "bbox": b["bbox"], "norm_bbox": [round(v, 1) for v in (nx1, ny1, nx2, ny2)]})
        frames.append(item)
    return {
        "video": str(video),
        "duration_sec": round(dur, 2),
        "ocr_status": ocr_status,
        "ocr_violations": ocr_violations,
        "frames": frames,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True, help="单个 MP4 文件路径")
    ap.add_argument("--out-dir", required=True, help="输出抽帧/叠加图/报告目录")
    ap.add_argument("--times", default="0.5,2.0,3.2,8.0,12.0", help="抽帧秒数，逗号分隔")
    ap.add_argument("--no-overlay", action="store_true", help="不生成安全区蒙版叠加图")
    args = ap.parse_args()

    times = []
    for x in args.times.split(","):
        try:
            times.append(float(x.strip()))
        except ValueError:
            pass
    report = audit_video(Path(args.video), Path(args.out_dir), times, overlay=not args.no_overlay)
    out_json = Path(args.out_dir) / f"{Path(args.video).stem}_pixel_audit.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
