# ai-short-drama-qc

[Test workflow](.github/workflows/tests.yml)

[简体中文](README.zh-CN.md)

Eleven local tools for AI-generated vertical short dramas and motion comics (manhua). Review scripts, flag phrases for compliance review, estimate narration time, screen stills, check subtitles, inspect the final video and cover, analyze reference videos, audit local skills, smoke-test reviewed local tools and quality-check interactive wallpapers.

Version 0.9.0 is an [unreleased candidate](V09-CANDIDATE.md). The latest release is 0.8.0 (2026-12-26).

Built for and used in a real AI short-drama production pipeline publishing finished episodes; extracted and generalized for public use.

## Quick start

Run from the repository root with Python 3.10+. Script Doctor, the compliance check, the skill auditor, measured narration estimates and the smoke runner use only the standard library. Automatic narration calibration and subtitle checks need ffprobe on PATH. Video QC and the episode gate also need ffmpeg with drawtext. Reference analysis needs ffmpeg/ffprobe. For the gate, image screening and reference analysis, install Pillow with the first command in a virtual environment. The smoke runner requires Linux/POSIX process groups and signals.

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

Everything in examples is synthetic. Episode 1 pairs two tones with a three-second blue placeholder for timing tests. Episode 2 has only a script. Expect about 1.38 seconds for episode 2 and PASS for episode 1 subtitles. The tiny silent video will fail delivery checks.

## Script Doctor

Supply a UTF-8 Chinese script with one sentence per line. The tool skips blank lines, Markdown headings (`#`) and metadata bullets (`- `), strips optional numbering and counts the remaining sentences from 1. Leave a space after a numbered period before a digit, as in `1. 3.5米。`, to preserve decimals.

- **Dialogue and exposition** are percentages of sentences. Quotes and speech cues such as `问：` mark dialogue. Other lines with time, place, sequence or quantity cues count as exposition unless they also contain action, emotion, conflict, turn or choice keywords.
- **Conflict, turns and active choices** are hits per 100 sentences. Each sentence counts once per category. The report checks the first 10 sentences for a hook (conflict, turn, suspense or an anomaly), flags runs of at least 30 sentences without conflict or turn keywords and summarizes every 50 sentences.
- **Length and repetition** include a rough duration at a measured effective rate of 4.96 non-whitespace characters per second, sentences over 45 characters, recurring four-character phrases and repeated two-character openings. This rate includes sentence pauses; punctuation still counts and no additional pause is added. Override it with `--chars-per-second`. Use `--help` for thresholds and other settings.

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

- **Narration** uses a UTF-8 JSON array with unique positive integer shot IDs in `shot`, strings in `narration` and optional planned seconds in `dur_est`. Use `"kind": "title"` for silent cards and optional `speaker` strings for merge suggestions. The default `--caliber auto` needs at least one voiced shot with a matching MP3 anywhere in the episode set. It fits seconds against alphanumeric character count across available pairs, including the requested episode if voiced, and falls back to pooled characters per second when the fit is unsuitable. Use one voice and pace per project. The optional measured caliber below needs no media. The default target is 140 seconds. Allow extra time for transitions.
- **Subtitles** require shots, ASS, a tts directory and a reference MP4, which can be a rough cut. Set Dialogue Name to `shot1`, `shot2`, etc. Review overlaps, gaps, coverage, speeds above six characters per second and end timing. Absolute differences between combined subtitle display time and MP3 duration above 0.8 s warn and above 1.5 s fail. Duration alone cannot establish lip sync.
- **Video** runs with `python3 tools/video_qc.py final.mp4` on your own export. It checks streams, 1080×1920, 24 fps, −14 LUFS, true peak, black frames, silence and freezes. Black and silent intervals entirely within the first seven or last two seconds are exempt. Inspect the 8×5 contact40.jpg sheet and listen to flagged sections.

## Measured narration and subtitle display planning

Use `--caliber measured` for 5.7 characters/s plus a 0.25 s pause per sentence, derived from measured TTS output of one voice profile anonymized as `reference-voice`. This is a planning preset, not a guarantee for other voices or individual sentences. It does not probe media or require ffprobe. Episode JSON treats each narration row as one sentence. For a plain UTF-8 script, use one sentence per line with optional numbering and `【speaker】` tags; `--script-file` requires the measured caliber. Headings and metadata bullets are skipped, and the next `## ` heading after body text ends the script. The episode number remains required as the report label.

```sh
python3 tools/narration_estimate.py 2 --base examples --caliber measured --out reports/measured --lang en
python3 tools/narration_estimate.py 1 --script-file script.txt --caliber measured --merge-short-threshold 9 --merge-max-chars 24 --out reports/script-timing --lang en
```

