# Changelog

## v4.0.0 (2026-12-27) — 开源通用版（女装直播切片专用）

- **彻底去私有化，适配 GitHub 发布**：剔除特定账号名、本地绝对路径、私有商品/素材编号与一次性内部文档，统一使用 `CLIP001`、`ACCOUNT_A`、`./input`、`./output` 通用占位。
- **完善开源工程结构**：新增 `README.md`、`LICENSE`（MIT）、`.gitignore`、`requirements.txt` 与通用 `assets/音乐挂歌清单_v4.0_模板.csv`。
- **完整保留核心能力**：
  - `score_segments.py`：五维冻结评分（`P0≥80 / P1≥68 / P2≥54`）+ 反营销种草诊断列 + `asr_glossary.json` 单趟最长匹配修正；
  - `pack_render.py`：纯本地 FFmpeg + Pillow 渲染 + `--dual-out` 一次画面编码双轨 BGM 输出（`-c:v copy` 无损派生）；
  - `denoise_audio.py`：`50Hz + 4k–8kHz` 联合分诊自动降噪与 `-14 LUFS / TP ≤ -1.5 dBTP` 复测；
  - `inspect_clip_v31.py`：首尾 `0.3s` 截断与 `0.0s` 穿搭区明度反差检测；
  - `tests/run_smoke.py`：20/20 通用化冒烟测试全通过。

## 历史里程碑

- **v3.2**：引入反营销种草分辅助诊断与 `--dual-out` 双轨 BGM（纯人声挂歌版 + CC0 投流版）。
- **v3.1**：新增 `asr_glossary.json` 词典、可选结尾 `cta_card` 与 `inspect_clip_v31.py`。
- **v3.0**：`denoise_audio.py --preset auto` 升级 `50Hz + 4k–8kHz` 联合分诊；新增 `prep_source_audio.py` 与 `assemble_clip.py`。
- **v2.7–v2.9**：去除剪映 GUI/MCP 依赖，切换 FFmpeg + Pillow 本地渲染引擎；新增 BGM 闪避混音与纯尺码弱钩子闸门。
- **v2.5–v2.6**：建立五维内容层评分、合规白名单、`doctor.py`、`topic_dedupe.py` 与 `calibrate_score.py`。
