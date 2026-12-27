#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量粗切干净母版：源直播/录播 → 高码率 H.264 干净母版 + 两遍响度（AAC 192k）+ 粗切清单 CSV。

与流水线对应关系：
- 输入是“选段/定边界”后的分段表（CSV），每条给出 编号、源视频、入点、出点；
- 视频帧率严格跟随源片（不插帧、不降帧），1080x1920，H.264 yuv420p，faststart；
- 音频走两遍 loudnorm（I=-14），AAC 192k/48k；AAC 后 TP>-1.5 或响度不在 -15~-13 时，从同一母版按 (TP, I) 梯子
  (-1.5,-14)→(-2.5,-14)→(-3.5,-14)→(-3.5,-13.0)→(-4.0,-12.8) 重跑；
- 产出干净母版（不带钩子卡/字幕/BGM），交给包装步骤或剪映工程；每条记录写进 粗切清单 CSV，可直接喂 batch_verify.py；
- 每条另写 `_切制记录/<编号>.json`（用的 TP/I、cq 等），`--skip-existing` 重建清单时回填“TP重跑”列。

用法（Windows 示例，脚本请用绝对路径启动，避免 WinError 5）：
  python scripts/cut_clean.py --segments segs.csv --out-dir ./output/raw_clips --date-tag 20261224
分段表必需列：编号, 源视频, 入点, 出点（HH:MM:SS.mmm 或秒）
可选列：素材ID, 优先级, 评分, 款式代码, 款式, 日期, 主类, 净段文本, 输出名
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
    raise FileNotFoundError(f"未找到 {name}；可设置 {' / '.join(envs)} 或 JIANYING_ROOT")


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


def hhmmss(sec: float) -> str:
    sec = max(0, int(round(sec)))
    return f"{sec // 3600:02d}{sec % 3600 // 60:02d}{sec % 60:02d}"


def fps_text(fps: float) -> str:
    if abs(fps - round(fps)) < 0.05:
        return str(int(round(fps)))
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def probe_src(ffprobe: str, path: Path) -> dict:
    cp = run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
              "stream=width,height,r_frame_rate,avg_frame_rate,codec_name:format=duration", "-of", "json", path])
    info = json.loads(cp)
    st = info["streams"][0]
    num, den = (st.get("r_frame_rate") or "0/1").split("/")
    fps = float(num) / float(den or 1)
    return {"fps": fps, "width": int(st["width"]), "height": int(st["height"]),
            "vcodec": st.get("codec_name", ""), "duration": float(info["format"]["duration"])}


def parse_after(text: str) -> dict:
    m = re.findall(r"AFTER\s+(\{.*?\})", text, flags=re.S)
    if not m:
        raise RuntimeError("normalize_audio 未输出 AFTER JSON：\n" + text[-1500:])
    return json.loads(m[-1])


