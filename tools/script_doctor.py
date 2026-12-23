#!/usr/bin/env python3
"""Review Chinese scripts offline, one sentence per line.

These heuristics can miss cues or flag them incorrectly. They cannot replace
literary judgment. Report language does not change the Chinese keyword lists.
启发式规则可能误判或漏判，不能代替文学判断。
"""

import argparse
import json
import math
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


@dataclass(frozen=True)
class Settings:
    # Measured effective narration rate, including typical sentence pauses.
    # This single-term estimate counts punctuation and adds no separate pause.
    chars_per_second: float = 4.96
    dry_run_threshold: int = 30
    hook_sentences: int = 10
    long_sentence_chars: int = 45
    segment_size: int = 50
    phrase_length: int = 4
    phrase_min_count: int = 3
    phrase_top: int = 10
    prefix_length: int = 2
    prefix_min_count: int = 5


KEYWORDS = {
    "conflict": "抢 争 拦 逼 威胁 不让 拒绝 吵 打 追 逃 危险 死".split(),
    "turn": "突然 却 没想到 原来 竟然 反而 可是 但是 然而 意外".split(),
    "choice": "决定 选择 咬牙 坚持 宁可 主动 站出来 我来 不退".split(),
}
SUSPENSE = "为什么 谁 消失 不见 秘密 不对劲 最后一 只剩".split()
UNUSUAL = "异常 反常 不正常 奇怪 诡异 不可能 居然 从未".split()
HOOK_WORDS = KEYWORDS["conflict"] + KEYWORDS["turn"] + SUSPENSE + UNUSUAL

ACTIONS = ("说 喊 问 答 叫 跑 走 冲 扑 抓 拉 推 抱 躲 站 坐 跳 挥 抬 转身 回头 "
           "望 看 盯 摸 握 救 伸手 踢 砸 摔 拍 敲 伸出 递 牵 低头 "
           "点头 摇头 停下 爬 赶 捡 拿 搬 背起 扛 买 卖 写 抛 撒网 播下 退回 撞 挤 "
           "骂 喘 扶 退后 后退 举起 抽出 伸向 挡 跪 捂 蹲").split()
EMOTIONS = ("哭 笑 泪 吓 怕 恐 惊 慌 怒 愤 气得 急 焦虑 紧张 担心 害羞 发抖 颤 "
            "心疼 难过 伤心 后悔 绝望 高兴 开心 兴奋 激动 犹豫 沉默 松了口气").split()
EXCLUSIONS = ACTIONS + EMOTIONS + sum(KEYWORDS.values(), [])
TIME = "今天 昨天 明天 当天 当晚 次日 清晨 早上 中午 下午 傍晚 晚上 夜里 凌晨 白天 每天 每周 每月 每年".split()
PLACE = "位于 坐落 地点 距离 相距 东侧 西侧 南侧 北侧 东边 西边 南边 北边 在上游 在下游 在对岸 在岛上 在村里 在城里 在仓库 在码头".split()
PROCESS = "然后 接着 随后 一共 总共 合计 共计 总计 依次 分别 首先 最后一步".split()
UNITS = ("年 月 周 天 日 夜 小时 分钟 秒 点 钟头 公里 千米 米 厘米 平方米 亩 斤 公斤 克 吨 "
         "升 毫升 个 台 件 箱 袋 桶 罐 套 盒 卷 提 间 辆 艘 条 只 头 口 人 户 枚 "
         "次 遍 批 处 份 层 格 段 类 筐 把 粒 元 万 亿").split()
NUMBER = r"[\d零〇一二两三四五六七八九十百千万亿半]+"
QUANTITY = re.compile(rf"{NUMBER}(?:[.点]{NUMBER})?\s*(?:{'|'.join(UNITS)})")
CUES = re.compile("先.*?再|" + "|".join(TIME + PLACE + PROCESS + ["小时", "分钟", "公里"]))
# A dot followed by a digit belongs to a decimal, such as 3.19.
LABEL = re.compile(r"^(?:\d+(?:[.．](?!\d)|[、:：)）]|\s+)|[（(]\d+[）)])\s*")
DIALOGUE = re.compile(r'「[^」]+」|“[^”]+”|『[^』]+』|"[^"]+"|(?:说|喊|问|答|道|叫|回应)\s*[:：]\s*\S')
WORD = re.compile(r"[^\W_]+")


