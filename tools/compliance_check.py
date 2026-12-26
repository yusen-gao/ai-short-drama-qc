"""离线逐行检查剧本中的疑似风险短语。"""

import argparse
import html
import json
from pathlib import Path

DISCLAIMER = "机检只报疑似命中，需人工复核，不下违规结论"
DEFAULT_LEXICON = Path(__file__).with_name("lexicon.json")
LEVELS = ("high", "medium", "low")
CATEGORIES = {
    "minors": "涉未成年",
    "vulgar": "低俗色情暗示",
    "money_worship": "拜金炫富",
    "violence": "暴力血腥与以暴制暴",
    "superstition": "封建迷信",
    "crime": "违法犯罪美化",
    "dangerous_imitation": "危险行为模仿风险",
}


def load_lexicon(path):
    entries = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("词库应为非空 JSON 数组")
    for index, entry in enumerate(entries, 1):
        fields = ("term", "category", "level", "basis")
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(key), str) and entry[key].strip() for key in fields
        ):
            raise ValueError(f"词库第 {index} 条的 term、category、level、basis 应为非空字符串")
        if len(entry["term"].strip()) < 2:
            raise ValueError(f"词库第 {index} 条的短语须至少两个字")
        if entry["category"] not in CATEGORIES or entry["level"] not in LEVELS:
            raise ValueError(f"词库第 {index} 条的类别或等级无效")
    return entries


def scan(path, entries):
    hits = []
    by_level = dict.fromkeys(LEVELS, 0)
    by_category = dict.fromkeys(CATEGORIES, 0)
    with path.open(encoding="utf-8-sig") as script:
        for number, line in enumerate(script, 1):
            line = line.rstrip("\n")
            for entry in entries:
                if entry["term"] in line:
                    hits.append({**entry, "line": number, "excerpt": line[:100]})
                    by_level[entry["level"]] += 1
                    by_category[entry["category"]] += 1
    return {
        "file": str(path),
        "disclaimer": DISCLAIMER,
        "summary": {"total": len(hits), "by_level": by_level, "by_category": by_category},
        "hits": hits,
    }


def markdown(report):
    summary = report["summary"]
    lines = [
        "# 剧本合规机检报告", "", f"> {report['disclaimer']}", "",
        f"文件　<code>{html.escape(report['file'])}</code>", "",
        f"## 共 {summary['total']} 条命中", "",
        " ｜ ".join(f"{key} {count}" for key, count in summary["by_level"].items()),
        "", "| 类别 | 命中数 |", "| --- | ---: |",
    ]
    for key, count in summary["by_category"].items():
        lines.append(f"| {CATEGORIES[key]}（{key}） | {count} |")
    lines.extend(["", "## 命中明细", ""])
    if not report["hits"]:
        lines.append("未命中词库短语。")
    for hit in report["hits"]:
        lines.extend([
            f"### 第 {hit['line']} 行 · {hit['category']} · {hit['level']}",
            "",
            f"- 短语　<code>{html.escape(hit['term'])}</code>",
            f"- 原文　<code>{html.escape(hit['excerpt'])}</code>",
            f"- 依据　{html.escape(hit['basis'])}",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=DISCLAIMER, allow_abbrev=False)
    parser.add_argument("script", type=Path, help="UTF-8 剧本（.txt 或 .md）")
    parser.add_argument("--out", type=Path, required=True, help="报告输出目录")
    parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON, help="替代 JSON 词库")
    args = parser.parse_args()
    if args.script.suffix.lower() not in {".txt", ".md"}:
        parser.error("剧本应为 .txt 或 .md 文件")
    try:
        entries = load_lexicon(args.lexicon)
        report = scan(args.script, entries)
        md_path = args.out / "report.md"
        json_path = args.out / "report.json"
        for target in (md_path, json_path):
            if target.exists() and (target.samefile(args.script) or target.samefile(args.lexicon)):
                parser.error(f"输出文件会覆盖剧本或词库 {target}")
        args.out.mkdir(parents=True, exist_ok=True)
        md_path.write_text(markdown(report), encoding="utf-8")
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return int(report["summary"]["by_level"]["high"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
