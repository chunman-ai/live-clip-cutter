# 高码率导出、音频验收与台账

## 目录

1. 工具路径
2. 帧率和码率判定
3. 本地高质量编码
4. 音频响度与 AAC 峰值
5. 抽帧和证据文件
6. CSV 台账
7. 旧版隔离与返工
8. 在线表 504/Canvas 占用

## 1. 工具路径

当前 WIN 主机的剪映自带工具位于动态版本目录，不要写死单一版本：

```powershell
$ToolDir = Get-ChildItem -LiteralPath './workspace' -Directory |
  Sort-Object Name -Descending |
  Where-Object { Test-Path (Join-Path $_.FullName 'ffprobe.exe') } |
  Select-Object -First 1
$ffmpeg  = Join-Path $ToolDir.FullName 'ffmpeg.exe'
$ffprobe = Join-Path $ToolDir.FullName 'ffprobe.exe'
```

该 ffmpeg 可能是裁剪版：无 `libx264`、无 `drawtext`，但通常支持 HEVC 解码、`h264_nvenc`、`h264_amf`、`h264_mf` 和 AAC。需要文字拼图时不要依赖 `drawtext`，生成无标签 tile 后由多模态读图或用 Python/PIL 另加标签。

Python 优先使用用户当次环境中的解释器；历史 WIN 沙箱路径示例：

```powershell
$py = './workspace Data\sandbox_runtime\bases\<runtime-id>\python\python.exe'
```

## 2. 帧率和码率判定

对最终 MP4 执行：

```powershell
& $ffprobe -v error `
  -select_streams v:0 `
  -show_entries stream=codec_name,width,height,r_frame_rate,avg_frame_rate,bit_rate,duration `
  -show_entries format=duration,size,bit_rate `
  -of json $Final
```

判定：

- 分辨率：1080×1920。
- 编码：H.264；音频 AAC、48kHz。
- 帧率：与源母版一致。`30/1` 为 30fps，`60/1` 为 60fps；`29.97`、`59.94` 等浮点帧率原样记录，不取整。
- 视频流码率：优先取视频流 `bit_rate`；缺失时用格式总码率减去音频码率，并在备注说明。
- 建议阈值：30fps ≥ 12Mbps；60fps ≥ 16Mbps；黑色高运动、快速换装、复杂纹理段可按 16–25Mbps 要求。

码率不足时：

1. 先确认 ffprobe 测的是视频流而不是容器总码率，确认时长没有因截断异常变短。
2. 回到剪映导出面板提高码率/选择自定义高码率，或从剪映原始高码率导出、干净母版重新编码。
3. 不能把低码率 MP4 二次转码成高码率文件后称为“高码率重做”；重编码不能恢复已经丢失的细节。
4. 若用户自行用本地脚本包装并产出终版，Agent 负责只读复核；码率不达标时把实测值和风险告诉用户，不擅自覆盖用户文件。

## 3. 本地高质量编码

从干净母版或未压缩高码率源做帧级精切时，历史验证参数：

```powershell
& $ffmpeg -y -ss $In -t $Duration -i $Source `
  -c:v h264_nvenc -preset p7 -tune hq `
  -rc vbr -cq 20 -maxrate 20M -bufsize 40M `
  -pix_fmt yuv420p `
  -c:a aac -b:a 192k -ar 48000 `
  -movflags +faststart $Output
```

只做音频标准化时视频流 copy，避免二次视频压缩：

```powershell
& $ffmpeg -y -i $RawExport `
  -map 0:v:0 -map 0:a:0? `
  -c:v copy `
  -c:a aac -b:a 192k -ar 48000 `
  -movflags +faststart $AudioFinal
```

若 60fps 高运动片段实测低于阈值，可从源/母版提高 `maxrate`、`bufsize` 或改用更高目标码率重编；不要从已经压缩的终版向上转码。新参数必须重新 ffprobe 和抽帧验收。

## 4. 音频响度与 AAC 峰值

用户最新终版口径：

- 积分响度约 `-14 LUFS`，验收容差可设 `-15～-13 LUFS`。
- AAC 编码后真峰值 `TP <= -1.5 dBTP`。
- 常规编码前 loudnorm 目标：`I=-14, TP=-1.5, LRA=11`。
- 若 AAC 后 `TP > -1.5`，不要二次处理已编码文件；把第一版移入证据目录，从剪映原始高码率导出或未做过 AAC 终编的母版重跑。梯子按 `(TP, I)` 两维走：`(-1.5,-14) → (-1.8,-13.7) → (-2.5,-14) → (-3.0,-13.5) → (-3.5,-13.0) → (-4.0,-12.8)`，每档要同时满足 `TP ≤ -1.5` 且响度 `-15 ~ -13 LUFS`（TP 压太低会把响度拉出下限，CLIP001 实测 `TP=-3.5, I=-14` 得 -15.05 LUFS，改 `I=-13.0` 后 -14.35 LUFS / TP -3.42）。

测量可使用：

```powershell
& $ffmpeg -hide_banner -nostats -i $Final `
  -af "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json" `
  -f null NUL