def parse_sentences(source: str) -> list[str]:
    sentences = []
    for line in source.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line == "-" or line.startswith(("#", "- ", "-\t")):
            continue
        line = LABEL.sub("", line).strip()
        if line:
            sentences.append(line)
    return sentences


def is_exposition(sentence: str) -> bool:
    """Check a non-dialogue line for a cue and any disqualifying words."""
    if not (QUANTITY.search(sentence) or CUES.search(sentence)):
        return False
    return not any(w in sentence for w in EXCLUSIONS)


def dry_runs(total: int, breaks: set[int], threshold: int) -> list[dict]:
    runs = []
    start = 1
    for i in range(1, total + 2):
        if i in breaks or i == total + 1:
            if i - start >= threshold:
                runs.append({"start": start, "end": i - 1, "length": i - start})
            start = i + 1
    return runs


def repetitions(sentences: list[str], cfg: Settings) -> dict:
    phrases, prefixes = Counter(), Counter()
    size = cfg.phrase_length
    for sentence in sentences:
        words = WORD.findall(sentence)
        if words and len(words[0]) >= cfg.prefix_length:
            prefixes[words[0][:cfg.prefix_length]] += 1
        for word in words:
            phrases.update(word[i:i + size] for i in range(len(word) - size + 1))

    def ranked(counter, minimum, limit=None):
        return [{"text": word, "count": count} for word, count in counter.most_common(limit)
                if count >= minimum]

    return {"phrases": ranked(phrases, cfg.phrase_min_count, cfg.phrase_top),
            "prefixes": ranked(prefixes, cfg.prefix_min_count)}


