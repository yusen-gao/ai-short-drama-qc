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


def rules(q):
    resolution = f"{q.expected_width}×{q.expected_height}"
    fps = f"{q.expected_fps} PASS"
    loudness = f"{q.target_lufs:g} LUFS"
    limits = f"≤{q.lufs_tolerance:g} PASS, ≤{q.lufs_warn:g} WARN"
    peak = f"> {q.true_peak:g} dBTP WARN"
    if q.lang == "en":
        return {
            "resolution": ("Resolution", f"{resolution} required"),
            "fps": ("Average frame rate", f"{fps}, deviation ≤{q.fps_tolerance:g} WARN, otherwise FAIL"),
            "duration": ("Container duration", "Positive"),
            "size": ("File size", "Nonempty"),
            "video_codec": ("Video codec", "Recognized"),
            "audio_codec": ("Audio codec", "Audio stream with a recognized codec"),
            "sample_rate": ("Sample rate", "Positive"),
            "channels": ("Audio channels", "Positive"),
            "loudness": ("Integrated loudness", f"Deviation from {loudness} {limits}, otherwise FAIL"),
            "true_peak": ("True peak", peak),
            "black": ("Black frames", f"Segments >{q.black_min:g} s, nonexempt total "
                      f">{q.black_warn:g} s WARN, >{q.black_fail:g} s FAIL"),
            "silence": ("Silence", f"Nonexempt segment >{q.silence_min:g} s WARN"),
            "freeze": ("Freeze", f"Segment >{q.freeze_min:g} s WARN"),
            "contact": ("Contact sheet", "8 columns × 5 rows, 40 frames"),
        }
    return {
        "resolution": ("分辨率", f"{resolution}，否则 FAIL"),
        "fps": ("平均帧率", f"{fps}，偏差 ≤{q.fps_tolerance:g} WARN，其余 FAIL"),
        "duration": ("容器时长", "正值"),
        "size": ("文件大小", "非空"),
        "video_codec": ("视频编码", "可识别"),
        "audio_codec": ("音频编码", "有音轨且编码可识别"),
        "sample_rate": ("音频采样率", "正值"),
        "channels": ("音频声道", "正值"),
        "loudness": ("综合响度", f"距 {loudness} {limits}，其余 FAIL"),
        "true_peak": ("真峰值", peak),
        "black": ("黑场", f"单段 >{q.black_min:g} 秒，扣除豁免段后累计 "
                  f">{q.black_warn:g} 秒 WARN，>{q.black_fail:g} 秒 FAIL"),
        "silence": ("静音", f"非豁免段单段 >{q.silence_min:g} 秒 WARN"),
        "freeze": ("冻结", f"单段 >{q.freeze_min:g} 秒 WARN"),
        "contact": ("联系表", "8 列 × 5 行，共 40 格"),
    }


AUDIO = ("audio_codec", "sample_rate", "channels", "loudness", "true_peak", "silence")
VIDEO = ("resolution", "fps", "video_codec", "black", "freeze", "contact")


def run(args, en=False):
    result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1200:] or (f"{args[0]} failed" if en else f"{args[0]} 执行失败"))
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


def rate(stream, q):
    en = q.lang == "en"
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            fps = Fraction(stream.get(key, "0/0"))
        except (ValueError, ZeroDivisionError):
            continue
        if fps > 0:
            diff = abs(fps - q.expected_fps)
            status = "PASS" if not diff else "WARN" if diff <= Fraction(str(q.fps_tolerance)) else "FAIL"
            return check(float(fps), f"{float(fps):.6g} fps ({fps})", status, "fps")
    return check(None, ("Frame rate unavailable" if en else "无法读取帧率"), "FAIL")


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


def interval_check(spans, kind, duration, q):
    en = q.lang == "en"
    counted, excluded = [], []
    for span in spans:
        reason = None
        if kind in ("black", "silence"):
            if 0 <= span["start"] and span["end"] <= q.intro_seconds:
                reason = ("Likely title card, excluded" if en else "疑似标题卡，不计入累计")
            elif duration - q.outro_seconds <= span["start"] and span["end"] <= duration:
                reason = ("Likely fade-out, excluded" if en else "疑似淡出，不计入累计")
        if reason:
            excluded.append({**span, "status": "PASS", "reason": reason})
        else:
            counted.append(span)

    total = round(sum(s["duration"] for s in counted), 6)
    if kind == "black":
        status = "FAIL" if total > q.black_fail else "WARN" if total > q.black_warn else "PASS"
    else:
        status = "WARN" if counted else "PASS"
    value = {"segments": counted, "total": total, "count": len(counted)}
    noun = "segment" if len(counted) == 1 else "segments"
    display = (f"{len(counted)} {noun} totaling {total:g} s"
        if en else f"{len(counted)} 段，合计 {total:g} 秒")
    if kind in ("black", "silence"):
        value["excluded_segments"] = excluded
        display = (f"Counted {display}, excluded {len(excluded)}"
            if en else f"计入 {display}，豁免 {len(excluded)} 段")
    return check(value, display, status, "s")


