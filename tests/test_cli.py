"""Regression tests for delivery thresholds and report language."""

from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import narration_estimate, subtitle_check, video_qc as video


class ThresholdTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(vars(video.parse_args(["clip.mp4"])), dict(
            mp4=Path("clip.mp4"), out=None, lang="zh",
            expected_width=1080, expected_height=1920, expected_fps=24,
            fps_tolerance=1, target_lufs=-14, lufs_tolerance=1, lufs_warn=2.5,
            true_peak=-1, intro_seconds=7, outro_seconds=2,
            black_min=0, black_warn=1, black_fail=3, freeze_min=4, silence_min=1.5))

    def test_invalid_thresholds(self):
        for options in ("--expected-fps 1/0", "--expected-width 0", "--true-peak nan",
                        "--intro-seconds -1", "--black-warn 4", "--lufs-warn 0.5"):
            with self.subTest(options=options), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                video.parse_args(["clip.mp4", *options.split()])

    def test_custom_criteria(self):
        args = video.parse_args("x --lang en --expected-fps 30000/1001 --fps-tolerance 0.1 "
                                "--expected-width 720 --expected-height 1280 --freeze-min 2".split())
        self.assertEqual(args.expected_fps, Fraction(30000, 1001))
        for fps, status in (("30000/1001", "PASS"), ("30", "WARN"), ("29", "FAIL")):
            self.assertEqual(video.rate({"avg_frame_rate": fps}, args)["status"], status)
        rules = video.rules(args)
        self.assertIn("720×1280", rules["resolution"][1])
        self.assertIn(">2 s", rules["freeze"][1])
        self.assertNotRegex(str(rules), "[一-鿿]")

    def test_interval_boundaries(self):
        args = video.parse_args("x --lang en --intro-seconds 1 --outro-seconds 1 "
                                "--black-min 0.5 --black-warn 2 --black-fail 4".split())
        log = " ".join(f"lavfi.black_start={a} lavfi.black_end={b}"
                       for a, b in [(0, 1), (2, 2.5), (3, 5), (6, 8), (8, 9.1), (9.2, 10)])
        spans = video.segments(log, "black", 10, args.black_min)
        self.assertEqual(len(spans), 5)
        for n, status in [(2, "PASS"), (3, "WARN"), (5, "FAIL")]:
            result = video.interval_check(spans[:n], "black", 10, args)
            self.assertEqual(result["status"], status)
            self.assertNotRegex(str(result), "[一-鿿]")
        self.assertEqual(len(result["value"]["excluded_segments"]), 2)

    @patch.object(video, "run")
    def test_audio_thresholds(self, run):
        args = video.parse_args("x --target-lufs -20 --lufs-tolerance 0.5 --lufs-warn 2 "
                                "--true-peak -3 --silence-min 0.4 --lang en".split())
        for level, status in [(-19.5, "PASS"), (-18, "WARN"), (-17, "FAIL")]:
            run.return_value.stderr = ("silence_start: 8 silence_end: 9\n" +
                                       json.dumps(dict(input_i=level, input_tp=-2)))
            checks = {}
            video.audio_analysis([], 15, checks, args)
            self.assertIn("d=0.4", run.call_args.args[0][1])
            self.assertEqual(checks["loudness"]["status"], status)
            self.assertEqual(checks["true_peak"]["status"], "WARN")
            self.assertEqual(checks["silence"]["status"], "WARN")


class EnglishReports(unittest.TestCase):
    def run_english(self, tool, episode, expected, phrase, *options):
        with tempfile.TemporaryDirectory() as folder:
            argv = [tool.__name__, episode, "--lang", "en", "--base", "examples",
                    "--out", folder, *options]
            console = StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(console), redirect_stderr(console):
                self.assertEqual(tool.main(), expected)
            md, data = [(Path(folder) / name).read_text(encoding="utf-8")
                        for name in ("report.md", "report.json")]
            self.assertIn(phrase, md)
            self.assertIn("Reports in", console.getvalue())
            self.assertNotRegex(console.getvalue() + md + data, "[一-鿿]")

    def test_subtitles(self):
        self.run_english(subtitle_check, "1", 0, "Reading speed")

    def test_narration_over_budget(self):
        self.run_english(narration_estimate, "2", 1, "over budget", "--target", "0.1")

    def test_narration_error(self):
        self.run_english(narration_estimate, "2", 2, "finite and positive", "--target", "0")