def analyze(sentences: list[str], cfg: Settings = Settings()) -> dict:
    total = len(sentences)
    if not total:
        raise ValueError("无有效句 / No valid sentences")
    lengths = [len("".join(s.split())) for s in sentences]
    chars = sum(lengths)
    groups = {"dialogue": [], "exposition": [], **{name: [] for name in KEYWORDS}}
    hook_hits = []
    window = min(total, cfg.hook_sentences)
    for i, sentence in enumerate(sentences, 1):
        if DIALOGUE.search(sentence):
            groups["dialogue"].append(i)
        elif is_exposition(sentence):
            groups["exposition"].append(i)
        for name, words in KEYWORDS.items():
            if any(w in sentence for w in words):
                groups[name].append(i)
        if i <= window:
            hits = [word for word in HOOK_WORDS if word in sentence]
            if hits:
                hook_hits.append({"sentence": i, "keywords": hits, "text": sentence})

    metrics = {}
    for name, ids in groups.items():
        unit = "per_100" if name in KEYWORDS else "percent"
        metrics[name] = {"count": len(ids), unit: round(100 * len(ids) / total, 2),
                         "sentences": ids}
        if name in KEYWORDS:
            metrics[name]["keywords"] = KEYWORDS[name]

    segments = []
    for start in range(1, total + 1, cfg.segment_size):
        end = min(start + cfg.segment_size - 1, total)
        segments.append({"start": start, "end": end, "count": end - start + 1,
                         **{name: 0 for name in groups}})
    for name, ids in groups.items():
        for i in ids:
            segments[(i - 1) // cfg.segment_size][name] += 1

    breaks = set(groups["conflict"]) | set(groups["turn"])
    return {
        "settings": asdict(cfg),
        "total_sentences": total, "total_chars": chars,
        "estimated_seconds": round(chars / cfg.chars_per_second, 2),
        **metrics,
        "dry_runs": dry_runs(total, breaks, cfg.dry_run_threshold),
        "hook": {"status": "PASS" if hook_hits else "WARN", "checked": window,
                 "keywords": HOOK_WORDS, "hits": hook_hits},
        "long_sentences": [{"sentence": i, "chars": n} for i, n in enumerate(lengths, 1)
                           if n > cfg.long_sentence_chars],
        **repetitions(sentences, cfg),
        "segments": segments,
    }


def markdown(data: dict, lang: str) -> str:
    def tr(zh, en):
        return en if lang == "en" else zh

    empty = tr("无", "None")
    sep = tr("、", ", ")

    def joined(items):
        return sep.join(map(str, items)) or empty

    def escape(text):
        return re.sub(r"([\\`*_{}\[\]<>|~&])", r"\\\1", text)

    cfg = data["settings"]
    seconds = data["estimated_seconds"]
    hook = data["hook"]
    names = {
        "dialogue": tr("对白", "Dialogue"),
        "exposition": tr("说明书式旁白", "Exposition"),
        "conflict": tr("冲突", "Conflict"),
        "turn": tr("转折", "Turn"),
        "choice": tr("主动选择", "Choice"),
    }
    lines = [
        tr("# 剧本体检报告", "# Script Doctor Report"), "",
        tr("> 启发式标记仅供人工复核。过滤后按正文顺序从 1 开始编号。",
           "> Heuristic flags for human review. Sentences are numbered from 1 after filtering. "
           "All keyword lists and narration rules use Chinese, even in English reports."), "",
        tr(f"共 **{data['total_sentences']} 句**，{data['total_chars']} 字，"
           f"按 {cfg['chars_per_second']} 字/秒估时 {seconds:.2f} 秒（约 {seconds / 60:.2f} 分钟）。",
           f"**{data['total_sentences']} sentences**, {data['total_chars']} characters, "
           f"{seconds:.2f} seconds (~{seconds / 60:.2f} minutes) at {cfg['chars_per_second']} chars/s."), "",
        tr("| 指标 | 命中句数 | 占比或每 100 句命中数 |",
           "| Metric | Sentences | Percent or hits per 100 sentences |"),
        "|---|---:|---:|",
    ]
    if "source" in data:
        lines[0] += " · " + escape(data["source"])
    for key, label in names.items():
        metric = data[key]
        rate = f"{metric['percent']:.2f}%" if "percent" in metric else f"{metric['per_100']:.2f} / 100"
        lines.append(f"| {label} | {metric['count']} | {rate} |")
    if not data["dialogue"]["count"]:
        lines.extend(["", tr("> 未发现引号或冒号引语。逗号引语、无标点对白可能漏记。",
                             "> No quoted or colon-led speech detected. Comma-led or unmarked speech may be missed.")])

    checked = hook["checked"]
    lines.extend(["", tr(f"## 开头钩子（前 {checked} 句）", f"## Opening hook (first {checked} sentences)")
                  + f" · {hook['status']}", ""])
    for hit in hook["hits"]:
        excerpt = escape(hit["text"])
        lines.append(f"- **{hit['sentence']}** · {joined(hit['keywords'])} · {excerpt}")
    if not hook["hits"]:
        lines.append(tr("未命中冲突、转折、悬念或反常词。", "No conflict, turn, suspense or anomaly cues."))

    threshold = cfg["dry_run_threshold"]
    lines.extend(["", tr(f"## 连续无冲突或转折词的段落（至少 {threshold} 句）",
                         f"## Runs without conflict or turn keywords (at least {threshold} sentences)"), ""])
    for run in data["dry_runs"]:
        lines.append(f"- **{run['start']}–{run['end']}** · {run['length']} " + tr("句", "sentences"))
    if not data["dry_runs"]:
        lines.append(empty)

    size = cfg["segment_size"]
    lines.extend(["", tr(f"## 分段小结（每 {size} 句）", f"## Segments ({size} sentences each)"), "",
                  tr("| 句序范围 | 句数 | 对白 | 说明书式旁白 | 冲突 | 转折 | 主动选择 |",
                     "| Range | Sentences | Dialogue | Exposition | Conflict | Turn | Choice |"),
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for seg in data["segments"]:
        counts = [seg[k] for k in ("count", *names)]
        lines.append(f"| {seg['start']}–{seg['end']} | " + " | ".join(map(str, counts)) + " |")

    lines.extend(["", tr("## 命中句序号与词表", "## Sentence numbers and keywords")])
    for key, label in names.items():
        metric = data[key]
        lines.extend(["", f"### {label}", ""])
        if "keywords" in metric:
            lines.extend([tr("词表", "Keywords") + " · " + joined(metric["keywords"]), ""])
        lines.append(tr("句序号", "Sentences") + " · " + joined(metric["sentences"]))

    limit = cfg["long_sentence_chars"]
    lines.extend(["", tr(f"## 长句（超过 {limit} 字）", f"## Long sentences (over {limit} characters)"), ""])
    for item in data["long_sentences"]:
        lines.append(f"- **{item['sentence']}** · {item['chars']} " + tr("字", "characters"))
    if not data["long_sentences"]:
        lines.append(empty)

    n, minimum, top = cfg["phrase_length"], cfg["phrase_min_count"], cfg["phrase_top"]
    p, freq = cfg["prefix_length"], cfg["prefix_min_count"]
    for key, title in [
        ("phrases", tr(f"{n} 字短语（至少 {minimum} 次，前 {top} 项）",
                       f"{n}-character phrases (at least {minimum} occurrences, top {top})")),
        ("prefixes", tr(f"句首 {p} 字（至少 {freq} 次）",
                        f"{p}-character openings (at least {freq} sentences)")),
    ]:
        lines.extend(["", f"## {title}", "",
                      joined(f"{item['text']} × {item['count']}" for item in data[key])])
    return "\n".join(lines) + "\n"


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须是正整数 / Expected a positive integer")
    return number


def positive_speed(value: str) -> float:
    speed = float(value)
    if not math.isfinite(speed) or speed <= 0:
        raise argparse.ArgumentTypeError("语速必须是有限正数 / Expected a finite positive speed")
    return speed


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="剧本体检器 / Script Doctor · 离线分析中文剧本 / Review Chinese scripts offline",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("script", type=Path, help="UTF-8 剧本，一句一行 / UTF-8 script, one sentence per line")
    parser.add_argument("--lang", choices=["zh", "en"], default="zh",
                        help="报告语言，关键词均为中文 / Report language (Chinese keywords in both)")
    parser.add_argument("--out", type=Path, help="另存 Markdown / Write Markdown to this file instead of stdout")
    parser.add_argument("--json", action="store_true", help="向标准输出写入 JSON / Print JSON, also works with --out")
    descriptions = {
        "chars_per_second": "含停顿的有效估时语速（字/秒）/ Effective characters per second, including pauses",
        "dry_run_threshold": "连续无冲突或转折词的最少句数 / Minimum run without conflict or turn cues",
        "hook_sentences": "检查开头钩子的句数 / Opening sentences to check",
        "long_sentence_chars": "长句字数上限 / Flag sentences exceeding this character count",
        "segment_size": "分段小结每段句数 / Sentences per segment",
        "phrase_length": "重复短语字数 / Characters per phrase",
        "phrase_min_count": "重复短语最少出现次数 / Minimum phrase occurrences",
        "phrase_top": "重复短语最多列出条数 / Maximum phrases to list",
        "prefix_length": "句首统计字数 / Characters per opening",
        "prefix_min_count": "相同句首最少出现句数 / Minimum sentences with the same opening",
    }
    for key, default in asdict(Settings()).items():
        parser.add_argument("--" + key.replace("_", "-"), default=default,
                            type=positive_speed if key == "chars_per_second" else positive_int,
                            help=descriptions[key])
    return parser


def main(argv=None) -> int:
    parser = argument_parser()
    args = parser.parse_args(argv)
    cfg = Settings(**{key: getattr(args, key) for key in asdict(Settings())})
    try:
        sentences = parse_sentences(args.script.read_text(encoding="utf-8-sig"))
        data = analyze(sentences, cfg)
        data["source"] = args.script.name
        if not math.isfinite(data["estimated_seconds"]):
            raise ValueError("语速过小，估时超出范围 / Duration out of range")
        if args.out:
            if args.out.exists() and args.out.samefile(args.script):
                raise ValueError("--out 不能覆盖输入剧本 / Cannot overwrite the input script")
            with TemporaryDirectory(dir=args.out.parent) as folder:
                report = Path(folder) / "report.md"
                report.write_text(markdown(data, args.lang), encoding="utf-8")
                report.replace(args.out)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
        elif not args.out:
            sys.stdout.write(markdown(data, args.lang))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    sys.exit(main())
