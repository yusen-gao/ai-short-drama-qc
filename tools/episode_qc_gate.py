#!/usr/bin/env python3
"""Run full video QC and sample an episode for clipping, repeats and burned-in subtitles."""

from array import array
import hashlib
import io
from itertools import combinations
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
except ModuleNotFoundError:
    if __name__ != "__main__":
        raise
    print('FAIL  Install Pillow with python3 -m pip install ".[images]"', file=sys.stderr)
    sys.exit(2)

if __package__:
    from . import video_qc as video
else:
    import video_qc as video

US = 1_000_000
STRIP_LIMIT = 20
PAIR_PREVIEW = 100
OCR_PREPROCESS = "upscale3x-lanczos+gray+threshold230-invert+pad20"
FFMPEG = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror",
          "-filter_threads", "1", "-threads", "2", "-protocol_whitelist", "file"]
ERRORS = (OSError, ValueError, subprocess.TimeoutExpired, Image.DecompressionBombError)


def rules(q):
    limits = f"≥ {q.clip_percent:g}% / ≥ {q.clip_ms:g} ms"
    band = "{:.1%}–{:.1%}".format(*q.subtitle_band)
    missing = "FAIL" if q.expect_subtitles else "WARN"
    size = f"{q.expected_width}×{q.expected_height}"
    if q.lang == "en":
        return {
            "images": ("Duplicate images", f"SHA-256 match or dHash distance ≤ {q.dup_threshold} bits WARN"),
            "frames": ("Repeated frames", f"Nonadjacent, > {q.dup_min_gap:g} s apart, "
                       f"dHash distance ≤ {q.dup_threshold} bits WARN"),
            "clipping": ("Clipping", f"Absolute PCM ≥ 0.999 WARN, either limit {limits} FAIL"),
            "subtitles": ("Burned-in subtitles", f"Band {band}, 3×3 range ≥ 80 on ≥ 0.5% of pixels. "
                          f"No hits {missing}, inspect the strip manually"),
            "cover": ("Cover safe area", f"{size} required, check title inside centered 3:4 crop manually"),
        }
    return {
        "images": ("图片重复", f"SHA-256 相同或 dHash 汉明距离 ≤ {q.dup_threshold} 位 WARN"),
        "frames": ("视频近重复", f"非相邻帧间隔 > {q.dup_min_gap:g} 秒且 dHash 汉明距离 ≤ {q.dup_threshold} 位 WARN"),
        "clipping": ("音频削波", f"PCM 绝对值 ≥ 0.999 WARN，任一达到 {limits} FAIL"),
        "subtitles": ("字幕烧录", f"高度 {band}，3×3 灰度差 ≥ 80 的像素占比 ≥ 0.5% 为疑似有字幕，"
                      f"全部未检出 {missing}，请人工复核"),
        "cover": ("封面安全区", f"要求 {size}，请人工确认标题位于居中 3:4 裁切框内"),
    }


def dhash(image):
    small = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    pixels = small.tobytes()
    value = 0
    for i in range(72):
        if i % 9 != 8:
            value = (value << 1) | (pixels[i] > pixels[i + 1])
    return value


def distance(a, b):
    return (a ^ b).bit_count()


def duplicates(samples, threshold, gap_us=None):
    """图片为 (文件名, 哈希, SHA256)，视频为 (时间微秒, 哈希, None)。"""
    pairs = []
    for (i, (a, ha, sa)), (j, (b, hb, sb)) in combinations(enumerate(samples), 2):
        if gap_us is not None:
            if j == i + 1 or b - a <= gap_us:
                continue
            a, b = a / US, b / US
        bits = distance(ha, hb)
        if bits <= threshold:
            kind = "exact" if sa is not None and sa == sb else "near"
            pairs.append(dict(a=a, b=b, distance=bits, kind=kind))
    return pairs


def image_check(directory, threshold, en):
    samples, errors = [], []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in Image.registered_extensions():
            continue
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with Image.open(path) as image:
                samples.append((path.name, dhash(image), digest))
        except ERRORS as exc:
            errors.append(f"{path.name} / {exc}")
    if not samples:
        errors.append("No readable images" if en else "没有可读取的图片")
    pairs = duplicates(samples, threshold)
    exact = sum(p["kind"] == "exact" for p in pairs)
    label = (f"{len(samples)} images, {exact} exact, {len(pairs)-exact} near" if en else
             f"{len(samples)} 张，完全相同 {exact} 对，近重复 {len(pairs)-exact} 对")
    return video.check(dict(count=len(samples), exact=exact, pairs=pairs, errors=errors),
                       label, "FAIL" if errors else "WARN" if pairs else "PASS")


