"""Offline tests; includes a system-temp output directory acceptance check."""
import builtins
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    from PIL import Image
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "wallpaper_gate.py"
CHECKS = {"loop_seamlessness", "clock_area_clean", "video_specs", "static_video_match"}


@unittest.skipIf(Image is None, "Pillow unavailable")
class MetricTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools import wallpaper_gate
        cls.gate = wallpaper_gate

    def test_difference_extremes_and_rgb_channels(self):
        black = Image.new("RGB", (256, 256), "black")
        white = Image.new("RGB", (256, 256), "white")
        red = Image.new("RGB", (256, 256), "red")
        self.assertEqual(self.gate.difference(black.tobytes(), black.tobytes()), 0)
        self.assertAlmostEqual(self.gate.difference(black.tobytes(), white.tobytes()), 1)
        self.assertAlmostEqual(self.gate.difference(black.tobytes(), red.tobytes()), 1 / 3)

    def test_grade_boundaries(self):
        for value, expected in [(0, "PASS"), (.02, "PASS"), (.020001, "WARN"),
                                (.06, "WARN"), (.060001, "FAIL")]:
            with self.subTest(value=value):
                self.assertEqual(self.gate.grade(value, .02, .06), expected)

    def test_clock_uniform_and_texture(self):
        plain = Image.new("RGB", (256, 256), "gray")
        textured = Image.new("RGB", (256, 256))
        textured.putdata([(255, 255, 255) if (x + y) % 2 else (0, 0, 0)
                          for y in range(256) for x in range(256)])
        clean = self.gate.clock_metrics(plain.tobytes(), .42)
        noisy = self.gate.clock_metrics(textured.tobytes(), .42)
        self.assertEqual(clean["stddev"], 0)
        self.assertEqual(clean["edge_density"], 0)
        self.assertEqual(noisy["stddev"], 0.5)
        self.assertEqual(noisy["edge_density"], 1)

    def test_clock_ignores_bottom_outside_ratio(self):
        picture = Image.new("RGB", (256, 256), "black")
        picture.paste("white", (0, 128, 256, 256))
        top = self.gate.clock_metrics(picture.tobytes(), .42)
        entire = self.gate.clock_metrics(picture.tobytes(), 1)
        self.assertEqual(top["stddev"], 0)
        self.assertGreater(entire["stddev"], 0)

    def test_module_works_without_pillow_or_numpy(self):
        original = builtins.__import__

        def stdlib_only(name, *args, **kwargs):
            if name.split(".")[0] in {"PIL", "numpy"}:
                raise ImportError("Optional image libraries intentionally unavailable")
            return original(name, *args, **kwargs)

        spec = importlib.util.spec_from_file_location("gate_stdlib", TOOL)
        module = importlib.util.module_from_spec(spec)
        with mock.patch("builtins.__import__", side_effect=stdlib_only):
            spec.loader.exec_module(module)
            black = bytes(256 * 256 * 3)
            self.assertEqual(module.difference(black, black), 0)

    def test_spec_numeric_tolerances_and_missing_measurement(self):
        measured = {"width": 64, "height": 64, "fps": 24, "duration": 6,
                    "codec": "h264", "bitrate": 1000}
        self.assertEqual(self.gate.specs(measured, measured)["grade"], "PASS")
        for bitrate, expected_grade in [(1090, "PASS"), (1150, "WARN"), (1250, "FAIL")]:
            with self.subTest(bitrate=bitrate):
                actual = dict(measured, bitrate=bitrate)
                result = self.gate.specs(actual, measured)
                self.assertEqual(result["fields"]["bitrate"]["grade"], expected_grade)
        result = self.gate.specs(dict(measured, bitrate=None), measured)
        self.assertEqual(result["fields"]["bitrate"]["grade"], "FAIL")

    def test_preset_bitrate_range_grading(self):
        expected = {"bitrate_min": 2000000, "bitrate_max": 4000000}
        # Center 3,000,000, tolerance 1,000,000; WARN doubles tolerance.
        cases = [(2000000, "PASS"), (3000000, "PASS"), (4000000, "PASS"),
                 (1999999, "WARN"), (4000001, "WARN"),
                 (1000000, "WARN"), (5000000, "WARN"),
                 (999999, "FAIL"), (5000001, "FAIL"), (None, "FAIL")]
        for bitrate, wanted in cases:
            with self.subTest(bitrate=bitrate):
                row = self.gate.specs({"bitrate": bitrate}, expected)["fields"]["bitrate"]
                self.assertEqual(row["grade"], wanted)
                self.assertEqual(row["expected"], {"min": 2000000, "max": 4000000})

    def test_missing_ffmpeg_and_ffprobe_fail_gracefully(self):
        with mock.patch.object(self.gate.shutil, "which", return_value=None):
            report = self.gate.analyze(Path("absent.png"), Path("absent.mp4"), {}, .42)
        self.assertEqual(set(report["checks"]), CHECKS)
        self.assertTrue(all(c["grade"] == "FAIL" for c in report["checks"].values()))
        self.assertIn("ffprobe", report["checks"]["video_specs"]["error"])
        self.assertIn("ffmpeg", report["checks"]["loop_seamlessness"]["error"])