```

或：

```powershell
& $ffmpeg -hide_banner -nostats -i $Final `
  -af ebur128=peak=true -f null NUL
```

`normalize_audio.py` 会输出 `BEFORE`/`AFTER` JSON；支持 `--target-tp`（默认 -1.5）与 `--target-i`（默认 -14.0），视频流 `-c:v copy`、音频 AAC 192k/48k。`accept_export.py` 与 `cut_clean.py` 在峰值超标或响度越界时自动从原始导出/中间母版按 `(TP, I)` 梯子重跑并留每档日志 `{id}_loudness_tp{TP}_I{I}.log`。

## 5. 抽帧和证据文件

每条建立独立证据目录，例如：

```text
高码率成片_YYYYMMDD/
├── CLIP001_HE018_高码率_1080p30_音频-14LUFS.mp4
└── CLIP001证据/
    ├── CLIP001_final_probe.json
    ├── CLIP001_verify_loudness.log
    ├── CLIP001_verify_contact.jpg
    └── CLIP001_local_verify.json
```

通用联系表：

```powershell
& $ffmpeg -y -i $Final `
  -vf "fps=1/2.5,scale=304:540:flags=lanczos,tile=4x2:padding=6:margin=6:color=white" `
  -frames:v 1 -q:v 2 $Contact
```

10 秒左右短片若 5 秒一帧只能得到 2 格，应改为 1–2.5 秒一帧，或按信息卡出现时间定点抽帧。联系表生成后必须用读图工具实际查看，不能只凭文件存在判断包装正确。

## 6. CSV 台账

固定 13 列，UTF-8 BOM：

```csv
编号,款式,草稿工程,帧率,视频码率Mbps,响度LUFS,真峰值dBTP,时长秒,最终文件,旧文件处理,状态,证据目录,备注
```

写入规则：

- 按“编号”upsert，不重复追加同一 CLEAN。
- 批量更新前复制备份：`verify_final.py` 同一天只建一份 `{台账}.bak_YYYYMMDD.csv`（同日已存在就跳过，不删旧份）；不要用“每进程一份时间戳备份 + 删旧份”的写法，批量验收每条是独立进程，几十次 unlink 会撞宿主 safe-delete 上限并污染 stdout。手工批量改台账仍建议先整份另存一份带日期的 `.bak_YYYYMMDD.csv`，旧备份收进 `_台账备份\`，别散在输出根目录。
- 时长、码率、LUFS、TP 以本机 ffprobe/响度复测为准；用户口头提供的数值可作为初值，但不能替代实测。
- “草稿工程”记录剪映工程名和 projectId；本地脚本包装填 `本地脚本包装（无剪映工程）`，未完成剪映工程可在备注保留。
- “旧文件处理”必须写清楚是否移动、移动到哪个隔离目录；没有旧终版就写“无旧最终导出”。
- 备注记录帧率修正、AAC 返工、结尾重截、口播数字、信息卡口径和未解决问题。

可使用：

```powershell
& $py "$SkillRoot\scripts\verify_final.py" `
  --id CLIP001 `
  --style "HE示例女装外套加厚保暖外套" `
  --project "本地脚本包装（无剪映工程）" `
  --final $Final --evidence-dir $Evidence `
  --expected-fps 30 --min-video-mbps 12 `
  --ledger $Ledger `
  --note "尺码介绍仅保留口播过渡，未做尺码参数卡"
```

### 6.1 包装验收与内容台账（v2.5）

包装终版用 `--stage pack --pack-meta <CLEANxxx_pack_meta.json>`；`verify_final.py` 会追加标题/字幕/贴片/五段式/商品对应/试穿人校验，并自动补 0.5/2.0/3.2s、贴片起止、片尾前 1s 定点帧：

