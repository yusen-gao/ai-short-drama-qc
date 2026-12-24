# v0.7.0 Release Notes

## Status

Released as v0.7.0 on 2026-12-25 with maintainer approval. The sections below
record the candidate preparation and validation that preceded publication.

## What is included

- `wallpaper_gate`: standalone offline quality gate for interactive/live wallpaper
  videos with exactly four checks: first/last decoded-frame RGB MAE, clock-area
  detail across the static PNG and every video frame, video specifications
  including bitrate ranges, and static PNG/first-frame RGB MAE.
- Python standard library plus ffmpeg/ffprobe runtime; no private imports or
  Python image dependency. FFmpeg normalizes PNGs with Lanczos; stdlib code
  calculates RGB MAE, grayscale edge density and standard deviation.
- Synthetic `example-1080p` preset, external preset files, config and CLI
  overrides, JSON/Markdown reports in arbitrary writable directories and system
  temporary files for decoder diagnostics. Input overwrite protection is retained.
- Synthetic regression tests and additive English/Chinese documentation. Existing
  tool implementations, tests and version metadata remain unchanged.

## Not included / limitations

- Validation uses synthetic fixtures only; no real-world media is included.
- Endpoint similarity cannot prove continuous motion through a loop boundary.
  Clock-area measurements are detail heuristics, not OCR or readability guarantees.
- Fixed 256×256 stretched analysis can hide small features. FFmpeg PNG scaling
  replaces Pillow normalization, so resampling can differ slightly. Video uses
  encoded orientation; audio is ignored. Runtime grows with decoded frame count.
- Reports and diagnostics for this tool are English. Preset settings are examples,
  not requirements for a particular player or device.

## Validation

- Full suite (2026-12-24): pytest is unavailable (`No module named pytest`).
  Used the v0.6 fallback with bytecode writes disabled:
  `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -q`.
  Result: **226 tests passed**, zero failures or skips (`Ran 226 tests in
  27.610s`, `OK`, exit code 0). The original 194 tests passed independently;
  32 new tests cover the 24 adapted source behaviors plus eight edge cases.
- Focused wallpaper suite: **32 tests passed**, zero skips, in 7.458s. CLI
  integration tests use `-B -S` to verify operation without site packages.
  Fixtures and output directories are created under system temp.
- Privacy scan: case-insensitive search for all seven requested terms across the
  working tree, including hidden/ignored files and binary content, excluding
  `.git`. **Zero hits in all seven added/changed files.** The only whole-tree
  matches are local checkout paths in 18 pre-existing ignored bytecode files
  under `tools/__pycache__/` and `tests/__pycache__/`; these were left untouched.
- Synthetic acceptance: FFmpeg generated a silent two-second 64×64, 24 fps H.264
  loop with a white box appearing below the clock area during the middle of the
  clip. Its first frame supplied the PNG. Ran with site packages disabled and
  explicit matching specifications (stream bitrate measured by ffprobe).
  **All four checks PASS**, overall PASS, exit 0; 48 frames decoded, loop RGB
  MAE 0 and static/first-frame MAE 0. Reports were generated outside the repo at
  `/tmp/wallpaper-v07-acceptance/reports/report.json` and `report.md`.
- `git diff --check` passes. Changes to existing tracked files are additive
  documentation only; existing tools, tests, v0.6 notes and version metadata
  are unchanged. No network, paid API, credentials or publication was needed.
