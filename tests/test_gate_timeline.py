"""Synthetic cue sampling and OCR preprocessing regression checks."""

from contextlib import redirect_stderr
import io
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from tools import episode_qc_gate as gate


class SubtitleTimelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def timeline(self, suffix, text):
        path = self.root / ("captions" + suffix)
        path.write_text(text, encoding="utf-8")
        return path

    def test_ass_cues_preserve_file_order_duplicates_and_text_commas(self):
        path = self.timeline(".ASS", "\ufeff[Events]\n"
            "Comment: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,Ignored\n"
            "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,Blue, bright.\n"
            "Dialogue: 0,0:00:00.01,0:00:00.04,Default,,0,0,0,,A light.\n"
            "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,Again.\n")
        self.assertEqual(gate.parse_subtitle_timeline(path), [2500000, 25000, 2500000])

    def test_srt_bom_multiline_and_optional_index(self):
        path = self.timeline(".srt", "\ufeff1\r\n00:00:00,001 --> 00:00:00,004\r\n"
            "Blue\r\nlight.\r\n\r\n00:01:00,000 --> 00:01:02,000 X1:12\r\nA bell.\r\n")
        self.assertEqual(gate.parse_subtitle_timeline(path), [2500, 61000000])

    def test_invalid_timeline_is_rejected(self):
        cases = [(".txt", "captions"), (".srt", ""), (".srt", "1"),
                 (".srt", "1\ninvalid\nBlue"),
                 (".srt", "00:60:00,000 --> 00:60:01,000\nBlue"),
                 (".srt", "00:00:02,000 --> 00:00:01,000\nBlue"),
                 (".srt", "00:00:01,000 --> 00:00:01,000\nBlue"),
                 (".ass", "Dialogue: incomplete"),
                 (".ass", "Dialogue: 0,0:00:00.000,0:00:01.00,Default,,0,0,0,,Blue"),
                 (".ass", "[Events]\n")]
        for suffix, text in cases:
            with self.subTest(suffix=suffix, text=text), self.assertRaises(ValueError):
                gate.parse_subtitle_timeline(self.timeline(suffix, text))

    def test_subtitle_seek_uses_each_midpoint_and_unique_files(self):
        q = SimpleNamespace(mp4=Path("clip.mp4"), lang="en", max_frames=1, sample_seconds=.1)
        calls = []

        def extract(command, en):
            calls.append(command)
            Image.new("RGB", (30, 40)).save(command[-1])

        with patch.object(gate.video, "run", side_effect=extract):
            frames = gate.sample_subtitle_frames(q, self.root, [125000, 2250000, 125000])
        self.assertEqual([t for t, _ in frames], [125000, 2250000, 125000])
        self.assertEqual([c[c.index("-ss") + 1] for c in calls], ["0.125000", "2.250000", "0.125000"])
        self.assertEqual(len({p for _, p in frames}), 3)

    def test_missing_sought_frame_is_error(self):
        q = SimpleNamespace(mp4=Path("clip.mp4"), lang="en")
        with patch.object(gate.video, "run"), self.assertRaisesRegex(ValueError, "cue 1"):
            gate.sample_subtitle_frames(q, self.root, [9000000])

    def test_uniform_ffmpeg_sampling_uses_supported_passthrough_option(self):
        q = SimpleNamespace(mp4=Path("clip.mp4"), lang="en", max_frames=1, frame_interval=2)
        Image.new("RGB", (10, 10)).save(self.root / "frame-000001.jpg")
        response = SimpleNamespace(stderr="[Parsed_showinfo_4] n: 0 pts: 0")
        with patch.object(gate.video, "run", return_value=response) as run:
            result = gate.sample_frames(q, self.root, 1)
        cmd = run.call_args.args[0]
        self.assertNotIn("-vsync", cmd)
        self.assertEqual(cmd[cmd.index("-fps_mode") + 1], "passthrough")
        self.assertEqual(result[0][0], 0)

    def check_args(self, timeline=None):
        return SimpleNamespace(subtitle_band=(.25, .75), subtitle_timeline=timeline,
                               subtitle_text=None, expect_subtitles=False, lang="en")

    def test_timeline_checks_all_cues_and_preserves_raw_presence(self):
        timeline = self.timeline(".srt", "00:00:00,000 --> 00:00:01,000\nBlue")
        frame = self.root / "frame.png"
        Image.new("RGB", (20, 40), "white").save(frame)
        points = list(range(25))
        with patch.object(gate, "parse_subtitle_timeline", return_value=points), patch.object(
                gate, "sample_subtitle_frames", return_value=[(t, frame) for t in points]), patch.object(
                gate, "preprocess_ocr", side_effect=AssertionError("OCR should be skipped")), patch.object(
                gate, "compare_ocr", wraps=gate.compare_ocr) as ocr:
            result = gate.subtitle_check(self.check_args(timeline), [], self.root)
        self.assertEqual(len(ocr.call_args.args[1]), 25)
        self.assertEqual(len(ocr.call_args.args[2]), 25)
        self.assertEqual(result["value"]["sampling_mode"], "timeline")
        self.assertEqual(result["value"]["cue_count"], 25)
        self.assertEqual(len(result["value"]["samples"]), 25)
        self.assertEqual(result["value"]["found"], 0)
        self.assertTrue((self.root / "subtitle-strip.jpg").is_file())
        with Image.open(self.root / "subtitle-strip.jpg") as preview:
            self.assertEqual(preview.size, (40, 400))

    def test_uniform_fallback_retains_twenty_sample_limit(self):
        frame = self.root / "frame.png"
        Image.new("RGB", (20, 40), "white").save(frame)
        result = gate.subtitle_check(self.check_args(), [(n * gate.US, frame) for n in range(41)], self.root)
        value = result["value"]
        self.assertEqual(value["sampling_mode"], "uniform")
        self.assertIsNone(value["cue_count"])
        self.assertEqual(len(value["samples"]), 20)
        self.assertEqual([value["samples"][i]["time_s"] for i in (0, -1)], [0, 40])

    def test_invalid_timeline_reports_failure_without_uniform_fallback(self):
        path = self.timeline(".srt", "invalid")
        with patch.object(gate, "sample_subtitle_frames") as sample:
            result = gate.subtitle_check(self.check_args(path), [], self.root)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["value"]["sampling_mode"], "timeline")
        self.assertIsNone(result["value"]["cue_count"])
        sample.assert_not_called()

    def test_failed_seek_keeps_cue_count(self):
        path = self.timeline(".srt", "00:00:00,000 --> 00:00:01,000\nBlue")
        with patch.object(gate, "sample_subtitle_frames", side_effect=ValueError("No frame")):
            result = gate.subtitle_check(self.check_args(path), [], self.root)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["value"]["cue_count"], 1)
        self.assertFalse((self.root / "subtitle-strip.jpg").exists())

    def test_timeline_output_collision_rejected(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            gate.parse_args(["clip.mp4", "--out", str(self.root), "--subtitle-timeline",
                             str(self.root / "report.json")])


class OCRPreprocessingTests(unittest.TestCase):
    def test_size_padding_threshold_and_input_unchanged(self):
        for value, expected in ((229, 255), (230, 0), (255, 0), (0, 255)):
            with self.subTest(value=value):
                crop = Image.new("RGB", (5, 7), (value, value, value))
                original = crop.tobytes()
                processed = gate.preprocess_ocr(crop)
                self.assertEqual(processed.mode, "L")
                self.assertEqual(processed.size, (55, 61))
                self.assertEqual(processed.getpixel((20, 20)), expected)
                self.assertEqual(processed.getpixel((34, 40)), expected)
                for xy in ((0, 0), (19, 20), (35, 20), (20, 19), (20, 41), (54, 60)):
                    self.assertEqual(processed.getpixel(xy), 255)
                self.assertEqual(crop.tobytes(), original)

    def test_lanczos_then_grayscale_order(self):
        crop = Image.new("RGB", (4, 3), "red")
        ImageDraw.Draw(crop).rectangle((1, 1, 2, 2), fill="white")
        expected = crop.resize((12, 9), Image.Resampling.LANCZOS).convert("L").point(
            lambda value: 0 if value >= 230 else 255)
        self.assertEqual(gate.preprocess_ocr(crop).crop((20, 20, 32, 29)).tobytes(), expected.tobytes())

    def test_ocr_receives_processed_image_and_exact_matching_is_unchanged(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "expected.txt"
            path.write_text("Blue beacon!\n1000", encoding="utf-8")
            crops = [Image.new("RGB", (8, 6), "white")] * 3
            points = [{}, {}, {}]
            seen = []
            responses = iter([b" BLUE beacon. ", b"Blue beacox", b"100"])

            def recognize(command, **kwargs):
                with Image.open(io.BytesIO(kwargs["input"])) as image:
                    seen.append((image.size, image.mode, image.getpixel((20, 20))))
                return subprocess.CompletedProcess(command, 0, next(responses), b"")

            with patch.object(gate.shutil, "which", return_value="tesseract"), patch.object(
                    gate.subprocess, "run", side_effect=recognize):
                result = gate.compare_ocr(path, crops, points, True)
            self.assertEqual(seen, [((64, 58), "L", 0)] * 3)
            self.assertEqual(result["value"]["matched"], 1)
            self.assertEqual(result["value"]["ocr_preprocess"], gate.OCR_PREPROCESS)
            self.assertEqual([p["match"] for p in points], [True, False, False])
            self.assertEqual(result["status"], "WARN")

    def test_skipped_and_failed_ocr_report_preprocessing_mode(self):
        with patch.object(gate.shutil, "which", return_value=None):
            skipped = gate.compare_ocr(Path("unused"), [], [], True)
        with patch.object(gate.shutil, "which", return_value="tesseract"):
            failed = gate.compare_ocr(Path("missing-captions.txt"), [], [], True)
        self.assertEqual(skipped["status"], "SKIP")
        self.assertEqual(failed["status"], "WARN")
        for check in (skipped, failed):
            self.assertEqual(check["value"]["ocr_preprocess"], gate.OCR_PREPROCESS)


if __name__ == "__main__":
    unittest.main()