MANIFEST_COLS = ["序号", "编号", "素材ID", "优先级", "评分", "款式代码", "款式", "日期", "源视频", "入点", "出点",
                 "时长秒", "成片时长秒", "帧率", "码率Mbps", "输出文件", "TP重跑", "净段文本", "备注"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--segments", required=True, help="分段 CSV")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--date-tag", default=time.strftime("%Y%m%d"))
    ap.add_argument("--cq", type=int, default=18, help="NVENC 质量档（越小越清晰越大，默认18）")
    ap.add_argument("--maxrate", default="16M")
    ap.add_argument("--bufsize", default="32M")
    ap.add_argument("--preset", default="p7")
    ap.add_argument("--tune", default="hq")
    ap.add_argument("--skip-existing", action="store_true", help="输出已存在则跳过（可断点续跑）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-audio-normalize", action="store_true", help="只切视频原声（AAC 192k 直出，不做 loudnorm）")
    ap.add_argument("--keep-tmp", action="store_true", help="保留 _中间文件 目录里的中间母版（排错用）")
    args = ap.parse_args()

    ffmpeg = find_tool("ffmpeg.exe"); ffprobe = find_tool("ffprobe.exe")
    normalize = SCRIPT_DIR / "normalize_audio.py"
    out_dir = Path(args.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    segs = list(csv.DictReader(open(args.segments, encoding="utf-8-sig")))
    if args.limit:
        segs = segs[: args.limit]
    manifest_path = out_dir / f"粗切清单_{args.date_tag}.csv"
    tmp_dir = out_dir / "_中间文件"          # 中间母版集中放这里，不散落在输出根目录
    tmp_dir.mkdir(parents=True, exist_ok=True)
    info_dir = out_dir / "_切制记录"          # 每条一个 json：记录使用的 (TP, I) 等，--skip-existing 重建清单时回填 TP重跑
    info_dir.mkdir(parents=True, exist_ok=True)
    # 临时母版复用同一个文件名（每条覆盖），不在循环里逐条删文件：
    # 宿主对单轮 unlink 超过 50 次会拦截并中止进程（75 条批跑到第 50 条被杀过）；进程结束只删 1 个文件。
    raw = tmp_dir / f"__raw_{os.getpid()}.mkv"
    tp_tmp = tmp_dir / f"__tp_{os.getpid()}.mp4"
    src_cache = {}
    manifest_rows, errors = [], []
    t_all = time.time()

    def write_info(cid: str, rel: str, note: str, tp=None, ti=None):
        try:
            (info_dir / f"{cid}.json").write_text(json.dumps({
                "编号": cid, "输出文件": rel, "TP重跑": note,
                "目标TP": tp, "目标I": ti, "cq": args.cq, "maxrate": args.maxrate,
                "时间": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def read_info(cid: str) -> str:
        p = info_dir / f"{cid}.json"
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8")).get("TP重跑", "") or ""
            except (OSError, ValueError):
                return ""
        return ""

    def write_manifest():
        # 每剪完一条就落盘，进程被中断也不丢清单
        with open(manifest_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=MANIFEST_COLS); w.writeheader(); w.writerows(manifest_rows)

    def probe_final(final: Path):
        pi = json.loads(run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                             "stream=bit_rate:format=duration,size", "-of", "json", final]))
        return int(pi["streams"][0].get("bit_rate") or 0) / 1e6, float(pi["format"]["duration"])

    for i, s in enumerate(segs, 1):
        cid = s["编号"].strip()
        src = Path(s["源视频"]); a = parse_tc(s["入点"]); b = parse_tc(s["出点"])
        dur = round(b - a, 3)
        if dur <= 0.2:
            errors.append((cid, f"时长异常 {dur}")); continue
        if not src.exists():
            errors.append((cid, f"源视频不存在 {src}")); continue
        key = str(src)
        if key not in src_cache:
            src_cache[key] = probe_src(ffprobe, src)
        meta = src_cache[key]
        if b > meta["duration"] + 0.2:
            errors.append((cid, f"出点 {b:.1f} 超出源时长 {meta['duration']:.1f}")); continue

        date = s.get("日期", "").strip() or time.strftime("%Y-%m-%d")
        code = s.get("款式代码", "").strip() or "XX"
        style = s.get("款式", "").strip() or "未命名"
        cat = s.get("主类", "").strip()
        out_name = s.get("输出名", "").strip() or "_".join(
            [cid, code, style, cat, date[5:7] + date[8:10], hhmmss(a)]) + ".mp4"
        sub = out_dir / date
        sub.mkdir(parents=True, exist_ok=True)
        final = sub / out_name
        rel = f"{date}\\{out_name}"

        if args.skip_existing and final.exists() and final.stat().st_size > 0:
            vbr, d_act = probe_final(final)
            manifest_rows.append({
                "序号": i, "编号": cid, "素材ID": s.get("素材ID", ""), "优先级": s.get("优先级", ""),
                "评分": s.get("评分", ""), "款式代码": code, "款式": style, "日期": date,
                "源视频": str(src), "入点": s["入点"], "出点": s["出点"], "时长秒": f"{dur:.2f}",
                "成片时长秒": f"{d_act:.3f}", "帧率": fps_text(meta["fps"]), "码率Mbps": f"{vbr:.2f}",
                "输出文件": rel, "TP重跑": read_info(cid) or "已存在(无切制记录)", "净段文本": s.get("净段文本", ""), "备注": "",
            })
            write_manifest()
            print(f"[{i}/{len(segs)}] skip {cid} {out_name} {d_act:.2f}s {vbr:.2f}Mbps", flush=True); continue

        t0 = time.time()
        try:
            # 1) 视频重编码 + 音频 PCM 进 mkv 中间母版（避免二次 AAC）
            run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
                 "-map", "0:v:0", "-map", "0:a:0?",
                 "-c:v", "h264_nvenc", "-preset", args.preset, "-tune", args.tune,
                 "-rc", "vbr", "-cq", str(args.cq), "-maxrate", args.maxrate, "-bufsize", args.bufsize,
                 "-pix_fmt", "yuv420p", "-r", fps_text(meta["fps"]), "-fps_mode", "cfr",
                 "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(raw)])
            tp_note = ""
            used_tp, used_ti = None, None
            if args.no_audio_normalize:
                run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw),
                     "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
                     "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(final)])
                tp_note = "未做响度标准化(--no-audio-normalize)"
            else:
                # 2) 两遍 loudnorm + AAC 192k，视频 copy；AAC 后 TP 超标或响度偏低则按 (TP, I) 梯子重跑（同一 raw 母版）
                # (target_tp, target_i)：实测 AAC 后 TP 会比目标高 ~0.03dB，所以第二档就留 -1.8 的余量并把 I 抬到 -13.7；
                # TP 压到 -3.5 时响度会掉到 -15 以下，继续用 -13.0 补偿。CLIP001 就是靠 (-1.8,-13.7) 拿到 -14.72LUFS/TP-1.77。
                ladder = [(-1.5, -14.0), (-1.8, -13.7), (-2.5, -14.0), (-3.0, -13.5), (-3.5, -13.0), (-4.0, -12.8)]
                for li, (tp, ti) in enumerate(ladder):
                    tmp_out = final if li == 0 else tp_tmp
                    txt = run([sys.executable, str(normalize), str(raw), str(tmp_out),
                               "--target-tp", str(tp), "--target-i", str(ti)])
                    m = parse_after(txt)
                    tp_ok = float(m["true_peak_dbtp"]) <= -1.5
                    lufs_ok = -15.0 <= float(m["integrated_lufs"]) <= -13.0
                    if tp_ok and lufs_ok:
                        if li > 0:
                            os.replace(tmp_out, final)
                            tp_note = f"TP={tp}/I={ti}重跑"
                        else:
                            tp_note = "首遍(-1.5/-14)通过"
                        used_tp, used_ti = tp, ti
                        break
                    if tp_ok and not lufs_ok:
                        tp_note = f"TP{tp}后响度{m['integrated_lufs']}偏低，升I重试"
                    else:
                        tp_note = f"TP{tp}后{m['true_peak_dbtp']}超-1.5"
                else:
                    # 档位全部用尽：最后试的一档（tp_ok 但响度偏低时）覆盖终版并标注需人工复核
                    if tp_tmp.exists() and tp_note.startswith("TP") and "偏低" in tp_note:
                        os.replace(tp_tmp, final)
                    tp_note += "（档位用尽，需人工复核）"
                try:
                    tp_tmp.unlink(missing_ok=True)
                except OSError:
                    pass
            # 3) 探测写入
            vbr, d_act = probe_final(final)
            write_info(cid, rel, tp_note, used_tp, used_ti)
            manifest_rows.append({
                "序号": i, "编号": cid, "素材ID": s.get("素材ID", ""), "优先级": s.get("优先级", ""),
                "评分": s.get("评分", ""), "款式代码": code, "款式": style, "日期": date,
                "源视频": str(src), "入点": s["入点"], "出点": s["出点"], "时长秒": f"{dur:.2f}",
                "成片时长秒": f"{d_act:.3f}", "帧率": fps_text(meta["fps"]), "码率Mbps": f"{vbr:.2f}",
                "输出文件": rel, "TP重跑": tp_note, "净段文本": s.get("净段文本", ""), "备注": "",
            })
            write_manifest()
            print(f"[{i}/{len(segs)}] {cid} {out_name} {d_act:.2f}s {vbr:.2f}Mbps {time.time()-t0:.1f}s {tp_note}", flush=True)
        except Exception as e:
            errors.append((cid, str(e)[:300]))
            print(f"[{i}/{len(segs)}] FAIL {cid}: {str(e)[:200]}", flush=True)
        finally:
            pass

    write_manifest()
    try:
        raw.unlink(missing_ok=True)          # 整批只删一次临时母版
        tp_tmp.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        if not args.keep_tmp and not any(tmp_dir.iterdir()):
            tmp_dir.rmdir()
    except Exception:
        pass
    print(json.dumps({"ok": len(manifest_rows), "errors": errors, "manifest": str(manifest_path),
                      "elapsed_sec": round(time.time() - t_all, 1)}, ensure_ascii=False, indent=1))
    return 0 if not errors else 2


if __name__ == "__main__":
    sys.exit(main())