def sample_frames(q, work, limit):
    # Select before scaling. Keep actual presentation times for variable-rate video.
    step = round(q.frame_interval * US)
    filters = ("settb=AVTB,setpts=PTS-STARTPTS,"
               f"select='lt(selected_n,{q.max_frames})*gte(pts,selected_n*{step})',"
               "scale=540:960:force_original_aspect_ratio=decrease:force_divisible_by=2,"
               "showinfo=checksum=0")
    log = video.run(FFMPEG + ["-reinit_filter", "0", "-t", f"{limit:.6f}", "-i", str(q.mp4),
                    "-map", "0:V:0", "-vf", filters, "-fps_mode", "passthrough", "-threads", "1",
                    "-q:v", "3", str(work / "frame-%06d.jpg")], q.lang == "en").stderr
    points = [int(s) for s in re.findall(r"\[Parsed_showinfo_[^\]]+\]\s+n:\s*\d+\s+pts:\s*(-?\d+)", log)]
    files = sorted(work.glob("frame-*.jpg"))
    if not points or len(points) != len(files) or points != sorted(set(points)):
        raise ValueError("Missing frames or timestamps" if q.lang == "en" else "抽帧或定位失败")
    return list(zip(points, files))


def parse_subtitle_timeline(path):
    """Read ASS/SRT cue midpoints in integer microseconds, preserving cue order."""
    suffix = path.suffix.lower()
    if suffix not in (".ass", ".srt"):
        raise ValueError("--subtitle-timeline requires .ass or .srt")
    text = path.read_text(encoding="utf-8-sig")

    def timestamp(value):
        pattern = (r"(\d+):([0-5]\d):([0-5]\d)\.(\d{2})" if suffix == ".ass"
                   else r"(\d{2,}):([0-5]\d):([0-5]\d),(\d{3})")
        match = re.fullmatch(pattern, value.strip())
        if not match:
            raise ValueError(f"Invalid subtitle timestamp: {value}")
        hours, minutes, seconds, fraction = map(int, match.groups())
        return (hours * 3600 + minutes * 60 + seconds) * US + fraction * (
            10000 if suffix == ".ass" else 1000)

    cues = []
    if suffix == ".ass":
        for line in text.splitlines():
            if line.lstrip().startswith("Dialogue:"):
                fields = line.lstrip().split(":", 1)[1].split(",", 9)
                if len(fields) != 10:
                    raise ValueError("Invalid ASS Dialogue row")
                cues.append((fields[1], fields[2]))
    else:
        for block in re.split(r"\n\s*\n", text.strip()):
            lines = block.splitlines()
            if not lines:
                continue
            timing = 1 if lines[0].strip().isdigit() else 0
            if timing >= len(lines):
                raise ValueError("SRT block has no timing row")
            match = re.fullmatch(r"\s*(\S+)\s+-->\s+(\S+)(?:\s+.*)?", lines[timing])
            if not match:
                raise ValueError(f"Invalid SRT timing row: {lines[timing]}")
            cues.append(match.groups())
    points = []
    for start, end in cues:
        start, end = timestamp(start), timestamp(end)
        if end <= start:
            raise ValueError("Subtitle cue end must be after its start")
        points.append((start + end) // 2)
    if not points:
        raise ValueError("Subtitle timeline has no cues")
    return points


def sample_subtitle_frames(q, work, points):
    """Seek separately to every cue midpoint, independent of uniform sample limits."""
    frames = []
    for index, stamp in enumerate(points, 1):
        path = work / f"subtitle-frame-{index:06d}.jpg"
        video.run(FFMPEG + ["-v", "error", "-ss", f"{stamp / US:.6f}",
                  "-i", str(q.mp4), "-map", "0:V:0", "-vf",
                  "scale=540:960:force_original_aspect_ratio=decrease:force_divisible_by=2",
                  "-frames:v", "1", "-threads", "1", "-q:v", "3", str(path)], q.lang == "en")
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"No frame at subtitle cue {index} midpoint ({stamp / US:g} s)")
        frames.append((stamp, path))
    return frames


