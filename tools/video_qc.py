#!/usr/bin/env python3
"""Check a vertical video using ffmpeg and ffprobe."""

import argparse
import json
import math
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

LEVELS = ("PASS", "WARN", "FAIL")
SHEET = "contact40.jpg"
COLS, ROWS = 8, 5
COUNT = COLS * ROWS
INTRO_SECONDS, OUTRO_SECONDS = 7, 2
RULES = {
    "resolution": ("分辨率", "1080×1920，否则 FAIL"),
    "fps": ("平均帧率", "24 PASS，偏差 ≤1 WARN，其余 FAIL"),
    "duration": ("容器时长", "正值"),
    "size": ("文件大小", "非空"),
    "video_codec": ("视频编码", "可识别"),
    "audio_codec": ("音频编码", "有音轨且编码可识别"),
    "sample_rate": ("音频采样率", "正值"),
    "channels": ("音频声道", "正值"),
    "loudness": ("综合响度", "距 −14 LUFS ≤1 PASS，≤2.5 WARN，其余 FAIL"),
    "true_peak": ("真峰值", "> −1 dBTP WARN"),
    "black": ("黑场", "扣除豁免段后累计 >1 秒 WARN，>3 秒 FAIL"),
    "silence": ("静音", "非豁免段单段 >1.5 秒 WARN"),
    "freeze": ("冻结", "单段 >4 秒 WARN"),
    "contact": ("联系表", "8 列 × 5 行，共 40 格"),
}
AUDIO = ("audio_codec", "sample_rate", "channels", "loudness", "true_peak", "silence")
VIDEO = ("resolution", "fps", "video_codec", "black", "freeze", "contact")


def run(args):
    result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1200:] or f"{args[0]} 执行失败")
    return result


def check(value, display, status="PASS", unit=None):
    item = {"status": status, "value": value, "display": display}
    if unit:
        item["unit"] = unit
    return item


def failed(checks, keys, reason):
    for key in keys:
        checks.setdefault(key, check(None, reason, "FAIL"))


def positive(value):
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def rate(stream):
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            fps = Fraction(stream.get(key, "0/0"))
        except (ValueError, ZeroDivisionError):
            continue
        if fps > 0:
            diff = abs(fps - 24)
            status = "PASS" if not diff else "WARN" if diff <= 1 else "FAIL"
            return check(float(fps), f"{float(fps):.6g} fps ({fps})", status, "fps")
    return check(None, "无法读取帧率", "FAIL")


def segments(log, kind, duration, minimum=0):
    # blackdetect 的摘要在片尾可能只计至最后一帧的起点。使用逐帧元数据，
    # 对没有 end 的黑场或冻结，用该轨道的时长补齐。
    prefix = {"black": r"lavfi\.black_", "silence": "silence_",
              "freeze": r"lavfi\.freezedetect\.freeze_"}[kind]
    pattern = prefix + r"(start|end)[:=]\s*([-+0-9.eE]+)"
    events = re.findall(pattern, log)
    start = None
    spans = []
    for event, timestamp in events + [("end", duration)]:
        if event == "start":
            start = float(timestamp)
        elif start is not None:
            end = min(float(timestamp), duration)
            length = round(end - start, 6)
            if length > minimum:
                spans.append({"start": start, "end": end, "duration": length})
            start = None
    return spans


def interval_check(spans, kind, duration):
    counted, excluded = [], []
    for span in spans:
        reason = None
        if kind in ("black", "silence"):
            if 0 <= span["start"] and span["end"] <= INTRO_SECONDS:
                reason = "疑似标题卡，不计入累计"
            elif duration - OUTRO_SECONDS <= span["start"] and span["end"] <= duration:
                reason = "疑似淡出，不计入累计"
        if reason:
            excluded.append({**span, "status": "PASS", "reason": reason})
        else:
            counted.append(span)

    total = round(sum(s["duration"] for s in counted), 6)
    if kind == "black":
        status = "FAIL" if total > 3 else "WARN" if total > 1 else "PASS"
    else:
        status = "WARN" if counted else "PASS"
    value = {"segments": counted, "total": total, "count": len(counted)}
    display = f"{len(counted)} 段，合计 {total:g} 秒"
    if kind in ("black", "silence"):
        value["excluded_segments"] = excluded
        display = f"计入 {display}，豁免 {len(excluded)} 段"
    return check(value, display, status, "s")


