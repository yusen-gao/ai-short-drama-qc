# ai-short-drama-qc

[测试工作流](.github/workflows/tests.yml)

[English](README.md)

面向 AI 竖屏短剧和动态漫的十一个本地工具，覆盖剧本体检、剧本合规机检、旁白估时、图片筛查、字幕核对、成片与整集检查、参考视频分析、本地技能静态审计、本地工具离线回归和交互式壁纸质量检查。

0.9.0 为[候选版本](V09-CANDIDATE.md)，尚未发布。最新正式版为 0.8.0（2026-12-26）。

本工具为实际发布成片的 AI 短剧制作流程开发并投入使用，现提取并通用化，供公众使用。

## 快速开始

在仓库根目录使用 Python 3.10+。剧本体检、剧本合规机检、实测预设旁白估时、技能静态审计和离线回归只需标准库。旁白自动校准和字幕检查需要 PATH 中的 ffprobe，成片质检和整集质检门还需要带 drawtext 的 ffmpeg。参考视频分析需要 ffmpeg/ffprobe。图片筛查、整集质检门和参考视频分析需要 Pillow，可在虚拟环境中用以下第一条命令安装。离线回归需要支持进程组和信号的 Linux/POSIX 环境。

```sh
python3 -m pip install ".[images]"
python3 tools/script_doctor.py examples/script_doctor_demo.txt
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
python3 tools/episode_qc_gate.py --help
python3 tools/image_defect_screen.py --help
python3 tools/benchmark_deconstruct.py --help
python3 tools/tool_regression.py --help
python3 tools/compliance_check.py --help
python3 tools/audit.py --help
```

样例全部为合成数据。第一集用两段纯音和三秒蓝屏模拟时长，第二集只有脚本。第二集预计约 1.38 秒，第一集字幕应通过。蓝屏视频尺寸小且没有音轨，无法通过成片质检。

## 剧本体检（Script Doctor）

用 UTF-8 保存中文剧本，一句一行。工具会跳过空行、Markdown 标题（`#`）和元信息列表项（`- `），剥离可选编号，再按正文顺序从 1 开始计数。若正文以数字开头，请在编号的句点后留一个空格，如 `1. 3.5米。`，以便区分编号和小数。

- **对白和说明书式旁白**按句数计算占比。引号或“问：”等引语标记用于识别对白。其余句子若含时间、地点、流程或数量线索，且未命中动作、情绪、冲突、转折或选择词，则计为说明书式旁白。
- **冲突、转折和主动选择**按每 100 句的命中句数计算，同一句在每类中最多计一次。默认检查前 10 句是否有开头钩子（冲突、转折、悬念或反常词），标记连续至少 30 句未命中冲突或转折词的段落，每 50 句做一次小结。
- **长度和重复**包括按实测有效语速每秒 4.96 个非空白字符粗估的时长、超过 45 字的长句、重复的四字短语和相同的句首两字。该语速已含句间停顿，仍计入标点，不额外叠加停顿；可用 `--chars-per-second` 覆盖。用 `--help` 查看可调阈值及其他参数。

启发式规则可能误判或漏判，不能代替文学判断。例如，样例第 10–40 句都未命中冲突或转折词，但第 36 句已经写到浮灯漂向黑礁。中英文报告都使用中文词表。

默认向标准输出打印 Markdown。`--out` 指定 Markdown 文件，`--json` 将 JSON 打印到标准输出，两者可同时使用。

```sh
python3 tools/script_doctor.py examples/script_doctor_demo.txt --lang en --segment-size 10 --out review.md --json
```

## 准备素材

旁白估时和字幕检查接收集数，`--base` 默认为当前目录。集数至少两位，配音镜号至少三位。以第一集为例。

```text
work_ep01/shots.json
work_ep01/subs_ep01.ass
work_ep01/tts/shot_001.mp3
ep01-final.mp4
```

