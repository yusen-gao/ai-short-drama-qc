# ai-short-drama-qc

[Test workflow](.github/workflows/tests.yml)

[简体中文](README.zh-CN.md)

Six local tools for AI-generated vertical short dramas and motion comics (manhua). Review scripts, estimate narration time, screen stills, check subtitles and inspect the final video and cover before publishing.

Built for and used in a real AI short-drama production pipeline publishing finished episodes; extracted and generalized for public use.

## Quick start

Run from the repository root with Python 3.10+. Script Doctor uses only the standard library. Narration and subtitle checks need ffprobe on PATH. Video QC and the episode gate also need ffmpeg with drawtext. For the gate and image screening, install Pillow with the first command in a virtual environment.

```sh
python3 -m pip install ".[images]"
python3 tools/script_doctor.py examples/script_doctor_demo.txt
python3 tools/narration_estimate.py 2 --base examples --target 5
python3 tools/subtitle_check.py 1 --base examples
python3 tools/video_qc.py --help
python3 tools/episode_qc_gate.py --help
python3 tools/image_defect_screen.py --help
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

## Episode QC gate

```sh
python3 tools/episode_qc_gate.py examples/ep01-final.mp4 --images examples/stills --cover examples/stills/panel-1.png --expect-subtitles --lang en --out reports/gate
```

Expect exit 2 for this small, silent sample with no subtitles. On your export, the gate applies all [video thresholds](#video-thresholds) to the full file. It adds the checks below to `report.md` and `report.json` in `<stem>-gate` or `--out`. Optional inputs are marked SKIP when omitted. The most severe result determines the exit code.

- **Clipping** counts decoded PCM samples with absolute value ≥0.999 across all channels. Any clipping warns. A proportion ≥0.01% (`--clip-percent`) or a continuous run ≥10 ms on any one channel (`--clip-ms`) fails.
- **Repeats** warn on exact SHA-256 matches in `--images` or a 64-bit dHash distance of at most 5 bits (`--dup-threshold`). Video comparisons skip adjacent samples and require a gap over 6 seconds (`--dup-min-gap`). Flat backgrounds and intentional cuts can match. Inspect the filenames and timestamps in `checks.images.value.pairs` and `checks.frames.value.pairs`.
- **Burned-in subtitles** use up to 20 crops from `--subtitle-band 0.78,0.90`, measured from the top. A crop suggests text if at least 0.5% of pixels have a 3×3 grayscale range ≥80. No hits warn, or fail with `--expect-subtitles`. Edges can mimic text. Check `subtitle-strip.jpg`. Optional `--subtitle-text lines.txt` compares OCR against any UTF-8 line with Tesseract (eng or chi_sim), ignoring case, punctuation and spaces. Mismatches warn. Missing Tesseract skips OCR. This cannot verify timing.
- **Cover** dimensions must match `--expected-width` and `--expected-height`. Check the centered 3:4 crop in `grid-preview.jpg` and the outline in `safe-area.jpg` for cut-off text.

The added video checks sample every 2 s (`--frame-interval`) up to 600 frames (`--max-frames`). Both frame sampling and continuous clipping analysis stop at the earliest of the end, `--sample-seconds`, interval × frame cap or one hour.

## Image defect screening

A reviewer makes the decisions offline. Run two independent passes over the same folder of PNG, JPEG or WebP stills. Keep labels and earlier decisions out of view until both reviews are complete. Use a fresh output directory for each pass.

```sh
python3 tools/image_defect_screen.py prepare --source examples/stills --out reports/visual --lang en
python3 tools/image_defect_screen.py prepare --source examples/stills --script examples/semantic-input.json --out reports/semantic --lang en
```

1. Inspect every cell left to right, top to bottom. In `sheets/` each JPEG has a matching UTF-8 JSON array in cell order, including filenames that do not fit the labels. Use `--cols`, `--rows`, `--width` and `--height` to customize the grid.
2. **Visual pass** (4×4) looks for visible defects. Choose one primary type from `hands`, `face`, `limbs`, `age_gender`, `subject`, `text` or `composition`. Allow normal occlusion, background blur and stiff expressions.
3. **Semantic pass** (10×4) compares each image with the full sentence and any character notes or reference portraits. The [script array](examples/semantic-input.json) needs exactly one `file` and nonblank `sentence` per image. Optional `ep`, `line`, `speaker`, `characters` and `scene` travel with the sentence. Check `character` (identity, age or gender), `action` (missing or wrong subject or action), `prop_scene` or `count_relation`. Dialogue can show just one speaker. Leave purely visual flaws to the first pass.
4. Edit `decisions` in each `reviews/sheet-*.json`. Keep unseen cells `pending`, mark clear ones `ok` and doubtful ones `suspect`. Run `zoom` for a pass with suspects. Check fine details in the original. Set `enlarged` to true when inspected up close, even if cleared. Every visual candidate requires this step.

```sh
python3 tools/image_defect_screen.py zoom --source examples/stills --script examples/semantic-input.json --out reports/semantic --lang en
```

For the sample, both images can pass visually. Mark the second semantic cell suspect before zooming. Resolve all suspects to `ok` or `candidate`. A candidate needs one type, numeric confidence from 0 to 1 and a reason. Semantic reasons must quote the exact sentence and describe the discrepancy.

```json
{"file":"panel-2.png","status":"candidate","enlarged":true,"type":"count_relation","confidence":0.95,"reason":"Only one blue light remains. Two are visible."}
```

```sh
python3 tools/image_defect_screen.py merge --source examples/stills --out reports/visual --lang en
python3 tools/image_defect_screen.py merge --source examples/stills --script examples/semantic-input.json --out reports/semantic --visual reports/visual --lang en
```

Merge checks hashes, sheet membership, script contents and complete, unique decisions. Each pass writes `reviewed.json` for every file, `candidates.json` with file, type, confidence and reason, plus `report.md` and `report.json`. Optional `--visual` adds `union.json`, counting each filename once and sorting by its highest score. Exit 0 means successful preparation, zoom or no flags, 1 means candidates need review and 2 means incomplete or invalid input.

Confidence is subjective. Review high scores (≥0.85) first, then medium (0.70 to <0.85) and low (<0.70). A grid can hide small details. To evaluate against known labels, add `--truth labels.json` to merge with a JSON array of unique defective filenames. Recall is hits divided by labeled positives, precision is hits divided by candidates. Undefined ratios are null. Incomplete labels can understate precision.

## Reports

All six tools accept `--lang zh` (default) or `--lang en` for reports. JSON keys and source text stay unchanged. Script Doctor returns 0 after analysis, even for a hook warning, and 2 on error.

For narration, subtitles and video, use `--out` to select a separate directory per run outside episode folders. Defaults are `reports/<tool>/epNN` for timing and `<stem>-qc` for video. Reruns replace report.md and report.json. JSON includes per-shot estimates, subtitle issues or video measurements depending on the tool. Reports can contain script text and local paths. Exit codes are 0 for success, 1 for warnings or over-budget narration and 2 for failure or invalid input.

See [contributing](CONTRIBUTING.md) for tests. MIT licensed.