def audio_analysis(args, duration, checks, q):
    en = q.lang == "en"
    # Only pre-normalization measurements are used, independent of the delivery targets.
    log = run(args + ["-af", f"asetpts=PTS-STARTPTS,silencedetect=n=-50dB:d={q.silence_min:.6f},"
                      "loudnorm=I=-14:TP=-1:print_format=json", "-f", "null", "-"], en).stderr
    checks["silence"] = interval_check(segments(log, "silence", duration, q.silence_min),
                                        "silence", duration, q)
    match = re.search(r'\{\s*"input_i"\s*:[^{}]+\}', log)
    if not match:
        raise ValueError(("Missing loudnorm input measurements" if en else "未得到 loudnorm 输入测量值"))
    data = json.loads(match.group())
    for key, field, unit in (("loudness", "input_i", "LUFS"), ("true_peak", "input_tp", "dBTP")):
        number = float(data[field])
        if number == -math.inf:
            checks[key] = check("-inf", f"−∞ {unit}", "FAIL" if key == "loudness" else "PASS", unit)
        elif not math.isfinite(number):
            checks[key] = check(None, ("Invalid measurement" if en else "测量无效"), "FAIL", unit)
        else:
            if key == "loudness":
                diff = abs(number - q.target_lufs)
                status = "PASS" if diff <= q.lufs_tolerance else "WARN" if diff <= q.lufs_warn else "FAIL"
            else:
                status = "WARN" if number > q.true_peak else "PASS"
            checks[key] = check(number, f"{number:.2f} {unit}", status, unit)


def video_analysis(args, duration, checks, sheet, q):
    en = q.lang == "en"
    # fps 按最近时间刻度舍入；每格标注其采样区间的中点。
    # 检测在抽帧和缩放之前进行。select 不会提前终止解码。
    filters = [
        "setpts=PTS-STARTPTS",
        "blackdetect=d=0:pic_th=0.98:pix_th=0.10",
        "metadata=mode=print:key=lavfi.black_start",
        "metadata=mode=print:key=lavfi.black_end",
        f"freezedetect=n=-60dB:d={q.freeze_min:.6f}",
        f"fps={COUNT / duration:.12f}:round=near",
        f"select='lt(n,{COUNT})'",
        "scale=270:480:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "pad=270:480:(ow-iw)/2:(oh-ih)/2,setsar=1",
        "showinfo=checksum=0",
        rf"drawtext=text='%{{pts\:hms\:{duration / (2 * COUNT):.9f}}}':"
        "fontsize=18:fontcolor=white:x=9:y=9:box=1:boxcolor=black@0.72:boxborderw=5",
        f"tile={COLS}x{ROWS}:margin=4:padding=4:color=0x202020",
    ]
    log = run(args + ["-vf", ",".join(filters), "-q:v", "2", "-update", "1", str(sheet)], en).stderr
    checks["black"] = interval_check(segments(log, "black", duration, q.black_min),
                                        "black", duration, q)
    checks["freeze"] = interval_check(segments(log, "freeze", duration, q.freeze_min),
                                        "freeze", duration, q)
    indices = re.findall(r"\[Parsed_showinfo_[^\]]+\]\s+n:\s*(\d+)\s+pts:", log)
    frames = len(indices)
    if list(map(int, indices)) != list(range(COUNT)) or not sheet.is_file() or not sheet.stat().st_size:
        raise ValueError((f"Invalid contact sheet sequence ({frames}/{COUNT} frames)"
            if en else f"联系表帧序列异常，抽到 {frames}/{COUNT} 帧"))
    size = sheet.stat().st_size
    checks["contact"] = check({"file": SHEET, "columns": COLS, "rows": ROWS,
                               "frames": frames, "bytes": size},
                              (f"{SHEET} ({frames} frames, {size:,} bytes)"
                                  if en else f"{SHEET}（{frames} 格，{size:,} 字节）"))


