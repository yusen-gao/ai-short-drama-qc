"""离线回归测试，临时分镜和报告均在当前目录创建。"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import narration_estimate as estimate


class EstimateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "base"
        self.out = Path(tmp.name) / "reports"
        self.work = self.base / "work_ep06"
        self.work.mkdir(parents=True)
        self.script = self.work / "shots.json"
        self.script.write_text(json.dumps([
            dict(shot=1, narration=" 一，二。A3！ ", dur_est=4),
            dict(shot=2, narration="（黑场大字）春天的第12天", dur_est=3),
            dict(shot=3, narration="三四", dur_est=1),
            dict(shot=4, narration="静默", source="标题卡", dur_est=2),
            dict(shot=5, narration=" … "),
        ]))
        train = self.base / "work_ep01"
        (train / "tts").mkdir(parents=True)
        (train / "shots.json").write_text(json.dumps([
            dict(shot=3, narration="六七八九"),
            dict(shot=1, narration="一二"),
        ]))
        for n in (1, 3):
            (train / "tts" / f"shot_{n:03d}.mp3").touch()

    def run_cli(self, code, *args):
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            status = estimate.main(["6", "--base", str(self.base), "--out", str(self.out), *args])
        self.assertEqual(status, code)
        report = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["exit_code"], code)
        self.assertIn("退出码", (self.out / "report.md").read_text(encoding="utf-8"))
        return report

    @patch("tools.narration_estimate.probe", lambda p: {"shot_001.mp3": 2, "shot_003.mp3": 3}[p.name])
    def test_new_script_no_target_media(self):
        # 每镜 1 秒 + 每字 0.5 秒。第一镜正好偏差 25%，不标记。
        report = self.run_cli(0, "--target", "5")
        self.assertEqual([s["chars"] for s in report["shots"]], [4, 0, 2, 0, 0])
        self.assertEqual(report["predicted_s"], 5)
        self.assertEqual(report["suspicious_shots"], [3])
        self.assertEqual(report["validation"], {})
        self.assertEqual(report["target"]["add_chars"], 0)
        self.assertEqual(self.run_cli(0, "--target", "6.4")["target"]["add_chars"], 2)
        warning = self.run_cli(1, "--target", "4.4")["target"]
        self.assertEqual(warning["remove_chars"], 2)
        self.assertEqual(warning["longest_shots"], [1, 3])
        self.assertTrue(self.run_cli(1, "--target", "1")["target"]["needs_fewer_shots"])

    def test_missing_ffprobe(self):
        with patch("tools.narration_estimate.shutil.which", return_value=None):
            self.assertIn("ffprobe", self.run_cli(2)["error"])
            self.assertIn("ffprobe", (self.out / "report.md").read_text(encoding="utf-8"))

    def test_invalid_inputs(self):
        self.run_cli(2, "--target", "nan")
        self.script.write_text("[]")
        self.run_cli(2)
        self.script.unlink()
        self.run_cli(2)

    def test_read_only_base(self):
        self.out.symlink_to(self.work.resolve(), target_is_directory=True)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(estimate.main(["6", "--base", str(self.base), "--out", str(self.out)]), 2)
        self.assertEqual(list(self.work.iterdir()), [self.script])

    def test_constant_counts_fallback(self):
        model = estimate.calibrate([dict(cps=2)], [(4, 2), (4, 2)])
        self.assertEqual((model["rate_cps"], model["overhead_s"]), (2, 0))


if __name__ == "__main__":
    unittest.main()
