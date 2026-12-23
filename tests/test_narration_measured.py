"""Synthetic coverage for measured planning and read-only merge suggestions."""

from contextlib import redirect_stderr, redirect_stdout
import copy
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import narration_estimate as estimate


class MeasuredNarrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "input"
        self.work = self.base / "work_ep01"
        self.work.mkdir(parents=True)
        self.script = self.root / "script.txt"
        self.out = self.root / "output"

    def rows(self, texts, speakers=None):
        entries = [dict(shot=n, narration=text, speaker=(speakers[n - 1] if speakers else None))
                   for n, text in enumerate(texts, 1)]
        return estimate.normalize_shots(Path("synthetic.json"), entries, True)

    def run_cli(self, *options):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return estimate.main(["1", "--base", str(self.base), "--out", str(self.out),
                                  "--caliber", "measured", *options])

    def test_measured_model(self):
        model = estimate.measured_model()
        self.assertEqual(model["rate_cps"], 5.7)
        self.assertEqual(model["overhead_s"], 0.25)
        self.assertEqual(model["caliber"], "measured")

    def test_measured_counts_punctuation_and_excludes_speaker(self):
        rows = self.rows(["【Guide】 星光，亮了！", "…", "【标题卡】星图"])
        result = estimate.predict(rows, estimate.measured_model(), 100)
        self.assertEqual(result["total_chars"], 6)
        self.assertEqual(result["voiced_shots"], 1)
        self.assertAlmostEqual(result["predicted_s"], 6 / 5.7 + 0.25)

    def test_display_math_and_headroom(self):
        table, groups = estimate.display_analysis(self.rows(["灯亮。", "风停。", "云散。", "星现。", "桥开。"] ))
        row = table[0]
        self.assertEqual(row["char_count"], 3)
        self.assertAlmostEqual(row["speech_s"], 3 / 5.7)
        self.assertEqual(row["predicted_cps"], 5.7)
        self.assertEqual(row["min_display_s"], 0.5)
        self.assertAlmostEqual(row["recommended_display_s"], 3 / 5.7 + 0.25)
        self.assertAlmostEqual(row["headroom_s"], 3 / 5.7 - 0.5)
        self.assertEqual(groups[0]["char_count"], 15)

    def test_prediction_does_not_mutate_rows(self):
        rows = self.rows(["星光。", "风铃。"])
        original = copy.deepcopy(rows)
        estimate.predict(rows, estimate.measured_model(), 20)
        self.assertEqual(rows, original)

    def test_measured_boundary_includes_equality(self):
        rows = self.rows(["桥开。"])
        duration = 3 / 5.7 + 0.25
        result = estimate.predict(rows, estimate.measured_model(), duration)
        self.assertFalse(result["target"]["over"])
        self.assertTrue(estimate.predict(rows, estimate.measured_model(), duration - 0.001)["target"]["over"])

    def test_each_row_is_one_sentence_even_with_multiple_punctuation_marks(self):
        result = estimate.predict(self.rows(["灯亮。风停。"]), estimate.measured_model(), 100)
        self.assertAlmostEqual(result["predicted_s"], 6 / 5.7 + 0.25)
        self.assertEqual(len(result["min_display_table"]), 1)

    def test_all_silent_rows(self):
        result = estimate.predict(self.rows(["…", "（标题卡）星图"]), estimate.measured_model(), 10)
        self.assertEqual(result["predicted_s"], 0)
        self.assertEqual(result["min_display_table"], [])
        self.assertEqual(result["merge_suggestions"], [])

    def test_default_threshold_and_cap_boundaries(self):
        _, groups = estimate.display_analysis(self.rows(["abcdefghi"] * 5))
        self.assertEqual([group["sentence_indices"] for group in groups], [[1, 2], [3, 4]])
        _, groups = estimate.display_analysis(self.rows(["abcdefgh"] * 4))
        self.assertEqual(groups[0]["sentence_indices"], [1, 2, 3])
        self.assertEqual(groups[0]["char_count"], 24)

    def test_short_threshold_is_configurable(self):
        rows = self.rows(["abcd", "efgh"])
        self.assertEqual(estimate.display_analysis(rows, 3)[1], [])
        self.assertEqual(len(estimate.display_analysis(rows, 4)[1]), 1)

    def test_group_cap_is_configurable(self):
        rows = self.rows(["ab", "cd", "ef"])
        self.assertEqual(estimate.display_analysis(rows, 9, 3)[1], [])
        self.assertEqual(estimate.display_analysis(rows, 9, 4)[1][0]["sentence_indices"], [1, 2])

    def test_invalid_merge_settings(self):
        for value in (0, -1, True, 2.5, "9"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                estimate.display_analysis(self.rows(["ab"]), value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                estimate.display_analysis(self.rows(["ab"]), 9, value)

    def test_speaker_change_breaks_group(self):
        rows = self.rows(["ab", "cd", "ef", "gh"], ["Guide", "Guide", "Pilot", "Pilot"])
        _, groups = estimate.display_analysis(rows)
        self.assertEqual([g["sentence_indices"] for g in groups], [[1, 2], [3, 4]])
        self.assertEqual([g["speaker"] for g in groups], ["Guide", "Pilot"])

    def test_tags_override_speaker_and_are_not_counted(self):
        rows = self.rows(["【Pilot】ab", "【Pilot】cd"], ["Guide", "Guide"])
        table, groups = estimate.display_analysis(rows)
        self.assertEqual([r["char_count"] for r in table], [2, 2])
        self.assertEqual(groups[0]["speaker"], "Pilot")

    def test_long_sentence_breaks_group(self):
        _, groups = estimate.display_analysis(self.rows(["ab", "cd", "abcdefghij", "ef", "gh"]))
        self.assertEqual([g["sentence_indices"] for g in groups], [[1, 2], [4, 5]])

    def test_silent_row_breaks_group(self):
        _, groups = estimate.display_analysis(self.rows(["ab", "cd", "…", "ef", "gh"]))
        self.assertEqual([g["sentence_indices"] for g in groups], [[1, 2], [4, 5]])

    def test_merged_display_keeps_original_pauses(self):
        _, groups = estimate.display_analysis(self.rows(["ab", "cd", "ef"]))
        group = groups[0]
        self.assertEqual(group["combined_text"], "abcdef")
        self.assertEqual(group["min_display_s"], 1)
        self.assertAlmostEqual(group["speech_s"], 6 / 5.7)
        self.assertAlmostEqual(group["recommended_display_s"], 6 / 5.7 + 3 * 0.25)
        self.assertIn("same-speaker", group["reason"])

    def test_script_reader_numbering_headers_and_speaker(self):
        self.script.write_text("# Script\n- Notes\n## Body\n1. 【Guide】星光亮了。\n2 【Guide】风铃响了。\n## Notes\nignore me\n", encoding="utf-8")
        _, rows = estimate.read_script(self.script, True)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["shot"] for r in rows], [1, 2])
        self.assertEqual(rows[0]["speaker"], "Guide")

    def test_script_reader_preserves_silent_title_cards(self):
        self.script.write_text("1 【标题卡】星图\n2 【Guide】星光。\n", encoding="utf-8")
        _, rows = estimate.read_script(self.script)
        self.assertEqual([r["chars_all"] for r in rows], [0, 3])

    def test_script_reader_preserves_decimal_prefixes(self):
        self.script.write_text("3.5米。\n2. 4.5米。\n3.风铃响了。\n", encoding="utf-8")
        _, rows = estimate.read_script(self.script)
        self.assertEqual([r["shot"] for r in rows], [1, 2, 3])
        self.assertEqual([r["narration"] for r in rows], ["3.5米。", "4.5米。", "风铃响了。"])

    def test_measured_longest_shots_use_selected_count(self):
        result = estimate.predict(self.rows(["abcd", "a!!!!!"]), estimate.measured_model(), 0.1)
        self.assertEqual(result["target"]["longest_shots"], [2, 1])

    def test_auto_prediction_and_measured_table_keep_distinct_counting(self):
        result = estimate.predict(self.rows(["灯亮！"]), dict(rate_cps=2, overhead_s=1), 100)
        self.assertEqual(result["total_chars"], 2)
        self.assertEqual(result["predicted_s"], 2)
        self.assertEqual(result["min_display_table"][0]["char_count"], 3)
        self.assertAlmostEqual(result["min_display_table"][0]["speech_s"], 3 / 5.7)

    def test_invalid_script_and_speaker(self):
        for text in ("# Empty\n", "1 ab\n1 cd\n"):
            self.script.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                estimate.read_script(self.script)
        with self.assertRaises(ValueError):
            self.rows(["ab"], [123])

    def test_measured_episode_needs_no_ffprobe_or_recordings(self):
        (self.work / "shots.json").write_text(json.dumps([dict(shot=1, narration="星光。")]), encoding="utf-8")
        with patch.object(estimate.shutil, "which", return_value=None), patch.object(estimate, "probe") as probe:
            self.assertEqual(self.run_cli(), 0)
            probe.assert_not_called()
        report = json.loads((self.out / "report.json").read_text())
        self.assertEqual(report["caliber"], "measured")
        self.assertEqual(report["validation"], {})

    def test_script_cli_exports_and_leaves_input_unchanged(self):
        self.script.write_text("1 【Guide】灯亮。\n2 【Guide】风停。\n", encoding="utf-8")
        before = self.script.read_bytes()
        self.assertEqual(self.run_cli("--script-file", str(self.script), "--lang", "en"), 0)
        self.assertEqual(self.script.read_bytes(), before)
        report = json.loads((self.out / "report.json").read_text())
        table = json.loads((self.out / "min_display.json").read_text())
        self.assertEqual(table, report["min_display_table"])
        with (self.out / "min_display.csv").open(newline="", encoding="utf-8") as stream:
            exported = list(csv.DictReader(stream))
        self.assertEqual(exported[0]["text"], table[0]["text"])
        self.assertEqual(float(exported[0]["speech_s"]), table[0]["speech_s"])
        markdown = (self.out / "report.md").read_text()
        self.assertIn("Sentence speed", markdown)
        self.assertIn("Short-sentence merge suggestions", markdown)
        self.assertIn("reference-voice", markdown)

    def test_error_rerun_clears_stale_table_exports(self):
        self.script.write_text("灯亮。\n风停。\n", encoding="utf-8")
        self.assertEqual(self.run_cli("--script-file", str(self.script)), 0)
        self.assertEqual(self.run_cli("--script-file", str(self.script), "--target", "nan"), 2)
        self.assertEqual(json.loads((self.out / "min_display.json").read_text()), [])
        with (self.out / "min_display.csv").open(newline="", encoding="utf-8") as stream:
            self.assertEqual(list(csv.DictReader(stream)), [])

    def test_reject_script_with_auto_calibration(self):
        self.script.write_text("灯亮。\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "requires"):
            estimate.estimate(self.base, 1, 100, script_file=self.script)

    def test_reports_cannot_overwrite_script(self):
        self.out.mkdir()
        for filename in estimate.REPORT_FILES:
            source = self.out / filename
            source.write_text("灯亮。\n", encoding="utf-8")
            before = source.read_bytes()
            self.assertEqual(self.run_cli("--script-file", str(source)), 2)
            self.assertEqual(source.read_bytes(), before)

    def test_cli_merge_settings_change_suggestions(self):
        self.script.write_text("ab\ncd\nef\n", encoding="utf-8")
        self.assertEqual(self.run_cli("--script-file", str(self.script),
                                     "--merge-short-threshold", "2", "--merge-max-chars", "4"), 0)
        report = json.loads((self.out / "report.json").read_text())
        self.assertEqual(report["merge_settings"], dict(short_threshold=2, max_chars=4))
        self.assertEqual(report["merge_suggestions"][0]["sentence_indices"], [1, 2])

    def test_cli_rejects_nonpositive_merge_settings(self):
        for option in ("--merge-short-threshold", "--merge-max-chars"):
            with self.subTest(option=option), self.assertRaises(SystemExit) as caught:
                self.run_cli(option, "0")
            self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