Measured counts include punctuation and exclude whitespace and speaker tags; silent title cards and unvoiced rows are excluded. Keep one sentence per row or line: punctuation does not split a row automatically. Automatic calibration retains its existing alphanumeric counting. Every successful report also includes a separate measured display table, even when the episode total uses automatic calibration.

| Table field | Meaning |
|---|---|
| `speech_s` | Character count / 5.7, excluding pauses. |
| `predicted_cps` | Character count / speech time, fixed at 5.7. |
| `min_display_s` | Character count / 6. |
| `recommended_display_s` | `max(speech_s + 0.25, min_display_s)`. |
| `headroom_s` | `speech_s - min_display_s`, excluding pauses. |

Find sentence indices, speakers, text and counts alongside these fields in `report.json` under `min_display_table`, standalone `min_display.json` and `min_display.csv`, and the Markdown table. `merge_suggestions` groups consecutive same-speaker sentences of at most 9 characters, capped at 24 combined characters by default; both limits are configurable positive integers. Untagged rows share the narrator role. Speaker changes, long sentences and silent rows break groups. Suggestions contain combined text, timing, counts and reasons; group timing retains the original sentence pauses. Inputs are never edited. Review a suggestion manually and estimate again after rewriting; a fixed rate cannot predict actual TTS speed variation.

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
- **Burned-in subtitles** crop `--subtitle-band 0.78,0.90`, measured from the top. With `--subtitle-timeline captions.ass` (or `.srt`), the gate independently samples every cue midpoint and reports `sampling_mode=timeline` and `cue_count` in `checks.subtitles.value`. Without a timeline it selects up to 20 uniform samples and reports `sampling_mode=uniform`. A crop suggests text if at least 0.5% of pixels have a 3×3 grayscale range ≥80. Presence detection and `subtitle-strip.jpg` use the original crops. No hits warn, or fail with `--expect-subtitles`. Edges can mimic text. Optional `--subtitle-text lines.txt` supplies the separate UTF-8 comparison lines for Tesseract (eng or chi_sim); a timeline does not supply expected OCR text. OCR alone receives 3× Lanczos upscaling, grayscale, inverted threshold 230 and 20 pixels of white padding on each side. Its result records `ocr_preprocess=upscale3x-lanczos+gray+threshold230-invert+pad20`. Matching still requires equality with any normalized expected line, ignoring case, punctuation and spaces. Mismatches warn; missing Tesseract skips OCR. This cannot establish synchronization or guarantee recognition.
- **Cover** dimensions must match `--expected-width` and `--expected-height`. Check the centered 3:4 crop in `grid-preview.jpg` and the outline in `safe-area.jpg` for cut-off text.

Repeated-frame checks sample every 2 s (`--frame-interval`) up to 600 frames (`--max-frames`). Uniform sampling and continuous clipping analysis stop at the earliest of the end, `--sample-seconds`, interval × frame cap or one hour. Timeline subtitle sampling checks every cue independently of these limits; its `time_s` is the requested midpoint. Invalid timelines or cues with no extractable frame fail instead of silently falling back to uniform sampling.

```sh
python3 tools/episode_qc_gate.py final.mp4 --subtitle-timeline captions.ass --subtitle-text lines.txt --expect-subtitles --out reports/gate --lang en
```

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

## Reference video analysis

Analyze a local reference clip without downloading media or calling speech recognition services:

```sh
python3 tools/benchmark_deconstruct.py examples/ep01-final.mp4 --output-dir reports/reference --lang en
python3 tools/benchmark_deconstruct.py reference.mp4 --transcript captions.srt --manual manual.json --output-dir reports/reference --lang en
```

The output directory (default `analysis-output`) contains `report.md`, `report.json` and `contact.jpg`. Reruns replace these artifacts; input files remain read-only. The synthetic blue sample has no audio or meaningful cuts. For your own clip, provide UTF-8 SRT or a JSON array such as `[{"start":0,"end":3,"text":"The signal suddenly stopped."}]`. Times are seconds and must satisfy `0 <= start < end <= video duration`; overlapping entries are rejected.

- **Pacing** uses FFmpeg scene-change candidates (`--scene-threshold 0.3`), cuts per minute and dwell-time statistics. The contact sheet shows up to 60 candidate frames, or the first frame when none are found.
- **Speech rate** counts Unicode letters and digits per minute of video and per minute covered by transcript entries; English is counted by letters, not words. Without a transcript, speech rate is unavailable. Non-silent audio is only an estimate and may include music and effects.
- **Structure and opening elements** use English and Chinese keyword rules. Stable JSON categories are `hook`, `setup`, `foreshadowing`, `escalation`, `conflict`, `cliffhanger` and `other`. Percentages use the whole video duration, including uncovered gaps as `other`. Opening evidence comes from transcript entries intersecting the first 30 seconds; it cannot locate a word precisely within an entry.
- **Manual comparison** accepts JSON such as `{"metrics":{"cut_count":3},"structure_percent":{"conflict":25}}`. Percentages use 25 for 25%; structure differences are percentage points. Unavailable measurements stay unavailable.

