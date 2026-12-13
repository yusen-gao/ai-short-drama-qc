#!/usr/bin/env python3
"""Estimate narration timing from paired scripts and MP3s."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile

CODES = {"0": "旁白在目标内（含相等）", "1": "WARN 旁白超目标", "2": "出错或缺少输入"}
CODES_EN = {"0": "Narration within target (including equality)", "1": "WARN Narration over target",
            "2": "Error or missing input"}
REL_LIMIT, ABS_LIMIT = 0.25, 1.5


def read_shots(base, episode, en=False):
    path = base / f"work_ep{episode:02d}" / "shots.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError((f"Could not parse {path} ({exc})" if en else f"{path} 解析失败，{exc}")) from exc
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
        shots.append(dict(shot=n, narration=text, chars=chars, dur_est=plan, kind=kind))
    return path, shots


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


def predict(shots, model, target):
    rate, overhead = model["rate_cps"], model["overhead_s"]
    voiced = [s for s in shots if s["chars"]]
    for s in shots:
        seconds = overhead + s["chars"] / rate if s["chars"] else 0.0
        plan = s["dur_est"]
        diff = seconds - plan if s["chars"] and plan is not None else None
        rel = diff / plan if diff is not None and plan else None
        flag = diff is not None and (abs(diff) > ABS_LIMIT or
                                     (rel is not None and abs(rel) > REL_LIMIT))
        s.update(predicted_s=seconds, delta_s=diff, relative_delta=rel, suspicious=flag)

    chars = sum(s["chars"] for s in voiced)
    total = math.fsum(s["predicted_s"] for s in voiced)
    delta = total - target
    # 如无旁白，新增第一镜也需要预留一次固定耗时。
    budget = max(0, math.floor((target - max(1, len(voiced)) * overhead) * rate))
    budget = min(budget, chars - 1) if delta > 0 else max(budget, chars)
    longest = sorted(voiced, key=lambda s: -s["chars"])[:5]
    return dict(shots=shots, total_chars=chars, voiced_shots=len(voiced),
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


def estimate(base, episode, target, en=False):
    if not shutil.which("ffprobe"):
        raise ValueError(("ffprobe unavailable. Check PATH and execute permissions"
            if en else "ffprobe 不可用，请检查 PATH 和执行权限"))
    if not math.isfinite(target) or target <= 0:
        raise ValueError(("--target must be finite and positive" if en else "--target 必须是有限正数"))
    path, shots = read_shots(base, episode, en)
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
        result = predict(shots, model, target)

    movie = base / f"ep{episode:02d}-final.mp4"
    if movie.is_file():
        actual["final"] = probe(movie, en)
    validation = {key: compare(result["predicted_s"], seconds) for key, seconds in actual.items()}
    if "final" in actual:
        validation["final"]["vs_target_s"] = actual["final"] - target
        if "tts" in actual:
            validation["final"]["vs_tts_s"] = actual["final"] - actual["tts"]
    return dict(**result, calibration=model, notes=notes, validation=validation,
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
            lines.append((f"- Shot {n} ({s['chars']} characters, {s['predicted_s']:.2f} s) {s['narration']}"
                if en else f"- 镜 {n}（{s['chars']} 字，{s['predicted_s']:.2f} 秒） {s['narration']}"))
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
        lines.append(f"| {s['shot']} | {s['chars']} | {s['predicted_s']:.2f} | {plan} | {diff} | "
                     f"{rel} | {mark} | {text} |")
    return "\n".join(lines + ["", (f"Exit code {r['exit_code']}. {codes}"
        if en else f"本次退出码 {r['exit_code']}。{codes}"), ""])


def write_reports(out, report, en=False):
    out.mkdir(parents=True, exist_ok=True)
    payloads = {"report.json": json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                "report.md": markdown(report, en)}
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
    args = parser.parse_args(argv)
    en = args.lang == "en"
    if args.episode < 1:
        parser.error("episode must be positive")
    report = dict(episode=args.episode, exit_codes=CODES_EN if en else CODES)
    try:
        base = args.base.resolve()
        out = (args.out or Path("reports/narration_estimate") / f"ep{args.episode:02d}").resolve()
        if out == base or any(out.is_relative_to(p.resolve()) for p in base.glob("work_ep[0-9]*")):
            raise ValueError("Choose an output outside episode folders")
        try:
            report.update(estimate(base, args.episode, args.target, en))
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
