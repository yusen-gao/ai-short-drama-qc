# Changelog

## 0.9.0 (2026-12-26) — Candidate / Unreleased

- Add an offline skill auditor with file inventory, license detection and line-level risk findings in Markdown and JSON. Include 22 tests, four synthetic risk examples and a clean example. See the [candidate notes](V09-CANDIDATE.md).
- 新增离线技能静态审计，输出文件清单、许可证识别结果和逐行风险报告。附 22 项测试、四组合成风险样本和一组干净样本。详见[候选版说明](V09-CANDIDATE.md)，尚未发布。

## 0.8.0 (2026-12-26)

- Add an offline script compliance check with 118 Chinese phrases across seven categories. Markdown and JSON reports include line numbers, excerpts, review priorities and regulatory references. Any high hit returns exit code 1 after both reports are written.
- Add a synthetic script, nine regression tests and bilingual usage documentation. See [candidate notes](V08-CANDIDATE.md) for validation results and scope.
- 新增离线剧本合规机检，词库共七类 118 条。Markdown 和 JSON 报告列出行号、摘录、复核优先级和依据。命中 high 时写出报告后返回 1。附合成剧本、九项回归测试和双语说明，详见[候选版说明](V08-CANDIDATE.md)。

## 0.7.0 (2026-12-25)

- Add an offline interactive/live wallpaper gate for loop endpoint MAE, clock-area detail, video specifications including bitrate ranges, and static/first-frame matching. Runtime uses only Python standard library and ffmpeg/ffprobe.
- Add synthetic example presets, CLI/config overrides, JSON/Markdown reports in arbitrary writable directories and system-temp decoder diagnostics.
- Add synthetic regression tests and bilingual usage documentation. See [release notes](V07-CANDIDATE.md) for validation results and scope.

## 0.6.0 (2026-12-23)

- Add ASS/SRT cue-midpoint sampling to the episode gate with timeline/uniform sampling metadata. Preprocess OCR crops with 3× Lanczos upscaling, grayscale, inverted threshold 230 and 20-pixel white padding; preserve original-frame presence detection and existing normalized exact matching.
- Add an optional `measured` narration caliber derived from measured TTS output of the neutral `reference-voice` profile: 5.7 characters/s plus 0.25 s per sentence. Preserve project-specific calibration as the default for episode input.
- Add per-sentence speech speed and minimum/recommended display tables in Markdown, JSON and CSV, plus configurable suggestions to merge consecutive short sentences from the same speaker. Suggestions never edit the input.
- Align Script Doctor's default effective rate to a measured 4.96 characters/s including pauses, retaining explicit overrides. This integrated without a rewrite; no requested capability was excluded.
- Fix gate frame extraction compatibility with FFmpeg versions that removed `-vsync`. Add synthetic regression coverage for the new behavior and preserve all baseline tests.
- Prepare version metadata and bilingual documentation. See [release notes](V06-CANDIDATE.md) for validation results and scope.

## 0.5.0 (2026-12-17)

- Add reference video analysis with candidate cuts, pacing, transcript speech rate and structure, opening elements, contact sheets and optional comparison with manual measurements. Heuristics remain reference only and require manual review.
- Add an allowlist-only offline smoke runner with configurable registry and whitelist paths, per-tool timeouts, guarded help or unit-test execution, and Markdown/JSON PASS/FAIL/SKIP reports. Ship fictional example configuration and synthetic tests, not a production tool registry.

## 0.4.0 (2026-12-16)

- Add an episode QC gate that combines full video checks with per-channel clipping, duplicate stills and sampled frames, burned-in subtitle previews and a centered 3:4 cover guide.
- Add visual and script-based image screening with labeled contact sheets, enlarged review, coverage checks, confidence rankings and optional precision and recall against supplied labels.
- Both tools use the optional Pillow extra and support Chinese and English reports. CI runs synthetic image and video tests.

## 0.3.0 (2026-12-14)

- Add Script Doctor for offline review of Chinese scripts. It flags dialogue, exposition, conflict, turns, active choices, opening hooks, long sentences and repetition, with configurable thresholds and segment summaries.
- Include a synthetic script and examples for Chinese and English Markdown reports and JSON output.

## 0.2.0 (2026-12-13)

- All three tools support English reports and console messages with `--lang en`. Chinese remains the default.
- Video QC accepts custom dimensions, frame rate, audio limits, exemption windows and interval thresholds. The default delivery checks are unchanged.

## 0.1.0

Initial public extraction of narration timing, ASS subtitle checks and final video QC with synthetic fixtures.
