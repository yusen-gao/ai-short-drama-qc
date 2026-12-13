"""在当前目录的临时样例上测试，不依赖制作素材。"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import subtitle_check as subcheck


class SubtitleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "source"
        self.out = Path(tmp.name) / "output"
        self.work = self.base / "work_ep01"
        (self.work / "tts").mkdir(parents=True)

    def sample(self, lines, shots, audio, video):
        ass = "\ufeff[Events]\nFormat: Name, Start, End, Style, Text\nComment: ignored\n"
        for name, start, end, style, text in lines:
            ass += f"Dialogue: {name},0:00:{start},0:00:{end},{style},{text}\n"
        (self.work / "subs_ep01.ass").write_text(ass, encoding="utf-8")
        (self.work / "shots.json").write_text(json.dumps([dict(shot=n) for n in shots]))
        times = {"ep01-final.mp4": video}
        for n, duration in audio.items():
            name = f"shot_{n:03d}.mp3"
            (self.work / "tts" / name).touch()
            times[name] = duration
        argv = ["subtitle_check.py", "01", "--base", str(self.base), "--out", str(self.out)]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()), \
                patch.object(subcheck, "probe", side_effect=lambda path: times[path.name]):
            code = subcheck.main()
        result = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertIn(result["status"], (self.out / "report.md").read_text(encoding="utf-8"))
        return code, result

    def test_pass_at_boundaries_and_link_safety(self):
        self.out.mkdir()
        target = self.base / "protected"
        target.write_text("original")
        (self.out / "report.md").symlink_to(target)
        code, r = self.sample([
            ("shot1", "00.00", "01.00", "Title", "标题"),
            ("shot2", "01.00", "02.00", "Default", r"{\b1}甲乙\N丙, 丁\h戊"),
            ("shot2", "04.00", "05.00", "Default", "第二段"),
        ], [1, 2], {2: 1_200_000}, 8_000_000)
        self.assertEqual(code, 0)
        self.assertEqual(r["events"][1]["chars"], 6)
        self.assertEqual(r["shots"][0]["kind"], "silent_title")
        self.assertEqual(r["shots"][1]["delta_s"], 0.8)
        self.assertEqual(target.read_text(), "original")

    def test_warn_missing_and_equal_counts_different_ids(self):
        code, r = self.sample([
            ("shot1", "00.00", "01.00", "Default", "一二三四五六七"),
            ("shot3", "03.01", "05.01", "Default", "字"),
        ], [1, 2], {2: 1_000_000, 3: 3_500_000}, 8_010_001)
        self.assertEqual(code, 1)
        self.assertEqual({i["code"] for i in r["issues"]},
                         {"fast", "gap", "early_end", "missing_audio", "missing_subtitle",
                          "missing", "extra", "deviation"})
        self.assertEqual(r["coverage"]["covered_count"], 1)
        self.assertEqual(r["shots"][-1]["delta_s"], -1.5)

    def test_fail_nested_and_out_of_order(self):
        code, r = self.sample([
            ("shot1", "00.00", "10.00", "Default", "长"),
            ("shot1", "07.00", "08.00", "Default", "后"),
            ("shot1", "01.00", "02.00", "Default", "前"),
            ("shot2", "10.00", "10.00", "Default", "零"),
        ], [1], {1: 11_500_001}, 9_999_999)
        self.assertEqual(code, 2)
        self.assertEqual(r["shots"][0]["subtitle_s"], 10)
        self.assertEqual(r["shots"][0]["status"], "FAIL")
        self.assertCountEqual([i["code"] for i in r["issues"]],
                              ["invalid_event", "overlap", "overlap", "out_of_order",
                               "overrun", "deviation"])

    def test_unreadable_media(self):
        with patch.object(subcheck.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "N/A\n"
            run.return_value.stderr = ""
            with self.assertRaises(ValueError):
                subcheck.probe(self.base / "bad.mp3")

    def test_reject_output_under_base(self):
        self.out.symlink_to(self.work)
        argv = ["subtitle_check.py", "1", "--base", str(self.base), "--out", str(self.out / "new")]
        with patch.object(sys, "argv", argv), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            subcheck.main()
        self.assertEqual(error.exception.code, 2)
        self.assertFalse((self.work / "new").exists())


if __name__ == "__main__":
    unittest.main()