def analyze(source, sheet, checks, errors, q):
    en = q.lang == "en"
    if not source.is_file():
        raise ValueError((f"Input file not found {source}" if en else f"找不到输入文件 {source}"))
    size = source.stat().st_size
    checks["size"] = check(size, (f"{size:,} bytes ({size / 2**20:.2f} MiB)"
        if en else f"{size:,} 字节（{size / 2**20:.2f} MiB）"),
                           "PASS" if size else "FAIL", "bytes")
    probe = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                            "-of", "json", str(source)], en).stdout)
    duration = positive(probe["format"].get("duration"))
    if duration:
        checks["duration"] = check(duration, (f"{duration:.6f} s" if en else f"{duration:.6f} 秒"), unit="s")
    else:
        failed(checks, ["duration"], ("Container duration unavailable" if en else "无法读取容器时长"))
    for kind, keys in (("video", VIDEO), ("audio", AUDIO)):
        stream = next((s for s in probe["streams"] if s.get("codec_type") == kind
                       and not s.get("disposition", {}).get("attached_pic")), None)
        if stream is None:
            failed(checks, keys, ("No video stream" if en else "无视频流") if kind == "video" else ("No audio stream" if en else "无音频流"))
            continue
        codec = stream.get("codec_name")
        checks[kind + "_codec"] = check(codec, codec or ("Unknown" if en else "未知"), "PASS" if codec else "FAIL")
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
                                             "PASS" if (w, h) == (q.expected_width, q.expected_height) else "FAIL")
                checks["fps"] = rate(stream, q)
                if seconds:
                    video_analysis(args, seconds, checks, sheet, q)
            else:
                for key, unit in (("sample_rate", "Hz"), ("channels", ("channels" if en else "声道"))):
                    if positive(stream.get(key)):
                        n = int(stream[key])
                        label = "channel" if en and key == "channels" and n == 1 else unit
                        checks[key] = check(n, f"{n} {label}", unit=unit)
                if seconds:
                    audio_analysis(args, seconds, checks, q)
        except (OSError, ValueError, KeyError) as exc:
            errors.append(f"{kind} / {exc}")
        failed(checks, keys, ("Measurement unavailable" if en else "无法获得实测值"))


def markdown(report, q, criteria=None, title="Video QC report"):
    criteria = criteria or rules(q)
    en = q.lang == "en"
    lines = [f"# {title}", "", (f"**Overall {report['overall']}**"
        if en else f"**总评 {report['overall']}**"),
             "", (f"Input file `{report['input']}`"
                 if en else f"输入文件 `{report['input']}`"), "",
             ("| Check | Result | Measurement | Criteria |"
                 if en else "| 检查项 | 结论 | 实测 | 判定条件 |"), "|---|---|---|---|"]
    for key, item in report["checks"].items():
        label, rule = criteria[key]
        lines.append(f"| {label} | {item['status']} | {item['display']} | {rule} |")
    lines += ["", ("## Intervals" if en else "## 时间段"), "",
              ("Times are in seconds from the first frame of each stream. "
               "Only intervals above the duration thresholds are listed."
               if en else "各轨道从首帧起计，单位为秒。仅列出超过阈值的静音和冻结。"),
              (f"Black and silent intervals entirely within the first {q.intro_seconds:g} s or "
               f"last {q.outro_seconds:g} s are exempt. Intervals crossing a boundary count in "
               "full. Freezes are never exempt."
                  if en else f"黑场和静音完整落在片头前 {q.intro_seconds:g} 秒或片尾最后 {q.outro_seconds:g} 秒内时豁免，"
              "跨界段按整段计入。冻结不豁免。")]
    for key in ("black", "silence", "freeze"):
        item = report["checks"][key]
        lines += ["", f"### {criteria[key][0]}", ""]
        value = item["value"] or {}
        spans = value.get("segments", []) + value.get("excluded_segments", [])
        if not spans:
            lines.append(item["display"])
            continue
        lines += [("| Start | End | Duration | Note |"
            if en else "| 开始 | 结束 | 时长 | 说明 |"), "|---:|---:|---:|---|"]
        for span in sorted(spans, key=lambda s: s["start"]):
            note = (f"{span['status']}, {span['reason']}"
                if en else f"{span['status']}，{span['reason']}") if "reason" in span else ("Counted" if en else "计入判定")
            lines.append("| {start:.6f} | {end:.6f} | {duration:.6f} | {note} |".format(**span, note=note))
    if report["checks"]["contact"]["status"] == "PASS":
        lines += ["", ("## 40-frame contact sheet" if en else "## 40 格联系表"), "", (f"![Contact sheet]({SHEET})" if en else f"![联系表]({SHEET})")]
    if report["errors"]:
        lines += ["", ("## Errors" if en else "## 运行错误"), "", "~~~", *report["errors"], "~~~"]
    return "\n".join(lines) + "\n"


