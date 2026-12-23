"""Offline checks for sentence parsing, heuristic flags and report output."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from tools import script_doctor as doctor


class ScriptTests(unittest.TestCase):
    def test_measured_effective_speed_default_includes_punctuation(self):
        data = doctor.analyze(["星 光。", "风起。"])
        self.assertEqual(data["settings"]["chars_per_second"], 4.96)
        self.assertEqual(data["total_chars"], 6)
        self.assertEqual(data["estimated_seconds"], 1.21)
        self.assertIn("4.96 chars/s", doctor.markdown(data, "en"))
        self.assertIn("4.96 字/秒", doctor.markdown(data, "zh"))

    def test_effective_speed_does_not_add_sentence_pauses_again(self):
        single = doctor.analyze(["星光。风起。"])
        split = doctor.analyze(["星光。", "风起。"])
        self.assertEqual(single["estimated_seconds"], split["estimated_seconds"])

    def test_numbering_preserves_decimals(self):
        for label in ("01.", "2．", "3、", "4:", "5：", "6)", "7）", "(8)", "（9）", "10 "):
            with self.subTest(label=label):
                self.assertEqual(doctor.parse_sentences(label + "水深3.5米。"), ["水深3.5米。"])
        self.assertEqual(doctor.parse_sentences("3.5米。\n1. 3.5米。\n12盏灯。"), ["3.5米。", "3.5米。", "12盏灯。"])

    def test_skip_headers_metadata_and_empty_lines(self):
        source = "\ufeff# 序幕\n - 场景：船舱\n-\t夜\n-\n\n1.\n 2. 雾起。\n## 尾声\n9、雾散。"
        self.assertEqual(doctor.parse_sentences(source), ["雾起。", "雾散。"])
        with self.assertRaises(ValueError):
            doctor.analyze(doctor.parse_sentences("# 标题\n- 元信息\n"))

    def test_dialogue_takes_precedence_over_exposition(self):
        data = doctor.analyze(['“每天一班船。”', '「到啦！」', '『好。』', '"好。"',
                               "船长喊：起锚！", "她问: 几点？", "她说，起锚。"])
        self.assertEqual(data["dialogue"]["sentences"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(data["exposition"]["count"], 0)

    def test_exposition_cues_and_exclusions(self):
        data = doctor.analyze(["清晨。", "港口位于北侧。", "先登记再入港。", "水深3.5米。", "共两艘船。",
                               "清晨她跑了。", "清晨她哭了。", "次日他拒绝了。", "次日她决定离开。", "雾散。"])
        self.assertEqual(data["exposition"], {"count": 5, "percent": 50, "sentences": [1, 2, 3, 4, 5]})

    def test_counts_once_per_category_and_includes_partial_segment(self):
        data = doctor.analyze(["“我来，我决定拒绝争抢！”", "雾散。", "船却远了。"],
                              doctor.Settings(segment_size=2))
        self.assertEqual(data["conflict"]["sentences"], [1])
        self.assertEqual(data["choice"]["per_100"], 33.33)
        self.assertEqual(data["dialogue"]["percent"], 33.33)
        self.assertEqual(data["segments"], [
            dict(start=1, end=2, count=2, dialogue=1, exposition=0, conflict=1, turn=0, choice=1),
            dict(start=3, end=3, count=1, dialogue=0, exposition=0, conflict=0, turn=1, choice=0),
        ])

    def test_dry_runs_include_boundaries_and_ignore_choices(self):
        data = doctor.analyze(["雾起。", "我来。", "危险！", "风起。", "突然。", "雾散。", "天亮。", "靠岸。"],
                              doctor.Settings(dry_run_threshold=2))
        self.assertEqual(data["dry_runs"], [dict(start=1, end=2, length=2), dict(start=6, end=8, length=3)])

    def test_hook_window_and_suspense(self):
        sentences = ["海上有雾。", "谁在那儿？"]
        self.assertEqual(doctor.analyze(sentences, doctor.Settings(hook_sentences=1))["hook"]["status"], "WARN")
        hook = doctor.analyze(sentences)["hook"]
        self.assertEqual((hook["status"], hook["checked"]), ("PASS", 2))
        self.assertEqual(hook["hits"], [dict(sentence=2, keywords=["谁"], text=sentences[1])])

    def test_length_and_repetition_boundaries(self):
        cfg = doctor.Settings(long_sentence_chars=4, chars_per_second=2, phrase_length=2,
                              phrase_min_count=2, prefix_min_count=2)
        data = doctor.analyze(["白 帆，白帆", "白帆白帆"], cfg)
        self.assertEqual(data["estimated_seconds"], 4.5)
        self.assertEqual(data["long_sentences"], [dict(sentence=1, chars=5)])
        self.assertEqual(data["phrases"], [dict(text="白帆", count=3)])
        self.assertEqual(data["prefixes"], [])


class ScriptCLITests(unittest.TestCase):
    demo = Path("examples/script_doctor_demo.txt")

    def run_demo(self, *options):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(doctor.main([str(self.demo), *options]), 0)
        return output.getvalue()

    def test_measured_default_and_explicit_speed_override(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic-script.txt"
            path.write_text("星光。\n风起。\n", encoding="utf-8")
            for options, speed, seconds in [([], 4.96, 1.21),
                                             (["--chars-per-second", "2"], 2.0, 3.0)]:
                with self.subTest(speed=speed):
                    output = StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(doctor.main([str(path), "--json", *options]), 0)
                    data = json.loads(output.getvalue())
                    self.assertEqual(data["settings"]["chars_per_second"], speed)
                    self.assertEqual(data["estimated_seconds"], seconds)
            self.assertEqual(path.read_text(encoding="utf-8"), "星光。\n风起。\n")

    def test_demo_markdown_languages(self):
        self.assertIn("# 剧本体检报告", self.run_demo())
        report = self.run_demo("--lang", "en")
        self.assertIn("# Script Doctor Report", report)
        self.assertIn("Opening hook", report)
        self.assertIn("为什么", report)

    def test_demo_json(self):
        data = json.loads(self.run_demo("--json"))
        self.assertEqual(data["source"], self.demo.name)
        self.assertEqual(data["total_sentences"], 54)
        self.assertEqual(data["dry_runs"], [dict(start=10, end=40, length=31)])
        self.assertEqual(data["hook"]["status"], "PASS")
        for key in ("dialogue", "exposition", "conflict", "turn", "choice"):
            self.assertGreater(data[key]["count"], 0)
        self.assertTrue(data["long_sentences"])
        self.assertIn(dict(text="第七盏灯", count=4), data["phrases"])
        self.assertIn(dict(text="栗壳", count=9), data["prefixes"])

    def test_out_with_and_without_json(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "report.md"
            self.assertEqual(self.run_demo("--out", str(path)), "")
            self.assertIn("剧本体检报告", path.read_text(encoding="utf-8"))
            data = json.loads(self.run_demo("--out", str(path), "--lang", "en", "--json",
                                            "--segment-size", "10", "--dry-run-threshold", "32"))
            self.assertEqual(len(data["segments"]), 6)
            self.assertEqual(data["dry_runs"], [])
            self.assertIn("Segments (10 sentences each)", path.read_text(encoding="utf-8"))

    def test_reject_input_overwrite(self):
        with tempfile.TemporaryDirectory(dir=".") as folder:
            path = Path(folder) / "script.txt"
            path.write_text("星光。", encoding="utf-8")
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                doctor.main([str(path), "--out", str(path)])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), "星光。")

    def test_reject_invalid_thresholds(self):
        for option in ("--segment-size 0", "--phrase-length -1", "--chars-per-second nan",
                       "--chars-per-second inf", "--chars-per-second 0"):
            with self.subTest(option=option), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                self.run_demo(*option.split())
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