- **旁白估时**读取 UTF-8 JSON 数组。每项包含唯一正整数 shot 和字符串 narration，可用 dur_est 指定计划秒数，用 `"kind": "title"` 标注无声标题卡，用可选的 `speaker` 字符串标注说话人以供合并建议使用。默认 `--caliber auto` 至少需要一条可与脚本配对的 MP3。工具用各集可配对的字母、汉字及数字计数和配音时长做线性回归，拟合不合适时用总字数除以总秒数。已有配音的目标集也参与校准。请保持音色和语速一致。下述实测预设无需媒体文件。默认目标为 140 秒，转场需另留时间。
- **字幕检查**需要分镜、ASS、tts 目录和参考 MP4，可使用粗剪版。Dialogue 的 Name 填 shot1、shot2 等。检查重叠、空档、分镜覆盖、每秒超过六字的字幕及片尾时差。逐镜字幕显示区间并集时长与配音时长相差超过 0.8 秒警告，超过 1.5 秒失败。时长一致仍需人工检查口型同步。
- **成片质检**对自己的导出文件运行 `python3 tools/video_qc.py final.mp4`。检查音视频流、1080×1920、24 fps、−14 LUFS、真峰值、黑场、静音和冻结。完全落在开头七秒或结尾两秒的黑场和静音豁免。请查看 8×5 的 contact40.jpg 并回听异常段。

## 实测旁白与字幕显示规划

`--caliber measured` 使用每秒 5.7 字、每句另加 0.25 秒停顿的口径，依据一个匿名标为 `reference-voice` 的音色配置的 TTS 输出实测。它是规划预设，不保证适用于其他音色或每个具体句子；无需 ffprobe，也不探测媒体。集数 JSON 中每条旁白视为一句。纯 UTF-8 剧本使用 `--script-file`，须同时指定实测口径，一句一行，支持可选编号与 `【说话人】` 标签。跳过标题和元信息列表项，读到正文后的下一个 `## ` 标题即停止。集数仍须提供，作为报告标识。

```sh
python3 tools/narration_estimate.py 2 --base examples --caliber measured --out reports/measured
python3 tools/narration_estimate.py 1 --script-file script.txt --caliber measured --merge-short-threshold 9 --merge-max-chars 24 --out reports/script-timing
```

实测口径计入标点，不计空白、说话人标签、无声标题卡和无旁白行。一行或一条记录就是一句，不按行内标点自动拆句。自动校准保留原有的字母、汉字和数字计数。每份成功报告均附独立的实测口径显示时长表，即使整集估时采用自动校准。

| 表字段 | 含义 |
|---|---|
| `speech_s` | 字数 / 5.7，不含停顿。 |
| `predicted_cps` | 字数 / 发声秒数，固定为 5.7。 |
| `min_display_s` | 字数 / 6。 |
| `recommended_display_s` | `max(speech_s + 0.25, min_display_s)`。 |
| `headroom_s` | `speech_s - min_display_s`，不含停顿。 |

序号、说话人、原文、字数及上述字段写入 `report.json` 的 `min_display_table`、独立的 `min_display.json` 和 `min_display.csv`，并在 Markdown 中成表展示。`merge_suggestions` 为连续同说话人短句提供合并建议：默认单句不超过 9 字、每组不超过 24 字，两项均可配置为正整数。未标注说话人的句子视为同一旁白角色；说话人变化、长句和无声行会断组。建议包含合并文本、字数、时长和理由，组时长保留原句各自的停顿。绝不自动改稿，人工修改后应重新估时；固定语速无法预测逐句 TTS 的实际波动。

## 视频质检阈值

可在 `video_qc.py` 命令中覆盖以下默认值。例如，横屏视频可使用 `python3 tools/video_qc.py final.mp4 --expected-width 1920 --expected-height 1080 --expected-fps 30 --lang en`。