def audio_analysis(args, duration, checks):
    log = run(args + ["-af", "asetpts=PTS-STARTPTS,silencedetect=n=-50dB:d=1.5,"
                      "loudnorm=I=-14:TP=-1:print_format=json", "-f", "null", "-"]).stderr
    checks["silence"] = interval_check(segments(log, "silence", duration, 1.5), "silence", duration)
    match = re.search(r'\{\s*"input_i"\s*:[^{}]+\}', log)
    if not match:
        raise ValueError("未得到 loudnorm 输入测量值")
    data = json.loads(match.group())
    for key, field, unit in (("loudness", "input_i", "LUFS"), ("true_peak", "input_tp", "dBTP")):
        number = float(data[field])
        if number == -math.inf:
            checks[key] = check("-inf", f"−∞ {unit}", "FAIL" if key == "loudness" else "PASS", unit)
        elif not math.isfinite(number):
            checks[key] = check(None, "测量无效", "FAIL", unit)
        else:
            if key == "loudness":
                diff = abs(number + 14)
                status = "PASS" if diff <= 1 else "WARN" if diff <= 2.5 else "FAIL"
            else:
                status = "WARN" if number > -1 else "PASS"
            checks[key] = check(number, f"{number:.2f} {unit}", status, unit)


def video_analysis(args, duration, checks, sheet):
    # fps 按最近时间刻度舍入；每格标注其采样区间的中点。
    # 检测在抽帧和缩放之前进行。select 不会提前终止解码。
    filters = [
        "setpts=PTS-STARTPTS",
        "blackdetect=d=0:pic_th=0.98:pix_th=0.10",
        "metadata=mode=print:key=lavfi.black_start",
        "metadata=mode=print:key=lavfi.black_end",
        "freezedetect=n=-60dB:d=4",
        f"fps={COUNT / duration:.12f}:round=near",
        f"select='lt(n,{COUNT})'",
        "scale=270:480:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "pad=270:480:(ow-iw)/2:(oh-ih)/2,setsar=1",
        "showinfo=checksum=0",
        rf"drawtext=text='%{{pts\:hms\:{duration / (2 * COUNT):.9f}}}':"
        "fontsize=18:fontcolor=white:x=9:y=9:box=1:boxcolor=black@0.72:boxborderw=5",
        f"tile={COLS}x{ROWS}:margin=4:padding=4:color=0x202020",
    ]
    log = run(args + ["-vf", ",".join(filters), "-q:v", "2", "-update", "1", str(sheet)]).stderr
    checks["black"] = interval_check(segments(log, "black", duration), "black", duration)
    checks["freeze"] = interval_check(segments(log, "freeze", duration, 4), "freeze", duration)
    indices = re.findall(r"\[Parsed_showinfo_[^\]]+\]\s+n:\s*(\d+)\s+pts:", log)
    frames = len(indices)
    if list(map(int, indices)) != list(range(COUNT)) or not sheet.is_file() or not sheet.stat().st_size:
        raise ValueError(f"联系表帧序列异常，抽到 {frames}/{COUNT} 帧")
    size = sheet.stat().st_size
    checks["contact"] = check({"file": SHEET, "columns": COLS, "rows": ROWS,
                               "frames": frames, "bytes": size},
                              f"{SHEET}（{frames} 格，{size:,} 字节）")


