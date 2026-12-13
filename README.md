# ai-short-drama-qc

[![tests](https://github.com/yusen-gao/ai-short-drama-qc/actions/workflows/tests.yml/badge.svg)](https://github.com/yusen-gao/ai-short-drama-qc/actions/workflows/tests.yml)

[简体中文](README.zh-CN.md)

Four local checks for AI-generated vertical short dramas and motion comics (manhua). Review a script, budget narration before text-to-speech (TTS), check subtitles before compositing and inspect the final export before publishing.

Built for and used in a real AI short-drama production pipeline publishing finished episodes; extracted and generalized for public use.

## Quick start

Script Doctor runs offline with just Python 3.10+ and the standard library. For the other checks, install FFmpeg on PATH. Narration and subtitle checks use ffprobe, and video QC also runs ffmpeg. Run from the repository root.

```sh
python3 tools/script_doctor.py examples/script_doctor_demo.txt
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
```

Everything in examples is synthetic. Episode 1 pairs two tones with a three-second blue placeholder for timing tests. Episode 2 has only a script. Expect about 1.38 seconds for episode 2 and PASS for episode 1 subtitles. The tiny silent video will fail delivery checks.

## Script Doctor

Supply a UTF-8 Chinese script with one sentence per line. The tool skips blank lines, Markdown headings (`#`) and metadata bullets (`- `), strips optional numbering and counts the remaining sentences from 1. Leave a space after a numbered period before a digit, as in `1. 3.5米。`, to preserve decimals.

- **Dialogue and exposition** are percentages of sentences. Quotes and speech cues such as `问：` mark dialogue. Other lines with time, place, sequence or quantity cues count as exposition unless they also contain action, emotion, conflict, turn or choice keywords.
- **Conflict, turns and active choices** are hits per 100 sentences. Each sentence counts once per category. The report checks the first 10 sentences for a hook (conflict, turn, suspense or an anomaly), flags runs of at least 30 sentences without conflict or turn keywords and summarizes every 50 sentences.
- **Length and repetition** include a rough duration at 3.19 non-whitespace characters per second, sentences over 45 characters, recurring four-character phrases and repeated two-character openings. Use `--help` for thresholds and other settings.

These heuristics can produce false positives and miss cues. They cannot replace literary judgment. In the demo, sentences 10–40 have no conflict or turn keywords, even as the lights drift toward the reef in sentence 36. Both report languages use Chinese keywords.

Markdown goes to stdout by default. Use `--out` for a Markdown file and `--json` for JSON on stdout. They can be combined.

```sh
python3 tools/script_doctor.py examples/script_doctor_demo.txt --lang en --segment-size 10 --out review.md --json
```

## Prepare a project

The narration and subtitle tools take an episode number and default to the current directory as `--base`. Follow this layout for episode 1, using at least two digits for episodes and three for audio files.

```text
work_ep01/shots.json
work_ep01/subs_ep01.ass
work_ep01/tts/shot_001.mp3
ep01-final.mp4
```

- **Narration** uses a UTF-8 JSON array with unique positive integer shot IDs in `shot`, strings in `narration` and optional planned seconds in `dur_est`. Use `"kind": "title"` for silent cards. Supply at least one voiced shot with a matching MP3 anywhere in the episode set. The tool fits seconds against alphanumeric character count across available pairs, including the requested episode if voiced. It falls back to pooled characters per second when the fit is unsuitable. Use one voice and pace per project. The default target is 140 seconds. Allow extra time for transitions.
- **Subtitles** require shots, ASS, a tts directory and a reference MP4, which can be a rough cut. Set Dialogue Name to `shot1`, `shot2`, etc. Review overlaps, gaps, coverage, speeds above six characters per second and end timing. Absolute differences between combined subtitle display time and MP3 duration above 0.8 s warn and above 1.5 s fail. Duration alone cannot establish lip sync.
- **Video** runs with `python3 tools/video_qc.py final.mp4` on your own export. It checks streams, 1080×1920, 24 fps, −14 LUFS, true peak, black frames, silence and freezes. Black and silent intervals entirely within the first seven or last two seconds are exempt. Inspect the 8×5 contact40.jpg sheet and listen to flagged sections.

## Video thresholds

Override any of these defaults on `video_qc.py`. For example, use `python3 tools/video_qc.py final.mp4 --expected-width 1920 --expected-height 1080 --expected-fps 30 --lang en`.

| Flags | Defaults | Decision |
|---|---|---|
| `--expected-width`, `--expected-height` | 1080, 1920 | Both dimensions must match in pixels. |
| `--expected-fps`, `--fps-tolerance` | 24, 1 | Exact rate passes. Deviations up to the tolerance warn, larger ones fail. Fractions such as `24000/1001` are accepted for the target. |
| `--target-lufs`, `--lufs-tolerance`, `--lufs-warn` | −14, 1, 2.5 | Absolute deviation from the LUFS target passes through 1 LU, warns through 2.5 LU and fails above that by default. |
| `--true-peak` | −1 | Warn above this ceiling in dBTP. |
| `--intro-seconds`, `--outro-seconds` | 7, 2 | Exempt black or silent intervals wholly inside either window. Crossing intervals count in full. |
| `--black-min`, `--black-warn`, `--black-fail` | 0, 1, 3 | Count black intervals longer than the minimum. Warn or fail if their nonexempt total exceeds the corresponding limit in seconds. |
| `--freeze-min`, `--silence-min` | 4, 1.5 | Warn for any freeze or nonexempt silence longer than its limit in seconds. |

## Reports

All four tools accept `--lang zh` (default) or `--lang en` for reports. JSON keys and source text stay unchanged. Script Doctor returns 0 after analysis, even for a hook warning, and 2 on error.

For narration, subtitles and video, use `--out` to select a separate directory per run outside episode folders. Defaults are `reports/<tool>/epNN` for timing and `<stem>-qc` for video. Reruns replace report.md and report.json. JSON includes per-shot estimates, subtitle issues or video measurements depending on the tool. Reports can contain script text and local paths. Exit codes are 0 for success, 1 for warnings or over-budget narration and 2 for failure or invalid input.

See [contributing](CONTRIBUTING.md) for tests. MIT licensed.
