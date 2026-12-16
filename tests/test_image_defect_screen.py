"""Exercise both review passes using temporary, synthetic stills."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest

from PIL import Image

from tools import image_defect_screen as screen


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "stills"
        self.src.mkdir()
        self.out = self.root / "visual"
        self.script = self.root / "script.json"
        self.rows = []
        for i, name in enumerate(["a.png", "b.jpg", "c.PNG", "d.jpeg", "圆.png"]):
            Image.new("RGB", (120, 200), (50 * i, 0, 200)).save(self.src / name)
            self.rows.append(dict(file=name, sentence=f"Panel {i} glows.", ep=1, line=i + 1,
                                  characters="A", scene="lab", speaker=""))
        screen.save(self.script, self.rows[::-1])

    def cli(self, command, *options, expected=0, semantic=False):
        cmd = [command, "--out", self.out, "--source", self.src, *options]
        if semantic:
            cmd.extend(["--script", self.script])
        stream = StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            code = screen.main(list(map(str, cmd)))
        self.assertEqual(code, expected, stream.getvalue())
        return stream.getvalue()

    def prepare(self, semantic=False):
        self.cli("prepare", "--cols", 2, "--rows", 2, "--width", 140, "--height", 220, semantic=semantic)
        self.pages = sorted((self.out / "reviews").glob("*.json"))
        self.first = self.pages[0]

    def reviewed(self):
        for page in self.pages:
            info = screen.read(page)
            for d in info["decisions"]:
                d["status"] = "ok"
            screen.save(page, info)
        return screen.read(self.first)

    def test_grid_coverage_and_unicode(self):
        self.prepare()
        m = screen.read(self.out / "manifest.json")
        self.assertEqual([len(names) for names in m["sheets"].values()], [4, 1])
        with Image.open(self.out / "sheets/sheet-001.jpg") as image:
            self.assertEqual(image.size, (280, 2 * (220 + screen.LABEL)))
        self.assertEqual(screen.read(self.out / "sheets/sheet-002.json"), [{"file": "圆.png"}])
        self.cli("prepare", expected=2)
        self.cli("merge", expected=2)
        self.assertFalse((self.out / "reviewed.json").exists())

    def test_invalid_inputs(self):
        self.cli("prepare", "--cols", 0, expected=2)
        self.cli("prepare", "--height", -1, expected=2)
        self.cli("prepare", "--out", self.src, expected=2)
        for data in (self.rows[:-1], self.rows + [self.rows[0]], self.rows[:-1] + [self.rows[0]],
                     [dict(self.rows[0], sentence="  ")] + self.rows[1:], {}):
            screen.save(self.script, data)
            self.cli("prepare", semantic=True, expected=2)

    def test_suspect_zoom_and_clear(self):
        self.prepare()
        page = self.reviewed()
        d = page["decisions"][0]
        d["status"] = "suspect"
        screen.save(self.first, page)
        self.cli("zoom")
        self.assertEqual(screen.read(self.out / "zoom/zoom-001.json"), [{"file": "a.png"}])
        with Image.open(self.out / "zoom/zoom-001.jpg") as im:
            self.assertGreater(im.width, 280)
        self.cli("merge", expected=2)
        d.update(status="ok", enlarged=True)
        screen.save(self.first, page)
        self.assertIn("总评 PASS", self.cli("merge"))
        self.assertEqual(screen.read(self.out / "report.json")["enlarged"], 1)
        self.assertEqual(screen.read(self.out / "candidates.json"), [])
        self.assertEqual(len(screen.read(self.out / "reviewed.json")), 5)

    def test_missing_duplicate_extra_and_swapped(self):
        self.prepare()
        page = self.reviewed()
        rows = page["decisions"]
        for changed in (rows[:-1], rows + [rows[0]], rows[:-1] + [rows[1]],
                        rows[:-1] + [dict(rows[0], file="extra.png")]):
            screen.save(self.first, dict(page, decisions=changed))
            self.cli("merge", expected=2)
        screen.save(self.first, dict(page, sheet="sheet-002"))
        self.cli("merge", expected=2)
        screen.save(self.first, page)
        self.pages[1].rename(self.out / "missing.json")
        self.cli("merge", expected=2)

    def test_changed_inputs(self):
        self.prepare(True)
        self.reviewed()
        screen.save(self.script, [dict(self.rows[0], sentence="Changed.")] + self.rows[1:])
        self.cli("merge", semantic=True, expected=2)
        screen.save(self.script, self.rows)
        self.cli("merge", semantic=True)
        (self.src / "a.png").write_bytes(b"changed")
        self.cli("merge", semantic=True, expected=2)

    def test_invalid_visual_decisions(self):
        self.prepare()
        page = self.reviewed()
        candidate = dict(file="a.png", status="candidate", enlarged=True, confidence=.8,
                         type="composition", reason="The panel floats.")
        for key, value in (("enlarged", False), ("enlarged", 1), ("status", "pending"),
                           ("type", "character"), ("confidence", True), ("confidence", 1.01),
                           ("confidence", -.1), ("reason", " ")):
            with self.subTest(key=key, value=value):
                page["decisions"][0] = dict(candidate, **{key: value})
                screen.save(self.first, page)
                self.cli("merge", expected=2)

    def test_confidence_bands_and_english(self):
        self.prepare()
        page = self.reviewed()
        for d, confidence in zip(page["decisions"], (.69, .85, .70, 1)):
            d.update(status="candidate", enlarged=True, type="text", confidence=confidence, reason="X | Y")
        screen.save(self.first, page)
        console = self.cli("merge", "--lang", "en", expected=1)
        report = screen.read(self.out / "report.json")
        self.assertEqual(report["confidence"], {"low": 1, "medium": 1, "high": 2})
        self.assertEqual(report["types"], {"text": 4})
        self.assertEqual(report["scores"]["visual"], {"candidates": 4})
        candidates = screen.read(self.out / "candidates.json")
        self.assertEqual([c["confidence"] for c in candidates], [1, .85, .70, .69])
        md = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Overall WARN", console)
        self.assertNotRegex(md + console, "[一-鿿]")
        self.assertIn("X ｜ Y", md)

    def test_semantic_quote_and_mode(self):
        self.prepare(True)
        self.assertEqual(screen.read(self.out / "sheets/sheet-001.json"), self.rows[:4])
        page = self.reviewed()
        d = page["decisions"][0]
        d.update(status="candidate", type="action", confidence=.8, reason="The panel is dark.")
        screen.save(self.first, page)
        self.cli("merge", semantic=True, expected=2)
        d["reason"] = "Panel 0 glows. The panel is dark."
        screen.save(self.first, page)
        self.cli("merge", expected=2)
        self.cli("merge", semantic=True, expected=1)
        self.assertIn("主体或动作错位", (self.out / "report.md").read_text(encoding="utf-8"))

    def test_union_and_truth(self):
        self.prepare()
        page = self.reviewed()
        for d in page["decisions"][:2]:
            d.update(status="candidate", enlarged=True, type="face", confidence=.7, reason="Extra eye.")
        screen.save(self.first, page)
        self.cli("merge", expected=1)
        visual = self.out
        self.out = self.root / "semantic"
        self.prepare(True)
        page = self.reviewed()
        for i in (1, 2):
            page["decisions"][i].update(status="candidate", type="prop_scene", confidence=.9,
                                        reason=f"Panel {i} glows. No panel visible.")
        screen.save(self.first, page)
        truth = self.root / "truth.json"
        for bad in (["missing.png"], ["a.png", "a.png"]):
            screen.save(truth, bad)
            self.cli("merge", "--truth", truth, semantic=True, expected=2)
        screen.save(truth, ["a.png", "c.PNG"])
        self.cli("merge", "--truth", truth, "--visual", visual, semantic=True, expected=1)
        metrics = screen.read(self.out / "report.json")["scores"]
        self.assertEqual(metrics["visual"]["recall"], .5)
        self.assertEqual(metrics["semantic"]["precision"], .5)
        self.assertEqual(metrics["union"], dict(candidates=3, hits=2, positives=2, recall=1, precision=2/3))
        union = screen.read(self.out / "union.json")
        self.assertEqual([r["file"] for r in union], ["b.jpg", "c.PNG", "a.png"])
        self.assertEqual(set(union[0]), {"file", "confidence", "visual", "semantic"})

    def test_undefined_metrics(self):
        self.assertEqual(screen.score([], set()),
                         dict(candidates=0, hits=0, positives=0, recall=None, precision=None))


if __name__ == "__main__":
    unittest.main()
