#!/usr/bin/env python3
"""Estimate narration timing from paired scripts and MP3s."""

import argparse
import csv
import io
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

CODES = {"0": "旁白在目标内（含相等）", "1": "WARN 旁白超目标", "2": "出错或缺少输入"}
CODES_EN = {"0": "Narration within target (including equality)", "1": "WARN Narration over target",
            "2": "Error or missing input"}
REL_LIMIT, ABS_LIMIT = 0.25, 1.5
# Derived from measured TTS output of the neutral "reference-voice" profile.
MEASURED_RATE_CPS, SENTENCE_PAUSE_S = 5.7, 0.25
SUBTITLE_SPEED_LIMIT_CPS = 6.0
MIN_DISPLAY_FIELDS = ("index", "speaker", "text", "char_count", "speech_s", "predicted_cps",
                      "min_display_s", "recommended_display_s", "headroom_s")
REPORT_FILES = ("report.json", "report.md", "min_display.json", "min_display.csv")


def split_speaker(text):
    tag = re.match(r"^【([^】]+)】\s*", text)
    return (tag[1], text[tag.end():]) if tag else (None, text)


def measured_model():
    return dict(caliber="measured", count_mode="all", rate_cps=MEASURED_RATE_CPS,
                overhead_s=SENTENCE_PAUSE_S, samples=[])


def read_script(path, en=False):
    """Read one sentence per line, with optional numbering and speaker tags."""
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        text = line.strip()
        if rows and text.startswith("## "):
            break
        if not text or text.startswith(("#", ">", "- ")):
            continue
        number = re.match(r"^(\d+)(?:\.(?!\d)\s*|[)、]\s*|\s+)", text)
        shot = int(number[1]) if number else len(rows) + 1
        if number:
            text = text[number.end():]
        rows.append(dict(shot=shot, narration=text))
    return path, normalize_shots(path, rows, en)


def read_shots(base, episode, en=False):
    path = base / f"work_ep{episode:02d}" / "shots.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError((f"Could not parse {path} ({exc})" if en else f"{path} 解析失败，{exc}")) from exc
    return path, normalize_shots(path, rows, en)


def normalize_shots(path, rows, en=False):
    if isinstance(rows, dict):
        rows = rows.get("shots")
    if not isinstance(rows, list) or not rows:
        raise ValueError((f"{path} must contain a nonempty shot list"
            if en else f"{path} 缺少非空分镜列表"))

    seen = set()
    shots = []
    for index, row in enumerate(rows, 1):
        where = (f"{path} shot entry {index}" if en else f"{path} 第 {index} 行分镜")
        if not isinstance(row, dict) or not isinstance(row.get("narration"), str):
            raise ValueError((f"{where} requires a narration string"
                if en else f"{where} 缺少 narration 字符串"))
        n = row.get("shot")
        if type(n) is not int or n <= 0 or n in seen:
            raise ValueError((f"{where} has an invalid or duplicate shot number"
                if en else f"{where} 镜号无效或重复"))
        seen.add(n)
        text = row["narration"].strip()
        title = (row.get("source") == "标题卡" or row.get("kind") == "title"
                 or row.get("note") == "标题卡无旁白"
                 or text.startswith(("（黑场大字）", "(黑场大字)", "（标题卡）", "【标题卡】")))
        chars = 0 if title else sum(c.isalnum() for c in text)
        plan = row.get("dur_est", row.get("dur", row.get("table_duration")))
        if plan is not None and (type(plan) not in (int, float)
                                 or not math.isfinite(plan) or plan < 0):
            raise ValueError((f"{where} has an invalid planned duration"
                if en else f"{where} 计划时长无效"))
        if title:
            kind = "Title card" if en else "标题卡"
        elif chars:
            kind = "Narration" if en else "旁白"
        else:
            kind = "No narration" if en else "无旁白"
        tag, body = split_speaker(text)
        speaker = tag if tag is not None else row.get("speaker")
        if speaker is not None and (not isinstance(speaker, str) or not speaker.strip()):
            raise ValueError("speaker must be a nonempty string or null")
        chars_all = sum(not c.isspace() for c in body) if chars and any(c.isalnum() for c in body) else 0
        shots.append(dict(shot=n, narration=text, chars=chars, chars_all=chars_all,
                          speaker=speaker, dur_est=plan, kind=kind))
    return shots