```powershell
& $py "$SkillRoot\scripts\verify_final.py" --id CLIP001 `
  --stage pack --pack-meta "./workspace" `
  --final $Final --evidence-dir $Evidence `
  --expected-fps 30 --min-video-mbps 12 `
  --ledger $Ledger --content-ledger "./workspace" `
  --style "MIX多品搭配" --project "本地脚本包装（无剪映工程）" `
  --note "v2.5 包装：标题居中3s/字幕69–77%/贴片1–2s"
```

- `pack_checks` 写入 `CLEANxxx_local_verify.json`；缺元数据、标题超 3.2s、贴片超 2s、字幕低于 1470px、缺 CTA/商品对应/试穿人信息 → `ok=false`。
- 内容台账 17 列独立维护：`编号,日期,账号,标题,钩子类型,主卖点,辅卖点,证据镜头数,试穿人信息,CTA,商品对应,贴片时长s,标题消失s,字幕底边px,结构版本,内容结论,复核人`；13 列技术台账不动。
- 元数据是自报参数，不能替代联系表人工看片；`--stage clean`（默认）不跑包装校验，干净母版不受影响。

## 7. 旧版隔离与返工

旧低码率、缺句、错误帧率或错误包装终版，只有在新版通过技术和画面验收、替代关系明确后才移动：

```text
高码率成片_YYYYMMDD/旧版隔离_YYYYMMDD/
└── CLIP001_初版_结尾缺句/
    ├── CLIP001_..._音频-14LUFS.mp4
    └── CLIP001证据_初版/
```

不得使用 `Remove-Item *.mp4` 一类通配永久删除。以下内容默认不删：

- D/E 盘源视频和 ASR。
- CLEAN/PARA 干净母版、段落母版。
- 渲染索引、时间码 CSV、商品主数据。
- 证据帧、probe、响度日志和隔离旧版。
- 剪映工程、剪映草稿和用户参考样片。

典型返工：

- **结尾缺句**：从原始直播源或未压缩母版重新截取完整句，重新包装/编码；旧版隔离。
- **裸核验片误登记**：无字幕卡片的核验导出只作为过程文件；帧率与源不一致时完整重做，不做音频标准化后冒充包装终版。
- **码率不足**：从工程或高质量母版重导，不回导低码率 MP4 刷码率。
- **AAC 峰值超标**：从编码前原始导出重跑，不连续处理已 AAC 编码文件。

## 8. 在线表 504/Canvas 占用

- 在线验收表持续 504 时，先维护本地累计 CSV，不阻塞生产。
- 若 CSV 正以 Canvas/在线表格打开，不能直接覆盖磁盘文件；等文件关闭，或通过对应 Lark token/CLI 操作。
- 接口恢复后先 `csv-get` 回读在线表，再按编号补登，避免覆盖用户手动修改或重复追加。
- 用户单独打开的“待补行 CSV”可能是另一个工作簿/token，不能把累计台账写入无关表格。

## 9. 批量流水线（v2 新增，2026-12-24 实测）

### 9.1 工具与环境变量

| 变量 | 用途 |
|---|---|
| `JIANYING_FFMPEG` / `FFMPEG` | 指定 ffmpeg.exe（优先于自动探测） |
| `JIANYING_FFPROBE` / `FFPROBE` | 指定 ffprobe.exe |
| `JIANYING_ROOT` | 剪映安装根目录，默认 `./workspace`，脚本取版本号最大的子目录 |

### 9.2 粗切：`cut_clean.py`

```
python <skill>\scripts\cut_clean.py --segments segs.csv ^
  --out-dir "./workspace" --date-tag 20261224 ^
  --cq 18 --maxrate 16M --bufsize 32M --skip-existing
```