@unittest.skipUnless(Image and shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "Pillow/ffmpeg/ffprobe unavailable")
class SyntheticCLITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wallpaper-test-")
        cls.base = Path(cls.temp.name)
        cls.static = cls.base / "static.png"
        Image.new("RGB", (64, 64), "black").save(cls.static)
        cls.video = cls.base / "constant.mp4"
        cls.cut = cls.base / "cut.mp4"
        cls.encode(cls.video, "color=c=black:s=64x64:r=4:d=1")
        cls.encode(cls.cut, "color=c=black:s=64x64:r=4:d=1,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='gte(t,0.5)'")
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=bit_rate", "-of", "json", str(cls.video)],
                               check=True, capture_output=True, text=True, timeout=30)
        cls.bitrate = json.loads(probe.stdout)["streams"][0]["bit_rate"]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @staticmethod
    def encode(path, source):
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", source,
                        "-an", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-y", str(path)],
                       check=True, capture_output=True, timeout=30)

    def run_gate(self, *options, static=None, video=None, out=None):
        out = out if out is not None else self.base / self._testMethodName
        command = [sys.executable, "-B", "-S", str(TOOL),
                   str(static or self.static), str(video or self.video), "--out", str(out), *options]
        run = subprocess.run(command, capture_output=True, text=True, timeout=60, cwd=ROOT)
        report = json.loads((out / "report.json").read_text()) if (out / "report.json").exists() else None
        return run, report, out

    def assert_report(self, report, out):
        self.assertEqual(set(report["checks"]), CHECKS)
        for item in report["checks"].values():
            self.assertIn(item["grade"], {"PASS", "WARN", "FAIL"})
        self.assertTrue((out / "report.md").is_file())
        self.assertIn(report["overall"], (out / "report.md").read_text())

    def test_constant_video_matches_expectations(self):
        run, report, out = self.run_gate("--width", "64", "--height", "64", "--fps", "4",
                                         "--duration", "1", "--codec", "h264", "--bitrate", self.bitrate)
        self.assertEqual(run.returncode, 0, (run.stderr, report))
        self.assert_report(report, out)
        self.assertEqual(report["overall"], "PASS")

    def test_difference_normalizes_size(self):
        other = self.base / "different-size.png"
        Image.new("RGB", (17, 31), "black").save(other)
        run, report, _ = self.run_gate(static=other)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(report["checks"]["static_video_match"]["metrics"]["normalized_rgb_mae"], 0)

    def test_cli_works_without_site_packages(self):
        # Every run_gate invocation uses -S, so Pillow is unavailable to the tool.
        run, report, out = self.run_gate()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_report(report, out)
        for key in CHECKS - {"video_specs"}:
            self.assertEqual(report["checks"][key]["grade"], "PASS")

    def test_abrupt_loop_is_failure(self):
        run, report, out = self.run_gate(video=self.cut)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["checks"]["loop_seamlessness"]["grade"], "FAIL")

    def test_image_checks_with_unwritable_install_directory(self):
        from tools import wallpaper_gate
        original_temporary_file = tempfile.TemporaryFile

        def deny_install_tempfile(*args, **kwargs):
            # Simulate permissions even when the tests run as a privileged user.
            if kwargs.get("dir") == wallpaper_gate.ROOT:
                raise PermissionError("Installation directory is read-only")
            return original_temporary_file(*args, **kwargs)

        expected = {"width": 64, "height": 64, "fps": 4, "duration": 1,
                    "codec": "h264", "bitrate": float(self.bitrate)}
        with mock.patch.object(wallpaper_gate.tempfile, "TemporaryFile",
                               side_effect=deny_install_tempfile) as temporary_file:
            report = wallpaper_gate.analyze(self.static, self.video, expected, .42)
        temporary_file.assert_called_once_with()
        self.assertEqual(report["overall"], "PASS", report)
        for key in CHECKS:
            self.assertEqual(report["checks"][key]["grade"], "PASS", key)
        for key in ("loop_seamlessness", "clock_area_clean"):
            self.assertEqual(report["checks"][key]["metrics"]["decoded_frames"], 4)

    def test_output_outside_tool_directory(self):
        with tempfile.TemporaryDirectory(prefix="wallpaper-outside-") as temp:
            out = Path(temp) / "reports"
            self.assertNotIn(ROOT, out.resolve().parents)
            run, report, out = self.run_gate(out=out)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assert_report(report, out)
            self.assertTrue((out / "report.json").is_file())

    def test_builtin_preset_loading(self):
        run, report, out = self.run_gate("--preset", "example-1080p")
        self.assertEqual(run.returncode, 1, run.stderr)  # Synthetic specs differ.
        self.assert_report(report, out)
        self.assertEqual(report["expected"], {
            "width": 1080, "height": 1920, "fps": 24, "duration": 6.0,
            "codec": "h264", "bitrate_min": 1000000, "bitrate_max": 3000000})

    def test_explicit_cli_overrides_preset(self):
        run, report, out = self.run_gate(
            "--preset", "example-1080p", "--width", "64", "--height", "64",
            "--fps", "4", "--duration", "1", "--codec", "h264", "--bitrate", self.bitrate)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["overall"], "PASS")
        self.assertEqual(report["expected"], {"width": 64, "height": 64, "fps": 4,
                         "duration": 1, "codec": "h264", "bitrate": float(self.bitrate)})

    def test_config_overrides_preset_and_cli_overrides_both(self):
        config = self.base / "preset-settings.json"
        config.write_text(json.dumps({"expected": {"width": 128, "height": 64,
            "fps": 4, "duration": 1, "bitrate": float(self.bitrate)}, "clock_ratio": .3}))
        run, report, _ = self.run_gate("--preset", "example-1080p", "--config", str(config),
                                       "--width", "64")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(report["overall"], "PASS")
        self.assertEqual(report["expected"], {"width": 64, "height": 64, "fps": 4,
                         "duration": 1, "codec": "h264", "bitrate": float(self.bitrate)})
        self.assertEqual(report["checks"]["clock_area_clean"]["metrics"]["top_ratio"], .3)

    def test_wrong_expected_resolution_is_failure(self):
        run, report, out = self.run_gate("--width", "128")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["checks"]["video_specs"]["grade"], "FAIL")

    def test_static_mismatch_is_failure(self):
        wrong = self.base / "white.png"
        Image.new("RGB", (80, 128), "white").save(wrong)
        run, report, _ = self.run_gate(static=wrong)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(report["checks"]["static_video_match"]["grade"], "FAIL")

    def test_config_expectations_and_cli_override(self):
        config = self.base / "settings.json"
        config.write_text(json.dumps({"expected": {"width": 128, "height": 64,
                                                   "fps": 4, "duration": 1, "codec": "h264"},
                                      "clock_ratio": .3}))
        run, report, _ = self.run_gate("--config", str(config), "--width", "64")
        self.assertEqual(run.returncode, 0, (run.stderr, report))
        self.assertEqual(report["checks"]["video_specs"]["grade"], "WARN")
        self.assertEqual(report["checks"]["video_specs"]["fields"]["width"]["grade"], "PASS")

    def test_missing_static_fails_with_report(self):
        run, report, out = self.run_gate(static=self.base / "absent.png")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["checks"]["static_video_match"]["grade"], "FAIL")

    def test_corrupt_video_fails_with_report(self):
        corrupt = self.base / "bad.mp4"
        corrupt.write_bytes(b"not video")
        run, report, out = self.run_gate(video=corrupt)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["checks"]["video_specs"]["grade"], "FAIL")

    def test_invalid_clock_ratio_is_usage_error(self):
        run, _, _ = self.run_gate("--clock-ratio", "1.1")
        self.assertEqual(run.returncode, 2, run.stderr)

    def test_invalid_config_is_usage_error(self):
        config = self.base / "broken.json"
        config.write_text("{broken")
        run, _, _ = self.run_gate("--config", str(config))
        self.assertEqual(run.returncode, 2, run.stderr)


    def test_custom_preset_file(self):
        preset = self.base / "custom-presets.json"
        preset.write_text(json.dumps({"synthetic": {
            "width": 64, "height": 64, "fps": 4, "duration": 1, "codec": "h264",
            "bitrate_min": float(self.bitrate) / 2,
            "bitrate_max": float(self.bitrate) * 2}}))
        run, report, out = self.run_gate("--presets-file", str(preset), "--preset", "synthetic")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_report(report, out)
        self.assertEqual(report["overall"], "PASS")

    def test_invalid_presets_are_usage_errors(self):
        preset = self.base / "invalid-presets.json"
        row = {"width": 64, "height": 64, "fps": 4, "duration": 1, "codec": "h264",
               "bitrate_min": 4000000, "bitrate_max": 2000000}
        cases = ["{broken", "[]", "{}", json.dumps({"example": {}}),
                 json.dumps({"example": row})]
        for contents in cases:
            with self.subTest(contents=contents):
                preset.write_text(contents)
                run, report, _ = self.run_gate("--presets-file", str(preset), "--preset", "example")
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIsNone(report)

    def test_reports_cannot_overwrite_inputs(self):
        out = self.base / "protected"
        out.mkdir()
        (out / "report.md").symlink_to(self.static)
        original = self.static.read_bytes()
        run, _, _ = self.run_gate(out=out)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(self.static.read_bytes(), original)

    def test_reports_cannot_overwrite_preset_source(self):
        out = self.base / "protected-preset"
        out.mkdir()
        preset = out / "report.json"
        original = (ROOT / "examples" / "wallpaper_presets.json").read_text()
        preset.write_text(original)
        run, _, _ = self.run_gate("--presets-file", str(preset), "--preset", "example-1080p", out=out)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(preset.read_text(), original)


    def test_single_frame_fails_loop_check(self):
        single = self.base / "single.mp4"
        self.encode(single, "color=c=black:s=64x64:r=1:d=1")
        run, report, _ = self.run_gate(video=single)
        self.assertEqual(run.returncode, 1, run.stderr)
        check = report["checks"]["loop_seamlessness"]
        self.assertEqual(check["grade"], "FAIL")
        self.assertEqual(check["metrics"]["decoded_frames"], 1)

    def test_clock_checks_intermediate_frames(self):
        middle = self.base / "middle-texture.mp4"
        self.encode(middle, "color=c=black:s=64x64:r=4:d=1,"
                    "drawbox=x=0:y=0:w=32:h=64:color=white:t=fill:enable='eq(n,1)'")
        run, report, _ = self.run_gate(video=middle)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(report["checks"]["loop_seamlessness"]["grade"], "PASS")
        check = report["checks"]["clock_area_clean"]
        self.assertEqual(check["grade"], "FAIL")
        self.assertEqual(check["metrics"]["decoded_frames"], 4)
        self.assertEqual(check["metrics"]["video_peak_frame_indices"]["stddev"], 1)
        self.assertEqual(check["metrics"]["static"]["stddev"], 0)

    def test_static_requires_png(self):
        other = self.base / "not-a-png.jpg"
        Image.new("RGB", (64, 64), "black").save(other)
        run, report, _ = self.run_gate(static=other)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("PNG", report["checks"]["static_video_match"]["error"])

    def test_invalid_expectations_are_usage_errors(self):
        for field, value in (("fps", "nan"), ("width", "1.5"),
                             ("duration", "-1"), ("codec", "")):
            with self.subTest(field=field):
                run, report, _ = self.run_gate("--" + field, value)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIsNone(report)


if __name__ == "__main__":
    unittest.main()
