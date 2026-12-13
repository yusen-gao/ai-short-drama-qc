# ai-short-drama-qc

[English](README.md)

面向 AI 竖屏短剧和动态漫的本地质检工具。合成旁白前估时，合成画面前核对字幕，发布前检查成片。

本工具为实际发布成片的 AI 短剧制作流程开发并投入使用，现提取并通用化，供公众使用。

Built for and used in a real AI short-drama production pipeline publishing finished episodes; extracted and generalized for public use.

## 快速开始

需要 Python 3.10+ 标准库。请将 FFmpeg 加入 PATH，前两个工具调用 ffprobe，成片质检还需要 ffmpeg。在仓库根目录运行以下命令。

```sh
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
```

样例全部为合成数据。第一集用两段纯音和三秒蓝屏模拟时长，第二集只有脚本。第二集预计约 1.38 秒，第一集字幕应通过。蓝屏视频尺寸小且没有音轨，无法通过成片质检。

## 准备素材

前两个工具接收集数，--base 默认为当前目录。集数至少两位，配音镜号至少三位。以第一集为例。

```text
work_ep01/shots.json
work_ep01/subs_ep01.ass
work_ep01/tts/shot_001.mp3
ep01-final.mp4
```

- **旁白估时**读取 UTF-8 JSON 数组。每项包含唯一正整数 shot 和字符串 narration，可用 dur_est 指定计划秒数，用 `"kind": "title"` 标注无声标题卡。至少提供一条可与脚本配对的 MP3。工具用各集可配对的字母、汉字及数字计数和配音时长做线性回归，拟合不合适时用总字数除以总秒数。已有配音的目标集也参与校准。请保持音色和语速一致。默认目标为 140 秒，转场需另留时间。
- **字幕检查**需要分镜、ASS、tts 目录和参考 MP4，可使用粗剪版。Dialogue 的 Name 填 shot1、shot2 等。检查重叠、空档、分镜覆盖、每秒超过六字的字幕及片尾时差。逐镜字幕显示区间并集时长与配音时长相差超过 0.8 秒警告，超过 1.5 秒失败。时长一致仍需人工检查口型同步。
- **成片质检**对自己的导出文件运行 `python3 tools/video_qc.py final.mp4`。检查音视频流、1080×1920、24 fps、−14 LUFS、真峰值、黑场、静音和冻结。完全落在开头七秒或结尾两秒的黑场和静音豁免。请查看 8×5 的 contact40.jpg 并回听异常段。其他语言或规格可能需要调整固定阈值。

## 报告与计划

用 --out 指定分集素材文件夹之外的独立输出目录。前两个工具默认写到 `reports/<工具名>/epNN`，成片质检默认写到 `<文件名主体>-qc`。重复运行会替换 report.md 和 report.json，分别供阅读和程序处理，包含逐镜预测、字幕问题或视频实测值，也可能含本地路径和原文。退出码 0 表示通过，1 表示警告或旁白超时，2 表示失败或输入错误。

计划支持自定义视频阈值和英文报告。测试方法见 [贡献指南](CONTRIBUTING.md)。采用 MIT 许可。
