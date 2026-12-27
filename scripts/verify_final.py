#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读复核直播切片终版/干净母版，并可选 upsert 到固定 13 列 CSV 台账。

不修改视频本体；会在证据目录写 probe、响度日志、联系表/定点帧和 JSON。

v2 增强（2026-12-24）：
- 工具探测统一支持 JIANYING_FFMPEG / FFMPEG、JIANYING_FFPROBE / FFPROBE、JIANYING_ROOT；
- 新增硬门槛检查：分辨率(默认 1080x1920)、H.264/yuv420p、AAC/48kHz、faststart(moov 在 mdat 前)；
- 视频码率优先取视频流 bit_rate，缺失时用 总码率-音频码率 回退并写入 JSON；
- 联系表间隔可调，支持 --extra-frames 定点补帧（信息卡/价格卡/结尾句）。
v2.5 增强（2026-12-25）：
- 新增 --stage {clean,pack}：clean 只跑技术检查；pack 额外校验 pack_meta.json（标题/字幕/贴片/五段式/商品对应/试穿人）；
- pack 阶段自动把 0.5/2.0/3.2s、贴片起止、片尾前 1s 加入定点抽帧；
- 新增 --content-ledger：写 17 列内容验收台账（技术台账 13 列保持不变）。
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

LEDGER_FIELDS = [
    "编号", "款式", "草稿工程", "帧率", "视频码率Mbps", "响度LUFS", "真峰值dBTP",
    "时长秒", "最终文件", "旧文件处理", "状态", "证据目录", "备注"
]
CONTENT_FIELDS = [
    "编号", "日期", "账号", "标题", "钩子类型", "主卖点", "辅卖点", "证据镜头数", "试穿人信息",
    "CTA", "商品对应", "贴片时长s", "标题消失s", "字幕底边px", "结构版本", "内容结论", "复核人"
]
FRAG_HEAD = re.compile(r"^\s*(这|那|它|然后|就是|因为|所以|而且|但是|还有|给你们|后面|这个|那个|我跟你讲)")
WEAK_CTA = re.compile(r"可以看|可以参考|可以试试|看这条|看这件|看这个|看细节|可以重点看")
FABRIC_100_OK = re.compile(r"100\s*%\s*(?:白鸭绒|灰鸭绒|鹅绒|鸭绒|纯棉|全棉|棉|桑蚕丝|真丝|羊毛|羊绒|涤纶|聚酯(?:纤维)?|锦纶|氨纶|莫代尔|粘纤|丝绒|亚麻|苎麻|醋酸|天丝|再生纤维素)")
ABS_CLAIM_PACK = re.compile(r"不跑棉|不跑绒|不成坨|机洗不成坨|不泛白|极致黑|奢侈黑|零下\s*(?:20|二十)\s*[度℃°cC]?|-\s*20\s*[度℃°cC]|不粘毛|不粘灰|不起球|不掉色|不褪色|不缩水|永久|绝对|100\s*%")
DOWN_WORD_ON_COTTON = re.compile(r"不跑绒|跑绒|钻绒")


def find_tool(name: str) -> str:
    """name: 'ffmpeg.exe' | 'ffprobe.exe'。支持环境变量覆盖。"""
    if name.startswith("ffmpeg"):
        envs = ("JIANYING_FFMPEG", "FFMPEG")
    else:
        envs = ("JIANYING_FFPROBE", "FFPROBE")
    for key in envs:
        val = os.environ.get(key)
        if val and Path(val).exists():
            return val
    roots = [os.environ.get("JIANYING_ROOT", ""), ""]
    for root_str in roots:
        if not root_str:
            continue
        root = Path(root_str)
        if root.exists():
            candidates = sorted(root.glob(f"*/{name}"), reverse=True)
            if candidates:
                return str(candidates[0])
    found = shutil.which(name) or shutil.which(name.replace(".exe", ""))
    if found:
        return found
    raise FileNotFoundError(f"未找到 {name}；可设置 {' / '.join(envs)} 或 JIANYING_ROOT")


