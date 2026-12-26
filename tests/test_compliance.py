"""全部剧本均为 synthetic（合成）测试样本，临时文件随测试清理。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "tools"
CLI = ROOT / "compliance_check.py"
NOTICE = "机检只报疑似命中，需人工复核，不下违规结论"
SYNTHETIC_CASES = {
    "minors": ("校园霸凌", "逼同学下跪"),
    "vulgar": ("性暗示", "出卖色相"),
    "money_worship": ("金钱至上", "嫁入豪门"),
    "violence": ("血肉横飞", "血债血偿"),
    "superstition": ("算命包准", "作法消灾"),
    "crime": ("冒充客服骗取验证码", "贩卖毒品"),
    "dangerous_imitation": ("挑战徒手爬高楼", "徒手抓电线"),
}


class ComplianceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.script = self.root / "synthetic.txt"
        self.out = self.root / "reports"
        self.lexicon = self.root / "synthetic_lexicon.json"

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *args], cwd=self.root,
            capture_output=True, text=True, encoding="utf-8",
        )

    def check_script(self, content, code, *options):
        self.script.write_text(content, encoding="utf-8")
        result = self.cli(self.script, "--out", self.out, *options)
        self.assertEqual(result.returncode, code, result.stderr)
        report = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["file"], str(self.script))
        self.assertEqual(report["disclaimer"], NOTICE)
        self.assertEqual(report["summary"]["total"], len(report["hits"]))
        self.assertEqual(sum(report["summary"]["by_level"].values()), len(report["hits"]))
        self.assertEqual(sum(report["summary"]["by_category"].values()), len(report["hits"]))
        md = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn(NOTICE, md.splitlines()[:3][2])
        return report

    def test_default_lexicon(self):
        entries = json.loads((ROOT / "lexicon.json").read_text(encoding="utf-8"))
        self.assertTrue(90 <= len(entries) <= 150)
        self.assertEqual({e["category"] for e in entries}, set(SYNTHETIC_CASES))
        self.assertEqual(len({e["term"] for e in entries}), len(entries))
        for category in SYNTHETIC_CASES:
            self.assertTrue(10 <= sum(e["category"] == category for e in entries) <= 25)
        for entry in entries:
            self.assertEqual(set(entry), {"term", "category", "level", "basis"})
            self.assertGreaterEqual(len(entry["term"].strip()), 2)
            self.assertIn(entry["level"], ("high", "medium", "low"))
            self.assertIn("《", entry["basis"])

    def test_synthetic_two_phrases_per_category(self):
        lines = [f"旁白提到「{a}」和「{b}」。" for a, b in SYNTHETIC_CASES.values()]
        report = self.check_script("\n".join(lines), 1)
        self.assertGreater(report["summary"]["by_level"]["high"], 0)
        md = (self.out / "report.md").read_text(encoding="utf-8")
        for number, (category, terms) in enumerate(SYNTHETIC_CASES.items(), 1):
            with self.subTest(category=category):
                hits = [hit for hit in report["hits"] if hit["category"] == category]
                self.assertTrue(set(terms) <= {hit["term"] for hit in hits})
                self.assertEqual(report["summary"]["by_category"][category], len(hits))
                for hit in hits:
                    self.assertEqual(hit["line"], number)
                    self.assertEqual(hit["excerpt"], lines[number - 1])
                    for value in (f"第 {number} 行", *hit.values()):
                        self.assertIn(str(value), md)

    def test_synthetic_clean(self):
        report = self.check_script("清早，小林拉开窗帘。\n阳光照进客厅。", 0)
        self.assertEqual(report["hits"], [])
        self.assertEqual(report["summary"]["by_level"]["high"], 0)

    def test_synthetic_neutral_words(self):
        report = self.check_script("他打了个电话，问杀菌灯多少钱。\n打、杀、钱。", 0)
        self.assertEqual(report["summary"]["by_level"]["high"], 0)
        self.assertEqual(report["hits"], [])

    def test_synthetic_non_high_repetition_and_excerpt(self):
        self.script = self.root / "synthetic.md"
        line = "  " + "雨" * 105 + "血迹，血迹。"
        report = self.check_script(f"\ufeff\n{line}\n血迹，血债血偿。\n金钱\n至上", 0)
        self.assertEqual(report["summary"]["by_level"], {"high": 0, "medium": 1, "low": 2})
        self.assertEqual([hit["line"] for hit in report["hits"]], [2, 3, 3])
        self.assertEqual(report["hits"][0]["excerpt"], line[:100])

    def test_synthetic_replace_lexicon_and_exit_code(self):
        content = "他坚持金钱至上，转身拿走蓝色信封。"
        default = self.check_script(content, 1)
        self.assertEqual(default["summary"]["by_level"]["high"], 1)
        entry = dict(term="蓝色信封", category="crime", level="low", basis="合成测试依据")
        self.lexicon.write_text(json.dumps([entry]), encoding="utf-8")
        custom = self.check_script(content, 0, "--lexicon", self.lexicon)
        self.assertEqual(custom["hits"], [dict(entry, line=1, excerpt=content)])
        self.assertEqual(custom["summary"]["by_level"]["high"], 0)

    def test_help(self):
        result = self.cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--lexicon", result.stdout)

    def test_synthetic_argument_and_file_errors(self):
        self.assertEqual(self.cli(self.script).returncode, 2)
        self.assertEqual(self.cli(self.script, "--out", self.out).returncode, 2)
        self.script.write_bytes(b"\xff")
        self.assertEqual(self.cli(self.script, "--out", self.out).returncode, 2)
        self.script.write_text("合成样本", encoding="utf-8")
        self.assertEqual(self.cli(self.script, "--out", self.script).returncode, 2)

    def test_synthetic_invalid_lexicon(self):
        self.script.write_text("钱", encoding="utf-8")
        entry = dict(term="合成短语", category="crime", level="low", basis="合成依据")
        for data in ("{", "{}", "[{}]", json.dumps([dict(entry, term="钱")]),
                     json.dumps([dict(entry, level="unknown")]),
                     json.dumps([dict(entry, category="unknown")])):
            with self.subTest(data=data):
                self.lexicon.write_text(data, encoding="utf-8")
                result = self.cli(self.script, "--out", self.out, "--lexicon", self.lexicon)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
