"""Synthetic episode gate checks, including real FFmpeg decoding."""

from array import array
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from tools import episode_qc_gate as gate


class GateUnits(unittest.TestCase):
    def test_dhash_and_hamming(self):
        image = Image.new("L", (9, 8))
        image.putdata(list(range(9)) * 8)
        a = gate.dhash(image)
        b = gate.dhash(image.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
        self.assertEqual(a, 0)
        self.assertEqual(gate.distance(a, b), 64)
        self.assertEqual(gate.distance(0b1101, 0b1000), 2)

    def test_exact_and_threshold(self):
        rows = [("a", 0, "x"), ("b", 0, "x"), ("c", 31, "y"), ("d", 255, "z")]
        pairs = gate.duplicates(rows, 5)
        self.assertEqual([(p["a"], p["b"], p["kind"]) for p in pairs],
                         [("a", "b", "exact"), ("a", "c", "near"),
                          ("b", "c", "near"), ("c", "d", "near")])
        self.assertEqual(len(gate.duplicates(rows, 0)), 1)

    def test_strict_gap_and_neighbors(self):
        rows = [(t * gate.US, 123, None) for t in [0, 1, 6, 13]]
        pairs = gate.duplicates(rows, 0, 6 * gate.US)
        # 0 和 6 刚好等于阈值，6 和 13 虽相隔 7 秒但为相邻采样点。
        self.assertEqual([(p["a"], p["b"]) for p in pairs], [(0, 13), (1, 13)])

    def pcm(self, values, channels=1, rate=1000):
        data = array("f", values)
        if sys.byteorder != "little":
            data.byteswap()
        return gate.count_pcm(io.BytesIO(data.tobytes()), channels, rate)

    def test_clip_thresholds(self):
        good = self.pcm([0.0, 0.99899, -0.99899])
        self.assertEqual(gate.clip_status(good, .01, 10), "PASS")
        one = self.pcm([-.999] + [0] * 9999)
        self.assertEqual(one["clipped"], 1)
        self.assertEqual(one["percent"], .01)
        self.assertEqual(gate.clip_status(one, .01, 10), "FAIL")
        self.assertEqual(gate.clip_status(one, .02, 10), "WARN")
        rare = self.pcm([.999] + [0] * 10000)
        self.assertEqual(gate.clip_status(rare, .01, 10), "WARN")

    def test_channels_and_chunk_boundary(self):
        samples = [0, 0] * 16380 + [1, 0, -1, 0] * 5 + [0, 1] * 7
        stats = self.pcm(samples, channels=2)
        self.assertEqual(stats["total"], len(samples))
        self.assertEqual(stats["clipped"], 17)
        self.assertEqual(stats["longest_ms"], 10)
        self.assertEqual(gate.clip_status(stats, 1, 10), "FAIL")
        self.assertEqual(gate.clip_status(stats, 1, 11), "WARN")

    def test_heuristic(self):
        for color in (0, 120, 255):
            crop = Image.new("L", (300, 48), color)
            self.assertFalse(gate.subtitle_metrics(crop)["present"])
        ImageDraw.Draw(crop).rectangle((30, 10, 270, 25), fill=0)
        self.assertTrue(gate.subtitle_metrics(crop)["present"])

    def test_ocr_fallback_and_match(self):
        with patch.object(gate.shutil, "which", return_value=None):
            fallback = gate.compare_ocr(Path("missing"), [], [], True)
        self.assertEqual(fallback["status"], "SKIP")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "expected.txt"
            path.write_text("Blue!\nRed", encoding="utf-8")
            points = [{}, {}]
            crops = [Image.new("RGB", (50, 20))] * 2
            responses = [subprocess.CompletedProcess([], 0, text) for text in (b"blue", b"green")]
            with patch.object(gate.shutil, "which", return_value="tesseract"), patch.object(
                    subprocess, "run", side_effect=responses):
                check = gate.compare_ocr(path, crops, points, True)
            self.assertEqual(check["value"]["matched"], 1)
            self.assertEqual(check["status"], "WARN")
            self.assertEqual([p["match"] for p in points], [True, False])

    def test_invalid_options_and_collisions(self):
        for options in ("--clip-percent nan", "--clip-ms 0", "--frame-interval 0",
                        "--max-frames 1201", "--dup-threshold 65", "--dup-min-gap -1",
                        "--subtitle-band 0.8,0.2", "--images .", "--out . --cover safe-area.jpg"):
            with self.subTest(options=options), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                gate.parse_args(["clip.mp4", *options.split()])

    def test_cover_default_and_custom(self):
        with TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            path = root / "cover.jpg"
            Image.new("RGB", (1080, 1920), "blue").save(path)
            original = path.read_bytes()
            check = gate.cover_check(path, (1080, 1920), root)
            self.assertEqual(check["status"], "PASS")
            self.assertEqual(check["value"]["crop_box"], (0, 240, 1080, 1680))
            with Image.open(root / "grid-preview.jpg") as image:
                self.assertEqual(image.size, (1080, 1440))
            with Image.open(root / "safe-area.jpg") as image:
                self.assertEqual(image.size, (1080, 1920))
            self.assertEqual(gate.cover_check(path, (90, 160), root)["status"], "FAIL")
            self.assertEqual(path.read_bytes(), original)


class SyntheticVideos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(dir=Path.cwd())
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.env = dict(os.environ, TMPDIR=tmp.name)
        cls.env.pop("FFREPORT", None)
        for name, color, seconds in [("black", "black", 11), ("missing", "gray", 3),
                                     ("clip", "navy", 4), ("clean", "navy", 3)]:
            video = f"color=c={color}:s=180x320:r=24:d={seconds}"
            if name in ("clean", "clip"):
                video += ",drawbox=x=20:y=261:w=140:h=14:color=white:t=fill"
                video += ",drawbox=x=28:y=264:w=124:h=8:color=black:t=fill"
            audio = ("aevalsrc=if(gte(t\\,2)\\,1\\,0):s=48000:d=4" if name == "clip"
                     else f"sine=frequency=440:sample_rate=48000:d={seconds}")
            # ALAC 保留精确满幅值，以免有损编码改变削波边界。
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", video,
                            "-f", "lavfi", "-i", audio, "-c:v", "libx264", "-threads", "1",
                            "-preset", "ultrafast", "-c:a", "alac", cls.root / f"{name}.mp4"],
                           check=True, timeout=30, cwd=cls.root, env=cls.env)

    def run_gate(self, video, *args, expected):
        self.out = self.root / self._testMethodName
        cmd = [sys.executable, "-B", gate.__file__, f"{video}.mp4", "--out", self.out,
               "--expected-width", "180", "--expected-height", "320", "--target-lufs", "-22", *args]
        proc = subprocess.run(cmd, cwd=self.root, env=self.env, timeout=90, capture_output=True, text=True)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        data = (self.out / "report.json").read_text(encoding="utf-8")
        report = json.loads(data)
        self.md = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertEqual(report["exit_code"], expected)
        self.assertEqual(report["overall"], gate.video.LEVELS[expected])
        if "en" in args:
            self.assertIn("Overall", self.md)
            self.assertNotRegex(self.md + data + proc.stdout, "[一-鿿]")
        else:
            self.assertIn(f"总评 {report['overall']}", self.md)
        return report["checks"]

    def test_clean_pass_and_reports(self):
        cover = self.root / "tiny.jpg"
        Image.new("RGB", (180, 320), "red").save(cover)
        checks = self.run_gate("clean", "--cover", cover, "--expect-subtitles", expected=0)
        self.assertEqual(checks["frames"]["value"]["timestamps_s"], [0, 2])
        self.assertEqual(checks["subtitles"]["value"]["found"], 2)
        self.assertEqual(checks["subtitles"]["value"]["sampling_mode"], "uniform")
        self.assertEqual(checks["clipping"]["value"]["clipped"], 0)
        self.assertEqual(checks["images"]["status"], "SKIP")
        self.assertEqual(checks["loudness"]["status"], "PASS")
        for text in ("未做 OCR", "每 2 秒", "0.01%", "人工", "疑似有字幕"):
            self.assertIn(text, self.md)
        for name in ("subtitle-strip.jpg", "safe-area.jpg", "grid-preview.jpg", "contact40.jpg"):
            with Image.open(self.out / name) as image:
                image.verify()

    def test_black_freeze_and_repeat(self):
        checks = self.run_gate("black", "--lang", "en", expected=2)
        self.assertEqual(checks["black"]["status"], "FAIL")
        self.assertEqual(checks["freeze"]["status"], "WARN")
        self.assertEqual(checks["frames"]["status"], "WARN")
        pairs = checks["frames"]["value"]["pairs"]
        self.assertEqual(len(pairs), 3)
        self.assertTrue(all(p["b"] - p["a"] > 6 for p in pairs))
        self.assertEqual(checks["subtitles"]["status"], "WARN")

    def test_missing_expectation(self):
        checks = self.run_gate("missing", "--expect-subtitles", expected=2)
        self.assertEqual(checks["subtitles"]["status"], "FAIL")
        self.assertEqual(checks["subtitles"]["value"]["found"], 0)

    def test_clip_and_prefix(self):
        checks = self.run_gate("clip", expected=2)
        self.assertEqual(checks["clipping"]["status"], "FAIL")
        self.assertGreaterEqual(checks["clipping"]["value"]["longest_ms"], 1900)
        checks = self.run_gate("clip", "--sample-seconds", "1.5", expected=2)
        self.assertEqual(checks["clipping"]["value"]["total"], 72000)
        self.assertEqual(checks["clipping"]["status"], "PASS")
        self.assertEqual(checks["frames"]["value"]["timestamps_s"], [0])
        self.assertEqual(checks["loudness"]["status"], "FAIL")

    def test_image_directory_and_cap(self):
        photos = self.root / "images"
        photos.mkdir()
        image = Image.new("L", (80, 50), 100)
        image.save(photos / "一.png")
        shutil.copyfile(photos / "一.png", photos / "二.png")
        image.save(photos / "三.bmp")
        checks = self.run_gate("clean", "--images", photos, "--frame-interval", "0.5",
                               "--max-frames", "3", expected=1)
        self.assertEqual(checks["frames"]["value"]["timestamps_s"], [0, .5, 1])
        self.assertEqual(checks["clipping"]["value"]["duration_s"], 1.5)
        check = checks["images"]["value"]
        self.assertEqual(check["count"], 3)
        self.assertEqual(check["exact"], 1)
        self.assertEqual(sorted(p["kind"] for p in check["pairs"]), ["exact", "near", "near"])

    def test_invalid_input_still_writes_failure(self):
        checks = self.run_gate("absent", expected=2)
        for key in ("black", "frames", "clipping", "subtitles"):
            self.assertEqual(checks[key]["status"], "FAIL")

    def test_timeline_all_cues_ignore_uniform_limits(self):
        timeline = self.root / "synthetic.ass"
        timeline.write_text("[Events]\n" + "".join(
            f"Dialogue: 0,0:00:{i // 10:02d}.{i % 10}0,0:00:{i // 10:02d}.{i % 10}8,"
            "Default,,0,0,0,,Blue beacon.\n" for i in range(21)), encoding="utf-8")
        before = timeline.read_bytes()
        checks = self.run_gate("clean", "--subtitle-timeline", timeline, "--sample-seconds", "0.1",
                               "--max-frames", "1", "--lang", "en", expected=0)
        subtitles = checks["subtitles"]["value"]
        self.assertEqual(subtitles["sampling_mode"], "timeline")
        self.assertEqual(subtitles["cue_count"], 21)
        self.assertEqual(len(subtitles["samples"]), 21)
        self.assertEqual([p["time_s"] for p in subtitles["samples"]], [(i * 10 + 4) / 100 for i in range(21)])
        self.assertEqual(checks["frames"]["value"]["timestamps_s"], [0])
        self.assertIn("independent of these limits", self.md)
        self.assertEqual(timeline.read_bytes(), before)

    def test_timeline_midpoint_beyond_video_fails_without_preview(self):
        timeline = self.root / "beyond.srt"
        timeline.write_text("1\n00:00:08,000 --> 00:00:09,000\nBlue beacon.\n", encoding="utf-8")
        checks = self.run_gate("clean", "--subtitle-timeline", timeline, "--lang", "en", expected=2)
        subtitles = checks["subtitles"]["value"]
        self.assertEqual(checks["subtitles"]["status"], "FAIL")
        self.assertEqual(subtitles["sampling_mode"], "timeline")
        self.assertEqual(subtitles["cue_count"], 1)
        self.assertFalse((self.out / "subtitle-strip.jpg").exists())


if __name__ == "__main__":
    unittest.main()
