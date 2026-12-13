# ai-short-drama-qc

[![tests](https://github.com/yusen-gao/ai-short-drama-qc/actions/workflows/tests.yml/badge.svg)](https://github.com/yusen-gao/ai-short-drama-qc/actions/workflows/tests.yml)

[English](README.md)

面向 AI 竖屏短剧和动态漫的四个本地质检工具。先做剧本体检，合成旁白前估时，合成画面前核对字幕，发布前检查成片。

本工具为实际发布成片的 AI 短剧制作流程开发并投入使用，现提取并通用化，供公众使用。

## 快速开始

剧本体检只需 Python 3.10+ 标准库，可离线运行。使用其他工具时，请将 FFmpeg 加入 PATH。旁白估时和字幕检查调用 ffprobe，成片质检还需要 ffmpeg。在仓库根目录运行以下命令。

```sh
python3 tools/script_doctor.py examples/script_doctor_demo.txt
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
```

样例全部为合成数据。第一集用两段纯音和三秒蓝屏模拟时长，第二集只有脚本。第二集预计约 1.38 秒，第一集字幕应通过。蓝屏视频尺寸小且没有音轨，无法通过成片质检。

## 剧本体检（Script Doctor）

用 UTF-8 保存中文剧本，一句一行。工具会跳过空行、Markdown 标题（`#`）和元信息列表项（`- `），剥离可选编号，再按正文顺序从 1 开始计数。若正文以数字开头，请在编号的句点后留一个空格，如 `1. 3.5米。`，以便区分编号和小数。

- **对白和说明书式旁白**按句数计算占比。引号或“问：”等引语标记用于识别对白。其余句子若含时间、地点、流程或数量线索，且未命中动作、情绪、冲突、转折或选择词，则计为说明书式旁白。
- **冲突、转折和主动选择**按每 100 句的命中句数计算，同一句在每类中最多计一次。默认检查前 10 句是否有开头钩子（冲突、转折、悬念或反常词），标记连续至少 30 句未命中冲突或转折词的段落，每 50 句做一次小结。
- **长度和重复**包括按每秒 3.19 个非空白字符粗估的时长、超过 45 字的长句、重复的四字短语和相同的句首两字。用 `--help` 查看可调阈值及其他参数。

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

- **旁白估时**读取 UTF-8 JSON 数组。每项包含唯一正整数 shot 和字符串 narration，可用 dur_est 指定计划秒数，用 `"kind": "title"` 标注无声标题卡。至少提供一条可与脚本配对的 MP3。工具用各集可配对的字母、汉字及数字计数和配音时长做线性回归，拟合不合适时用总字数除以总秒数。已有配音的目标集也参与校准。请保持音色和语速一致。默认目标为 140 秒，转场需另留时间。
- **字幕检查**需要分镜、ASS、tts 目录和参考 MP4，可使用粗剪版。Dialogue 的 Name 填 shot1、shot2 等。检查重叠、空档、分镜覆盖、每秒超过六字的字幕及片尾时差。逐镜字幕显示区间并集时长与配音时长相差超过 0.8 秒警告，超过 1.5 秒失败。时长一致仍需人工检查口型同步。
- **成片质检**对自己的导出文件运行 `python3 tools/video_qc.py final.mp4`。检查音视频流、1080×1920、24 fps、−14 LUFS、真峰值、黑场、静音和冻结。完全落在开头七秒或结尾两秒的黑场和静音豁免。请查看 8×5 的 contact40.jpg 并回听异常段。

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

## 报告

四个工具均可用 `--lang zh`（默认）或 `--lang en` 选择报告语言。JSON 键名和输入原文保持不变。剧本体检完成分析后返回 0，即使开头钩子有警告也一样，出错时返回 2。

旁白估时、字幕检查和成片质检用 `--out` 指定分集素材文件夹之外的独立输出目录。旁白估时和字幕检查默认写到 `reports/<工具名>/epNN`，成片质检默认写到 `<文件名主体>-qc`。重复运行会替换 report.md 和 report.json，分别供阅读和程序处理，包含逐镜预测、字幕问题或视频实测值，也可能含本地路径和原文。退出码 0 表示通过，1 表示警告或旁白超时，2 表示失败或输入错误。

测试方法见 [贡献指南](CONTRIBUTING.md)。采用 MIT 许可。
