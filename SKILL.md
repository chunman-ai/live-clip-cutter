---
name: live-clip-cutter
description: 女装直播带货切片全流程自动化 Skill（v4.0.0 通用开源版）。涵盖逐字稿五维评分与反营销种草诊断、粗剪母版、联合频段自动降噪、FFmpeg+Pillow 纯本地包装渲染、一次编码双轨 BGM 输出与技术/合规质检。
---

# live-clip-cutter (`v4.0.0` 女装直播切片通用版)

## 1. 适用范围与核心红线

- **适用类目**：女装直播回放切片（自然流种草 / 付费投流通用）。
- **纯本地渲染**：不依赖剪映 GUI/MCP，统一使用 `FFmpeg + Pillow` 单一数据源生成标题、贴片、字幕与 `pack_meta.json`。
- **技术硬指标**：
  - `1080×1920`、H.264 / `yuv420p`、AAC `48kHz`、`+faststart`、保持源片原生帧率；
  - 码率 `≥ 12 Mbps`（30fps）/ `≥ 16 Mbps`（60fps）；
  - 响度 `-14 LUFS`（`-15 ~ -13 LUFS`），AAC 复测真峰值 `TP ≤ -1.5 dBTP`。
- **评分红线**：默认五维冻结阈值 `P0≥80 / P1≥68 / P2≥54`（真实投放 CSV 回传前不改权重）。
- **合规红线**：仅使用源口播已证实的数据，禁用未证温度、无依据比价及绝对化词（如 `100%显瘦 / 永久不粘毛 / 零下20℃`）。

## 2. 标准工作流

1. **环境校验**：运行 `python scripts/doctor.py` 确认 `ffmpeg` / `ffprobe` / `Pillow` / `numpy` 就绪。
2. **逐字稿评分与种草诊断**：运行 `scripts/score_segments.py`，先过 `assets/asr_glossary.json` 错别字词典，再筛除直播事故/否定起手/纯尺码弱钩子，并参考 `种草分_v32` 优先保留向往场景、一衣多穿、参数翻译、利他决策与履约数字。
3. **非线重排与干声预处理**：必要时使用 `scripts/assemble_clip.py`（钩子前置 + 30ms 接缝淡入淡出）与 `scripts/prep_source_audio.py`（无损抽 48kHz WAV 离线增强后回填）。
4. **降噪与双轨 BGM 渲染**：运行 `scripts/pack_render.py --dual-out --bgm-pool assets/bgm_pool`，画面与降噪人声仅编码 1 次，同步输出 `*_纯人声_抖音挂歌.mp4` 与 `*_CC0混音_千川投流.mp4`。
5. **出片质检**：运行 `scripts/inspect_clip_v31.py`（检查首尾 `0.3s` 截断与 `0.0s` 穿搭区明度 `≥55`）与 `scripts/verify_final.py`，登记 13 列技术台账。
6. **多账号发布与复盘**：多账号同日发同款时使用分层差异化话题并错峰发布（参考 `assets/音乐挂歌清单_v4.0_模板.csv`）；数据回传后登记 `assets/AB赛马记录表_模板.csv`，再运行 `scripts/calibrate_score.py` 做相关性验证。

## 3. 主要脚本速查

| 脚本 | 职责 |
|---|---|
| `scripts/doctor.py` | 环境与依赖自检 |
| `scripts/score_segments.py` | 五维评分、硬门槛拦截、ASR 词典修正与种草分诊断 |
| `scripts/make_cut_segments.py` | 生成粗切区间清单 |
| `scripts/cut_clean.py` | 按清单切出干净母版 |
| `scripts/assemble_clip.py` | 非线性钩子前置重排（30ms 接缝淡变） |
| `scripts/prep_source_audio.py` | 48kHz 无损干声提取与 `-c:v copy` 回填 |
| `scripts/denoise_audio.py` | `50Hz + 4k–8kHz` 联合分诊自动降噪与响度归一化 |
| `scripts/pack_render.py` | FFmpeg + Pillow 包装渲染与 `--dual-out` 双轨输出 |
| `scripts/inspect_clip_v31.py` | 100ms RMS 动态、首尾硬截断与首帧明度检查 |
| `scripts/verify_final.py` / `batch_verify.py` | 终版参数、响度、像素安全区与台账核验 |
| `scripts/topic_dedupe.py` | 7 天滚动同题去重 |
| `scripts/calibrate_score.py` | 投放数据回传后的 Spearman 校准 |
