# 本地无版权 BGM 曲库与双轨挂歌说明（v3.2.0）

## 1. 本地 CC0 曲库（用于预混成片、千川投流、跨平台分发）
把 3–5 首已确认商用无版权的纯音乐（`.mp3` / `.wav` / `.m4a`）放到本目录，并可选新建 `config.json`：

```json
{
  "default": "warm_strings.mp3",
  "category_map": {
    "显瘦版型": "chic_piano.mp3",
    "气质": "chic_piano.mp3",
    "场景搭配": "light_commute.mp3",
    "保暖材质": "warm_strings.mp3",
    "工艺证据": "minimal_pulse.mp3"
  }
}
```

## 2. 一次编码、双版并行输出（推荐）
传 `--dual-out` + `--bgm-pool assets/bgm_pool`：
1. 画面与降噪人声只编码 1 次，先落盘 `CLEANxxx_纯人声_抖音挂歌.mp4`（供抖音 App 发布页自然流挂歌）；
2. 紧接着用 `-c:v copy` 无损派生 `CLEANxxx_CC0混音_千川投流.mp4`（`1200Hz -4dB` 人声让位 + `sidechaincompress(ratio=2.5, threshold=0.08)`，默认 `--bgm-db -15.5`）；
3. 两版均自动复测 `-14 LUFS`（`-15 ~ -13`）、`TP ≤ -1.5 dBTP`。

## 3. 抖音 App 挂歌收藏夹分桶（严禁把汽水音频下载进本地 MP4）
- 建议仅建 3 个收藏夹：`质感显瘦（钢琴/弦乐）`、`日常通勤（轻快无词）`、`过年拜年（轻国风）`；
- 高频口播优先纯音乐（发布页建议音量 `12%–18%`）；带歌词人声曲（`≤8%`）标“防抢词慎用”，只留给慢节奏展示镜头；
- 企业号/蓝V/挂车号上线前须核验是否属于“抖音商用音乐库”白名单（见 `assets/汽水音乐挂歌清单_v3.2_模板.csv`）。
