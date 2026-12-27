# live-clip-cutter (`v4.0.0`)

面向**女装直播带货切片**的纯本地自动化剪辑、种草选片、音频降噪与双轨 BGM 包装 Skill（**去剪映依赖，基于 FFmpeg + Pillow 单一数据源渲染**）。

## 核心特性

- **反营销种草选片与评分诊断 (`scripts/score_segments.py`)**
  - 五维冻结评分口径：`P0 ≥ 80 / P1 ≥ 68 / P2 ≥ 54`（真实投放 CSV 回传前不随意改动权重）；
  - 硬门槛拦截：直播事故（断播/限流/卡顿）、纯尺码指令起手、口癖填充、否定句开头；
  - 辅助诊断列 **`种草分_v32`**：识别喊麦空词（绝绝子/闭眼入等），加标向往感场景、第一人称理由、一衣多穿、参数翻译、利他决策与真实履约数字；
  - 常见 ASR 错别字单趟最长匹配归一化（`assets/asr_glossary.json`）。
- **纯本地渲染引擎 (`scripts/pack_render.py`)**
  - Pillow 生成像素级透明叠加层（标题默认 `y_center=210` 防挡脸、最多 1 张信息贴片、贴片时段字幕自动避让、可选结尾 `cta_card`）；
  - **`--dual-out` 一次画面编码、双版并行输出**：
    - `*_纯人声_抖音挂歌.mp4`（供平台 App 发布页挂歌）；
    - `*_CC0混音_千川投流.mp4`（`-c:v copy` 秒级无损派生 + `1200Hz -4dB` 人声让位 + `sidechaincompress` 温和闪避）。
- **音频质检与降噪 (`scripts/denoise_audio.py`, `scripts/prep_source_audio.py`)**
  - `50Hz + 4k–8kHz` 联合分诊自动选预设（`none / hum50 / ambient`），可选接入本地 RNNoise 模型；
  - 响度硬门槛：`-14 LUFS`（`-15 ~ -13 LUFS`）、AAC 复测真峰值 `TP ≤ -1.5 dBTP`。
- **首尾与视觉质检 (`scripts/inspect_clip_v31.py`, `scripts/verify_final.py`)**
  - 检测 100ms RMS 动态范围、首尾 `0.3s` 半句硬截断预警、`0.0s` 穿搭区明度反差（`<55` 预警）。
- **A/B 单变量赛马与校准 (`scripts/topic_dedupe.py`, `scripts/calibrate_score.py`)**
  - 7 天滚动同题去重；支持真实投放数据回传后做 Spearman 相关性校验。

## 目录结构

```text
live-clip-cutter/
├── SKILL.md                  # Skill 说明与工作流
├── README.md                 # GitHub 开源说明
├── CHANGELOG.md              # 公开版本更新日志
├── LICENSE                   # MIT
├── requirements.txt          # Python 依赖
├── scripts/                  # 17 个核心自动化脚本
├── assets/                   # 通用模板、ASR 词典、BGM 曲库说明
├── references/               # 选片/钩子/种草/质检参考文档
└── tests/run_smoke.py        # 20 项本地冒烟测试
```

## 快速开始

### 1. 环境准备
- Python `>= 3.10`
- 系统已安装 `ffmpeg` 与 `ffprobe`（并加入 `PATH`）
- 安装 Python 依赖：

```bash
pip install -r requirements.txt
```

### 2. 环境自检与冒烟测试

```bash
python scripts/doctor.py
python tests/run_smoke.py
```

### 3. 常用命令示例

```bash
# 1) 逐字稿评分 + 反营销种草诊断
python scripts/score_segments.py input/segments.csv --dedupe -o output/segments_scored.csv

# 2) 一次画面编码、双轨 BGM 输出（纯人声版 + CC0 投流版）
python scripts/pack_render.py   --input input/CLIP001.mp4   --spec assets/pack_meta.example.json   --output output/CLIP001.mp4   --meta-out output/CLIP001_pack_meta.json   --bgm-pool assets/bgm_pool   --dual-out

# 3) 首尾硬截断与首帧明度质检
python scripts/inspect_clip_v31.py --input output/CLIP001_CC0混音_千川投流.mp4
```

## 版权与合规提醒

- **严禁将平台 App 曲库（如汽水音乐/抖音热歌）音频下载混入本地 MP4**；此类歌曲仅限平台发布页挂歌，企业号/蓝V/挂车号须先核验商用音乐库白名单。
- 预混与付费投流素材请使用已确认商用无版权（CC0）的纯音乐放入 `assets/bgm_pool/`。
- 文案与标题中严禁未证参数、虚构比价与绝对化用语（如“不粘毛/零下20℃/100%显瘦”等）。

## License

MIT License
