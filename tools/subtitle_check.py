#!/usr/bin/env python3
"""Check ASS timing, reading speed and voiceover alignment."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


SECOND = 1_000_000  # 统一用整数微秒判断边界，输出时再换算成秒
LEVELS = ("PASS", "WARN", "FAIL")
CHECKS = {
    "timeline": "ASS 时间轴",
    "reading": "阅读速度",
    "ending": "字幕末尾与成片",
    "alignment": "逐镜配音",
    "coverage": "分镜覆盖",
}


CHECKS_EN = {
    "timeline": "ASS timeline",
    "reading": "Reading speed",
    "ending": "Subtitle end vs. video",
    "alignment": "Voiceover alignment",
    "coverage": "Storyboard coverage",
}


def seconds(us):
    return None if us is None else us / SECOND


def timestamp(value, en=False):
    match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d)\.(\d{1,3})", value)
    if not match:
        raise ValueError((f"Invalid timestamp {value!r}" if en else f"时间格式错误 {value!r}"))
    h, m, s, fraction = match.groups()
    return (int(h) * 3600 + int(m) * 60 + int(s)) * SECOND + int(fraction.ljust(6, "0"))


def probe(path, en=False):
    """只允许 ffprobe 读取本地文件，取容器时长。"""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
             "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, errors="replace", timeout=20,
            env={k: v for k, v in os.environ.items() if k != "FFREPORT"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError((f"Could not run ffprobe for {path.name} ({exc})"
            if en else f"{path.name} 无法运行 ffprobe，{exc}")) from exc
    raw = proc.stdout.strip()
    if proc.returncode or not re.fullmatch(r"\d+(?:\.\d{1,6})?", raw):
        raise ValueError((f"Could not measure duration for {path.name} "
                          f"({proc.stderr.strip() or raw or 'no output'})"
            if en else f"{path.name} 无法测得时长，{proc.stderr.strip() or raw or '无输出'}"))
    whole, _, fraction = raw.partition(".")
    duration = int(whole) * SECOND + int(fraction.ljust(6, "0"))
    if duration <= 0:
        raise ValueError((f"Duration must be positive for {path.name}"
            if en else f"{path.name} 时长必须为正"))
    return duration


@dataclass
class Event:
    line: int
    start: int
    end: int
    style: str
    name: str
    shot: int | None
    text: str

    def reading(self):
        visible = re.sub(r"\{[^}]*\}|\\[Nnh]|\s", "", self.text)
        duration = self.end - self.start
        fast = len(visible) * SECOND > 6 * duration
        return dict(line=self.line, name=self.name, shot=self.shot, style=self.style,
                    text=self.text, start_s=seconds(self.start), end_s=seconds(self.end),
                    duration_s=seconds(duration), chars=len(visible),
                    cps=round(len(visible) * SECOND / duration, 6),
                    status="WARN" if fast else "PASS")


def parse_ass(path, issue, en=False):
    events = []
    count = 0
    inside = False
    fields = []
    for line, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        raw = raw.strip()
        if raw.startswith("["):
            inside = raw.lower() == "[events]"
            fields = []
            continue
        key, sep, body = raw.partition(":")
        if not inside or not sep:
            continue
        if key.strip().lower() == "format":
            fields = [k.strip().lower() for k in body.split(",")]
            continue
        if key.strip().lower() != "dialogue":
            continue
        count += 1
        try:
            if not {"start", "end", "style", "name"} <= set(fields) or fields[-1] != "text":
                raise ValueError(("Invalid Events Format. Text must be the last field"
                    if en else "缺少有效的 Events Format，Text 须在末列"))
            # Text 可以包含英文逗号。
            values = body.split(",", len(fields) - 1)
            if len(values) != len(fields):
                raise ValueError(("Too few fields" if en else "字段不足"))
            row = dict(zip(fields, (v.strip() for v in values)))
            start, end = timestamp(row["start"], en), timestamp(row["end"], en)
            if end <= start:
                raise ValueError(("End time must be later than start time" if en else "结束时间未晚于开始时间"))
            match = re.fullmatch(r"shot(\d+)", row["name"], re.I)
            shot = int(match[1]) if match else None
            if not shot:
                issue("coverage", "WARN", "invalid_name",
                      (f"Line {line} has no valid shot number in Name={row['name']!r}"
                          if en else f"第 {line} 行 Name={row['name']!r} 无有效镜号"), line=line)
            events.append(Event(line, start, end, row["style"], row["name"], shot or None, row["text"]))
        except ValueError as exc:
            issue("timeline", "FAIL", "invalid_event", (f"Line {line} · {exc}" if en else f"第 {line} 行 {exc}"), line=line)
    if not events:
        issue("timeline", "FAIL", "no_events", ("No usable Dialogue events" if en else "没有可用的 Dialogue 事件"))
    return count, events


def check_timeline(events, issue, en=False):
    for prev, cur in zip(events, events[1:]):
        if cur.start < prev.start:
            issue("timeline", "FAIL", "out_of_order",
                  (f"Line {cur.line} starts before line {prev.line}"
                      if en else f"第 {cur.line} 行开始时间早于第 {prev.line} 行"), line=cur.line)
    # 在时间顺序上维护最远结束点，嵌套事件不会制造虚假的空档。
    frontier = None
    for cur in sorted(events, key=lambda e: e.start):
        if frontier:
            gap = cur.start - frontier.end
            pair = (f"Lines {frontier.line} and {cur.line}"
                if en else f"第 {frontier.line}、{cur.line} 行")
            if gap < 0:
                overlap = seconds(min(cur.end, frontier.end) - cur.start)
                issue("timeline", "FAIL", "overlap", (f"{pair} overlap by {overlap:g} s"
                    if en else f"{pair} 重叠 {overlap:g} 秒"),
                      lines=[frontier.line, cur.line], overlap_s=overlap)
            elif gap > 2 * SECOND:
                issue("timeline", "WARN", "gap", (f"{pair} have a gap of {seconds(gap):g} s"
                    if en else f"{pair} 间隙 {seconds(gap):g} 秒"),
                      lines=[frontier.line, cur.line], gap_s=seconds(gap))
        if not frontier or cur.end > frontier.end:
            frontier = cur


def display_time(group):
    """同镜取显示区间的并集，不计空白，也不重复计重叠。"""
    total = last = 0
    for event in sorted(group, key=lambda e: e.start):
        total += max(0, event.end - max(last, event.start))
        last = max(last, event.end)
    return total


def storyboard(path, en=False):
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list) or not rows:
        raise ValueError(("shots.json must contain a nonempty list"
            if en else "shots.json 应为非空列表"))
    shots = set()
    for i, row in enumerate(rows, 1):
        number = row.get("shot") if isinstance(row, dict) else None
        if type(number) is not int or number < 1 or number in shots:
            raise ValueError((f"Invalid or duplicate shot number in shots.json entry {i}"
                if en else f"shots.json 第 {i} 项镜号无效或重复"))
        shots.add(number)
    return shots


def audio_files(directory, en=False):
    files = {}
    for path in directory.iterdir():
        match = re.fullmatch(r"shot_(\d+)\.mp3", path.name, re.I)
        if match and path.is_file():
            number = int(match[1])
            if number < 1 or number in files:
                raise ValueError((f"Invalid or duplicate shot number in {path.name}"
                    if en else f"配音镜号无效或重复 {path.name}"))
            files[number] = path
    return files


def alignment(groups, files, issue, en=False):
    rows = []
    for shot in sorted(groups.keys() | files.keys()):
        group = groups.get(shot, [])
        sub = display_time(group) if group else None
        audio = delta = None
        status, note = "PASS", ("OK" if en else "正常")
        if shot in files:
            try:
                audio = probe(files[shot], en=True) if en else probe(files[shot])
            except ValueError as exc:
                status, note = "FAIL", str(exc)
                issue("alignment", status, "audio_error", (f"Shot {shot} · {note}" if en else f"镜 {shot} {note}"), shot=shot)

        if shot not in files:
            if all(e.style.lower() == "title" for e in group):
                note = ("Title card without voiceover as expected" if en else "标题卡，正常无配音")
                kind = "silent_title"
            else:
                status, note, kind = "WARN", ("Subtitle without voiceover" if en else "有字幕无配音"), "missing_audio"
                issue("alignment", status, kind, (f"Shot {shot} · {note}" if en else f"镜 {shot} {note}"), shot=shot)
        elif not group:
            kind = "missing_subtitle"
            issue("alignment", "WARN", kind, (f"Shot {shot} · Voiceover without subtitles"
                if en else f"镜 {shot} 有配音无字幕"), shot=shot)
            status = "FAIL" if audio is None else "WARN"
            note = ("Voiceover without subtitles" if en else "有配音无字幕") if audio else ("Voiceover without subtitles. Duration unavailable"
                if en else "有配音无字幕，测时失败")
        elif audio is None:
            kind = "audio_error"
        else:
            kind = "paired"
            delta = sub - audio
            if abs(delta) > 800_000:
                status = "FAIL" if abs(delta) > 1_500_000 else "WARN"
                note = (f"Subtitles are {abs(seconds(delta)):.6f} s "
                        f"{'longer' if delta > 0 else 'shorter'} than the voiceover"
                    if en else f"字幕比配音{'长' if delta > 0 else '短'} {abs(seconds(delta)):.6f} 秒")
                issue("alignment", status, "deviation", (f"Shot {shot} · {note}" if en else f"镜 {shot} {note}"),
                      shot=shot, delta_s=seconds(delta))
        rows.append(dict(shot=shot, lines=[e.line for e in group], subtitle_s=seconds(sub),
                         audio_s=seconds(audio), delta_s=seconds(delta),
                         kind=kind, status=status, note=note))
    return rows


def inspect(ep, base, en=False):
    directory = base / f"work_{ep}"
    issues = []
    checks = dict.fromkeys(CHECKS, "PASS")

    def issue(check, status, code, message, **data):
        issues.append(dict(check=check, status=status, code=code, message=message, **data))
        checks[check] = max(checks[check], status, key=LEVELS.index)

    def read(check, fn, *args):
        try:
            return fn(*args, en=True) if en else fn(*args)
        except (ValueError, OSError) as exc:
            issue(check, "FAIL", "input_error", str(exc))
            return None

    parsed = read("timeline", parse_ass, directory / f"subs_{ep}.ass", issue)
    count, events = parsed or (0, [])
    check_timeline(events, issue, en)
    readings = [e.reading() for e in events]
    groups = defaultdict(list)
    for event, row in zip(events, readings):
        if row["status"] == "WARN":
            issue("reading", "WARN", "fast",
                  (f"Line {event.line} {event.name} · reading speed {row['cps']} characters/s"
                      if en else f"第 {event.line} 行 {event.name} 阅读速度 {row['cps']} 字/秒"), line=event.line)
        if event.shot:
            groups[event.shot].append(event)

    video = read("ending", probe, base / f"{ep}-final.mp4")
    end = max((e.end for e in events), default=None)
    delta = None
    if not events:
        for check in ("reading", "ending", "coverage", "alignment"):
            issue(check, "FAIL", "unavailable", ("Cannot check without valid subtitles" if en else "无有效字幕，无法完成检查"))
    if end is not None and video is not None:
        delta = end - video
        if delta > 0:
            issue("ending", "FAIL", "overrun", (f"Subtitles extend {seconds(delta):.6f} s past the video"
                if en else f"字幕超出成片 {seconds(delta):.6f} 秒"))
        elif delta < -3 * SECOND:
            issue("ending", "WARN", "early_end", (f"Subtitles end {-seconds(delta):.6f} s before the video ends"
                if en else f"字幕早于片尾 {-seconds(delta):.6f} 秒"))

    shots = read("coverage", storyboard, directory / "shots.json")
    coverage = dict(storyboard_count=None, subtitle_count=len(groups), covered_count=None,
                    missing=None, extra=None)
    if shots is not None:
        missing, extra = sorted(shots - groups.keys()), sorted(groups.keys() - shots)
        coverage.update(storyboard_count=len(shots), covered_count=len(shots & groups.keys()),
                        missing=missing, extra=extra)
        for key, numbers, label in [
            ("missing", missing, "Storyboard shots without subtitles" if en else "分镜缺字幕"),
            ("extra", extra, "Subtitle shots missing from the storyboard" if en else "字幕镜号超出分镜"),
        ]:
            if numbers:
                issue("coverage", "WARN", key, f"{label} {numbers}", shots=numbers)

    files = read("alignment", audio_files, directory / "tts")
    rows = alignment(groups, files, issue, en) if files is not None and parsed is not None else []
    ranked = sorted((r for r in rows if r["delta_s"] is not None),
                    key=lambda r: -abs(r["delta_s"]))
    return dict(episode=ep, base=str(base), status=max(checks.values(), key=LEVELS.index),
                checks=checks, issues=issues, event_count=count, valid_event_count=len(events),
                subtitle_end_s=seconds(end), video_s=seconds(video), end_delta_s=seconds(delta),
                coverage=coverage, events=readings, shots=rows, paired_count=len(ranked),
                top_shots=[r["shot"] for r in ranked[:5]])


def fmt(value, signed=False):
    if value is None:
        return "—"
    return f"{value:+.6f}" if signed else f"{value:.6f}"


def cell(text):
    return text.replace("\n", " ").replace("|", r"\|").replace("<", "&lt;")


def markdown(r, en=False):
    labels = CHECKS_EN if en else CHECKS
    cov = r["coverage"]
    rows = r["shots"]
    lines = [f"# Subtitle check report · {r['episode']} · {r['status']}", "",
             (f"Dialogue events {r['event_count']} ({r['valid_event_count']} valid). Subtitled "
              f"shots {cov['subtitle_count']}. Storyboard coverage "
              f"{cov['covered_count'] if cov['covered_count'] is not None else '—'} / "
              f"{cov['storyboard_count'] if cov['storyboard_count'] is not None else '—'}. Shots "
              f"with comparable audio {r['paired_count']}."
                 if en else f"共 {r['event_count']} 条 Dialogue，其中 {r['valid_event_count']} 条有效。"
             f"字幕涉及 {cov['subtitle_count']} 镜，"
             f"分镜覆盖 {cov['covered_count'] if cov['covered_count'] is not None else '—'}"
             f" / {cov['storyboard_count'] if cov['storyboard_count'] is not None else '—'} 镜，"
             f"可比较配音 {r['paired_count']} 镜。"), "",
             (f"Subtitle end {fmt(r['subtitle_end_s'])} s. Video duration {fmt(r['video_s'])} s. "
              f"Subtitle end minus video duration {fmt(r['end_delta_s'], True)} s."
                 if en else f"字幕末尾 {fmt(r['subtitle_end_s'])} 秒，成片 {fmt(r['video_s'])} 秒，"
             f"字幕末尾减成片时长为 {fmt(r['end_delta_s'], True)} 秒。"), "",
             ("| Check | Result |" if en else "| 检查项 | 结果 |"), "|---|---|"]
    lines.extend(f"| {label} | {r['checks'][key]} |" for key, label in labels.items())
    lines.extend(["", ("## Review" if en else "## 需复核"), ""])
    for item in sorted(r["issues"], key=lambda i: -LEVELS.index(i["status"])):
        lines.append(f"- **{item['status']}** · {labels[item['check']]} · {cell(item['message'])}")
    if not r["issues"]:
        lines.append(("None." if en else "无。"))

    lines.extend(["", ("## Missing subtitles or voiceovers" if en else "## 字幕与配音缺项"), ""])
    if not rows:
        lines.append(("No shot records available." if en else "无可列出的逐镜记录。"))
    else:
        lines.extend([("| Case | Shots |" if en else "| 情况 | 镜号 |"), "|---|---|"])
        for kind, label in [("silent_title", ("Title only, no voiceover expected" if en else "仅 Title，正常无配音")),
                            ("missing_audio", ("Other subtitles without voiceover" if en else "其他有字幕无配音")),
                            ("missing_subtitle", ("Voiceover without subtitles" if en else "有配音无字幕"))]:
            numbers = (", " if en else "、").join(str(row["shot"]) for row in rows if row["kind"] == kind)
            lines.append((f"| {label} | {numbers or 'None'} |"
                if en else f"| {label} | {numbers or '无'} |"))

    lines.extend(["", ("## Shot alignment" if en else "## 逐镜对齐"), "",
                  ("Overlapping subtitle intervals count once per shot. Difference = subtitle "
                   "duration minus voiceover duration. Absolute differences above 0.8 s trigger "
                   "WARN and above 1.5 s trigger FAIL."
                      if en else "同镜取字幕显示区间的并集。偏差为字幕时长减配音时长，正值表示字幕较长。"
                  "绝对值超过 0.8 秒为 WARN，超过 1.5 秒为 FAIL。"), ""])
    if r["top_shots"]:
        by_shot = {row["shot"]: row for row in rows}
        top = [(f"Shot {n} ({fmt(by_shot[n]['delta_s'], True)} s)"
            if en else f"镜 {n}（{fmt(by_shot[n]['delta_s'], True)} 秒）") for n in r["top_shots"]]
        lines.extend([("Largest absolute differences · " if en else "绝对偏差最大的几镜为") + (", " if en else "、").join(top) + ("." if en else "。"), ""])
    lines.extend([("| Shot | ASS lines | Subtitles (s) | Voiceover (s) | Difference (s) | Result | Note |"
        if en else "| 镜号 | ASS 行 | 字幕秒数 | 配音秒数 | 偏差秒数 | 结果 | 说明 |"),
                  "|---:|---|---:|---:|---:|---|---|"])
    for row in rows:
        source = (", " if en else "、").join(map(str, row["lines"])) or "—"
        lines.append(f"| {row['shot']} | {source} | {fmt(row['subtitle_s'])} | "
                     f"{fmt(row['audio_s'])} | {fmt(row['delta_s'], True)} | "
                     f"{row['status']} | {cell(row['note'])} |")

    lines.extend(["", ("## Reading speed by event" if en else "## 逐条阅读速度"), "", ("Rates above 6 characters/s trigger WARN."
        if en else "超过 6 字/秒为 WARN。"), "",
                  ("| ASS line | Name | Start (s) | End (s) | Duration (s) | Characters | "
                   "Characters/s | Result | Subtitle |"
                      if en else "| ASS 行 | Name | 开始秒 | 结束秒 | 时长秒 | 字数 | 字/秒 | 结果 | 字幕 |"),
                  "|---:|---|---:|---:|---:|---:|---:|---|---|"])
    for e in r["events"]:
        lines.append(f"| {e['line']} | {cell(e['name'])} | {e['start_s']:.3f} | "
                     f"{e['end_s']:.3f} | {e['duration_s']:.3f} | {e['chars']} | "
                     f"{e['cps']:.3f} | {e['status']} | {cell(e['text'])} |")
    lines.extend(["", ("ffprobe measures container durations for voiceovers and video. Pauses "
                       "and trailing silence can affect differences. Check actual speech timing "
                       "and audiovisual sync separately."
        if en else "配音和成片均取 ffprobe 容器时长。停顿和片尾留白可能影响时差，"
                  "实际发声位置与成片内的音画同步需另行复核。"), ""])
    return "\n".join(lines)


def write_reports(out, result, en=False):
    out.mkdir(parents=True, exist_ok=True)
    # 先写齐两份，再替换目录项，避免跟随已有报告的链接写入源文件。
    with tempfile.TemporaryDirectory(dir=out) as temp:
        md = Path(temp) / "report.md"
        data = Path(temp) / "report.json"
        md.write_text(markdown(result, en), encoding="utf-8")
        data.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for path in (md, data):
            path.replace(out / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode", type=int, help="episode number")
    parser.add_argument("--base", type=Path, default=Path.cwd(), help="episode root (default current directory)")
    parser.add_argument("--out", type=Path, help="report directory")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="report language (default zh)")
    args = parser.parse_args()
    en = args.lang == "en"
    if args.episode < 1:
        parser.error("episode must be positive")
    ep = f"ep{args.episode:02d}"
    try:
        base = args.base.resolve()
        out = (args.out or Path("reports/subtitle_check") / f"ep{args.episode:02d}").resolve()
        if out == base or any(out.is_relative_to(p.resolve()) for p in base.glob("work_ep[0-9]*")):
            parser.error("Choose an output outside episode folders")
        result = inspect(ep, base, en)
        write_reports(out, result, en)
    except (OSError, RuntimeError) as exc:
        print((f"FAIL Could not generate report ({exc})"
            if en else f"FAIL 无法生成报告，{exc}"), file=sys.stderr)
        return 2
    print((f"{ep} {result['status']} · {result['event_count']} subtitles · "
           f"{result['paired_count']} shots with comparable audio · Reports in {out}"
        if en else f"{ep} {result['status']}，{result['event_count']} 条字幕，"
          f"{result['paired_count']} 镜可比较，报告见 {out}"))
    for item in result["issues"]:
        print(item["status"], item["message"])
    return LEVELS.index(result["status"])


if __name__ == "__main__":
    sys.exit(main())
