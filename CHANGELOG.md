# Changelog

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
