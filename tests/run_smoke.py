#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live-clip-cutter 永久回归冒烟测试（v2.8.0，零第三方强制依赖）。

覆盖全部 v2.5.1–v2.8.0 历史 Bug 与核心能力：
1. 全部 scripts/*.py 语法编译通过；
2. pack_meta.example.json 正例通过；
3. 缺失新字段默认告警，--allow-legacy-meta 可跳过；
4. main_selling_point / sub_selling_points / model_info 均被扫描；
5. 100%棉 / 100%白鸭绒 / 100%醋酸 / 100%天丝 放行，100%显瘦拦截；
6. TEMP 忽略 70cm / 160cm / 100cm，命中 零下20℃ / -20℃ / 零下 20 度；
7. CATEGORY_MISMATCH_COTTON_DOWN 统一扣分并降档；
8. audit_pack_pixels._normalize_bbox 分辨率归一化准确；
9. 合成 2s 含 50Hz 嗡声 WAV → denoise_audio --preset auto 选 hum50 且 pre_norm 50Hz 衰减 ≥12dB；
10. 合成 2s 纯净 440Hz WAV → denoise_audio --preset auto 选 none/light，防过度滤波；
11. ambient 预设运行正常并输出 high_4k_8kHz 频段；
12. topic_dedupe.py 7 天内跨账号相似标题标记 STAGGER_72H，超 7 天保留 KEEP；
13. calibrate_score.py Spearman 秩相关计算精确；
14. pack_render 叠加层（贴片暂停字幕、默认 y_center=210、slim_single 单行紧凑标题）；
15. pack_render --bgm sidechaincompress 端到端混音（合成视频 + BGM → 响度/峰值达标）；
16. score_segments v2.8 直播事故黑名单 / 口癖填充 / 泛价格钩子 / 痛点正例。
"""
import json
import subprocess
import sys
import tempfile
import py_compile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import verify_final as vf
import score_segments as sg
import audit_pack_pixels as apx
import denoise_audio as da
import topic_dedupe as td
import calibrate_score as cs
import pack_render as pr


def test_compile():
    files = sorted(SCRIPTS.glob("*.py"))
    for sc in files:
        py_compile.compile(str(sc), doraise=True)
    return f"compiled {len(files)} scripts"


def test_pack_meta_and_legacy():
    ex = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    assert vf.validate_pack_meta(ex, ex["duration"]) == [], "example should pass"

    leg = json.loads(json.dumps(ex))
    for k in ("category", "audio_visual_match", "model_weight_jin"):
        leg.pop(k, None)
    leg["subtitles"].pop("x_min", None)
    leg["subtitles"].pop("x_max", None)
    assert any("缺少 v2.5.1/v2.5.2 字段" in x for x in vf.validate_pack_meta(leg, 20.0))
    assert not any("缺少 v2.5.1/v2.5.2 字段" in x for x in vf.validate_pack_meta(leg, 20.0, allow_legacy=True))

    vf_src = (SCRIPTS / "verify_final.py").read_text(encoding="utf-8")
    assert "allow_legacy=args.allow_legacy_meta" in vf_src, "N2 CLI wiring missing"
    assert "未安装 rapidocr_onnxruntime 未做 OCR 坐标实测" in vf_src, "N4 warning missing"

    sp = json.loads(json.dumps(ex))
    sp["main_selling_point"] = "极致黑·不跑绒"
    cs_res = vf.validate_pack_meta(sp, 20.0)
    assert any("极致黑" in x for x in cs_res) and any("类目矛盾" in x for x in cs_res)
    return "pack_meta / legacy / selling_point OK"


def test_fabric_temp_mismatch():
    ex = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    ok_meta = json.loads(json.dumps(ex))
    ok_meta["cards"][0]["text"] = "100%棉·100%醋酸"
    assert vf.validate_pack_meta(ok_meta, 20.0) == []

    bad_meta = json.loads(json.dumps(ex))
    bad_meta["cards"][0]["text"] = "100%显瘦"
    assert any("100%" in x for x in vf.validate_pack_meta(bad_meta, 20.0))

    r_ok = sg.score_v25("150斤姐姐穿，100%白鸭绒和100%天丝，转身看细节，评论区看码。", 25.0)
    assert r_ok["合规v25"] == "", f"false positive: {r_ok['合规v25']}"

    for cm in ("衣长70cm", "裤长100cm 腰围68cm", "身高160cm 体重150斤"):
        assert sg.TEMP.findall(cm) == [], f"cm false hit: {cm}"
    for tmp in ("零下20℃", "-20℃", "零下 20 度", "零下5度"):
        assert sg.TEMP.findall(tmp) != [], f"temp miss: {tmp}"

    r_c_ok = sg.score_v25("150斤姐姐穿，一整张棉服，转身看细节，评论区看码，接孩子通勤保暖防风。", 25.0)
    r_c_bad = sg.score_v25("150斤姐姐穿，一整张棉服，不跑绒，转身看细节，评论区看码，接孩子通勤保暖防风。", 25.0)
    assert float(r_c_bad["评分v25"]) < float(r_c_ok["评分v25"])
    assert "CATEGORY_MISMATCH_COTTON_DOWN" in r_c_bad["合规v25"]
    return "fabric whitelist / TEMP / mismatch OK"


def test_pixel_norm():
    nb = apx._normalize_bbox([540, 960, 720, 1440], 720, 1280)
    assert [round(v, 1) for v in nb] == [810.0, 1440.0, 1080.0, 2160.0]
    return "bbox normalization OK"


def test_denoise_synthetic():
    ffmpeg = vf.find_tool("ffmpeg.exe")
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        # 1) Dirty: 440Hz tone + loud 50Hz AC hum
        dirty_in = tdir / "dirty.wav"
        dirty_out = tdir / "dirty_dn.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=50:duration=2",
            "-filter_complex", "[0:a]volume=0.25[v];[1:a]volume=0.35[h];[v][h]amix=inputs=2:duration=shortest",
            str(dirty_in)
        ], capture_output=True, check=True)
        rep_d = da.denoise_file(dirty_in, dirty_out, preset="auto", normalize=True, measure=True, is_audio_only=True)
        assert rep_d["selected_preset"] == "hum50", f"expected hum50, got {rep_d['selected_preset']}"
        assert "high_4k_8kHz" in rep_d["bands_before_db"], "missing high_4k_8kHz band"
        drop_50 = rep_d["bands_delta_pre_norm_db"]["hum_45_55Hz"]
        assert drop_50 <= -12.0, f"50Hz pre_norm drop too small: {drop_50}"

        # 2) Clean: 440Hz tone only
        clean_in = tdir / "clean.wav"
        clean_out = tdir / "clean_dn.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-af", "volume=0.25", str(clean_in)
        ], capture_output=True, check=True)
        rep_c = da.denoise_file(clean_in, clean_out, preset="auto", normalize=False, measure=True, is_audio_only=True)
        assert rep_c["selected_preset"] in ("none", "light"), f"clean clip over-filtered: {rep_c['selected_preset']}"

        # 3) Ambient preset on broadband white noise + tone
        amb_in = tdir / "amb.wav"
        amb_out = tdir / "amb_dn.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=500:duration=2",
            "-f", "lavfi", "-i", "anoisesrc=d=2:c=pink:a=0.12",
            "-filter_complex", "[0:a]volume=0.2[v];[1:a]volume=0.4[n];[v][n]amix=inputs=2:duration=shortest",
            str(amb_in)
        ], capture_output=True, check=True)
        rep_a = da.denoise_file(amb_in, amb_out, preset="ambient", normalize=False, measure=True, is_audio_only=True)
        assert rep_a["selected_preset"] == "ambient"
        assert rep_a["bands_delta_pre_norm_db"]["high_4k_8kHz"] < 0.0
    return f"denoise auto+ambient OK (dirty->{rep_d['selected_preset']} {drop_50}dB, clean->{rep_c['selected_preset']}, amb_hf={rep_a['bands_delta_pre_norm_db']['high_4k_8kHz']}dB)"


def test_topic_dedupe():
    rows = [
        {"编号": "C1", "日期": "2026-12-25", "账号": "ACCOUNT_B", "标题": "零下5度怕冷怎么穿外套", "首句": "130斤以上怕冷怎么选"},
        {"编号": "C2", "日期": "2026-12-27", "账号": "ACCOUNT_C", "标题": "零下5度怕冷怎么穿外套", "首句": "130斤以上怕冷怎么选"},
        {"编号": "C3", "日期": "2027-01-10", "账号": "ACCOUNT_A", "标题": "零下5度怕冷怎么穿外套", "首句": "130斤以上怕冷怎么选"},
    ]
    res = td.dedupe_rows(rows, days=7, sim_threshold=0.55)
    by_id = {r["编号"]: r["去重状态"] for r in res}
    assert by_id == {"C1": "KEEP", "C2": "STAGGER_72H", "C3": "KEEP"}, by_id
    return "topic_dedupe 7-day rolling window OK"


def test_calibrate_score():
    rho = cs.spearman([1, 2, 3, 4, 5], [10, 20, 30, 40, 50])
    assert rho == 1.0, f"expected 1.0, got {rho}"
    rep = cs.analyze_backtest([
        {"评分v25": "85", "优先级v25": "P0", "3s留存": "42", "GPM": "1200"},
        {"评分v25": "72", "优先级v25": "P1", "3s留存": "35", "GPM": "900"},
        {"评分v25": "58", "优先级v25": "P2", "3s留存": "26", "GPM": "500"},
    ], metrics=["3s留存", "GPM"])
    assert rep["spearman"]["GPM"]["rho"] == 1.0
    assert rep["group_means"]["GPM"]["P0"]["mean"] == 1200.0
    return "calibrate_score Spearman OK"


def test_pack_render():
    spec = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    spec["title"]["style"] = "slim_single"
    spec["title"]["y_center"] = 195
    spec["subtitle_events"] = [
        {"start": 0.5, "end": 2.5, "text": "130斤以上怕冷怎么选"},
        {"start": 10.2, "end": 11.4, "text": "这条应被贴片时段避让"},
        {"start": 12.0, "end": 14.0, "text": "防风袖口拉着不灌风"},
    ]
    fp = pr.find_font()
    with tempfile.TemporaryDirectory() as td:
        items, meta_upd = pr.render_overlays(spec, 1080, 1920, fp, Path(td))
        kinds = [x["kind"] for x in items]
        assert "title" in kinds and "card" in kinds
        assert kinds.count("sub") == 2, f"expected 2 subs (1 paused during card), got {kinds}"
        assert meta_upd["title"]["lines"] == 1, "slim_single should collapse to 1 line"
        assert meta_upd["title"]["y_center"] == 195
        assert meta_upd["title"]["top_safe_ok"] is True
        assert meta_upd["subtitles"]["bottom_max"] <= 1470
        assert meta_upd["cards"][0]["bbox"][2] <= 918
    return f"pack_render overlays OK ({len(items)} PNGs, slim_single y=195, card pauses sub)"


def test_pack_render_bgm():
    ffmpeg = vf.find_tool("ffmpeg.exe")
    spec = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    spec["title"]["style"] = "slim_single"
    spec["cards"] = []
    spec["subtitle_events"] = [{"start": 0.2, "end": 1.8, "text": "40岁后背很显瘦"}]
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        src_mp4 = tdir / "src.mp4"
        bgm_wav = tdir / "bgm.wav"
        out_mp4 = tdir / "out_bgm.mp4"
        meta_json = tdir / "meta.json"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=30:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", str(src_mp4)
        ], capture_output=True, check=True)
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=220:duration=3.0",
            "-af", "volume=0.3", str(bgm_wav)
        ], capture_output=True, check=True)
        res = pr.render_video(
            src_mp4, spec, out_mp4, meta_out=meta_json,
            denoise_preset="none", encoder="libx264", normalize=True,
            bgm_path=str(bgm_wav), bgm_db=-22.0, bgm_fade_out=0.6,
        )
        assert res["bgm"]["track_mode"] == "qianchuan_royalty_free"
        assert "sidechaincompress" in res["bgm"]["ducking"] and res["bgm"]["bgm_to_voice_active_db"] is not None
        assert res["loudness_ok"] is True, f"loudness failed: {res}"
        meta = json.loads(meta_json.read_text(encoding="utf-8"))
        assert meta["structure_version"] == "v4.0.0"
        assert meta["bgm"]["track_mode"] == "qianchuan_royalty_free"
    return f"pack_render --bgm sidechain OK ({res['lufs']} LUFS, {res['true_peak_dbtp']} dBTP)"


def test_score_v28_opening():
    r_inc = sg.score_v25("150斤姐姐看，怎么被踢出去了那个账号，转身看背面，评论区看码。", 28.0)
    assert r_inc["优先级v25"] == "P3", f"incident should downgrade to P3: {r_inc}"
    assert "直播事故" in r_inc["首句诊断"]

    r_fil = sg.score_v25("我们家卖得便宜真的是我那个那个什么赚得少而已。150斤姐姐穿转身看，评论区看码。", 28.0)
    assert "口癖填充" in r_fil["首句诊断"]

    r_gen = sg.score_v25("129物超所值。转身看版型，评论区选码。", 28.0)
    assert "泛价格钩子" in r_gen["首句诊断"]

    r_good = sg.score_v25("像我们40岁的话，这个背后真的很显瘦。转身看侧面，评论区看码。", 28.0)
    assert r_good["首句诊断"] == "PASS", f"good hook wrongly flagged: {r_good['首句诊断']}"
    return "score_segments v2.8 incident/filler/price/good OK"




def test_size_only_hook():
    # CLIP001 / CLIP001 反例：纯尺码/体重指令缺少变美/痛点/场景结果
    for bad in ("116斤买XL码 卡码往小拍", "梨形苹果型 142斤穿2XL"):
        assert sg.is_size_only_hook(bad) is True, f"should flag size-only hook: {bad}"
        r = sg.score_v25(f"{bad}。转身看版型，评论区看码。", 25.0)
        assert "尺码型弱钩子" in r["首句诊断"], f"missing diagnosis for {bad}: {r}"
        assert r["优先级v25"] != "P0", f"size-only hook must not be P0: {r}"

    # verify_final 也应拦截纯尺码标题
    ex = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    ex["title"]["text"] = "116斤买XL码 卡码往小拍"
    vf_issues = vf.validate_pack_meta(ex, ex["duration"])
    assert any("尺码型弱钩子" in x for x in vf_issues), f"verify_final missed size-only title: {vf_issues}"

    # CLIP001 / CLIP001 / CLIP001 正例：有年龄/痛点/场景结果
    for good in ("40岁穿丝绒外套 后背显瘦?", "短款露胯的姐妹 试试这件小棉服", "不会穿搭的姐妹 一整套直接出门"):
        assert sg.is_size_only_hook(good) is False, f"false positive on good hook: {good}"
    return "SIZE_ONLY_HOOK gate OK (CLIP001/111 blocked, CLIP001/108/110 passed)"


def test_pack_render_bgm_pool_and_warning():
    ffmpeg = vf.find_tool("ffmpeg.exe")
    spec = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    spec["category"] = "显瘦版型"
    spec["title"]["style"] = "slim_single"
    spec["cards"] = []
    spec["subtitle_events"] = [{"start": 0.2, "end": 1.8, "text": "40岁后背很显瘦"}]
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        src_mp4 = tdir / "src.mp4"
        pool_dir = tdir / "bgm_pool"
        pool_dir.mkdir()
        track = pool_dir / "chic_piano.wav"
        out_pool = tdir / "out_pool.mp4"
        out_nobgm = tdir / "out_nobgm.mp4"
        meta_pool = tdir / "meta_pool.json"
        meta_nobgm = tdir / "meta_nobgm.json"
        (pool_dir / "config.json").write_text(
            json.dumps({"default": "chic_piano.wav", "category_map": {"显瘦版型": "chic_piano.wav"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=30:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", str(src_mp4)
        ], capture_output=True, check=True)
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=262:duration=3.0",
            "-af", "volume=0.25", str(track)
        ], capture_output=True, check=True)

        r_pool = pr.render_video(
            src_mp4, spec, out_pool, meta_out=meta_pool,
            denoise_preset="none", encoder="libx264", normalize=True,
            bgm_pool=str(pool_dir), bgm_db=-22.0, bgm_fade_out=0.6,
        )
        assert r_pool["bgm_missing_warning"] is False
        assert r_pool["bgm"]["tag"] == "显瘦版型"
        assert r_pool["loudness_ok"] is True
        mp = json.loads(meta_pool.read_text(encoding="utf-8"))
        assert mp["structure_version"] == "v4.0.0"

        r_no = pr.render_video(
            src_mp4, spec, out_nobgm, meta_out=meta_nobgm,
            denoise_preset="none", encoder="libx264", normalize=True,
        )
        assert r_no["bgm_missing_warning"] is True
        assert r_no["bgm"]["track_mode"] == "douyin_native_post_add"
    return f"bgm_pool auto-pick + missing warning OK ({r_pool['lufs']} LUFS, {r_pool['true_peak_dbtp']} dBTP)"




def test_denoise_auto_hf_ambient():
    ffmpeg = vf.find_tool("ffmpeg.exe")
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        hf_in = tdir / "hf_noisy.wav"
        hf_out = tdir / "hf_dn.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=600:duration=2",
            "-f", "lavfi", "-i", "anoisesrc=d=2:c=white:a=0.18",
            "-filter_complex", "[0:a]volume=0.2[v];[1:a]volume=0.35[n];[v][n]amix=inputs=2:duration=shortest",
            str(hf_in)
        ], capture_output=True, check=True)
        rep = da.denoise_file(hf_in, hf_out, preset="auto", normalize=False, measure=True, is_audio_only=True)
        assert rep["selected_preset"] == "ambient", f"expected ambient on HF noise, got {rep}"
        assert rep["hf_to_voice_before_db"] is not None and rep["hf_to_voice_before_db"] > -19.0
    return f"denoise auto HF triage OK (hf_to_voice={rep['hf_to_voice_before_db']}dB -> {rep['selected_preset']})"


def test_assemble_clip():
    import assemble_clip as ac
    ffmpeg = vf.find_tool("ffmpeg.exe")
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        src = tdir / "src6.mp4"
        dst = tdir / "reordered.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=360x640:r=30:d=6.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", str(src)
        ], capture_output=True, check=True)
        res = ac.assemble_segments(src, [
            {"start": 4.0, "end": 5.5, "role": "hook"},
            {"start": 0.5, "end": 2.0, "role": "evidence"},
            {"start": 2.5, "end": 3.5, "role": "cta"},
        ], dst, fade_ms=30, encoder="libx264")
        assert res["segments_count"] == 3 and dst.exists()
        assert res["expected_duration_s"] == 4.0 and res["warnings"] == []
    return f"assemble_clip non-linear reorder OK ({res['expected_duration_s']}s, 30ms fades)"


def test_score_v30_neg_opening():
    r = sg.score_v25("不是说那种呆板的棉服。转身看侧面，评论区看码。", 25.0)
    assert "否定句开场" in r["首句诊断"], f"expected 否定句开场, got {r}"
    return "score_segments v3.0 NEG_OPENING OK"




def test_asr_glossary_fix():
    fixed, hits = sg.apply_asr_glossary("漆抹黑的黑色丝绒，妈妈囤必看")
    assert fixed == "乌漆嘛黑的黑色丝绒，妈妈臀必看", fixed
    assert "漆抹黑->乌漆嘛黑" in hits and "妈妈囤->妈妈臀" in hits
    return f"asr_glossary OK ({len(hits)} replacements)"


def test_pack_render_cta_card():
    spec = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    spec["cta_card"] = {"text": "评论区打体重帮选码", "duration": 2.5}
    spec["subtitle_events"] = [{"start": 0.5, "end": 2.0, "text": "漆抹黑的黑丝绒"}]
    fp = pr.find_font()
    with tempfile.TemporaryDirectory() as td:
        items, meta_upd = pr.render_overlays(spec, 1080, 1920, fp, Path(td), duration=20.0)
        kinds = [x["kind"] for x in items]
        assert "cta_card" in kinds, f"missing cta_card in {kinds}"
        assert meta_upd["cta_card"]["start"] == 17.5 and meta_upd["cta_card"]["end"] == 20.0
        assert "漆抹黑->乌漆嘛黑" in meta_upd["asr_glossary_fixes"]
    return "pack_render cta_card + glossary OK"


def test_inspect_clip_v31():
    import inspect_clip_v31 as ic
    ffmpeg = vf.find_tool("ffmpeg.exe")
    with tempfile.TemporaryDirectory() as td:
        dark = Path(td) / "dark.mp4"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=0x111111:s=360x640:r=30:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-af", "volume=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", str(dark)
        ], capture_output=True, check=True)
        rep = ic.inspect_clip(dark)
        assert "LOW_CONTRAST_HOOK" in rep["flags"], rep
        assert "TAIL_HARD_CUT_NO_CTA" in rep["flags"], rep
    return f"inspect_clip_v31 OK (flags={rep['flags']})"




def test_score_v32_seeding():
    r_bad = sg.score_v25("所有宝贝看过来，绝绝子一定要买，调了50次色，闭眼入。", 25.0)
    assert "LOW_SEEDING" in r_bad["种草诊断_v32"], r_bad
    assert int(r_bad["种草分_v32"]) < 50, r_bad
    assert "绝绝子" in r_bad["喊麦词提示"], r_bad

    r_good = sg.score_v25(
        "过年走亲戚被夸显年轻，我个人更推荐黑色不挑素颜。一衣多穿温柔通勤，这件100支更细滑软糯，纠结颜色就选黑色，今天拍明天11点前发，有运费险放心试，评论区打体重帮选码。",
        26.0,
    )
    assert int(r_good["种草分_v32"]) >= 90, r_good
    assert r_good["喊麦词提示"] == "", r_good
    assert r_good["优先级v25"] in ("P0", "P1", "P2", "P3"), r_good
    return f"score_segments v3.2 seeding diag OK (bad={r_bad['种草分_v32']}, good={r_good['种草分_v32']})"


def test_pack_render_dual_out():
    ffmpeg = vf.find_tool("ffmpeg.exe")
    spec = json.loads((ROOT / "assets" / "pack_meta.example.json").read_text(encoding="utf-8"))
    spec["cards"] = []
    spec["subtitle_events"] = [{"start": 0.2, "end": 1.6, "text": "过年走亲戚被夸显年轻"}]
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        src_mp4 = tdir / "src.mp4"
        bgm_wav = tdir / "cc0.wav"
        base_out = tdir / "CLIP999.mp4"
        meta_json = tdir / "CLIP999_pack_meta.json"
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=30:d=2.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", str(src_mp4)
        ], capture_output=True, check=True)
        subprocess.run([
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "sine=frequency=220:duration=3.0",
            "-af", "volume=0.25", str(bgm_wav)
        ], capture_output=True, check=True)
        res = pr.render_video(
            src_mp4, spec, base_out, meta_out=meta_json,
            denoise_preset="none", encoder="libx264", normalize=True,
            bgm_path=str(bgm_wav), bgm_db=-15.5, bgm_fade_out=0.6,
            dual_out=True,
        )
        duo = res["dual_outputs"]
        assert duo and duo["voice_only"] and duo["cc0_mixed"], res
        v_p = Path(duo["voice_only"]["path"])
        c_p = Path(duo["cc0_mixed"]["path"])
        assert v_p.exists() and v_p.name.endswith("_纯人声_抖音挂歌.mp4"), v_p
        assert c_p.exists() and c_p.name.endswith("_CC0混音_千川投流.mp4"), c_p
        assert duo["voice_only"]["loudness_ok"] is True, duo
        assert duo["cc0_mixed"]["loudness_ok"] is True, duo
        meta = json.loads(meta_json.read_text(encoding="utf-8"))
        assert meta["structure_version"] == "v4.0.0"
        assert meta["dual_outputs"]["cc0_mixed"]["bgm_to_voice_active_db"] is not None
    return f"pack_render --dual-out OK (voice={duo['voice_only']['lufs']}, cc0={duo['cc0_mixed']['lufs']})"


def main():
    tests = [
        ("compile", test_compile),
        ("pack_meta_and_legacy", test_pack_meta_and_legacy),
        ("fabric_temp_mismatch", test_fabric_temp_mismatch),
        ("pixel_norm", test_pixel_norm),
        ("denoise_synthetic", test_denoise_synthetic),
        ("topic_dedupe", test_topic_dedupe),
        ("calibrate_score", test_calibrate_score),
        ("pack_render", test_pack_render),
        ("pack_render_bgm", test_pack_render_bgm),
        ("score_v28_opening", test_score_v28_opening),
        ("size_only_hook", test_size_only_hook),
        ("pack_render_bgm_pool_and_warning", test_pack_render_bgm_pool_and_warning),
        ("denoise_auto_hf_ambient", test_denoise_auto_hf_ambient),
        ("assemble_clip", test_assemble_clip),
        ("score_v30_neg_opening", test_score_v30_neg_opening),
        ("asr_glossary_fix", test_asr_glossary_fix),
        ("pack_render_cta_card", test_pack_render_cta_card),
        ("inspect_clip_v31", test_inspect_clip_v31),
        ("score_v32_seeding", test_score_v32_seeding),
        ("pack_render_dual_out", test_pack_render_dual_out),
    ]
    for name, fn in tests:
        msg = fn()
        print(f"[PASS] {name}: {msg}")
    print(f"\nALL {len(tests)}/{len(tests)} SMOKE TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
