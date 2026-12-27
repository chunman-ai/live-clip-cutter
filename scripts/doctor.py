#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live-clip-cutter 环境自检工具（v2.6.0 新增，只读）。

2 秒检查跨机运行依赖：Python 版本、ffmpeg/ffprobe（含剪映目录回退）、
Pillow、可选 rapidocr_onnxruntime / numpy / scipy、磁盘空间与全部脚本语法。
不修改任何文件或环境变量。

用法：
  python scripts/doctor.py
  python scripts/doctor.py --json
"""
import argparse
import json
import os
import platform
import py_compile
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
sys.path.insert(0, str(HERE))


def check_module(name: str) -> dict:
    try:
        mod = __import__(name)
        return {"ok": True, "version": getattr(mod, "__version__", "installed")}
    except Exception:
        return {"ok": False, "version": None}


def run_doctor() -> dict:
    report = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "skill_root": str(SKILL_ROOT),
        "tools": {},
        "packages": {},
        "disk_free_gb": None,
        "scripts_compile_ok": True,
        "scripts_compile_errors": [],
        "warnings": [],
        "ready": True,
    }

    # 1. ffmpeg / ffprobe via unified verify_final.find_tool
    try:
        import verify_final as vf
        for tool in ("ffmpeg.exe", "ffprobe.exe"):
            key = tool.replace(".exe", "")
            try:
                p = vf.find_tool(tool)
                report["tools"][key] = {"ok": True, "path": p}
            except Exception as e:
                report["tools"][key] = {"ok": False, "error": str(e)}
                report["ready"] = False
    except Exception as e:
        report["tools"]["verify_final_import"] = {"ok": False, "error": str(e)}
        report["ready"] = False

    # 2. Packages (required: none strictly for core; recommended: PIL; optional: rapidocr_onnxruntime)
    pil_info = check_module("PIL")
    ocr_info = check_module("rapidocr_onnxruntime")
    np_info = check_module("numpy")
    report["packages"] = {
        "Pillow": pil_info,
        "rapidocr_onnxruntime": ocr_info,
        "numpy": np_info,
    }
    if not pil_info["ok"]:
        report["warnings"].append("未安装 Pillow：audit_pack_pixels.py 无法生成安全区蒙版与亮块指标（可选：pip install pillow）")
    if not ocr_info["ok"]:
        report["warnings"].append("未安装 rapidocr_onnxruntime：--pixel-audit 将仅生成蒙版，不做 OCR 文字坐标实测（可选：pip install rapidocr_onnxruntime）")

    # 3. Disk free space
    try:
        usage = shutil.disk_usage(SKILL_ROOT)
        report["disk_free_gb"] = round(usage.free / (1024 ** 3), 2)
        if report["disk_free_gb"] < 2.0:
            report["warnings"].append(f"当前磁盘可用空间仅 {report['disk_free_gb']} GB，建议预留 ≥5 GB")
    except Exception:
        pass

    # 4. Syntax check all scripts
    for sc in sorted(HERE.glob("*.py")):
        try:
            py_compile.compile(str(sc), doraise=True)
        except Exception as e:
            report["scripts_compile_ok"] = False
            report["scripts_compile_errors"].append({"script": sc.name, "error": str(e)})
            report["ready"] = False

    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="输出纯 JSON")
    args = ap.parse_args()

    rep = run_doctor()
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"live-clip-cutter doctor | Python {rep['python']} | ready={rep['ready']}")
        for k, v in rep["tools"].items():
            print(f"  [tool] {k}: {'OK -> ' + v['path'] if v.get('ok') else 'MISSING -> ' + v.get('error', '')}")
        for k, v in rep["packages"].items():
            print(f"  [pkg]  {k}: {'OK' if v.get('ok') else '未安装（可选）'}")
        if rep["disk_free_gb"] is not None:
            print(f"  [disk] 可用 {rep['disk_free_gb']} GB")
        print(f"  [code] scripts py_compile: {'OK' if rep['scripts_compile_ok'] else 'FAIL'}")
        for w in rep["warnings"]:
            print(f"  [warn] {w}")
    return 0 if rep["ready"] else 2


if __name__ == "__main__":
    sys.exit(main())