def frame_check(q, frames):
    samples = []
    for stamp, path in frames:
        with Image.open(path) as image:
            samples.append((stamp, dhash(image), None))
    pairs = duplicates(samples, q.dup_threshold, round(min(q.dup_min_gap, 3600) * US))
    label = (f"{len(samples)} frames, {len(pairs)} pairs" if q.lang == "en" else
             f"{len(samples)} 帧，近重复 {len(pairs)} 对")
    return video.check(dict(timestamps_s=[t / US for t, _ in frames], pairs=pairs),
                       label, "WARN" if pairs else "PASS")


def subtitle_metrics(crop):
    gray = crop.convert("L")
    low, high = gray.getextrema()
    contrast = ImageChops.difference(gray.filter(ImageFilter.MaxFilter(3)),
                                     gray.filter(ImageFilter.MinFilter(3)))
    ratio = sum(contrast.histogram()[80:]) / (gray.width * gray.height)
    # 纯黑、纯白、平坦灰区的局部灰度差均为 0。
    return dict(min_gray=low, max_gray=high, contrast_ratio=ratio, present=ratio >= 0.005)


def subtitle_strip(crops, points, work):
    w, h = crops[0].size
    cols = 2 if len(crops) > 5 else 1
    strip = Image.new("RGB", (w * cols, (h + 20) * math.ceil(len(crops) / cols)), "#202020")
    draw = ImageDraw.Draw(strip)
    for i, (crop, point) in enumerate(zip(crops, points)):
        x, y = i % cols * w, i // cols * (h + 20)
        draw.text((x + 3, y + 3), f"{point['time_s']:.3f} s", fill="white")
        strip.paste(crop, (x, y + 20))
    strip.save(work / "subtitle-strip.jpg", quality=94)


def normalize(text):
    return "".join(c for c in text.casefold() if c.isalnum())


def preprocess_ocr(crop):
    """Create black text on white for OCR; keep presence metrics and previews raw."""
    enlarged = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS).convert("L")
    binary = enlarged.point(lambda value: 0 if value >= 230 else 255)
    padded = Image.new("L", (binary.width + 40, binary.height + 40), 255)
    padded.paste(binary, (20, 20))
    return padded


def compare_ocr(text_path, crops, points, en):
    if not text_path or not shutil.which("tesseract"):
        reason = "--subtitle-text" if not text_path else "tesseract"
        return video.check(dict(ocr_preprocess=OCR_PREPROCESS),
                           f"OCR skipped, missing {reason}" if en else f"未做 OCR，缺少 {reason}", "SKIP")
    try:
        lines = text_path.read_text(encoding="utf-8-sig").splitlines()
        expected = {normalize(s) for s in lines if normalize(s)}
        if not expected:
            raise ValueError("Empty subtitle text" if en else "期望字幕为空")
        language = "chi_sim" if any(re.search(r"[一-鿿]", s) for s in expected) else "eng"
        matched = 0
        for crop, point in zip(crops, points):
            buf = io.BytesIO()
            preprocess_ocr(crop).save(buf, format="PNG")
            proc = subprocess.run(["tesseract", "stdin", "stdout", "-l", language, "--psm", "7"],
                                  input=buf.getvalue(), capture_output=True, timeout=10)
            if proc.returncode:
                raise ValueError(proc.stderr.decode(errors="replace").strip()[-300:])
            point["ocr_text"] = proc.stdout.decode().strip()
            point["match"] = normalize(point["ocr_text"]) in expected
            matched += point["match"]
    except ERRORS as exc:
        return video.check(dict(ocr_preprocess=OCR_PREPROCESS), f"OCR / {exc}", "WARN")
    return video.check(dict(matched=matched, language=language, ocr_preprocess=OCR_PREPROCESS),
                       f"OCR ({language}) {matched}/{len(points)}",
                       "PASS" if matched == len(points) else "WARN")