def run(cmd):
    return subprocess.run(cmd, text=True, encoding="utf-8", errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def probe(ffprobe: str, path: Path) -> dict:
    cp = run([
        ffprobe, "-v", "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,"
        "sample_rate,channels,bit_rate",
        "-show_entries", "format=format_name,duration,bit_rate,size",
        "-of", "json", str(path)
    ])
    if cp.returncode != 0:
        raise RuntimeError(cp.stdout[-3000:])
    return json.loads(cp.stdout)


def first_stream(info: dict, kind: str) -> dict:
    for stream in info.get("streams", []):
        if stream.get("codec_type") == kind:
            return stream
    return {}


def parse_fps(value: str) -> float:
    if not value or "/" not in value:
        return 0.0
    num, den = value.split("/", 1)
    den_f = float(den)
    return float(num) / den_f if den_f else 0.0


def measure_loudness(ffmpeg: str, path: Path, log_path: Path) -> dict:
    cp = run([
        ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
        "-map", "0:a:0",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", os.devnull,
    ])
    log_path.write_text(cp.stdout, encoding="utf-8")
    blocks = re.findall(r"\{[^{}]*\}", cp.stdout, flags=re.S)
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
            continue
    raise RuntimeError(f"未能解析响度结果（可能无音轨），见 {log_path}")


def make_contact(ffmpeg: str, path: Path, duration: float, dst: Path, interval: float = 0.0) -> None:
    if interval <= 0:
        interval = max(1.5, duration / 8.0) if duration > 0 else 2.5
    vf = f"fps=1/{interval:.3f},scale=304:540:flags=lanczos,tile=4x2:padding=6:margin=6:color=white"
    cp = run([
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(path),
        "-vf", vf, "-frames:v", "1", "-q:v", "2", str(dst)
    ])
    if cp.returncode != 0 or not dst.exists():
        raise RuntimeError("抽帧失败：" + cp.stdout[-2000:])


def make_point_frames(ffmpeg: str, path: Path, seconds, dst_dir: Path, prefix: str) -> list:
    out = []
    for sec in seconds:
        try:
            sec_f = float(sec)
        except ValueError:
            continue
        dst = dst_dir / f"{prefix}_frame_{sec_f:06.2f}s.jpg"
        cp = run([
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{sec_f:.3f}", "-i", str(path), "-frames:v", "1",
            "-vf", "scale=540:960:flags=lanczos", "-q:v", "2", str(dst)
        ])
        if cp.returncode == 0 and dst.exists():
            out.append(str(dst))
    return out


def faststart_ok(path: Path) -> bool:
    """moov 盒子出现在 mdat 之前、且位于文件前部，视为已 faststart。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4 * 1024 * 1024)
    except OSError:
        return False
    idx_moov = head.find(b"moov")
    idx_mdat = head.find(b"mdat")
    if idx_moov == -1:
        return False
    return idx_mdat == -1 or idx_moov < idx_mdat


def fps_text(fps: float) -> str:
    if abs(fps - round(fps)) < 0.05:
        return str(int(round(fps)))
    return f"{fps:.3f}".rstrip("0").rstrip(".")


_BACKUP_STATE = {"stamp": None}


def _backup_ledger(ledger: Path, keep: int = 3) -> None:
    """台账每天只备份一份（同日已存在就跳过），不做循环 unlink：
    批量验收时每条是一个独立进程，之前“每进程一份再删旧份”会在同一轮里累计几十次 unlink，
    触发宿主 safe-delete（50 次）拦截，并把策略 JSON 打到 stdout 干扰上层解析。"""
    day = datetime.now().strftime("%Y%m%d")
    backup_path = ledger.with_name(f"{ledger.stem}.bak_{day}.csv")
    if not backup_path.exists():
        shutil.copy2(ledger, backup_path)


def upsert_ledger(ledger: Path, row: dict, backup: bool = True) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if ledger.exists():
        if backup:
            _backup_ledger(ledger)
        with ledger.open("r", encoding="utf-8-sig", newline="") as f:
            for old in csv.DictReader(f):
                old.pop(None, None)
                rows.append({k: old.get(k, "") for k in LEDGER_FIELDS})

    replaced = False
    for i, old in enumerate(rows):
        if old.get("编号") == row["编号"]:
            merged = {**old, **{k: v for k, v in row.items() if v != ""}}
            rows[i] = {k: merged.get(k, "") for k in LEDGER_FIELDS}
            replaced = True
            break
    if not replaced:
        rows.append({k: row.get(k, "") for k in LEDGER_FIELDS})

    def id_key(item):
        match = re.search(r"(\d+)", item.get("编号", ""))
        return int(match.group(1)) if match else 999999

    rows.sort(key=id_key)
    with ledger.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def is_fragment_cue(text: str) -> bool:
    text = (text or "").strip()
    if len(text) < 6:
        return True
    if FRAG_HEAD.match(text):
        return True
    return text.endswith(("的", "着", "了", "话", "然后", "就是", "但是", "因为", "所以"))


def validate_pack_meta(meta: dict, duration: float, min_dur: float = 18.0, max_dur: float = 36.0, allow_legacy: bool = False) -> list:
    """校验包装元数据（v2.5 包装契约）。返回问题列表；空列表=通过。"""
    if not isinstance(meta, dict):
        return ["包装元数据不是 JSON 对象"]
    checks = []
    title = meta.get("title") or {}
    bbox = title.get("bbox") or []
    if len(bbox) != 4:
        checks.append("标题 bbox 缺失")
    else:
        center = (float(bbox[0]) + float(bbox[2])) / 2
        if abs(center - 540) > 30:
            checks.append(f"标题未居中（中心 x={center:.0f}）")
        if float(bbox[1]) < 120 or float(bbox[3]) > 380:
            checks.append(f"标题超出顶部安全区 y 120–380（{bbox[1]}–{bbox[3]}）")
    try:
        if float(title.get("start", 99)) > 0.3 or float(title.get("end", 99)) > 3.2:
            checks.append(f"标题未在前 3 秒消失（{title.get('start')}–{title.get('end')}s）")
    except (TypeError, ValueError):
        checks.append("标题时间不是数字")
    if int(title.get("lines", 99)) > 2 or int(title.get("chars", 99)) > 18:
        checks.append("标题超 2 行或 18 字")
    title_text = str(title.get("text", "")).strip()
    if not title_text:
        checks.append("标题文本为空")
    else:
        try:
            import score_segments as _sg
            if _sg.is_size_only_hook(title_text):
                checks.append(f"尺码型弱钩子：标题仅含尺码/体重指令缺少显瘦/痛点/场景结果（{title_text}）")
        except Exception:
            pass

    subs = meta.get("subtitles") or {}
    if int(subs.get("font_px", 0)) < 58:
        checks.append(f"字幕字号 {subs.get('font_px')} < 58px")
    if int(subs.get("max_lines", 99)) > 2:
        checks.append("字幕超 2 行")
    if int(subs.get("max_chars_per_line", 99)) > 14:
        checks.append("字幕单行超 14 字")
    if int(subs.get("bottom_max", 9999)) > 1470 or subs.get("all_above_1470") is not True:
        checks.append("字幕低于安全线 1470px")
    if "x_min" in subs and int(subs.get("x_min", 0)) < 120:
        checks.append(f"字幕左界 {subs.get('x_min')} < 120px（20:9 全面屏可能裁切）")
    if "x_max" in subs and int(subs.get("x_max", 1080)) > 960:
        checks.append(f"字幕右界 {subs.get('x_max')} > 960px（20:9/右侧 UI 风险）")

    cards = meta.get("cards") or []
    if len(cards) > 1:
        checks.append(f"贴片 {len(cards)} 张，超过 1 张")
    for i, c in enumerate(cards, 1):
        try:
            span = float(c.get("end", 0)) - float(c.get("start", 0))
            if span > 2.0:
                checks.append(f"贴片{i} 停留 {span:.1f}s > 2.0s")
        except (TypeError, ValueError):
            checks.append(f"贴片{i} 起止时间不是数字")
        if int(c.get("lines", 99)) > 2:
            checks.append(f"贴片{i} 超 2 行")
        cb = c.get("bbox") or []
        if len(cb) == 4:
            if float(cb[3]) > 1500:
                checks.append(f"贴片{i} 落入底部 UI 区（底边 {cb[3]}）")
            if float(cb[2]) > 918 and float(cb[3]) > 1056 and float(cb[1]) < 1574:
                checks.append(f"贴片{i} 压右侧互动区（x 到 {cb[2]}）")
        else:
            checks.append(f"贴片{i} bbox 缺失")

    support = bool(meta.get("support", False))
    if duration < min_dur and not support:
        checks.append(f"时长 {duration:.1f}s < {min_dur:g}s 且未标 support")
    if duration > max_dur:
        checks.append(f"时长 {duration:.1f}s > {max_dur:g}s")
    first = str(meta.get("first_cue", "")).strip()
    if not first or is_fragment_cue(first):
        checks.append("首句是半句或缺失")
    cta = str(meta.get("cta", "")).strip()
    if not cta or WEAK_CTA.search(cta):
        checks.append("缺明确 CTA（或仍是“可以看/参考”）")
    if bool(meta.get("mix", False)) and not str(meta.get("product_link", "")).strip():
        checks.append("MIX 未标商品对应（product_link）")
    if not str(meta.get("model_info", "")).strip():
        checks.append("缺试穿人信息（model_info）")
    if len(meta.get("evidence_shots") or []) < 2:
        checks.append("证据镜头少于 2 个")
    # v2.5.2: 新闸门缺失告警（防止不填字段静默绕过）
    if not allow_legacy:
        missing_v251 = []
        if not str(meta.get("category", "")).strip():
            missing_v251.append("category")
        if "audio_visual_match" not in meta:
            missing_v251.append("audio_visual_match")
        if "x_min" not in subs or "x_max" not in subs:
            missing_v251.append("subtitles.x_min/x_max")
        if "model_weight_jin" not in meta:
            missing_v251.append("model_weight_jin")
        if missing_v251:
            checks.append("缺少 v2.5.1/v2.5.2 字段：" + "、".join(missing_v251))

    # v2.5.2: 全量文本扫描（含主/辅卖点与试穿信息）+ 100% 成分白名单
    texts = [
        str(title.get("text", "")), first, cta,
        str(meta.get("main_selling_point", "")),
        str(meta.get("sub_selling_points", "")),
        str(meta.get("model_info", "")),
    ] + [str(c.get("text", "")) for c in cards]
    joined = " | ".join(texts)
    sanitized = FABRIC_100_OK.sub("", joined)
    abs_hits = sorted(set(ABS_CLAIM_PACK.findall(sanitized)))
    if abs_hits:
        checks.append("含禁用/高危词：" + "、".join(abs_hits))
    cat = str(meta.get("category", "")).strip().lower()
    if cat == "cotton" and DOWN_WORD_ON_COTTON.search(joined):
        checks.append("类目矛盾：棉服(cotton)文案含羽绒词(不跑绒/跑绒/钻绒)")
    if "model_weight_jin" in meta:
        try:
            mw = float(meta["model_weight_jin"])
            if mw < 130:
                checks.append(f"试穿人体重 {mw:g}斤 < 130斤（slim_model：仅限版型参考，需补 140-160 斤真人参照）")
        except (TypeError, ValueError):
            checks.append("model_weight_jin 不是数字")
    if meta.get("audio_visual_match") is False:
        checks.append("声画不一致（audio_visual_match=false）")
    return checks


def _upsert_generic(path: Path, fields: list, key: str, row: dict, backup: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if path.exists():
        if backup:
            day = datetime.now().strftime("%Y%m%d")
            bak = path.with_name(f"{path.stem}.bak_{day}.csv")
            if not bak.exists():
                shutil.copy2(path, bak)
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            for old in csv.DictReader(f):
                old.pop(None, None)
                rows.append({k: old.get(k, "") for k in fields})
    replaced = False
    for i, old in enumerate(rows):
        if old.get(key) == row.get(key):
            rows[i] = {**old, **{k: v for k, v in row.items() if v not in ("", None)}}
            replaced = True
            break
    if not replaced:
        rows.append({k: row.get(k, "") for k in fields})
    rows.sort(key=lambda x: str(x.get(key, "")))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def content_row(args, meta: dict, duration: float, pack_checks: list) -> dict:
    meta = meta or {}
    title = meta.get("title") or {}
    subs = meta.get("subtitles") or {}
    cards = meta.get("cards") or []
    spans = []
    for c in cards:
        try:
            spans.append(f"{float(c.get('end', 0)) - float(c.get('start', 0)):.1f}")
        except (TypeError, ValueError):
            pass
    return {
        "编号": args.id,
        "日期": meta.get("date", ""),
        "账号": meta.get("account", ""),
        "标题": title.get("text", ""),
        "钩子类型": meta.get("hook_type", ""),
        "主卖点": meta.get("main_selling_point", ""),
        "辅卖点": meta.get("sub_selling_points", ""),
        "证据镜头数": len(meta.get("evidence_shots") or []),
        "试穿人信息": meta.get("model_info", ""),
        "CTA": meta.get("cta", ""),
        "商品对应": meta.get("product_link", ""),
        "贴片时长s": ",".join(spans),
        "标题消失s": title.get("end", ""),
        "字幕底边px": subs.get("bottom_max", ""),
        "结构版本": meta.get("structure_version", "v2.5.3"),
        "内容结论": "通过" if not pack_checks else "；".join(pack_checks),
        "复核人": meta.get("reviewer", ""),
    }


def _frame_list(args, meta: dict, duration: float) -> list:
    secs = []
    for x in (args.extra_frames or "").split(","):
        try:
            secs.append(float(x))
        except ValueError:
            pass
    if args.stage == "pack":
        secs += [0.5, 2.0, 3.2, max(0.0, duration - 1.0)]
        for c in (meta or {}).get("cards") or []:
            for k in ("start", "end"):
                try:
                    tv = float(c.get(k))
                    secs.extend([max(0.0, tv - 0.2), tv, tv + 0.2])
                except (TypeError, ValueError):
                    pass
    out = []
    for s in secs:
        if 0 <= s < duration and round(s, 2) not in [round(x, 2) for x in out]:
            out.append(s)
    return out


def evaluate(args) -> dict:
    final = Path(args.final)
    if not final.exists():
        raise FileNotFoundError(final)
    evidence = Path(args.evidence_dir)
    evidence.mkdir(parents=True, exist_ok=True)
    ffprobe = find_tool("ffprobe.exe")
    ffmpeg = find_tool("ffmpeg.exe")

    info = probe(ffprobe, final)
    (evidence / f"{args.id}_final_probe.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    video = first_stream(info, "video")
    audio = first_stream(info, "audio")
    if not video:
        raise RuntimeError("缺少视频流")
    fmt = info.get("format", {})
    fps = parse_fps(video.get("r_frame_rate") or video.get("avg_frame_rate", "0/1"))
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    vcodec = video.get("codec_name", "")
    pix_fmt = video.get("pix_fmt", "")
    acodec = audio.get("codec_name", "")
    asr = int(audio.get("sample_rate") or 0)
    ach = int(audio.get("channels") or 0)
    duration = float(fmt.get("duration") or video.get("duration") or 0)
    fmt_bitrate = int(fmt.get("bit_rate") or 0)
    v_bitrate_raw = int(video.get("bit_rate") or 0)
    bitrate_source = "stream"
    if v_bitrate_raw > 0:
        v_bitrate = v_bitrate_raw
    else:
        a_bitrate = int(audio.get("bit_rate") or 0)
        v_bitrate = max(0, fmt_bitrate - a_bitrate)
        bitrate_source = "format-minus-audio"
    bitrate = v_bitrate / 1_000_000

    log_path = evidence / f"{args.id}_verify_loudness.log"
    audio_metrics = measure_loudness(ffmpeg, final, log_path) if audio else {}
    loudness = audio_metrics.get("integrated_lufs", 0.0)
    tp = audio_metrics.get("true_peak_dbtp", 0.0)

    contact = evidence / f"{args.id}_verify_contact.jpg"
    make_contact(ffmpeg, final, duration, contact, args.contact_interval)
    meta = None
    pack_checks = []
    if args.stage == "pack":
        if args.pack_meta and Path(args.pack_meta).exists():
            try:
                meta = json.loads(Path(args.pack_meta).read_text(encoding="utf-8"))
            except Exception as e:
                pack_checks.append(f"pack_meta 解析失败: {e}")
        else:
            pack_checks.append("缺少包装元数据 pack_meta.json（包装未验收）")
        if meta is not None:
            pack_checks += validate_pack_meta(meta, duration, args.min_duration, args.max_duration, allow_legacy=args.allow_legacy_meta)
    extra = make_point_frames(ffmpeg, final, _frame_list(args, meta or {}, duration), evidence, args.id)

    checks = []
    if not audio:
        checks.append("无音轨")
    if args.expected_resolution and args.expected_resolution.lower() != "any":
        try:
            ew, eh = [int(x) for x in args.expected_resolution.lower().split("x")]
            if (width, height) != (ew, eh):
                checks.append(f"分辨率 {width}x{height} 不是 {ew}x{eh}")
        except ValueError:
            pass
    if args.expected_vcodec and vcodec != args.expected_vcodec:
        checks.append(f"视频编码 {vcodec} 不是 {args.expected_vcodec}")
    if args.expected_pix_fmt and pix_fmt != args.expected_pix_fmt:
        checks.append(f"像素格式 {pix_fmt} 不是 {args.expected_pix_fmt}")
    if audio and args.expected_acodec and acodec != args.expected_acodec:
        checks.append(f"音频编码 {acodec} 不是 {args.expected_acodec}")
    if audio and args.expected_sample_rate and asr != args.expected_sample_rate:
        checks.append(f"音频采样率 {asr} 不是 {args.expected_sample_rate}")
    if args.expected_channels and audio and ach != args.expected_channels:
        checks.append(f"声道数 {ach} 不是 {args.expected_channels}")
    if args.expected_fps and abs(fps - args.expected_fps) > 0.12:
        checks.append(f"帧率 {fps_text(fps)} 与期望 {fps_text(args.expected_fps)} 不一致")
    if args.min_video_mbps and bitrate < args.min_video_mbps:
        checks.append(f"视频码率 {bitrate:.2f}Mbps 低于 {args.min_video_mbps:g}Mbps（来源:{bitrate_source}）")
    if audio and not (-15.0 <= loudness <= -13.0):
        checks.append(f"响度 {loudness:.2f}LUFS 不在 -15~-13")
    if audio and tp > -1.5:
        checks.append(f"真峰值 {tp:.2f}dBTP 高于 -1.5；应从编码前原始导出按 TP=-2.5 重跑")
    if not contact.exists():
        checks.append("缺少抽帧联系表")
    if args.require_faststart and not faststart_ok(final):
        checks.append("未 faststart（moov 不在 mdat 之前）")
    warnings = []
    pixel_audit_result = None
    if args.stage == "pack" and args.pixel_audit:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import audit_pack_pixels as _apx
            audit_times = [0.5, 2.0, 3.2, max(0.0, duration - 1.0)]
            for _c in (meta or {}).get("cards") or []:
                try:
                    audit_times.append((float(_c.get("start", 0)) + float(_c.get("end", 0))) / 2.0)
                except (TypeError, ValueError):
                    pass
            audit_dir = evidence / "pixel_audit"
            pixel_audit_result = _apx.audit_video(
                final, audit_dir,
                sorted(set(round(t, 2) for t in audit_times if 0 <= t < duration)),
                ffmpeg=ffmpeg, ffprobe=ffprobe,
            )
            if str(pixel_audit_result.get("ocr_status", "")).startswith("skipped"):
                warnings.append("像素审计仅生成蒙版，未安装 rapidocr_onnxruntime 未做 OCR 坐标实测")
            (audit_dir / f"{args.id}_pixel_audit.json").write_text(
                json.dumps(pixel_audit_result, ensure_ascii=False, indent=2), encoding="utf-8")
            for v in pixel_audit_result.get("ocr_violations") or []:
                checks.append(f"像素OCR越界({v.get('rule')} @{v.get('time_sec')}s): {v.get('text')}")
        except Exception as e:
            pixel_audit_result = {"error": str(e)}
            checks.append(f"像素自检失败：{e}")
    if args.stage == "pack":
        checks.extend(f"包装: {x}" for x in pack_checks)

    status = "本地复核通过" if not checks else "需人工复核：" + "；".join(checks)
    result = {
        "ok": not checks,
        "id": args.id,
        "stage": args.stage,
        "pack_checks": pack_checks,
        "warnings": warnings,
        "pack_meta": meta,
        "pixel_audit": pixel_audit_result,
        "fps": fps_text(fps),
        "width": width,
        "height": height,
        "vcodec": vcodec,
        "pix_fmt": pix_fmt,
        "acodec": acodec,
        "audio_sample_rate": asr,
        "audio_channels": ach,
        "video_mbps": round(bitrate, 2),
        "video_mbps_source": bitrate_source,
        "duration_sec": round(duration, 2),
        "lufs": round(loudness, 2),
        "true_peak_dbtp": round(tp, 2),
        "faststart": faststart_ok(final),
        "contact": str(contact),
        "extra_frames": extra,
        "evidence_dir": str(evidence),
        "checks": checks,
        "final_path": str(final),
    }
    (evidence / f"{args.id}_local_verify.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.ledger:
        row = {
            "编号": args.id,
            "款式": args.style or "",
            "草稿工程": args.project or "",
            "帧率": fps_text(fps),
            "视频码率Mbps": f"{bitrate:.2f}",
            "响度LUFS": f"{loudness:.2f}",
            "真峰值dBTP": f"{tp:.2f}",
            "时长秒": f"{duration:.2f}",
            "最终文件": final.name,
            "旧文件处理": args.old_handling or "",
            "状态": status,
            "证据目录": str(evidence),
            "备注": args.note or "",
        }
        upsert_ledger(Path(args.ledger), row, backup=not args.no_backup)
        result["ledger"] = args.ledger
    if args.stage == "pack" and args.content_ledger:
        _upsert_generic(Path(args.content_ledger), CONTENT_FIELDS, "编号",
                        content_row(args, meta or {}, duration, pack_checks), backup=not args.no_backup)
        result["content_ledger"] = args.content_ledger
    return result


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", required=True, help="如 CLIP001")
    ap.add_argument("--final", required=True)
    ap.add_argument("--evidence-dir", required=True)
    ap.add_argument("--expected-fps", type=float, default=0)
    ap.add_argument("--min-video-mbps", type=float, default=0)
    ap.add_argument("--expected-resolution", default="1080x1920", help="默认 1080x1920；传 any 关闭")
    ap.add_argument("--expected-vcodec", default="h264")
    ap.add_argument("--expected-pix-fmt", default="yuv420p")
    ap.add_argument("--expected-acodec", default="aac")
    ap.add_argument("--expected-sample-rate", type=int, default=48000)
    ap.add_argument("--expected-channels", type=int, default=0, help="0=不检查")
    ap.add_argument("--require-faststart", action="store_true", default=True)
    ap.add_argument("--no-require-faststart", dest="require_faststart", action="store_false")
    ap.add_argument("--contact-interval", type=float, default=0.0, help="联系表抽帧间隔秒；0=自动(1.5~dur/8)")
    ap.add_argument("--extra-frames", default="", help="定点补帧秒数，逗号分隔，如 0.5,2.0,9.5；pack 阶段自动补标题/贴片/片尾")
    ap.add_argument("--stage", choices=("clean", "pack"), default="clean",
                    help="clean=只验技术；pack=额外校验 pack_meta（标题/字幕/贴片/五段式/商品对应/试穿人）")
    ap.add_argument("--pack-meta", default="", help="pack 阶段的元数据 JSON（CLEANxxx_pack_meta.json）")
    ap.add_argument("--content-ledger", default="", help="pack 阶段写 17 列内容验收台账")
    ap.add_argument("--pixel-audit", action="store_true", help="pack 阶段联动 audit_pack_pixels.py 生成安全区蒙版与 OCR 越界检查")
    ap.add_argument("--allow-legacy-meta", action="store_true", help="兼容旧版 v2.5 pack_meta，跳过新增字段缺失告警")
    ap.add_argument("--min-duration", type=float, default=18.0, help="pack 阶段最短时长（support=true 例外）")
    ap.add_argument("--max-duration", type=float, default=36.0, help="pack 阶段最长时长")
    ap.add_argument("--ledger")
    ap.add_argument("--style", help="台账款式；更新已有行时可省略以保留原值")
    ap.add_argument("--project", help="台账草稿工程；本地脚本包装填“本地脚本包装（无剪映工程）”")
    ap.add_argument("--old-handling", help="旧文件处理说明")
    ap.add_argument("--note", help="备注")
    ap.add_argument("--no-backup", action="store_true", help="写台账前不生成备份")
    return ap


def main():
    args = build_parser().parse_args()
    result = evaluate(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