Dynamic scenes can repeatedly trigger candidate cuts, and keyword classification can miss or misread story structure. These numbers are reference only, not a substitute for manual shot analysis. Neither report language changes the keyword rules. Analysis returns 0 on completion and 2 for invalid input or processing errors.

## Offline tool regression

Run only explicitly reviewed help entries or offline unit tests from an allowlist:

```sh
python3 tools/tool_regression.py --lang en --out reports/smoke-example
python3 tools/tool_regression.py --tools-dir ./local-tools --registry registry.json --whitelist whitelist.json --timeout 60 --out reports/smoke --lang en
```

The defaults use [a fictional registry](examples/tool_regression_registry.json) and [a fictional whitelist](examples/tool_regression_whitelist.json). They describe three example tools, not an installed library; the default run reports SKIP when the corresponding directories are absent. Replace these configurations after reviewing your own code. `--tools-dir` defaults to the current directory; each registry name maps to a child directory. `--registry` and `--whitelist` accept independent JSON paths. `--only example-help,example-tests` restricts the selection, and a whitelist entry's positive `timeout` overrides the default per-tool limit.

Registry entries use `{"tools":[{"name":"example-help"}]}`. Whitelist entries live under a `tools` object keyed by the same names. Each requires a nonblank `reason` and one of these types:

- `help`: `"command":["python3","-B","main.py","--help"]` (also accepts omitted `-B` or `-h`).
- `test`: `"command":["python3","-B","-m","unittest","test_main"]`, with explicit local test modules and optional `-v` or `-q`.
- `skip`: a reason and no command.

Commands are never inferred from registry descriptions or README examples. Shell commands, arbitrary Python snippets, automatic test discovery, escaping paths and dangerous operation arguments are rejected. Review the script, imports and fixtures before allowlisting: help must exit before side effects, and tests must use disposable offline data. The runner never authorizes publishing, sending, spending, networking or changes to real data.

The current Python interpreter runs each entry in isolation. An audit hook blocks sockets, child processes and writes outside a dedicated temporary directory; tests may write synthetic fixtures there. This is additional protection for reviewed code, not an operating-system security sandbox, and cannot contain every native-extension system call. Tests needing subprocesses, including FFmpeg, are unsuitable for this runner. Inputs and the whitelist remain unchanged; safety attempts produce SKIP with evidence in the report.

`report.md` and `report.json` go to `--out` (default `reports/tool-regression`). PASS means a nonempty help entry exited 0, or unittest reported a positive test count and OK. FAIL covers errors, empty output/tests and timeouts; SKIP includes absent, unreviewed or blocked entries. Read coverage and SKIP reasons: exit 0 means no FAIL, not that everything was tested. Exit 1 means failures, 2 means configuration/report errors, and 3 means a usage-limit message stopped this and subsequent checks. Output retains bounded diagnostic tails; help success does not prove business logic works.

## Interactive wallpaper gate (v0.7)

Version 0.7 adds a ninth tool alongside the released v0.6 set: the [wallpaper gate](tools/wallpaper_gate.py), an offline quality gate for interactive/live wallpaper videos; see [release notes](V07-CANDIDATE.md). It needs only Python 3.10+ standard library and ffmpeg/ffprobe on PATH, with FFmpeg support for `-fps_mode`. Its reports and diagnostics are in English.

```sh
python3 tools/wallpaper_gate.py static.png loop.mp4 --preset example-1080p --out reports/wallpaper
python3 tools/wallpaper_gate.py static.png loop.mp4 --width 1080 --height 1920 --fps 24 --duration 6 --codec h264 --bitrate 2000000 --clock-ratio 0.42 --out reports/wallpaper
```

Supply your own static PNG and video. The [example preset file](examples/wallpaper_presets.json) contains only synthetic settings, not delivery requirements. Use `--presets-file presets.json --preset example-1080p` to load another file with this format:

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

Optional `--config settings.json` accepts `{"expected":{"fps":24,"bitrate":2000000},"clock_ratio":0.42}`. Expectation priority is CLI > config `expected` > preset, field by field. Config supports width, height, fps, duration, codec and a single bitrate; ranges come from presets. A single config/CLI bitrate replaces the preset range. `--clock-ratio` overrides config, defaults to 0.42 and must be in (0, 1]. Duration is seconds; bitrate is video-stream bits/s, never total container bitrate. Unknown fields, invalid values and unknown preset names are rejected.