def probe(path, en=False):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
             "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, errors="replace", timeout=20, check=True)
        seconds = float(result.stdout.strip())
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise ValueError((f"ffprobe could not read {path} ({detail.strip()})"
            if en else f"ffprobe 无法读取 {path}，{detail.strip()}")) from exc
    raise ValueError((f"ffprobe returned an invalid or nonpositive duration for {path}"
        if en else f"ffprobe 返回非正或无效时长，{path}"))


def measure_tts(path, shots, pool, en=False):
    tts = path.parent / "tts"
    counts, files, missing = [], [], []
    for s in shots:
        if not s["chars"]:
            continue
        file = tts / f"shot_{s['shot']:03d}.mp3"
        if file.is_file():
            counts.append(s["chars"])
            files.append(file)
        else:
            missing.append(s["shot"])
    return list(zip(counts, pool.map(partial(probe, en=True) if en else probe, files))), missing


def calibrate(samples, pairs, en=False):
    if not pairs:
        raise ValueError(("Calibration requires at least one shot with a matching TTS MP3"
            if en else "没有可配对的分镜与 TTS MP3，无法校准"))
    counts, durations = zip(*pairs)
    pooled = sum(counts) / math.fsum(durations)
    rate, overhead = pooled, 0.0
    # 各镜独立合成。用截距描述短句也会有的固定耗时。
    if len(set(counts)) > 1:
        slope, intercept = statistics.linear_regression(counts, durations)
        if slope > 0 and intercept >= 0:
            rate, overhead = 1 / slope, intercept
    rates = [s["cps"] for s in samples]
    return dict(samples=samples, episodes=len(samples), voiced_shots=len(pairs),
                total_chars=sum(counts), total_tts_s=math.fsum(durations),
                rate_cps=rate, overhead_s=overhead, pooled_cps=pooled,
                mean_cps=statistics.mean(rates), std_cps=statistics.pstdev(rates),
                min_cps=min(rates), max_cps=max(rates))


def display_analysis(shots, short_threshold=9, max_chars=24):
    """Measured display estimates and suggestions; never change the input rows."""
    for name, value in (("merge-short-threshold", short_threshold),
                        ("merge-max-chars", max_chars)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"--{name} must be a positive integer")
    rows, suggestions, group = [], [], []

    def finish_group():
        if len(group) < 2:
            return
        chars = sum(row["char_count"] for row in group)
        speech = math.fsum(row["speech_s"] for row in group)
        minimum = chars / SUBTITLE_SPEED_LIMIT_CPS
        suggestions.append(dict(
            sentence_indices=[row["index"] for row in group], speaker=group[0]["speaker"],
            combined_text="".join(row["text"] for row in group), char_count=chars,
            speech_s=speech, predicted_cps=MEASURED_RATE_CPS, min_display_s=minimum,
            recommended_display_s=max(speech + len(group) * SENTENCE_PAUSE_S, minimum),
            headroom_s=speech - minimum,
            reason=f"{len(group)} consecutive same-speaker sentences of at most "
                   f"{short_threshold} characters; consider combining subtitle display "
                   "to allow more reading time. Original sentence pauses are retained."))

    for shot in shots:
        tag, text = split_speaker(shot["narration"])
        speaker = tag if tag is not None else shot.get("speaker")
        chars = sum(not c.isspace() for c in text) if shot["chars"] and any(c.isalnum() for c in text) else 0
        if chars:
            speech = chars / MEASURED_RATE_CPS
            minimum = chars / SUBTITLE_SPEED_LIMIT_CPS
            row = dict(index=shot["shot"], speaker=speaker, text=text, char_count=chars,
                       speech_s=speech, predicted_cps=MEASURED_RATE_CPS,
                       min_display_s=minimum,
                       recommended_display_s=max(speech + SENTENCE_PAUSE_S, minimum),
                       headroom_s=speech - minimum)
            rows.append(row)
        eligible = 0 < chars <= min(short_threshold, max_chars)
        if (not eligible or (group and speaker != group[-1]["speaker"])
                or sum(r["char_count"] for r in group) + chars > max_chars):
            finish_group()
            group = []
        if eligible:
            group.append(row)
    finish_group()
    return rows, suggestions