def subtitle_check(args, frames, work):
    top, bottom = args.subtitle_band
    timeline = getattr(args, "subtitle_timeline", None)
    mode = "timeline" if timeline else "uniform"
    cue_count = None
    try:
        if timeline:
            midpoints = parse_subtitle_timeline(timeline)
            cue_count = len(midpoints)
            selected = sample_subtitle_frames(args, work, midpoints)
        else:
            n = min(len(frames), STRIP_LIMIT)
            selected = [frames[round(i * (len(frames) - 1) / max(1, n - 1))] for i in range(n)]
        if not selected:
            raise ValueError("No subtitle samples")
    except ERRORS as exc:
        return video.check(dict(sampling_mode=mode, cue_count=cue_count, samples=[], found=0),
                           f"{mode} / {exc}", "FAIL")
    n = len(selected)
    crops, points = [], []
    for stamp, path in selected:
        with Image.open(path) as image:
            crop = image.convert("RGB").crop((0, int(image.height * top),
                                              image.width, math.ceil(image.height * bottom)))
        crops.append(crop)
        points.append(dict(time_s=stamp / US, **subtitle_metrics(crop)))
    preview_n = min(n, STRIP_LIMIT)
    preview_indices = [round(i * (n - 1) / max(1, preview_n - 1)) for i in range(preview_n)]
    subtitle_strip([crops[i] for i in preview_indices], [points[i] for i in preview_indices], work)
    found = sum(p["present"] for p in points)
    status = "PASS" if found else "FAIL" if args.expect_subtitles else "WARN"
    en = args.lang == "en"
    ocr = compare_ocr(args.subtitle_text, crops, points, en)
    if ocr["status"] == "WARN" and status == "PASS":
        status = "WARN"
    label = (f"Possible subtitles at {found}/{n} samples" if en else f"疑似有字幕 {found}/{n} 处")
    return video.check(dict(samples=points, ocr=ocr, found=found, sampling_mode=mode, cue_count=cue_count),
                       f"{mode} · " + label + " · " + ocr["display"], status)


def count_pcm(stream, channels, rate, en=False):
    """按声道维护连续段，不能把左右声道相邻样本串成一段。"""
    runs = [0] * channels
    total = clipped = longest = 0
    while block := stream.read(16384 * channels * 4):
        if len(block) % (4 * channels):
            raise ValueError("Incomplete PCM data" if en else "PCM 数据不完整")
        samples = array("f", block)
        if sys.byteorder != "little":
            samples.byteswap()
        total += len(samples)
        for channel in range(channels):
            run = runs[channel]
            for value in samples[channel::channels]:
                if abs(value) >= 0.999:
                    clipped += 1
                    run += 1
                    longest = max(longest, run)
                else:
                    run = 0
            runs[channel] = run
    if not total:
        raise ValueError("No decoded samples" if en else "未解码出音频样本")
    return dict(total=total, clipped=clipped, percent=clipped * 100 / total,
                longest_samples=longest, longest_ms=longest * 1000 / rate,
                channels=channels, rate_hz=rate, duration_s=total / channels / rate)


def clip_status(stats, percent, ms):
    if not stats["clipped"]:
        return "PASS"
    return "FAIL" if stats["percent"] >= percent or stats["longest_ms"] >= ms else "WARN"


def audio_check(q, limit, checks):
    rate, channels = (checks[key]["value"] for key in ("sample_rate", "channels"))
    en = q.lang == "en"
    if not rate or not channels:
        raise ValueError("Audio format unavailable" if en else "无法确定音频格式")
    cmd = FFMPEG + ["-v", "error", "-i", str(q.mp4), "-t", f"{limit:.6f}",
                    "-map", "0:a:0", "-f", "f32le", "pipe:1"]
    with TemporaryFile() as log, subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log) as proc:
        stats = count_pcm(proc.stdout, channels, rate, en)
        if proc.wait():
            log.seek(0)
            raise ValueError(log.read().decode(errors="replace")[-500:])
    label = ("{clipped}/{total} ({percent:.6g}%), {longest_ms:.6g} ms max" if en else
             "{clipped}/{total}（{percent:.6g}%），最长 {longest_ms:.6g} 毫秒")
    return video.check(stats, label.format(**stats), clip_status(stats, q.clip_percent, q.clip_ms))


def cover_check(path, expected, work):
    with Image.open(path) as image:
        cover = image.convert("RGB")
    w, h = cover.size
    # 居中最大 3:4 框。标准竖版恰好上下各裁 240 像素。
    width, height = min(w, max(1, round(h * 3 / 4))), min(h, max(1, round(w * 4 / 3)))
    x, y = (w - width) // 2, (h - height) // 2
    box = (x, y, x + width, y + height)
    cover.crop(box).save(work / "grid-preview.jpg", quality=95)
    draw = ImageDraw.Draw(cover)
    for color, size in (("black", 9), ("#39ffcf", 5)):
        draw.rectangle((x, y, x + width - 1, y + height - 1), outline=color, width=size)
    cover.save(work / "safe-area.jpg", quality=95)
    return video.check(dict(width=w, height=h, crop_box=box), f"{w}×{h} → {width}×{height}",
                       "PASS" if (w, h) == expected else "FAIL")