| 参数 | 默认值 | 判定条件 |
|---|---|---|
| `--expected-width`、`--expected-height` | 1080、1920 | 宽高像素数须完全匹配。 |
| `--expected-fps`、`--fps-tolerance` | 24、1 | 帧率一致通过，有偏差但未超过容差则警告，超过则失败。目标帧率支持 `24000/1001` 等分数。 |
| `--target-lufs`、`--lufs-tolerance`、`--lufs-warn` | −14、1、2.5 | 默认与目标响度相差不超过 1 LU 通过，超过 1 但不超过 2.5 LU 警告，更大则失败。 |
| `--true-peak` | −1 | 真峰值超过此上限（dBTP）则警告。 |
| `--intro-seconds`、`--outro-seconds` | 7、2 | 黑场或静音完整落在片头或片尾豁免区间内时豁免，跨界段整段计入，单位为秒。 |
| `--black-min`、`--black-warn`、`--black-fail` | 0、1、3 | 仅计入超过最短时长的黑场，扣除豁免段后累计超过对应阈值则警告或失败，单位为秒。 |
| `--freeze-min`、`--silence-min` | 4、1.5 | 单段冻结或未豁免静音超过对应秒数则警告。 |

## 整集质检门

```sh
python3 tools/episode_qc_gate.py examples/ep01-final.mp4 --images examples/stills --cover examples/stills/panel-1.png --expect-subtitles --out reports/gate
```