def predict(shots, model, target, merge_short_threshold=9, merge_max_chars=24):
    display_rows, suggestions = display_analysis(shots, merge_short_threshold, merge_max_chars)
    key = "chars_all" if model.get("count_mode") == "all" else "chars"
    # Predictions enrich copies, leaving caller-owned script data unchanged.
    shots = [dict(s, counted_chars=s.get(key, s["chars"])) for s in shots]
    rate, overhead = model["rate_cps"], model["overhead_s"]
    voiced = [s for s in shots if s["counted_chars"]]
    for s in shots:
        seconds = overhead + s["counted_chars"] / rate if s["counted_chars"] else 0.0
        plan = s["dur_est"]
        diff = seconds - plan if s["counted_chars"] and plan is not None else None
        rel = diff / plan if diff is not None and plan else None
        flag = diff is not None and (abs(diff) > ABS_LIMIT or
                                     (rel is not None and abs(rel) > REL_LIMIT))
        s.update(predicted_s=seconds, delta_s=diff, relative_delta=rel, suspicious=flag)

    chars = sum(s["counted_chars"] for s in voiced)
    total = math.fsum(s["predicted_s"] for s in voiced)
    delta = total - target
    # 如无旁白，新增第一镜也需要预留一次固定耗时。
    budget = max(0, math.floor((target - max(1, len(voiced)) * overhead) * rate))
    budget = min(budget, chars - 1) if delta > 0 else max(budget, chars)
    longest = sorted(voiced, key=lambda s: -s["counted_chars"])[:5]
    return dict(shots=shots, total_chars=chars, voiced_shots=len(voiced),
                min_display_table=display_rows, merge_suggestions=suggestions,
                merge_settings=dict(short_threshold=merge_short_threshold, max_chars=merge_max_chars),
                predicted_s=total, suspicious_shots=[s["shot"] for s in shots if s["suspicious"]],
                thresholds=dict(relative=REL_LIMIT, absolute_s=ABS_LIMIT),
                target=dict(seconds=target, delta_s=delta, over=delta > 0,
                            remove_chars=max(0, chars - budget),
                            add_chars=max(0, budget - chars),
                            needs_fewer_shots=budget < len(voiced),
                            longest_shots=[s["shot"] for s in longest]))


def compare(predicted, actual):
    return dict(actual_s=actual, error_s=predicted - actual,
                error_pct=100 * (predicted - actual) / actual)


def estimate(base, episode, target, en=False, caliber="auto", script_file=None,
             merge_short_threshold=9, merge_max_chars=24):
    if caliber not in ("auto", "measured"):
        raise ValueError("Unknown narration caliber")
    if script_file is not None and caliber != "measured":
        raise ValueError("--script-file requires --caliber measured")
    if caliber == "auto" and not shutil.which("ffprobe"):
        raise ValueError(("ffprobe unavailable. Check PATH and execute permissions"
            if en else "ffprobe 不可用，请检查 PATH 和执行权限"))
    if not math.isfinite(target) or target <= 0:
        raise ValueError(("--target must be finite and positive" if en else "--target 必须是有限正数"))
    path, shots = read_script(script_file, en) if script_file is not None else read_shots(base, episode, en)
    if caliber == "measured":
        model = measured_model()
        result = predict(shots, model, target, merge_short_threshold, merge_max_chars)
        return dict(**result, caliber="measured", calibration=model, notes=[], validation={},
                    in_calibration=False, exit_code=int(result["target"]["over"]))
    samples, pairs, notes = [], [], []
    actual = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        episodes = {episode}
        for folder in base.glob("work_ep[0-9]*"):
            suffix = folder.name.removeprefix("work_ep")
            if suffix.isdecimal() and (folder / "tts").is_dir():
                episodes.add(int(suffix))
        for ep in sorted(episodes):
            try:
                src, rows = (path, shots) if ep == episode else read_shots(base, ep, en)
            except FileNotFoundError:
                notes.append((f"Episode {ep} excluded from calibration because the shot list is missing"
                    if en else f"第 {ep} 集缺少分镜，未参与校准"))
                continue
            data, missing = measure_tts(src, rows, pool, en)
            if missing:
                notes.append((f"Episode {ep} is missing {len(missing)} recordings. Only matched shots were "
                    "used for calibration"
                    if en else f"第 {ep} 集缺少 {len(missing)} 条配音，仅校准已配对镜头"))
            if data:
                n = sum(x for x, _ in data)
                seconds = math.fsum(y for _, y in data)
                samples.append(dict(episode=ep, source=str(src.relative_to(base)),
                                    voiced_shots=len(data), chars=n, tts_s=seconds,
                                    cps=n / seconds, missing_shots=missing))
                pairs.extend(data)
                if ep == episode and not missing:
                    actual["tts"] = seconds
        model = calibrate(samples, pairs, en)
        result = predict(shots, model, target, merge_short_threshold, merge_max_chars)

    movie = base / f"ep{episode:02d}-final.mp4"
    if movie.is_file():
        actual["final"] = probe(movie, en)
    validation = {key: compare(result["predicted_s"], seconds) for key, seconds in actual.items()}
    if "final" in actual:
        validation["final"]["vs_target_s"] = actual["final"] - target
        if "tts" in actual:
            validation["final"]["vs_tts_s"] = actual["final"] - actual["tts"]
    return dict(**result, caliber="auto", calibration=model, notes=notes, validation=validation,
                in_calibration=any(s["episode"] == episode for s in samples),
                exit_code=int(result["target"]["over"]))