def analyze(q, work):
    report = video.build_report(q, work)
    report["input"] = q.mp4.name
    checks = report["checks"]
    en = q.lang == "en"
    duration = checks["duration"]["value"]
    limit = min(duration or 3600, q.sample_seconds or 3600, q.frame_interval * q.max_frames, 3600)
    report["sampling"] = dict(limit_s=limit, frame_interval_s=q.frame_interval, max_frames=q.max_frames)

    def attempt(key, fn, *args):
        try:
            checks[key] = fn(*args)
        except ERRORS as exc:
            report["errors"].append(f"{key} / {exc}")
            video.failed(checks, [key], "Check incomplete" if en else "未完成检测")

    if q.images:
        attempt("images", image_check, q.images, q.dup_threshold, en)
    else:
        checks["images"] = video.check(None, "No --images" if en else "未提供 --images", "SKIP")
    if q.cover:
        attempt("cover", cover_check, q.cover, (q.expected_width, q.expected_height), work)
    else:
        checks["cover"] = video.check(None, "No --cover" if en else "未提供 --cover", "SKIP")
    attempt("clipping", audio_check, q, limit, checks)
    try:
        frames = sample_frames(q, work, limit)
    except ERRORS as exc:
        report["errors"].append(f"frames / {exc}")
        video.failed(checks, ["frames"], "No samples" if en else "无有效抽帧")
        frames = []
    else:
        attempt("frames", frame_check, q, frames)
    attempt("subtitles", subtitle_check, q, frames, work)
    code = max(video.LEVELS.index(c["status"]) for c in checks.values() if c["status"] != "SKIP")
    report.update(overall=video.LEVELS[code], exit_code=code, files=[])
    if checks["cover"]["value"]:
        report["files"].extend(["grid-preview.jpg", "safe-area.jpg"])
    if (checks["subtitles"]["value"] or {}).get("samples"):
        report["files"].append("subtitle-strip.jpg")
    return report


def cell(value):
    return str(value).replace("|", "｜").replace("\n", " ").replace("<", "&lt;")


def markdown(report, q, criteria):
    en = q.lang == "en"
    title = "Episode QC gate" if en else "成片质检门"
    limit = report["sampling"]["limit_s"]
    lines = [video.markdown(report, q, criteria, title),
             "## Additional checks" if en else "## 附加检查", "",
             (f"Clipping and repeated-frame checks cover up to the first {limit:g} s. "
              f"Sample every {q.frame_interval:g} s, up to {q.max_frames} frames."
              if en else f"削波与重复画面最多检查前 {limit:g} 秒，每 {q.frame_interval:g} 秒抽一帧，"
              f"上限 {q.max_frames} 帧。")]
    if getattr(q, "subtitle_timeline", None):
        lines += [("Subtitle sampling_mode=timeline: every cue midpoint, independent of these limits. "
                   "Subtitle time_s records the requested midpoint; the preview shows up to 20 samples."
                   if en else "字幕 sampling_mode=timeline：全部 cue 中点独立抽帧，不受上述范围或帧数上限限制。"
                   "字幕 time_s 为请求的中点时间；预览图最多展示 20 个采样点。")]
    else:
        lines += [("Subtitle sampling_mode=uniform: up to 20 evenly selected samples within this range."
                   if en else "字幕 sampling_mode=uniform：在上述范围中均匀选取至多 20 帧。")]
    for name in report["files"]:
        lines.extend(["", f"[{name}]({name})"])
    for key in ("images", "frames"):
        data = report["checks"][key]["value"] or {}
        lines.extend(f"- {cell(error)}" for error in data.get("errors", []))
        pairs = data.get("pairs")
        if pairs:
            label = criteria[key][0] + (" (s)" if key == "frames" else "")
            lines += ["", f"### {label}", "",
                      "| First | Second | Bits | Type |" if en else "| 第一项 | 第二项 | 相差位数 | 类型 |",
                      "|---|---|---:|---|"]
            for pair in pairs[:PAIR_PREVIEW]:
                lines.append(f"| {cell(pair['a'])} | {cell(pair['b'])} | {pair['distance']} | {pair['kind']} |")
            if len(pairs) > PAIR_PREVIEW:
                lines += ["", ("All pairs" if en else "全部配对") + f" → [report.json](report.json) · checks.{key}.value.pairs"]
    subs = report["checks"]["subtitles"]["value"]
    if subs:
        lines += ["", f"sampling_mode={subs['sampling_mode']} · cue_count={subs['cue_count']}",
                  f"OCR preprocess: {OCR_PREPROCESS}", "",
                  "### Subtitle samples" if en else "### 字幕抽样", "",
                  "| Time (s) | Contrast | Possible text | OCR / match |" if en else
                  "| 时间（秒） | 高对比占比 | 疑似有字幕 | OCR / 匹配 |", "|---:|---:|---|---|"]
        answers = ("No", "Yes") if en else ("否", "是")
        for p in subs["samples"]:
            ocr = cell(p["ocr_text"]) + " / " + answers[p["match"]] if "match" in p else "—"
            lines.append(f"| {p['time_s']} | {p['contrast_ratio']:.3%} | {answers[p['present']]} | {ocr} |")
    return "\n".join(lines) + "\n"