def analyze(source, sheet, checks, errors):
    if not source.is_file():
        raise ValueError(f"找不到输入文件 {source}")
    size = source.stat().st_size
    checks["size"] = check(size, f"{size:,} 字节（{size / 2**20:.2f} MiB）",
                           "PASS" if size else "FAIL", "bytes")
    probe = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                            "-of", "json", str(source)]).stdout)
    duration = positive(probe["format"].get("duration"))
    if duration:
        checks["duration"] = check(duration, f"{duration:.6f} 秒", unit="s")
    else:
        failed(checks, ["duration"], "无法读取容器时长")
    for kind, keys in (("video", VIDEO), ("audio", AUDIO)):
        stream = next((s for s in probe["streams"] if s.get("codec_type") == kind
                       and not s.get("disposition", {}).get("attached_pic")), None)
        if stream is None:
            failed(checks, keys, "无视频流" if kind == "video" else "无音频流")
            continue
        codec = stream.get("codec_name")
        checks[kind + "_codec"] = check(codec, codec or "未知", "PASS" if codec else "FAIL")
        seconds = positive(stream.get("duration")) or duration
        args = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-xerror"]
        # 拼接成片会交替出现 yuv420p 与 yuvj420p。重建滤镜会清空
        # blackdetect、freezedetect 和 tile 的状态，导致时间轴断裂。
        if kind == "video":
            args += ["-reinit_filter", "0"]
        args += ["-i", str(source), "-map", f"0:{stream['index']}"]
        try:
            if kind == "video":
                w, h = stream["width"], stream["height"]
                checks["resolution"] = check({"width": w, "height": h}, f"{w}×{h}",
                                             "PASS" if (w, h) == (1080, 1920) else "FAIL")
                checks["fps"] = rate(stream)
                if seconds:
                    video_analysis(args, seconds, checks, sheet)
            else:
                for key, unit in (("sample_rate", "Hz"), ("channels", "声道")):
                    if positive(stream.get(key)):
                        n = int(stream[key])
                        checks[key] = check(n, f"{n} {unit}", unit=unit)
                if seconds:
                    audio_analysis(args, seconds, checks)
        except (OSError, ValueError, KeyError) as exc:
            errors.append(f"{kind} / {exc}")
        failed(checks, keys, "无法获得实测值")


def markdown(report):
    lines = ["# Video QC report", "", f"**总评 {report['overall']}**",
             "", f"输入文件 `{report['input']}`", "",
             "| 检查项 | 结论 | 实测 | 判定条件 |", "|---|---|---|---|"]
    for key, item in report["checks"].items():
        label, rule = RULES[key]
        lines.append(f"| {label} | {item['status']} | {item['display']} | {rule} |")
    lines += ["", "## 时间段", "", "各轨道从首帧起计，单位为秒。仅列出超过阈值的静音和冻结。",
              f"黑场和静音完整落在片头前 {INTRO_SECONDS} 秒或片尾最后 {OUTRO_SECONDS} 秒内时豁免，"
              "跨界段按整段计入。冻结不豁免。"]
    for key in ("black", "silence", "freeze"):
        item = report["checks"][key]
        lines += ["", f"### {RULES[key][0]}", ""]
        value = item["value"] or {}
        spans = value.get("segments", []) + value.get("excluded_segments", [])
        if not spans:
            lines.append(item["display"])
            continue
        lines += ["| 开始 | 结束 | 时长 | 说明 |", "|---:|---:|---:|---|"]
        for span in sorted(spans, key=lambda s: s["start"]):
            note = f"{span['status']}，{span['reason']}" if "reason" in span else "计入判定"
            lines.append("| {start:.6f} | {end:.6f} | {duration:.6f} | {note} |".format(**span, note=note))
    if report["checks"]["contact"]["status"] == "PASS":
        lines += ["", "## 40 格联系表", "", f"![联系表]({SHEET})"]
    if report["errors"]:
        lines += ["", "## 运行错误", "", "~~~", *report["errors"], "~~~"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mp4", type=Path, help="local MP4 file")
    parser.add_argument("--out", type=Path, help="report directory (default ./<stem>-qc)")
    args = parser.parse_args()
    source = args.mp4.resolve()
    out = (args.out or Path(f"{args.mp4.stem}-qc")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if source in (out / name for name in (SHEET, "report.md", "report.json")):
        parser.error("输入与输出文件重名")
    checks, errors = {}, []
    with TemporaryDirectory(dir=out) as work:
        temp = Path(work)
        try:
            analyze(source, temp / SHEET, checks, errors)
        except (OSError, ValueError, KeyError) as exc:
            errors.append(str(exc))
            failed(checks, RULES, "未完成检测")
        code = max(LEVELS.index(item["status"]) for item in checks.values())
        report = {"input": str(source), "overall": LEVELS[code], "exit_code": code,
                  "checks": {k: checks[k] for k in RULES}, "errors": errors}
        (temp / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                    allow_nan=False) + "\n", encoding="utf-8")
        (temp / "report.md").write_text(markdown(report), encoding="utf-8")
        if checks["contact"]["status"] == "PASS":
            (temp / SHEET).replace(out / SHEET)
        for name in ("report.md", "report.json"):
            (temp / name).replace(out / name)
    for key, item in report["checks"].items():
        print(f"{item['status']:4}  {RULES[key][0]}  {item['display']}")
    for error in errors:
        print(error, file=sys.stderr)
    print(f"总评 {LEVELS[code]}  {out / 'report.md'}")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        sys.exit(2)