def summary(r, en=False):
    t = r["target"]
    diff = t["delta_s"]
    if t["over"]:
        action = (f"{diff:.2f} s over budget. Cut about {t['remove_chars']} characters"
            if en else f"超出 {diff:.2f} 秒，建议删减约 {t['remove_chars']} 字")
    else:
        action = (f"{abs(diff):.2f} s left. Room for about {t['add_chars']} more characters"
            if en else f"余 {abs(diff):.2f} 秒，可增加约 {t['add_chars']} 字")
    return ((f"{'WARN' if t['over'] else 'OK'} · Episode {r['episode']} · {r['total_chars']} "
             f"characters · predicted narration {r['predicted_s']:.2f} s · target "
             f"{t['seconds']:g} s · {action}."
        if en else f"{'WARN' if t['over'] else 'OK'} · 第 {r['episode']} 集 "
            f"{r['total_chars']} 字，预测旁白 {r['predicted_s']:.2f} 秒，"
            f"目标 {t['seconds']:g} 秒，{action}。"))


def markdown(r, en=False):
    lines = [f"# Narration estimate report · episode {r['episode']}", ""]
    codes = "　".join(f"{code} = {desc}" for code, desc in (CODES_EN if en else CODES).items())
    if r["exit_code"] == 2:
        return "\n".join(lines + [(f"**Error (exit code 2)** {r['error']}"
            if en else f"**错误（退出码 2）** {r['error']}"), "", codes, ""])
    t, m = r["target"], r["calibration"]
    lines += [f"**{summary(r, en)}**", "",
              (f"{r['voiced_shots']} of {len(r['shots'])} shots have narration. Character "
               "budgets assume the same number of voiced shots. Allow extra time for title "
               "cards, transitions and music breaks."
                  if en else f"共 {len(r['shots'])} 镜，其中 {r['voiced_shots']} 镜有旁白。"
              "增删字数按有声镜数不变换算。成片还需为标题卡、转场和音乐间隙等另留时间。"), ""]
    if t["needs_fewer_shots"]:
        lines += [("**Even one character per voiced shot exceeds the target. Merge or remove "
                   "some voiceovers and estimate again.**"
            if en else "**目标过短，保留每镜至少一字也会超时。需合并或取消部分旁白镜，再重新估算。**"), ""]
    if t["over"]:
        lines += [("Trim repetition in these longer passages first. Keep the key plot points."
            if en else "建议先精简以下长镜的重复信息，保留关键情节。"), ""]
        for n in t["longest_shots"]:
            s = next(x for x in r["shots"] if x["shot"] == n)
            lines.append((f"- Shot {n} ({s['counted_chars']} characters, {s['predicted_s']:.2f} s) {s['narration']}"
                if en else f"- 镜 {n}（{s['counted_chars']} 字，{s['predicted_s']:.2f} 秒） {s['narration']}"))
        lines.append("")
    if r["validation"]:
        scope = ("This episode was part of the calibration sample."
            if en else "本集参与校准，属于样本内对照。") if r["in_calibration"] else ("This episode was outside the calibration sample."
            if en else "本集未参与校准。")
        lines += [("## Measured durations" if en else "## 实测对照"), "",
                  (f"{scope} Error is predicted minus measured duration. "
                   "Relative error uses measured duration as the denominator."
                   if en else f"{scope}误差为预测减实测，百分比以实测为分母。"), "",
                  ("| Reference | Measured (s) | Error (s) | Relative error |"
                      if en else "| 对照 | 实测秒 | 误差秒 | 相对误差 |"), "|---|---:|---:|---:|"]
        for key, v in r["validation"].items():
            name = ("Total TTS" if en else "TTS 合计") if key == "tts" else ("Final video" if en else "成片")
            lines.append(f"| {name} | {v['actual_s']:.3f} | {v['error_s']:+.3f} | {v['error_pct']:+.2f}% |")
        lines.append("")
        if "final" in r["validation"]:
            final = r["validation"]["final"]
            gap = final["vs_target_s"]
            if gap > 0:
                status = f"{gap:.3f} s over target" if en else f"超出目标 {gap:.3f} 秒"
            else:
                status = f"{-gap:.3f} s under target" if en else f"距目标还剩 {-gap:.3f} 秒"
            extra = (f"{final['vs_tts_s']:+.3f} s relative to total TTS and "
                if en else f"相对 TTS 合计 {final['vs_tts_s']:+.3f} 秒，") if "vs_tts_s" in final else ""
            lines += [(f"The final video is {extra}{status}. Only predicted narration determines "
                       "the budget exit code."
                if en else f"成片{extra}{status}。退出码只按预测旁白判定。"), ""]
    if r.get("caliber") == "measured":
        lines += [("## Measured caliber" if en else "## 实测口径"), "",
                  ('reference-voice: measured TTS speech rate 5.7 characters/s plus '
                   '0.25 s pause per sentence. Each narration row is one sentence; punctuation does not split it. Counts non-whitespace characters including '
                   'punctuation, excluding speaker tags and silent title cards. This profile '
                   'is a planning estimate, not a guarantee for other voices.' if en else
                   'reference-voice：依据 TTS 实测，发声速率为 5.7 字/秒，每句另加 0.25 秒停顿。'
                   '每条旁白视为一句，不按标点拆分。计入标点，不计空白、说话人标签和无声标题卡。此口径用于计划估算，不保证适用于其他音色。'), ""]
    else:
        lines += [("## Calibration" if en else "## 校准"), "",
                  (f"{m['episodes']} episodes, {m['voiced_shots']} recordings, {m['total_chars']} "
                   f"characters, {m['total_tts_s']:.3f} s. Predicted seconds per recording = "
                   f"{m['overhead_s']:.6f} + characters ÷ {m['rate_cps']:.6f}."
                      if en else f"共 {m['episodes']} 集、{m['voiced_shots']} 条配音、{m['total_chars']} 字、"
                  f"{m['total_tts_s']:.3f} 秒。每条旁白预测秒数 = {m['overhead_s']:.6f} + 字数 ÷ {m['rate_cps']:.6f}。"),
                  "", (f"Episode rates in characters per second have mean {m['mean_cps']:.4f}, "
                       f"population standard deviation {m['std_cps']:.4f}, minimum "
                       f"{m['min_cps']:.4f} and maximum {m['max_cps']:.4f}. Pooled rate "
                       f"{m['pooled_cps']:.4f}."
                      if en else f"各集实测速率（字/秒）均值 {m['mean_cps']:.4f}，总体标准差 {m['std_cps']:.4f}，"
                  f"最低 {m['min_cps']:.4f}，最高 {m['max_cps']:.4f}。合并速率 {m['pooled_cps']:.4f}。"), "",
                  ("| Episode | Recordings | Characters | TTS (s) | Characters/s |"
                      if en else "| 集 | 配音条数 | 有效字数 | TTS 秒 | 字/秒 |"), "|---:|---:|---:|---:|---:|"]
        for s in m["samples"]:
            lines.append(f"| {s['episode']} | {s['voiced_shots']} | {s['chars']} | {s['tts_s']:.3f} "
                         f"| {s['cps']:.4f} |")
    for note in r["notes"]:
        lines += ["", f"> {note}"]
    flags = r["suspicious_shots"]
    longer = sum(s["suspicious"] and s["delta_s"] > 0 for s in r["shots"])
    numbers = (", " if en else "、").join(map(str, flags)) or ("None" if en else "无")
    lines += ["", ("## Shot review" if en else "## 逐镜核对"), "",
              (f"Flagged shots ({len(flags)}) · " if en else f"可疑镜头（{len(flags)} 个）　") + numbers, "",
              (f"Longer than planned · {longer}. Shorter than planned · {len(flags) - longer}."
                  if en else f"其中预测长于计划 {longer} 镜，短于计划 {len(flags) - longer} 镜。"), "",
              (f"Difference = predicted − planned. Flag absolute differences above {ABS_LIMIT} s "
               f"or {REL_LIMIT:.0%}. Positive values suggest narration may run long. Negative "
               "values suggest a gap. Shots without narration or a plan are skipped."
                  if en else f"偏差 = 预测 − 计划。绝对偏差 > {ABS_LIMIT} 秒或相对偏差绝对值 > {REL_LIMIT:.0%} 时标记。"
              "正值表示旁白可能放不下，负值表示画面可能留有空档。无旁白或缺计划时不标记。"), "",
              ("| Shot | Characters | Predicted (s) | Planned (s) | Difference (s) | Relative "
               "difference | Flag | Text |"
                  if en else "| 镜 | 字 | 预测秒 | 计划秒 | 偏差秒 | 相对偏差 | 标记 | 文本 |"),
              "|---:|---:|---:|---:|---:|---:|---|---|"]
    for s in r["shots"]:
        plan = "—" if s["dur_est"] is None else f"{s['dur_est']:.2f}"
        diff = "—" if s["delta_s"] is None else f"{s['delta_s']:+.2f}"
        rel = "—" if s["relative_delta"] is None else f"{s['relative_delta']:+.1%}"
        mark = s["kind"]
        if s["suspicious"]:
            mark = ("Too long" if en else "偏长") if s["delta_s"] > 0 else ("Too short" if en else "偏短")
        text = " ".join(s["narration"].splitlines()).replace("|", "\\|")
        lines.append(f"| {s['shot']} | {s.get('counted_chars', s['chars'])} | {s['predicted_s']:.2f} | {plan} | {diff} | "
                     f"{rel} | {mark} | {text} |")
    lines += display_markdown(r, en)
    return "\n".join(lines + ["", (f"Exit code {r['exit_code']}. {codes}"
        if en else f"本次退出码 {r['exit_code']}。{codes}"), ""])