- 分段表必需列：`编号,源视频,入点,出点`（时间码 `HH:MM:SS.mmm` 或秒）；可选 `素材ID,优先级,评分,款式代码,款式,主类,日期,净段文本,输出名`。可用 `make_cut_segments.py --rating 16_评级.csv --priorities P2 --start 113 --exclude-root E://...//粗剪目录 --out logs/cut_p2_segments.csv` 从评级表直接生成（跳过该目录已切的素材ID）。14 表列名不同（`新优先级/直播日期/净段入点/净段出点/净段时长`），脚本已做别名兼容，并支持 `--pool 12-17深挖` 按池筛选、无 `包装顺序` 列时按评分从高到低排序。
- 内部链路：源 → `_中间文件\__raw_<pid>.mkv`（nvenc 视频 + PCM 音轨；整批复用同一文件名、每条覆盖，避免逐条删除触发宿主 50 次 unlink 拦截）→ `normalize_audio.py` 两遍 loudnorm + AAC 192k（视频 copy）→ 终版 mp4；AAC 后 TP>-1.5 或响度越界时在同一 PCM 母版上按 `(TP, I)` 梯子 `(-1.5,-14)→(-1.8,-13.7)→(-2.5,-14)→(-3.0,-13.5)→(-3.5,-13.0)→(-4.0,-12.8)` 重跑，批次结束才删一次临时文件。默认输出名 `编号_款式代码_款式_主类_MMDD_HHMMSS.mp4`，按源日期建子目录。每条切完立刻写清单（中断不丢），`--skip-existing` 可只补清单。
- 默认参数 `-preset p7 -tune hq -rc vbr -cq 18 -maxrate 16M -bufsize 32M`；12-15 场（5.7Mbps HEVC 源）实测每条 12–51 秒，成片 14–16Mbps，单条 5–12 秒。`-cq 17` 约 23Mbps，`-cq 20 -maxrate 20M` 仅 9–12Mbps（会卡门槛，不要用于低码率源）。
- 产出 `粗切清单_YYYYMMDD.csv`，列：`序号,编号,素材ID,优先级,评分,款式代码,款式,日期,源视频,入点,出点,时长秒,成片时长秒,帧率,码率Mbps,输出文件,TP重跑,净段文本,备注`；`源视频` 为完整路径。
- 另写 `_切制记录\<编号>.json`（`TP重跑,目标TP,目标I,cq,maxrate,时间`）；`--skip-existing` 重建清单时从 json 回填 `TP重跑`，不会丢档位。
- 12-15 场实测：25 条（CLIP001–112）`batch_verify.py` 汇总 `{"total":25,"ok":25,"fail":[]}`；24 条落 `TP=-2.5/I=-14` 档，CLIP001 落 `(-3.5,-13.0)` 档（初版 `TP=-3.5/I=-14` 得 -15.05 LUFS 不合格，初版移入 `验收证据\CLIP001证据\CLIP001_初版_TP-3.5后响度-15.05.mp4`）。汇总表见 `12-15解锁_25条干净母版_CLIP001-112_20261224.xlsx`。

### 9.5 单条音频返工：`rework_audio.py`

```
python <skill>\scripts\rework_audio.py --manifest "./workspace" --id CLIP001 --tp -3.5 --i -13.0
```

- 视频流 `-c:v copy`，从源片按清单入出点重取 PCM（48k/2ch/s16）→ 与现终版视频合成 `_中间文件\raw2_<id>.mkv` → `normalize_audio.py` 两遍 loudnorm + AAC 192k → 达标才替换终版。
- 旧终版移到 `<evidence>\<id>_初版_重跑前_TP{tp}_I{i}.mp4`；回写清单 `TP重跑` 与 `_切制记录`；不达标直接退出不动终版。
- 返工完必须再跑 `verify_final.py --id <id>` 重验并 upsert 台账（联系表/响度/probe 都要重出）。

### 9.3 批量验收：`batch_verify.py`

```
python <skill>\scripts\batch_verify.py ^
  --manifest "./workspace" --root "./workspace" ^
  --evidence-root "./workspace" ^
  --ledger "./workspace" ^
  --expected-fps 30 --min-video-mbps 12 --note "干净母版，未包装"
```

- 每条证据目录 `<evidence-root>\<编号>证据\`，含 probe JSON、响度日志、联系表、`_local_verify.json`。
- 汇总写 `<evidence-root>\批量验收结果.json` 与 `.csv`，`--summary-tag P2_20261224` 时写 `批量验收结果_P2_20261224.*`，同目录多批不覆盖；`verify_final.py` 新增的校验项：分辨率/像素格式/音频编码/采样率/faststart。
- 逐条 JSON 字段：`fps,width,height,vcodec,pix_fmt,acodec,audio_sample_rate,audio_channels,video_mbps,video_mbps_source,duration_sec,lufs,true_peak_dbtp,faststart,checks`。

### 9.4 干净母版的台账写法

- 拼写：`草稿工程=本地脚本粗切（无剪映工程）`；`状态=本地复核通过`；`备注` 写清“干净母版，未包装（无钩子卡/字幕/BGM）”。结论：`状态` 为“本地复核通过”的粗切母版**不等于**包装成片，包装后再用 `verify_final.py`/`accept_export.py` upsert 同一编号，`最终文件` 指向包装终版。