示例视频尺寸小、无音轨、无字幕，预期退出码为 2。检查自己的成片时，质检门会对全片应用[视频质检阈值](#视频质检阈值)，再把以下检查写入 `<文件名主体>-gate` 或 `--out` 下的 `report.md` 和 `report.json`。未提供的可选项标为 SKIP，总评取最严重的结果。

- **音频削波**统计所有声道中绝对值 ≥0.999 的解码 PCM 样本。有削波即警告，占比 ≥0.01%（`--clip-percent`）或任一声道连续削波 ≥10 毫秒（`--clip-ms`）则失败。
- **重复图与画面**检查 `--images` 目录。SHA-256 相同或 64 位 dHash 汉明距离 ≤5 位（`--dup-threshold`）则警告。视频比对跳过相邻采样帧，实际间隔须超过 6 秒（`--dup-min-gap`）。纯色背景和有意回切也可能命中，按 `checks.images.value.pairs` 和 `checks.frames.value.pairs` 的文件名或时间戳复核。
- **字幕烧录**从画面顶部向下取高度的 78% 至 90%（`--subtitle-band 0.78,0.90`）。指定 `--subtitle-timeline captions.ass`（或 `.srt`）后，在每条字幕显示区间中点独立抽帧，`checks.subtitles.value` 标注 `sampling_mode=timeline` 和 `cue_count`；不提供时间轴则均匀选取最多 20 帧，标注 `sampling_mode=uniform`。若至少 0.5% 的像素在 3×3 邻域中灰度极差 ≥80，则疑似有字幕。存在性判断与 `subtitle-strip.jpg` 均使用原始裁图。全部未检出时警告，指定 `--expect-subtitles` 时失败。高对比边缘可能误报。`--subtitle-text lines.txt` 另行提供 UTF-8 预期字幕，每行一条；时间轴不会替代该文本。送入 Tesseract（eng 或 chi_sim）前才进行 3 倍 Lanczos 放大、灰度化、阈值 230 反相二值化和四边 20 像素白色留边，OCR 结果记录 `ocr_preprocess=upscale3x-lanczos+gray+threshold230-invert+pad20`。匹配规则保持不变：忽略大小写、空白和标点后须与任一预期行完全相同。失配则警告，未安装 Tesseract 时跳过 OCR。此检查不能证明同步，也不保证识别准确。
- **封面安全区**要求尺寸与 `--expected-width`、`--expected-height` 一致。对照 `grid-preview.jpg` 的居中 3:4 裁切和 `safe-area.jpg` 的框线，人工确认标题完整。

重复画面检查默认每 2 秒抽一帧（`--frame-interval`），最多 600 帧（`--max-frames`）。均匀抽帧与连续削波统计均从片头开始，范围取片长、`--sample-seconds`、间隔乘帧数上限、一小时中的最小值。时间轴字幕采样不受这些限制，每条均检查，`time_s` 为请求抽帧的中点时间。时间轴无效或某条字幕无法抽取画面时失败，不会静默改为均匀抽帧。

```sh
python3 tools/episode_qc_gate.py final.mp4 --subtitle-timeline captions.ass --subtitle-text lines.txt --expect-subtitles --out reports/gate
```

## 图片缺陷筛查

由审查者离线逐图判断。对同一目录顶层的 PNG、JPEG、WebP 静帧做两轮独立筛查，分别使用空输出目录。完成两轮判读后再看真值或另一轮的结论。

```sh
python3 tools/image_defect_screen.py prepare --source examples/stills --out reports/visual
python3 tools/image_defect_screen.py prepare --source examples/stills --script examples/semantic-input.json --out reports/semantic
```

1. 按从左到右、从上到下的顺序看完每格。`sheets/` 内每张 JPEG 都配有同名 UTF-8 JSON 数组，按格子顺序记录完整文件名。放不下的标签只显示格号。可用 `--cols`、`--rows`、`--width`、`--height` 调整网格。
2. **视觉初筛**默认 4×4，每图只选一个最明显的类型。可选手部畸形 `hands`、脸崩 `face`、肢体畸形 `limbs`、性别年龄明显错位 `age_gender`、主体异常 `subject`、文字乱码 `text` 或构图崩坏 `composition`。正常遮挡、背景虚化或表情僵硬本身不计。
3. **语义对照**默认 10×4，逐格对照剧本原句，结合人物设定和定妆图复核。[剧本数组](examples/semantic-input.json) 每图一条，必填 `file` 和非空 `sentence`，可附 `ep`、`line`、`speaker`、`characters`、`scene`。检查人物身份、年龄或性别错位 `character`，主体缺失或动作相反 `action`，道具场景不符 `prop_scene`，数量关系错位 `count_relation`。对白允许只拍一方，纯视觉瑕疵留给第一轮。
4. 编辑 `reviews/sheet-*.json` 的 `decisions`。没看过的保留 `pending`，通过的填 `ok`，疑点填 `suspect`。有疑点的轮次运行 `zoom` 生成放大表，细节请打开原图确认。实际放大过的图即使通过也将 `enlarged` 改成 true。视觉候选必须放大复核。

```sh
python3 tools/image_defect_screen.py zoom --source examples/stills --script examples/semantic-input.json --out reports/semantic
```

示例两图视觉上均可通过。语义轮先将第二格标疑再放大。复核后把所有疑点改成 `ok` 或 `candidate`。候选须给出一个主类型、0 到 1 的数值置信度和理由。语义理由须完整引用剧本原句并说明画面差异。

```json
{"file":"panel-2.png","status":"candidate","enlarged":true,"type":"count_relation","confidence":0.95,"reason":"剧本写的是 Only one blue light remains. 画面却亮着两盏蓝灯。"}
```

```sh
python3 tools/image_defect_screen.py merge --source examples/stills --out reports/visual
python3 tools/image_defect_screen.py merge --source examples/stills --script examples/semantic-input.json --out reports/semantic --visual reports/visual
```

合并会核验原图哈希、逐表文件名、剧本内容及每图唯一且已完成的判断。每轮生成全量 `reviewed.json`、仅含文件名、类型、置信度与理由的 `candidates.json`，以及 `report.md` 与 `report.json`。指定 `--visual` 还会生成 `union.json`，按文件名去重并按最高置信度降序排列。制表、放大成功或无候选返回 0，有候选待复核返回 1，未完成或输入无效返回 2。

置信度为主观判断。优先复核高分（≥0.85），再看中分（≥0.70 且 <0.85）和低分（<0.70）。网格易漏细节。若有真值，合并时可加 `--truth labels.json`，传入缺陷文件名组成的无重复 JSON 数组。召回率为命中数除以真值缺陷数，精确率为命中数除以候选数。分母为零时写 null。真值不完整可能低估精确率。

## 参考视频分析

分析本地参考视频，不下载媒体，也不调用语音识别服务：

```sh
python3 tools/benchmark_deconstruct.py examples/ep01-final.mp4 --output-dir reports/reference
python3 tools/benchmark_deconstruct.py reference.mp4 --transcript captions.srt --manual manual.json --output-dir reports/reference
```

输出目录默认 `analysis-output`，包含 `report.md`、`report.json` 和 `contact.jpg`，重复运行会替换这些产物，输入文件只读。合成蓝屏样例没有音轨或有意义的切点。自己的视频可附 UTF-8 SRT，或 JSON 数组，如 `[{"start":0,"end":3,"text":"信号突然中断了。"}]`。时间以秒计，须满足 `0 <= start < end <= 视频时长`，重叠字幕会被拒绝。

- **节奏**使用 FFmpeg 场景变化候选切点（`--scene-threshold 0.3`），统计每分钟切点数和停留时长。联系表最多展示 60 个候选切点画面，无切点时展示首帧。
- **语速**按 Unicode 字母和数字计数，分别除以全片时长与字幕覆盖时长；英文按字母而非单词计算。无转写稿时语速不可测。非静音音频占比只是估计，音乐和音效也可能计入。
- **结构与开头元素**使用中英文关键词规则。JSON 分类键固定为 `hook`、`setup`、`foreshadowing`、`escalation`、`conflict`、`cliffhanger`、`other`。占比以全片时长为分母，字幕空档计入 `other`。开头证据来自与前 30 秒相交的字幕条目，不能确定词语在条目内的准确发音时刻。
- **人工数字对照**接受 JSON，如 `{"metrics":{"cut_count":3},"structure_percent":{"conflict":25}}`。25 代表 25%，结构差值以百分点表示；不可测指标不会冒充零。

动态画面可能反复触发候选切点，关键词分类可能漏判或误判。数字仅供参考，不能替代人工分镜分析。切换报告语言不改变词表。分析完成返回 0，输入无效或处理错误返回 2。

## 本地工具离线回归

按白名单运行明确审查过的帮助入口或离线单元测试：

```sh
python3 tools/tool_regression.py --out reports/smoke-example
python3 tools/tool_regression.py --tools-dir ./local-tools --registry registry.json --whitelist whitelist.json --timeout 60 --out reports/smoke
```

默认读取[虚构工具注册表](examples/tool_regression_registry.json)和[虚构白名单](examples/tool_regression_whitelist.json)，只包含三个示例工具，不代表已安装工具库。对应目录不存在时默认报告 SKIP。审查自己的代码后再替换配置。`--tools-dir` 默认为当前目录，每个工具名对应一个子目录；`--registry` 和 `--whitelist` 可独立指定 JSON 路径。`--only example-help,example-tests` 限定选择范围，白名单条目的正数 `timeout` 可覆盖默认每工具超时秒数。

注册表格式为 `{"tools":[{"name":"example-help"}]}`。白名单的 `tools` 对象以同名工具为键。每项须提供非空 `reason`，类型只能是：

- `help`：`"command":["python3","-B","main.py","--help"]`，也可省略 `-B` 或使用 `-h`。
- `test`：`"command":["python3","-B","-m","unittest","test_main"]`，显式指定本地测试模块，可加 `-v` 或 `-q`。
- `skip`：只提供原因，不得带命令。

不会从注册表描述或 README 示例推断执行命令。拒绝 shell 命令、任意 Python 代码、自动发现测试、越界路径及危险操作参数。登记前须审查脚本、导入链与测试夹具：帮助必须在产生副作用前退出，测试仅使用可丢弃的离线数据。运行器不授权发布、发送、花费、联网或修改正式数据的操作。

每项使用当前 Python 解释器的隔离模式执行。审计钩子拦截 socket、子进程和专用临时目录外的写入；测试可在该临时目录生成合成夹具。这是对已审查代码的附加防护，并非操作系统安全沙箱，也不能拦截原生扩展的所有系统调用。需要启动子进程（包括 FFmpeg）的测试不适合此运行器。输入及白名单保持不变，副作用尝试记为 SKIP 并保留证据。

`report.md` 和 `report.json` 写入 `--out`（默认 `reports/tool-regression`）。PASS 表示帮助非空且退出码为 0，或 unittest 报告正数测试数和 OK；FAIL 包括错误、空帮助、测试空跑和超时；SKIP 包括缺失、未审查或被拦截的条目。须查看覆盖情况与 SKIP 原因：退出码 0 只代表没有 FAIL，不代表全部测试过。退出码 1 表示存在失败，2 表示配置或报告错误，3 表示检测到额度提示而停止当前及后续执行。诊断仅保留有限长度的输出尾部，帮助通过不代表业务逻辑正确。

## 交互式壁纸质检门（v0.7）

v0.7 在已发布的八个工具之外新增第九个工具：[壁纸质检门](tools/wallpaper_gate.py)，用于交互式／动态壁纸视频的离线质量检查，详见[发布说明](V07-CANDIDATE.md)。运行仅需 Python 3.10+ 标准库和 PATH 中的 ffmpeg/ffprobe；FFmpeg 须支持 `-fps_mode`。本工具报告与诊断为英文。

```sh
python3 tools/wallpaper_gate.py static.png loop.mp4 --preset example-1080p --out reports/wallpaper
python3 tools/wallpaper_gate.py static.png loop.mp4 --width 1080 --height 1920 --fps 24 --duration 6 --codec h264 --bitrate 2000000 --clock-ratio 0.42 --out reports/wallpaper
```

输入为自行提供的静态 PNG 和视频。[示例预设](examples/wallpaper_presets.json)仅含合成参数，不代表交付标准。可用 `--presets-file presets.json --preset example-1080p` 读取自定义文件，格式如下：

```json
{
  "example-1080p": {
    "width": 1080,
    "height": 1920,
    "fps": 24,
    "duration": 6,
    "codec": "h264",
    "bitrate_min": 1000000,
    "bitrate_max": 3000000
  }
}
```

`--config settings.json` 接受 `{"expected":{"fps":24,"bitrate":2000000},"clock_ratio":0.42}`。期望值逐字段按 CLI > 配置 `expected` > 预设覆盖。配置支持 width、height、fps、duration、codec 和单值 bitrate；区间仅通过预设提供。配置或 CLI 的单值 bitrate 替代预设区间。`--clock-ratio` 覆盖配置，默认 0.42，取值须在 (0, 1]。时长单位为秒，码率为视频流 bits/s，不使用容器总码率。未知字段、非法值和未知预设名均被拒绝。

- **循环接缝：**比较首帧与实际解码末帧的归一化 RGB 平均绝对误差（MAE）。解码直到文件结束；少于两帧判 FAIL。
- **时钟区域洁净度：**检查静态图和每一帧视频顶部指定比例的区域，计算灰度标准差 / 255，以及水平、垂直相邻像素灰度差大于 20 的比例。报告视频最大值和从 0 开始的峰值帧索引；按静态图与视频的最差值评分。
- **视频规格：**宽、高、编码须完全一致。帧率 PASS 容差为 max(0.01, 目标值的 0.1%)，时长为 max(0.05 秒, 一帧时长)，单值码率为目标值的 10%；WARN 延伸至两倍容差。时长依次使用期望帧率、实测帧率、24 fps。码率区间含端点为 PASS；以区间中点为中心，WARN 延伸至两倍半区间宽度。未提供期望值记 WARN；无法取得已要求的实测值记 FAIL。
- **静态图与视频匹配：**比较静态 PNG 和视频首帧的归一化 RGB MAE。

| 指标 | PASS 上限 | WARN 上限 |
|---|---:|---:|
| 循环 RGB MAE | 0.02 | 0.06 |
| 静态图／视频 RGB MAE | 0.04 | 0.12 |
| 时钟区域边缘密度 | 0.03 | 0.10 |
| 时钟区域灰度标准差 / 255 | 0.08 | 0.18 |

上限均含边界，超过 WARN 上限判 FAIL。单项与总评均取最差等级。输入拉伸至 256×256 RGB；PNG 使用 FFmpeg Lanczos，视频使用 FFmpeg 默认缩放器，按编码方向分析，不自动旋转。PNG 丢弃透明通道。灰度按 0.299R + 0.587G + 0.114B 四舍五入计算，顶部裁剪至少两行。这些启发式指标可能忽略细节，不能保证接缝运动连续、时钟可读或适配特定播放器。忽略音频。逐帧处理保持有界图像内存，耗时随视频长度增长。

`--out` 可指定任意可写目录，默认 `reports/wallpaper-gate`。解码诊断临时文件使用系统临时目录，工具安装目录可为只读。重复运行替换 `report.json` 和 `report.md`，其中包含输入路径、期望值、阈值、实测值和错误。输入保持只读，报告不得覆盖输入。缺失依赖或无效媒体使相关检查生成 FAIL 报告。退出码：**0** 为 PASS/WARN，**1** 为存在 FAIL，**2** 为参数、配置或报告写入错误。

## 剧本合规机检（v0.8）

[剧本合规机检](tools/compliance_check.py)仅用 Python 标准库离线扫描 UTF-8 中文剧本（`.txt` 或 `.md`）。[默认词库](tools/lexicon.json)共 118 条，覆盖涉未成年、低俗色情暗示、拜金炫富、暴力血腥与以暴制暴、封建迷信、违法犯罪美化和危险行为模仿风险。可用 `--lexicon custom.json` 完整替换默认词库。

```sh
python3 tools/compliance_check.py examples/compliance_demo.txt --out reports/compliance
```

[合成示例](examples/compliance_demo.txt)写出两份报告后返回 **1**。第 2 行虽是反问，仍命中一条 high。第 3 行劝人别炫富，命中一条 low。机检只报疑似命中，需人工复核，不下违规结论。换一种说法也可能漏检。

按行原样匹配，同一词条每行只计一次，不同词条即使重叠也分别计数。必填的 `--out` 指定输出目录，重复运行会覆盖 `report.md` 和 `report.json`。报告含输入路径、分类与分级计数、行号、原文摘录（每行前 100 个字符）和中文复核依据，请妥善保管。无 high 命中返回 **0**，至少一条 high 命中返回 **1**，参数、文件、编码或词库错误返回 **2**。

## 本地技能静态审计（v0.9 候选版）

[审计工具](tools/audit.py)离线读取本地技能或仓库目录，不执行其中的代码。它按行标记可能的联网外传、读凭证、下载执行、无限循环或长驻、改系统设置行为，并识别许可证。

```sh
python3 tools/audit.py examples/audit/toxic/pipe --out reports/audit/pipe
python3 tools/audit.py examples/audit/clean --out reports/audit/clean
```

第一个合成示例在第 2 行命中一条下载执行高危，第二个示例零命中。两次成功运行均返回 **0**。自动化检查请读取 `report.json` 的 `counts["高"]`。输出目录默认为 `audit-out`，请放在扫描目录外。重复运行会替换 `report.md` 和 `report.json`。报告含文件清单、行号和完整命中行，请妥善保管。静态匹配会误报或漏报，运行代码前仍需人工复核。

## 报告

前八个工具均可用 `--lang zh`（默认）或 `--lang en` 选择报告语言。参考视频分析切换 Markdown 展示语言，离线回归切换报告标题与汇总标签；这两个新工具的诊断信息及机器可读说明文字仍为英文。JSON 键名和输入原文保持不变。剧本体检完成分析后返回 0，即使开头钩子有警告也一样，出错时返回 2。

旁白估时、字幕检查和成片质检用 `--out` 指定分集素材文件夹之外的独立输出目录。旁白估时和字幕检查默认写到 `reports/<工具名>/epNN`，成片质检默认写到 `<文件名主体>-qc`。重复运行会替换 report.md 和 report.json，分别供阅读和程序处理，包含逐镜预测、字幕问题或视频实测值，也可能含本地路径和原文。退出码 0 表示通过，1 表示警告或旁白超时，2 表示失败或输入错误。

测试方法见 [贡献指南](CONTRIBUTING.md)。采用 MIT 许可。