def parse_args(argv=None):
    parser = video.make_parser(__doc__, "gate")
    parser.add_argument("--images", type=Path, help="directory of still images to compare")
    parser.add_argument("--cover", type=Path, help="cover to check against the target video dimensions")
    parser.add_argument("--sample-seconds", type=float, help="limit extra audio and video checks to the first N seconds")
    parser.add_argument("--frame-interval", type=float, default=2, help="seconds between samples")
    parser.add_argument("--max-frames", type=int, default=600, help="sample cap (1–1200)")
    parser.add_argument("--dup-threshold", type=int, default=5, help="maximum differing dHash bits")
    parser.add_argument("--dup-min-gap", type=float, default=6, help="ignore frames this close in seconds")
    parser.add_argument("--subtitle-band", default="0.78,0.90", help="top,bottom as fractions of frame height")
    parser.add_argument("--expect-subtitles", action="store_true", help="fail if no samples suggest text")
    parser.add_argument("--subtitle-text", type=Path, help="optional UTF-8 lines for Tesseract OCR comparison")
    parser.add_argument("--subtitle-timeline", type=Path,
                        help="ASS/SRT timeline: sample every cue midpoint, independent of uniform sample limits")
    parser.add_argument("--clip-percent", type=float, default=0.01, help="FAIL percentage of clipped samples")
    parser.add_argument("--clip-ms", type=float, default=10, help="FAIL run length in milliseconds")
    q = video.parse_args(argv, parser)
    try:
        top, bottom = map(float, q.subtitle_band.split(","))
        if not 0 <= top < bottom <= 1:
            raise ValueError
        q.subtitle_band = top, bottom
    except ValueError:
        parser.error("--subtitle-band requires 0 <= top < bottom <= 1")
    if not 1 <= q.max_frames <= 1200 or not 0 <= q.dup_threshold <= 64:
        parser.error("require --max-frames 1–1200 and --dup-threshold 0–64")
    if not 0 < q.clip_percent <= 100 or q.clip_ms <= 0:
        parser.error("require 0 < --clip-percent <= 100 and --clip-ms > 0")
    if not 1 / US <= q.frame_interval <= 3600 or (q.sample_seconds is not None and q.sample_seconds < 1 / US):
        parser.error("minimum time step is one microsecond, maximum --frame-interval is 3600")
    q.out = (q.out or Path(q.mp4.stem + "-gate")).resolve()
    q.mp4 = q.mp4.resolve()
    targets = {q.out / name for name in (video.SHEET, "report.md", "report.json", "subtitle-strip.jpg",
                                         "grid-preview.jpg", "safe-area.jpg")}
    if (q.images and q.out.is_relative_to(q.images.resolve())) or any(
            p and (p.resolve() in targets or p.absolute() in targets)
            for p in (q.mp4, q.cover, q.subtitle_text, q.subtitle_timeline)):
        parser.error("choose a separate --out directory to protect inputs")
    return q


def main(argv=None):
    q = parse_args(argv)
    criteria = video.rules(q) | rules(q)
    try:
        q.out.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=q.out) as work:
            temp = Path(work)
            report = analyze(q, temp)
            video.write_report(report, markdown(report, q, criteria), temp, q.out, report["files"])
    except ERRORS as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 2
    return video.print_report(report, criteria, q.out, q.lang == "en")


if __name__ == "__main__":
    sys.exit(main())