- **Loop seamlessness:** normalized RGB mean absolute error (MAE) between the first and actual last decoded frames. Decode to EOF; fewer than two frames fails.
- **Clock area cleanliness:** inspect the top fraction of the static PNG and every video frame. Measure grayscale standard deviation / 255 and the fraction of horizontal/vertical neighboring pixels differing by more than 20 gray levels. Report video maxima and zero-based peak frame indices; grade the worst static/video values.
- **Video specs:** width, height and codec must match exactly. Numeric PASS tolerances are max(0.01, 0.1% of target) for fps, max(0.05 s, one frame) for duration, and 10% for a single bitrate; WARN extends to twice each tolerance. Duration uses expected fps, else measured fps, else 24. A bitrate range passes inclusively; WARN extends to twice the half-range from its midpoint. Missing expectations WARN; unavailable expected measurements FAIL.
- **Static/video match:** normalized RGB MAE between the static PNG and first video frame.

| Metric | PASS maximum | WARN maximum |
|---|---:|---:|
| Loop RGB MAE | 0.02 | 0.06 |
| Static/video RGB MAE | 0.04 | 0.12 |
| Clock edge density | 0.03 | 0.10 |
| Clock grayscale standard deviation / 255 | 0.08 | 0.18 |

Boundaries are inclusive; higher values FAIL. Each check and the overall grade use the worst component. Analysis stretches inputs to 256×256 RGB: FFmpeg Lanczos for the PNG and FFmpeg's default scaler for video, with encoded orientation and no autorotation. PNG alpha is discarded. Grayscale uses rounded 0.299R + 0.587G + 0.114B; the top crop has at least two rows. These heuristics can hide small details and do not guarantee smooth motion across the loop boundary, clock readability or compatibility with any particular player. Audio is ignored. Frames are streamed with bounded image memory; runtime grows with video length.

`--out` accepts any writable directory (default `reports/wallpaper-gate`). Temporary decoder diagnostics use system temp, so the installation directory can be read-only. Reruns replace `report.json` and `report.md`; reports include input paths, expectations, thresholds, metrics and errors. Inputs are read-only and report targets cannot overwrite them. Missing dependencies or invalid media produce FAIL reports for affected checks. Exit codes: **0** PASS/WARN, **1** any FAIL, **2** invalid arguments/configuration or output errors.

## Script compliance check (v0.8)

The [compliance check](tools/compliance_check.py) scans UTF-8 Chinese scripts (`.txt` or `.md`) offline using only the Python standard library. Its [118 phrases](tools/lexicon.json) cover minors, sexual innuendo, wealth worship, violence, superstition, crime and dangerous imitation. Use `--lexicon custom.json` to replace the default list.

```sh
python3 tools/compliance_check.py examples/compliance_demo.txt --out reports/compliance
```

The [synthetic example](examples/compliance_demo.txt) exits **1** after writing both reports. Line 2 asks a question but still matches a high-priority phrase. Line 3 discourages showing off wealth and matches a low-priority phrase. Check each match in context. Literal matching can miss other wording.

Each phrase counts once per line, even if repeated. Distinct overlapping phrases count separately. The tool writes or replaces `report.md` and `report.json` in the required `--out` directory. Reports include the input path, counts by category and priority, line numbers, excerpts (first 100 characters) and a Chinese review note citing the basis for each hit. Keep reports private. Exit **0** means no high hits, **1** means at least one high hit and **2** indicates an argument, file, encoding or lexicon error.

## Local skill auditor (v0.9 candidate)

The [auditor](tools/audit.py) reads a local skill or repository directory offline without running its code. It flags possible uploads, credential reads, downloaded code execution, persistent loops and system changes. It also checks for a license.

```sh
python3 tools/audit.py examples/audit/toxic/pipe --out reports/audit/pipe
python3 tools/audit.py examples/audit/clean --out reports/audit/clean
```

The first synthetic example flags one high-risk download pipeline on line 2. The second has no findings. Both successful runs exit **0**. For automation, read `counts["高"]` in `report.json`. Keep the output directory (default `audit-out`) outside the scanned tree. Reruns replace `report.md` and `report.json`. Keep reports private because they include the file inventory, line numbers and full matching lines. Review the code before running it. Static matches can miss risks or flag harmless text.

## Reports

The first eight tools accept `--lang zh` (default) or `--lang en` for reports. Reference analysis localizes Markdown presentation; the smoke runner localizes report headings and summary labels. Their diagnostic messages and machine-readable explanatory text remain English. JSON keys and source text stay unchanged. Script Doctor returns 0 after analysis, even for a hook warning, and 2 on error.

For narration, subtitles and video, use `--out` to select a separate directory per run outside episode folders. Defaults are `reports/<tool>/epNN` for timing and `<stem>-qc` for video. Reruns replace report.md and report.json. JSON includes per-shot estimates, subtitle issues or video measurements depending on the tool. Reports can contain script text and local paths. Exit codes are 0 for success, 1 for warnings or over-budget narration and 2 for failure or invalid input.

See [contributing](CONTRIBUTING.md) for tests. MIT licensed.
