# ai-short-drama-qc

[简体中文](README.zh-CN.md)

Three local checks for AI-generated vertical short dramas and motion comics (manhua). Budget narration before text-to-speech (TTS), check subtitles before compositing and inspect the final export before publishing.

Built for and used in a real AI short-drama production pipeline publishing finished episodes; extracted and generalized for public use.

## Quick start

Use Python 3.10+ with the standard library. Install FFmpeg with ffprobe on PATH. Both timing tools use ffprobe, and video QC also runs ffmpeg. Run from the repository root.

```sh
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
```

Everything in examples is synthetic. Episode 1 pairs two tones with a three-second blue placeholder for timing tests. Episode 2 has only a script. Expect about 1.38 seconds for episode 2 and PASS for episode 1 subtitles. The tiny silent video will fail delivery checks.

## Prepare a project

Both timing tools take an episode number and default to the current directory as --base. Follow this layout for episode 1, using at least two digits for episodes and three for audio files.

```text
work_ep01/shots.json
work_ep01/subs_ep01.ass
work_ep01/tts/shot_001.mp3
ep01-final.mp4
```

- **Narration** uses a UTF-8 JSON array with unique positive integer shot IDs in `shot`, strings in `narration` and optional planned seconds in `dur_est`. Use `"kind": "title"` for silent cards. Supply at least one voiced shot with a matching MP3 anywhere in the episode set. The tool fits seconds against alphanumeric character count across available pairs, including the requested episode if voiced. It falls back to pooled characters per second when the fit is unsuitable. Use one voice and pace per project. The default target is 140 seconds. Allow extra time for transitions.
- **Subtitles** require shots, ASS, a tts directory and a reference MP4, which can be a rough cut. Set Dialogue Name to `shot1`, `shot2`, etc. Review overlaps, gaps, coverage, speeds above six characters per second and end timing. Absolute differences between combined subtitle display time and MP3 duration above 0.8 s warn and above 1.5 s fail. Duration alone cannot establish lip sync.
- **Video** runs with `python3 tools/video_qc.py final.mp4` on your own export. It checks streams, 1080×1920, 24 fps, −14 LUFS, true peak, black frames, silence and freezes. Black and silent intervals entirely within the first seven or last two seconds are exempt. Inspect the 8×5 contact40.jpg sheet and listen to flagged sections. Fixed thresholds may need adjustment for other formats or languages.

## Reports

Use --out to select a separate directory per run outside episode folders. Defaults are `reports/<tool>/epNN` for timing and `<stem>-qc` for video. Reruns replace report.md and report.json. Human-readable details are in Chinese. JSON includes per-shot estimates, subtitle issues or video measurements depending on the tool. Reports can contain script text and local paths. Exit codes are 0 for success, 1 for warnings or over-budget narration and 2 for failure or invalid input.

## Roadmap

Add configurable video thresholds and English report text. See [contributing](CONTRIBUTING.md) for tests. MIT licensed.