def frame_rate(value):
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError("expected a decimal or fraction") from exc


def make_parser(description=__doc__, suffix="qc"):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("mp4", type=Path, help="local MP4 file")
    parser.add_argument("--out", type=Path, help=f"report directory (omit for ./<stem>-{suffix})")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="report language")
    parser.add_argument("--expected-width", type=int, default=1080, help="required width in pixels")
    parser.add_argument("--expected-height", type=int, default=1920, help="required height in pixels")
    parser.add_argument("--expected-fps", type=frame_rate, default=24, help="exact rate, decimal or fraction")
    parser.add_argument("--fps-tolerance", type=float, default=1, help="maximum WARN deviation in fps")
    parser.add_argument("--target-lufs", type=float, default=-14, help="integrated loudness target")
    parser.add_argument("--lufs-tolerance", type=float, default=1, help="maximum PASS deviation in LU")
    parser.add_argument("--lufs-warn", type=float, default=2.5, help="maximum WARN deviation in LU")
    parser.add_argument("--true-peak", type=float, default=-1, help="peak ceiling in dBTP")
    parser.add_argument("--intro-seconds", type=float, default=7, help="opening exemption in seconds")
    parser.add_argument("--outro-seconds", type=float, default=2, help="closing exemption in seconds")
    parser.add_argument("--black-min", type=float, default=0, help="count black segments longer than this many seconds")
    parser.add_argument("--black-warn", type=float, default=1, help="WARN above this total black time in seconds")
    parser.add_argument("--black-fail", type=float, default=3, help="FAIL above this total black time in seconds")
    parser.add_argument("--freeze-min", type=float, default=4, help="WARN above this freeze duration in seconds")
    parser.add_argument("--silence-min", type=float, default=1.5, help="WARN above this silence duration in seconds")
    return parser


def parse_args(argv=None, parser=None):
    parser = parser or make_parser()
    args = parser.parse_args(argv)
    for name, value in vars(args).items():
        flag = "--" + name.replace("_", "-")
        if isinstance(value, float) and not math.isfinite(value):
            parser.error(f"{flag} must be finite")
        if name.startswith("expected_") and value <= 0:
            parser.error(f"{flag} must be positive")
        if isinstance(value, float) and name not in ("target_lufs", "true_peak") and value < 0:
            parser.error(f"{flag} must be nonnegative")
    if args.black_warn > args.black_fail or args.lufs_tolerance > args.lufs_warn:
        parser.error("require --black-warn <= --black-fail and --lufs-tolerance <= --lufs-warn")
    return args


def build_report(args, temp):
    source = args.mp4.resolve()
    criteria = rules(args)
    checks, errors = {}, []
    try:
        analyze(source, temp / SHEET, checks, errors, args)
    except (OSError, ValueError, KeyError) as exc:
        errors.append(str(exc))
        failed(checks, criteria, "Check incomplete" if args.lang == "en" else "未完成检测")
    code = max(LEVELS.index(item["status"]) for item in checks.values())
    return {"input": str(source), "overall": LEVELS[code], "exit_code": code,
            "checks": {k: checks[k] for k in criteria}, "errors": errors}


def write_report(report, md, temp, out, files=()):
    (temp / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                allow_nan=False) + "\n", encoding="utf-8")
    (temp / "report.md").write_text(md, encoding="utf-8")
    if report["checks"]["contact"]["status"] == "PASS":
        (temp / SHEET).replace(out / SHEET)
    for name in (*files, "report.md", "report.json"):
        (temp / name).replace(out / name)


def print_report(report, criteria, out, en):
    code = report["exit_code"]
    for key, item in report["checks"].items():
        print(f"{item['status']:4}  {criteria[key][0]}  {item['display']}")
    for error in report["errors"]:
        print(error, file=sys.stderr)
    print((f"Overall {LEVELS[code]}  {out / 'report.md'}"
        if en else f"总评 {LEVELS[code]}  {out / 'report.md'}"))
    return code


def main(argv=None):
    args = parse_args(argv)
    en = args.lang == "en"
    criteria = rules(args)
    source = args.mp4.resolve()
    out = (args.out or Path(f"{args.mp4.stem}-qc")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if source in (out / name for name in (SHEET, "report.md", "report.json")):
        parser.error(("Input and output filenames conflict" if en else "输入与输出文件重名"))
    with TemporaryDirectory(dir=out) as work:
        temp = Path(work)
        report = build_report(args, temp)
        write_report(report, markdown(report, args), temp, out)
    return print_report(report, criteria, out, en)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OSError as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        sys.exit(2)
