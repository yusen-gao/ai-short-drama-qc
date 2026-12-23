# v0.6.0 Release Notes

## Status

Released as v0.6.0 on 2026-12-23 with maintainer approval. The sections below
record the candidate preparation and validation that preceded publication.

## What is included

- `episode_qc_gate`: ASS/SRT cue-midpoint sampling with `--subtitle-timeline`,
  including timeline/uniform sampling metadata. OCR crop preprocessing uses 3×
  Lanczos upscaling, grayscale, inverted threshold 230, and 20-pixel white padding.
  Original-frame presence detection and existing normalized exact matching are
  unchanged.
- `narration_estimate`: optional `measured` caliber derived from measured TTS output
  of the neutral `reference-voice` profile: 5.7 characters/s plus 0.25 s per sentence.
  Project-specific calibration remains the default for episode input. Per-sentence
  speech-speed and minimum/recommended display tables are available in Markdown,
  JSON, and CSV. Configurable merge suggestions cover consecutive short sentences
  from the same speaker; suggestions never edit the input.
- `script_doctor`: default effective rate aligned to the measured 4.96 characters/s
  including pauses, with explicit overrides retained.
- Gate frame extraction compatibility with FFmpeg versions that removed `-vsync`.
- Version metadata and bilingual documentation prepared locally, with synthetic
  regression coverage for the new behavior and all baseline tests preserved.

## Not included / limitations

- Ported tools are validated on synthetic fixtures only in this repository. They
  have not been validated against real-world benchmark videos or a production tool
  library.
- OCR matching remains sensitive to subtitle-band background texture.
- Merge suggestions are advisory and do not rewrite scripts.
- No capability from the porting list was excluded; `script_doctor` integrated
  without a rewrite.

## Validation

- Full test suite (2026-12-23): `python3 -m pytest tests/ -q` was unavailable
  (`No module named pytest`), so the permitted fallback
  `python3 -m unittest discover -s tests -q` was run. Result: **194 tests passed**
  (`Ran 194 tests in 12.332s`, `OK`, exit code 0). The 194-test baseline is preserved.
- Privacy self-check (2026-12-23): **zero hits for all 17 specified terms** across
  the candidate delivery tree after removal of both brief files, excluding only
  `.git`. Each term was checked separately with ripgrep using fixed-string matching,
  including hidden and ignored files and treating binary files as text.
  The initial scan found expected matches in the briefs and local paths embedded
  in generated Python bytecode caches. Those caches were moved outside the
  repository before the final scan; the remaining pre-deletion matches were
  confined to the two briefs. The same scan was repeated after their removal.
- All Python source files in `tools/` and `tests/` were verified byte-for-byte
  unchanged during this documentation close-out.