def display_markdown(report, en=False):
    def cell(value):
        return str(value or "").replace("|", "\\|").replace("\n", " ")

    lines = ["", "## Sentence speed and minimum display" if en else "## 逐句语速与最短显示时长", "",
             ("Measured profile: speech = characters / 5.7; predicted speed = 5.7 characters/s. "
              "Minimum display = characters / 6; recommended display = max(speech + 0.25, minimum). "
              "Headroom = speech − minimum, excluding pauses. Counts include punctuation, "
              "exclude spaces and speaker tags. A fixed rate cannot predict sentence-level TTS variation."
              if en else "实测口径：发声秒数 = 字数 / 5.7；预测语速 = 5.7 字/秒。最短显示 = 字数 / 6；"
              "建议显示 = max(发声 + 0.25, 最短显示)。余量 = 发声 − 最短显示，不含停顿。"
              "计入标点，不计空白与说话人标签。固定速率无法预测逐句 TTS 波动。"), "",
             ("| Sentence | Speaker | Text | Characters | Speech (s) | Characters/s | Minimum (s) | Recommended (s) | Headroom (s) |"
              if en else "| 句号 | 说话人 | 原文 | 字数 | 发声秒 | 字/秒 | 最短秒 | 建议秒 | 余量秒 |"),
             "|---:|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in report["min_display_table"]:
        lines.append(f"| {row['index']} | {cell(row['speaker'])} | {cell(row['text'])} | "
                     f"{row['char_count']} | {row['speech_s']:.3f} | {row['predicted_cps']:.3f} | "
                     f"{row['min_display_s']:.3f} | {row['recommended_display_s']:.3f} | {row['headroom_s']:.3f} |")
    settings = report["merge_settings"]
    lines += ["", "## Short-sentence merge suggestions" if en else "## 短句合并建议", "",
              (f"Consecutive same-speaker sentences ≤{settings['short_threshold']} characters; "
               f"group cap {settings['max_chars']}. Suggestions only; input is unchanged. "
               "Merged display retains every original sentence pause; regenerate timing after rewriting."
               if en else f"连续同说话人短句 ≤{settings['short_threshold']} 字，组上限 {settings['max_chars']} 字。"
               "仅供建议，不修改输入。合并显示保留各原句停顿；实际改稿后需重新估时。"), ""]
    for group in report["merge_suggestions"]:
        lines.append(f"- {', '.join(map(str, group['sentence_indices']))}: {cell(group['combined_text'])} "
                     f"({group['char_count']}; {group['recommended_display_s']:.3f} s). "
                     + (group['reason'] if en else "连续同说话人短句，可考虑合并显示以增加阅读时间。"))
    if not report["merge_suggestions"]:
        lines.append("No eligible groups." if en else "无可合并组。")
    return lines


def write_reports(out, report, en=False):
    out.mkdir(parents=True, exist_ok=True)
    payloads = {"report.json": json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                "report.md": markdown(report, en)}
    rows = report["min_display_table"] if report["exit_code"] != 2 else []
    payloads["min_display.json"] = json.dumps(rows, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    table = io.StringIO(newline="")
    writer = csv.DictWriter(table, fieldnames=MIN_DISPLAY_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    payloads["min_display.csv"] = table.getvalue()
    # 原子替换单个文件，避免沿已有报告的符号链接写入其他位置。
    for name, body in payloads.items():
        with tempfile.NamedTemporaryFile(dir=out, mode="w", encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            try:
                f.write(body)
                f.close()
                temp.replace(out / name)
            finally:
                temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode", type=int, help="episode number")
    parser.add_argument("--base", type=Path, default=Path.cwd(), help="episode root (default current directory)")
    parser.add_argument("--target", type=float, default=140, help="target seconds (default 140)")
    parser.add_argument("--out", type=Path, help="report directory")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="report language (default zh)")
    parser.add_argument("--caliber", choices=("auto", "measured"), default="auto",
                        help="auto: calibrate matching MP3s (default); measured: 5.7 chars/s + 0.25 s/sentence")
    parser.add_argument("--script-file", type=Path,
                        help="one sentence per line, optional numbering and speaker tags; requires measured caliber")
    parser.add_argument("--merge-short-threshold", type=int, default=9, help="short sentence limit (default 9)")
    parser.add_argument("--merge-max-chars", type=int, default=24, help="merge group limit (default 24)")
    args = parser.parse_args(argv)
    en = args.lang == "en"
    if args.episode < 1:
        parser.error("episode must be positive")
    if args.merge_short_threshold <= 0 or args.merge_max_chars <= 0:
        parser.error("merge thresholds must be positive integers")
    report = dict(episode=args.episode, exit_codes=CODES_EN if en else CODES)
    try:
        base = args.base.resolve()
        out = (args.out or Path("reports/narration_estimate") / f"ep{args.episode:02d}").resolve()
        if out == base or any(out.is_relative_to(p.resolve()) for p in base.glob("work_ep[0-9]*")):
            raise ValueError("Choose an output outside episode folders")
        if args.script_file is not None and any(
                args.script_file.resolve() == (out / name).resolve() for name in REPORT_FILES):
            raise ValueError("Report files must not overwrite the input script")
        try:
            report.update(estimate(base, args.episode, args.target, en, args.caliber,
                                   args.script_file, args.merge_short_threshold, args.merge_max_chars))
        except (OSError, ValueError, OverflowError) as exc:
            report.update(exit_code=2, error=str(exc))
        write_reports(out, report, en)
    except (OSError, ValueError, RuntimeError) as exc:
        print((f"Could not write report ({exc})" if en else f"无法写入报告，{exc}"), file=sys.stderr)
        return 2
    if report["exit_code"] == 2:
        print((f"Error · {report['error']}. Reports in {out}"
            if en else f"错误，{report['error']}。报告见 {out}"), file=sys.stderr)
    else:
        print(summary(report, en), (f"Reports in {out}" if en else f"报告见 {out}"))
    return report["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
