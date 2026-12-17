#!/usr/bin/env python3
"""Offline, rule-based video deconstruction. Requires Pillow and ffmpeg/ffprobe."""
from __future__ import annotations

import argparse
import io
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageOps
except ModuleNotFoundError:
    Image = ImageDraw = ImageOps = None

CATEGORIES = ('hook', 'setup', 'foreshadowing', 'escalation', 'conflict', 'cliffhanger', 'other')
RULES = (
    ('conflict', ('confront', 'conflict', 'threat', 'betray', 'argue', 'attack', '对峙', '冲突', '威胁', '背叛', '争执', '反击')),
    ('escalation', ('crisis', 'out of control', 'disaster', 'emergency', '危机', '失控', '灾难', '爆发')),
    ('setup', ('prepare', 'plan', 'practice', 'training', '准备', '计划', '练习', '训练')),
    ('foreshadowing', ('warning', 'strange', 'clue', 'suspicious', '预警', '异常', '线索', '可疑')),
)
TAIL_WORDS = ('to be continued', 'next episode', 'what happens next', '下集', '未完待续', '会发生什么')
HOOK_WORDS = ('my name', 'what if', 'imagine', 'countdown', '我叫', '如果', '谁能想到', '倒计时')
ELEMENTS = {
    'introduction': ('my name', 'i am', '我叫', '我的名字'),
    'role': ('doctor', 'teacher', 'engineer', 'student', 'artist', '医生', '教师', '工程师', '学生', '画家'),
    'opportunity': ('discover', 'chance', 'opportunity', '发现', '机会', '意外获得'),
    'goal': ('goal', 'plan', 'prepare', '目标', '计划', '准备'),
    'obstacle': ('enemy', 'obstacle', 'threat', 'conflict', '敌人', '障碍', '威胁', '冲突'),
}
NUMBER_RE = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'


class AnalysisError(ValueError):
    """Expected, actionable input or tool failure."""


def finite_number(value: Any, name: str, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise AnalysisError(f'{name} must be a finite number')
    value = float(value)
    if minimum is not None and value < minimum:
        raise AnalysisError(f'{name} must be at least {minimum}')
    return value


def distribution(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return dict(count=0, mean=None, median=None, p10=None, p90=None, min=None, max=None)
    ordered = sorted(values)
    def quantile(q: float) -> float:
        pos = (len(ordered) - 1) * q
        low = int(pos)
        high = min(low + 1, len(ordered) - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)
    return dict(count=len(values), mean=statistics.mean(values), median=statistics.median(values),
                p10=quantile(.1), p90=quantile(.9), min=ordered[0], max=ordered[-1])


def local_file(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise AnalysisError(f'Local file missing or not a regular file: {path}')
    return path


def run_tool(args: list[str]) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    except FileNotFoundError as exc:
        raise AnalysisError(f'Missing command: {args[0]}') from exc
    # Do not mask a quota error, even if emitted by a wrapper executable.
    stderr = result.stderr.decode('utf-8', errors='replace')
    if b'usage limit' in result.stdout.lower() or b'usage limit' in result.stderr.lower():
        # Wrappers may emit quota diagnostics on either stream. Preserve both
        # complete streams without truncation; ordinary frame bytes stay binary.
        raise AnalysisError(result.stdout.decode('utf-8', errors='replace') + stderr)
    if result.returncode:
        raise AnalysisError(f'{args[0]} failed (exit code {result.returncode}): \n{stderr[-6000:]}')
    return result


def probe_video(video: Path) -> dict[str, Any]:
    result = run_tool(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                       '-show_streams', '-show_format', '-of', 'json', str(video)])
    try:
        data = json.loads(result.stdout)
        videos = [s for s in data.get('streams', []) if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')]
        if not videos:
            raise AnalysisError('Input has no video stream')
        stream = videos[0]
        duration = float(stream.get('duration') or data.get('format', {}).get('duration', 0))
        if not math.isfinite(duration) or duration <= 0:
            raise AnalysisError('Cannot determine positive video duration')
        def ratio(raw: str) -> float | None:
            try:
                a, b = str(raw).split('/')
                value = float(a) / float(b)
                return value if math.isfinite(value) and value > 0 else None
            except (ValueError, ZeroDivisionError):
                return None
        audio = next((s for s in data.get('streams', []) if s.get('codec_type') == 'audio'), None)
        audio_duration = None
        if audio:
            try:
                value = float(audio.get('duration', duration))
                audio_duration = min(value, duration) if math.isfinite(value) and value > 0 else duration
            except (ValueError, TypeError):
                audio_duration = duration
        return dict(duration_seconds=duration, width=int(stream['width']), height=int(stream['height']),
                    fps=ratio(stream.get('avg_frame_rate', '0/0')) or ratio(stream.get('r_frame_rate', '0/0')),
                    frame_rate_raw=stream.get('avg_frame_rate'), video_stream_index=stream['index'],
                    has_audio=audio is not None, audio_duration_seconds=audio_duration,
                    video_start_time_seconds=float(stream.get('start_time') or 0),
                    duration_source='video_stream' if stream.get('duration') else 'container')
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        if isinstance(exc, AnalysisError):
            raise
        raise AnalysisError(f'Cannot parse ffprobe metadata: {exc}') from exc


def cut_statistics(times: list[float], duration: float) -> dict[str, Any]:
    clean = sorted(set(t for t in times if math.isfinite(t) and 0 < t < duration))
    boundaries = [0.0, *clean, duration]
    dwell = [b - a for a, b in zip(boundaries, boundaries[1:])]
    return dict(count=len(clean), times_seconds=clean, cuts_per_minute=len(clean) * 60 / duration,
                dwell_seconds=distribution(dwell), dwell_values_seconds=dwell)


def detect_cuts(video: Path, metadata: dict, threshold: float) -> dict[str, Any]:
    result = run_tool(['ffmpeg', '-hide_banner', '-nostdin', '-v', 'info', '-protocol_whitelist', 'file,pipe',
                       '-i', str(video), '-map', f"0:{metadata['video_stream_index']}", '-an',
                       '-vf', f"setpts=PTS-STARTPTS,select='gt(scene,{threshold})',showinfo",
                       '-fps_mode', 'vfr', '-f', 'null', '-'])
    log = result.stderr.decode('utf-8', errors='replace')
    times = [float(t) for t in re.findall(r'\bpts_time:(' + NUMBER_RE + ')', log)]
    cuts = cut_statistics(times, metadata['duration_seconds'])
    cuts['scene_threshold'] = threshold
    cuts['method'] = "ffmpeg select='gt(scene,X)'; native resolution; timestamps relative to first frame; nearby candidates are not merged"
    return cuts


def parse_srt(text: str) -> list[dict[str, Any]]:
    text = text.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    if not text.strip():
        return []
    entries = []
    time_pattern = r'(\d+):(\d{2}):(\d{2})[,.](\d{3})'
    matcher = re.compile(r'^' + time_pattern + r'\s*-->\s*' + time_pattern + r'(?:\s+.*)?$')
    def stamp(parts: tuple[str, ...]) -> float:
        h, m, s, ms = map(int, parts)
        if m >= 60 or s >= 60:
            raise AnalysisError('SRT minutes/seconds must be below 60')
        return h * 3600 + m * 60 + s + ms / 1000
    for block in re.split(r'\n[ \t]*\n', text.strip()):
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        match = matcher.fullmatch(lines[0].strip()) if lines else None
        if not match or len(lines) < 2:
            raise AnalysisError(f'Invalid SRT block: {block[:100]}')
        content = re.sub(r'<[^>]*>', '', ' '.join(lines[1:])).strip()
        entries.append(dict(start=stamp(match.groups()[:4]), end=stamp(match.groups()[4:]), text=content))
    return entries


def validate_transcript(entries: Any, duration: float) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise AnalysisError('Transcript JSON must be a [{start,end,text}] array')
    result = []
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not all(k in entry for k in ('start', 'end', 'text')):
            raise AnalysisError(f'Transcript entry {index} is missing start/end/text')
        start = finite_number(entry['start'], f'entry {index} start', 0)
        end = finite_number(entry['end'], f'entry {index} end', 0)
        if end <= start:
            raise AnalysisError(f'Transcript entry {index} end must exceed start')
        if end > duration + 1e-6:
            raise AnalysisError(f'Transcript entry {index} exceeds video duration: {end} > {duration}; align timestamps first')
        if not isinstance(entry['text'], str) or not entry['text'].strip():
            raise AnalysisError(f'Transcript entry {index} text must be a nonempty string')
        result.append(dict(start=start, end=min(end, duration), text=entry['text'].strip()))
    result.sort(key=lambda entry: (entry['start'], entry['end']))
    for previous, current in zip(result, result[1:]):
        if current['start'] < previous['end'] - 1e-6:
            raise AnalysisError(f"Transcript overlap: {previous['start']}–{previous['end']} and {current['start']}–{current['end']}; remove overlap first")
        # Absorb only floating-point roundoff, never real overlapping subtitles.
        if current['start'] < previous['end']:
            current['start'] = previous['end']
    return result


def load_transcript(path: Path, duration: float) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding='utf-8-sig')
        if path.suffix.lower() == '.srt':
            entries = parse_srt(text)
        elif path.suffix.lower() == '.json':
            entries = json.loads(text)
        else:
            raise AnalysisError('Transcript supports only .srt or .json (UTF-8)')
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise AnalysisError(f'Cannot parse transcript: {exc}') from exc
    return validate_transcript(entries, duration)


def character_count(text: str) -> int:
    """Count Unicode letters and numbers, excluding spaces and punctuation."""
    return sum(char.isalnum() for char in text)


def classify(text: str, start: float, end: float, duration: float) -> tuple[str, list[str]]:
    text = text.casefold()
    hits = [word for word in TAIL_WORDS if word in text]
    if end >= .85 * duration and hits:
        return 'cliffhanger', hits
    for category, words in RULES:
        hits = [word for word in words if word in text]
        if hits:
            return category, hits
    hits = [word for word in HOOK_WORDS if word in text]
    if start < 30 and hits:
        return 'hook', hits
    return 'other', []


def analyze_transcript(entries: list[dict], duration: float) -> tuple[dict, dict, dict]:
    entries = validate_transcript(entries, duration)
    count = sum(character_count(entry['text']) for entry in entries)
    covered = sum(entry['end'] - entry['start'] for entry in entries)
    sentence_lengths = [character_count(sentence) for entry in entries
                        for sentence in re.split(r'[。！？!?；;\n]+|(?<=[a-zA-Z])\.(?:\s|$)', entry['text'])
                        if character_count(sentence)]
    speech = dict(status='transcript' if entries else 'empty_transcript', character_count=count,
                  characters_per_minute=count * 60 / duration,
                  characters_per_minute_transcript=count * 60 / covered if covered else None,
                  sentence_length_chars=distribution(sentence_lengths), transcript_seconds=covered,
                  transcript_coverage_percent=covered * 100 / duration,
                  speaking_ratio_estimate=None,
                  note='Counts Unicode letters/numbers, including individual English letters. Reports characters/minute over video and subtitle coverage separately; subtitle duration is not actual speaking time.')
    totals = {category: 0.0 for category in CATEGORIES}
    timeline = []
    cursor = 0.0
    for entry in entries:
        if entry['start'] > cursor:
            timeline.append(dict(start=cursor, end=entry['start'], text='', category='other', matched_keywords=[], source='transcript_gap'))
            totals['other'] += entry['start'] - cursor
        category, matched = classify(entry['text'], entry['start'], entry['end'], duration)
        timeline.append(dict(**entry, category=category, matched_keywords=matched, source='transcript'))
        totals[category] += entry['end'] - entry['start']
        cursor = entry['end']
    if cursor < duration:
        timeline.append(dict(start=cursor, end=duration, text='', category='other', matched_keywords=[], source='transcript_gap'))
        totals['other'] += duration - cursor
    structure = dict(available=True, duration_seconds=totals,
                     percent={key: value * 100 / duration for key, value in totals.items()},
                     timeline=timeline, uncovered_seconds=max(0.0, duration - covered),
                     method='One category per subtitle; priority: cliffhanger, conflict, escalation, setup, foreshadowing, hook, other. Gaps count as other; denominator is total video duration.')
    elements = {}
    for name, words in ELEMENTS.items():
        evidence = [dict(start=e['start'], end=e['end'], text=e['text'],
                         matched_keywords=[w for w in words if w in e['text'].casefold()])
                    for e in entries if e['start'] < 30 and e['end'] > 0 and any(w in e['text'].casefold() for w in words)]
        elements[name] = dict(hit=bool(evidence), evidence=evidence)
    first = dict(available=True, window_seconds=min(30, duration), elements=elements,
                 note='Checks entire subtitle blocks intersecting the first 30 seconds. A matching word in a crossing block may occur after 30 seconds. Keyword hits do not establish complete narrative elements.')
    return speech, structure, first


def silence_intervals(log: str, duration: float) -> list[list[float]]:
    events = re.findall(r'\bsilence_(start|end):\s*(' + NUMBER_RE + ')', log)
    intervals = []
    start = None
    for kind, raw in events:
        value = min(duration, max(0.0, float(raw)))
        if kind == 'start':
            start = value if start is None else min(start, value)
        else:
            a = start if start is not None else 0.0
            if value > a:
                intervals.append([a, value])
            start = None
    if start is not None and start < duration:
        intervals.append([start, duration])
    merged = []
    for a, b in sorted(intervals):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def analyze_audio(video: Path, metadata: dict, noise_db: float, min_silence: float) -> dict:
    base = dict(status='no_transcript', character_count=None, characters_per_minute=None,
                characters_per_minute_transcript=None, sentence_length_chars=distribution([]),
                transcript_seconds=None, speaking_ratio_estimate=None,
                note='No transcript: speech rate unavailable. Non-silent proportion is only a proxy; music, effects and noise can count. This is not speech recognition.')
    if not metadata['has_audio']:
        base.update(status='no_audio', note='No transcript: speech rate unavailable. No audio track: speaking proportion also unavailable.')
        return base
    duration = metadata['audio_duration_seconds'] or metadata['duration_seconds']
    result = run_tool(['ffmpeg', '-hide_banner', '-nostdin', '-v', 'info', '-protocol_whitelist', 'file,pipe',
                       '-i', str(video), '-map', '0:a:0', '-vn', '-t', str(duration),
                       '-af', f'asetpts=PTS-STARTPTS,silencedetect=noise={noise_db}dB:d={min_silence}',
                       '-f', 'null', '-'])
    intervals = silence_intervals(result.stderr.decode('utf-8', errors='replace'), duration)
    silent = sum(b - a for a, b in intervals)
    base.update(speaking_ratio_estimate=max(0.0, duration - silent) / metadata['duration_seconds'],
                silence_seconds=silent, silence_intervals=intervals,
                audio_analyzed_seconds=duration, silence_noise_db=noise_db,
                silence_min_duration_seconds=min_silence)
    return base


def select_contact_times(times: list[float], limit: int = 60) -> list[float]:
    if not 1 <= limit <= 60:
        raise AnalysisError('Contact sheet frame limit must be between 1 and 60')
    if not times:
        return [0.0]
    if len(times) <= limit:
        return list(times)
    if limit == 1:
        return [times[0]]
    return [times[round(i * (len(times) - 1) / (limit - 1))] for i in range(limit)]


def contact_sheet(video: Path, metadata: dict, times: list[float], output: Path) -> dict:
    selected = select_contact_times(times)
    columns = min(5, len(selected))
    width, height, label = 240, 160, 26
    rows = math.ceil(len(selected) / columns)
    canvas = Image.new('RGB', (columns * width, rows * (height + label)), '#17191e')
    draw = ImageDraw.Draw(canvas)
    for index, time in enumerate(selected):
        result = run_tool(['ffmpeg', '-hide_banner', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                           '-ss', f'{time:.9f}', '-i', str(video), '-map', f"0:{metadata['video_stream_index']}",
                           '-frames:v', '1', '-an', '-vf', f'scale={width}:{height}:force_original_aspect_ratio=decrease',
                           '-threads', '1', '-f', 'image2pipe', '-c:v', 'ppm', '-'])
        try:
            with Image.open(io.BytesIO(result.stdout)) as frame:
                thumbnail = ImageOps.contain(frame.convert('RGB'), (width, height))
                x = index % columns * width
                y = index // columns * (height + label)
                canvas.paste(thumbnail, (x + (width - thumbnail.width) // 2, y + (height - thumbnail.height) // 2))
                draw.text((x + 8, y + height + 5), f'{index + 1:02d}  {time:.3f}s', fill='white')
        except (OSError, ValueError) as exc:
            raise AnalysisError(f'Cannot decode contact frame at {time:.6f}s: {exc}') from exc
    canvas.save(output, format='JPEG', quality=90)
    return dict(file='contact.jpg', frame_count=len(selected), times_seconds=selected,
                selection='Uniform sampling of candidate cut indices, at most 60 frames; frame at zero if no cuts', width=canvas.width, height=canvas.height)


MANUAL_METRICS = {
    'duration_seconds': ('metadata', 'duration_seconds', 'seconds'),
    'cut_count': ('cuts', 'count', 'cuts'),
    'cuts_per_minute': ('cuts', 'cuts_per_minute', 'cuts/minute'),
    'characters_per_minute': ('speech', 'characters_per_minute', 'characters/minute'),
    'characters_per_minute_transcript': ('speech', 'characters_per_minute_transcript', 'characters/minute'),
    'speaking_ratio_estimate': ('speech', 'speaking_ratio_estimate', 'ratio'),
}


def validate_manual(manual: Any) -> dict:
    if not isinstance(manual, dict) or not manual:
        raise AnalysisError('manual must be a nonempty object with metrics or structure_percent')
    if set(manual) - {'metrics', 'structure_percent'}:
        raise AnalysisError('Unknown manual field; supports only metrics and structure_percent')
    for group, allowed in [('metrics', MANUAL_METRICS), ('structure_percent', CATEGORIES)]:
        values = manual.get(group, {})
        if not isinstance(values, dict):
            raise AnalysisError(f'manual.{group} must be an object')
        for key, raw in values.items():
            if key not in allowed:
                raise AnalysisError(f'Unknown manual.{group} metric: {key}')
            value = finite_number(raw, f'manual.{group}.{key}', 0)
            if group == 'structure_percent' and value > 100:
                raise AnalysisError('Structure percentages must be between 0 and 100')
            if key == 'speaking_ratio_estimate' and value > 1:
                raise AnalysisError('speaking_ratio_estimate must be between 0 and 1')
    if not any(manual.values()):
        raise AnalysisError('manual must contain at least one comparison metric')
    return manual


def compare_manual(report: dict, manual: dict) -> list[dict]:
    validate_manual(manual)
    comparisons = []
    def append(metric: str, expected: float, actual: float | None, unit: str) -> None:
        error = actual - expected if actual is not None else None
        comparisons.append(dict(metric=metric, expected=expected, actual=actual,
                                error=error, absolute_error=abs(error) if error is not None else None,
                                relative_error_percent=error * 100 / expected if error is not None and expected else None,
                                unit=unit, status='compared' if actual is not None else 'unavailable'))
    for key, expected in manual.get('metrics', {}).items():
        section, field, unit = MANUAL_METRICS[key]
        append(key, expected, report[section].get(field), unit)
    for category, expected in manual.get('structure_percent', {}).items():
        actual = report['structure'].get('percent', {}).get(category) if report['structure']['available'] else None
        append(f'structure_percent.{category}', expected, actual, 'percentage points')
    return comparisons


def fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return 'unavailable'
    if isinstance(value, (int, float)):
        return f'{value:.{digits}f}'
    return str(value).replace('|', '\\|').replace('\n', ' ')


def render_markdown(report: dict, lang: str = 'zh') -> str:
    """Localize presentation; machine-readable category names stay stable."""
    def t(en, zh):
        return zh if lang == 'zh' else en
    meta, cuts, speech = report['metadata'], report['cuts'], report['speech']
    dwell = cuts['dwell_seconds']
    labels = dict(zip(CATEGORIES, ('开场钩子', '铺垫', '伏笔', '升级', '冲突', '悬念结尾', '其他')))
    category = lambda key: labels[key] if lang == 'zh' else key
    lines = [t('# Reference video analysis', '# 参考视频分析'), '',
             t('Source: ', '源文件：') + fmt(report['source']['video']), '',
             t('> Candidate cuts and keyword matches are reference only; review shots manually.',
               '> 候选切点和关键词命中仅供参考，请人工核对分镜。'), '',
             t('## Metadata', '## 基本信息'), '',
             f"- {t('Duration', '时长')}: {fmt(meta['duration_seconds'])} s; {meta['width']} × {meta['height']}; {fmt(meta['fps'])} fps.",
             f"- {t('Audio track', '音轨')}: {meta['has_audio']}", '',
             t('## Candidate cuts', '## 候选切点'), '',
             f"- {t('Threshold', '阈值')}: {cuts['scene_threshold']}; {t('count', '数量')}: {cuts['count']}; {t('cuts/minute', '次/分')}: {fmt(cuts['cuts_per_minute'])}.",
             f"- {t('Dwell seconds (including opening and tail)', '停留时长（秒，含首尾）')}: " + ', '.join(f"{key}={fmt(dwell[key])}" for key in ('mean', 'median', 'p10', 'p90')),
             t('- Quantiles use linear interpolation.', '- 分位数采用线性插值。'), '',
             '![Contact sheet](contact.jpg)', '',
             f"{t('Contact frames', '联系表帧数')}: {report['contact_sheet']['frame_count']} "
             + t('(at most 60, sampled across candidate cut indices; first frame if no cuts).', '（最多60帧，按候选切点序号等距抽样；无切点取首帧）。'), '',
             t('## Speech rate', '## 语速'), '']
    if speech['character_count'] is not None:
        lines += [t('Counts Unicode letters/numbers, including individual English letters. Subtitle duration is not actual speaking time.',
                    '按 Unicode 字母/数字计字，英文逐字母统计。字幕时长并非实际发声时长。'), '',
                  f"- {t('Characters', '字数')}: {speech['character_count']}; "
                  f"{t('characters/minute (whole video)', '整片字/分')}: {fmt(speech['characters_per_minute'])}; "
                  f"{t('characters/minute (subtitle coverage)', '字幕覆盖字/分')}: {fmt(speech['characters_per_minute_transcript'])}.",
                  f"- {t('Subtitle coverage', '字幕覆盖')}: {fmt(speech['transcript_seconds'])} s ({fmt(speech['transcript_coverage_percent'])}%).",
                  f"- {t('Sentence length in characters', '句长（字）')}: " + ', '.join(f"{key}={fmt(speech['sentence_length_chars'][key])}" for key in ('count', 'mean', 'median', 'p10', 'p90')), '']
    else:
        lines += [t('No transcript: speech rate unavailable. Non-silent proportion includes music, effects and noise; it is not speech recognition.',
                    '无转写稿，语速不可测。非静音占比可能包含音乐、音效和噪声，并非语音识别。'), '']
        if speech['speaking_ratio_estimate'] is not None:
            lines += [f"- {t('Non-silent proportion (proxy only)', '非静音占比（仅为代理）')}: {fmt(speech['speaking_ratio_estimate'] * 100)}%; "
                      f"{t('silence', '静音')}: {fmt(speech['silence_seconds'])} s.",
                      f"- {speech['silence_noise_db']} dB; {t('minimum silence duration', '最短静音时长')}: {speech['silence_min_duration_seconds']} s.", '']
        else:
            lines += [t('No audio track: speaking proportion unavailable.', '无音轨，说话占比不可测。'), '']
    structure = report['structure']
    lines += [t('## Structure proportions', '## 结构占比'), '']
    if structure['available']:
        lines += [t('One category per subtitle, in this priority: cliffhanger → conflict → escalation → setup → foreshadowing → hook → other. Gaps count as other; denominator is total video duration.',
                    '每条字幕仅归一类，优先级为悬念结尾→冲突→升级→铺垫→伏笔→开场钩子→其他。空隙归其他，分母为整片时长。'), '',
                  t('| Category | Seconds | % of video |', '| 类别 | 秒 | 占整片（%） |'), '| --- | ---: | ---: |']
        for key in CATEGORIES:
            lines.append(f"| {category(key)} | {fmt(structure['duration_seconds'][key])} | {fmt(structure['percent'][key])} |")
        lines += ['', f"{t('Uncovered seconds', '未覆盖秒数')}: {fmt(structure['uncovered_seconds'])}.", '',
                  t('## First 30 seconds', '## 前30秒要素'), '',
                  t('Checks entire intersecting subtitle blocks. In a block crossing 30 seconds, a matching word may occur later. A missing keyword does not prove absence.',
                    '检查与前30秒相交的整条字幕；跨界字幕中的词可能在30秒后出现。未命中关键词不代表要素不存在。'), '']
        element_labels = dict(zip(ELEMENTS, ('人物介绍', '身份', '机会', '目标', '障碍')))
        for name, result in report['first_30_seconds']['elements'].items():
            lines.append(f"- {t(name, element_labels[name])}: {t('hit', '命中') if result['hit'] else t('not found', '未命中')}.")
            for evidence in result['evidence']:
                lines.append(f"  {fmt(evidence['start'])}–{fmt(evidence['end'])} s: {fmt(evidence['text'])}")
        lines += ['', t('## Timeline', '## 时间轴'), '',
                  t('| Start | End | Category | Keywords | Text |', '| 开始 | 结束 | 类别 | 关键词 | 文本 |'), '| ---: | ---: | --- | --- | --- |']
        for item in structure['timeline']:
            lines.append(f"| {fmt(item['start'])} | {fmt(item['end'])} | {category(item['category'])} | {fmt(', '.join(item['matched_keywords']))} | {fmt(item['text'])} |")
    else:
        lines += [t('No transcript: structure and first-30-second elements unavailable.', '无转写稿，结构和前30秒要素不可测。')]
    if report['manual_comparison']:
        lines += ['', t('## Manual comparison', '## 人工对照'), '',
                  t('Error = automatic − manual; structure errors use percentage points.', '误差 = 自动值 − 人工值；结构误差单位为百分点。'), '',
                  t('| Metric | Manual | Automatic | Error | Absolute error | Unit |', '| 指标 | 人工值 | 自动值 | 误差 | 绝对误差 | 单位 |'), '| --- | ---: | ---: | ---: | ---: | --- |']
        for row in report['manual_comparison']:
            lines.append('| ' + ' | '.join(fmt(row[key]) for key in ('metric', 'expected', 'actual', 'error', 'absolute_error', 'unit')) + ' |')
    limitations_zh = [
        '动态画面可能反复触发候选切点；闪光和字幕变化可能误报，渐变和相似构图可能漏报。数字仅供参考，不能替代人工分镜分析。',
        '关键词结构分类可能漏判或误判，不理解否定、隐喻和上下文；每条字幕按固定优先级归一类。',
        '结构分母为整片时长，未覆盖时间归其他；关键词命中率不等于分类准确率。',
        '字幕重叠、负时间和超出片长均拒绝；无转写时不猜测语速或结构。',
        '非静音占比并非语音活动检测；仅分析第一条音轨，偏移和背景音乐会影响结果。',
        'P10/P90 使用线性插值；联系表最多60个候选切点，不保证展示每个分镜。',
    ]
    lines += ['', t('## Limitations', '## 局限'), '',
              *['- ' + value for value in (limitations_zh if lang == 'zh' else report['limitations'])], '']
    return '\n'.join(lines)


def check_output_paths(output_dir: Path, protected: list[Path]) -> None:
    protected = [p.resolve() for p in protected]
    for filename in ('report.json', 'report.md', 'contact.jpg'):
        target = output_dir / filename
        if target.is_symlink():
            raise AnalysisError(f'Refusing symlink output: {target}')
        if target.resolve() in protected:
            raise AnalysisError(f'Output/input collision: {target}')
        if target.exists():
            if not target.is_file():
                raise AnalysisError(f'Output path is not a regular file: {target}')
            for source in protected:
                if os.path.samefile(target, source):
                    raise AnalysisError(f'Output/input hardlink collision: {target}')


def analyze(video: Path, output_dir: Path, transcript: Path | None = None, manual: Path | None = None,
            scene_threshold: float = .3, silence_noise_db: float = -35,
            silence_min_duration: float = .3, lang: str = 'zh') -> dict:
    if lang not in ('en', 'zh'):
        raise AnalysisError('lang must be en or zh')
    if Image is None:
        raise AnalysisError('Install Pillow with python3 -m pip install ".[images]"')
    threshold = finite_number(scene_threshold, 'scene_threshold', 0)
    if threshold > 1:
        raise AnalysisError('scene_threshold must be between 0 and 1')
    noise = finite_number(silence_noise_db, 'silence_noise_db')
    min_silence = finite_number(silence_min_duration, 'silence_min_duration', 0)
    if min_silence <= 0:
        raise AnalysisError('silence_min_duration must exceed zero')
    video = local_file(video)
    transcript = local_file(transcript) if transcript else None
    manual = local_file(manual) if manual else None
    output_dir = output_dir.expanduser().resolve()
    protected = [p for p in (video, transcript, manual) if p]
    check_output_paths(output_dir, protected)
    manual_data = None
    if manual:
        try:
            manual_data = validate_manual(json.loads(manual.read_text(encoding='utf-8-sig')))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise AnalysisError(f'Cannot parse manual JSON: {exc}') from exc
    metadata = probe_video(video)
    entries = load_transcript(transcript, metadata['duration_seconds']) if transcript else None
    cuts = detect_cuts(video, metadata, threshold)
    if entries is not None:
        speech, structure, first = analyze_transcript(entries, metadata['duration_seconds'])
    else:
        speech = analyze_audio(video, metadata, noise, min_silence)
        structure = dict(available=False, duration_seconds={}, percent={}, timeline=[], uncovered_seconds=None)
        first = dict(available=False, elements={name: dict(hit=None, evidence=[]) for name in ELEMENTS})
    report = dict(schema_version=1, lang=lang,
                  source=dict(video=str(video), transcript=str(transcript) if transcript else None,
                              manual=str(manual) if manual else None),
                  metadata=metadata, cuts=cuts, speech=speech, structure=structure,
                  first_30_seconds=first, manual_comparison=[],
                  limitations=[
                      'Candidate cuts can re-trigger in dynamic scenes, flashes or subtitle changes; fades and similar compositions can be missed. These are reference numbers, not a substitute for manual shot analysis.',
                      'Keyword structure classification can miss or misclassify content. It does not understand negation, metaphor or context; fixed priority selects one category per subtitle block.',
                      'Structure uses total video duration; uncovered time counts as other. Keyword hit rates do not measure classification accuracy.',
                      'Overlapping, negative or out-of-range subtitle timestamps are rejected. Speech rate and structure are unavailable without a transcript.',
                      'Non-silent proportion is not voice activity detection. Only the first audio track is analyzed; offsets and background music affect estimates.',
                      'P10/P90 use linear interpolation. The contact sheet samples at most 60 candidate cuts and may not show every shot.',
                  ])
    if manual_data:
        report['manual_comparison'] = compare_manual(report, manual_data)
    output_dir.mkdir(parents=True, exist_ok=True)
    # Stage all artifacts before replacing existing reports; source paths remain read-only.
    with tempfile.TemporaryDirectory(prefix='.analyze-', dir=output_dir) as tmp:
        staging = Path(tmp)
        report['contact_sheet'] = contact_sheet(video, metadata, cuts['times_seconds'], staging / 'contact.jpg')
        (staging / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        (staging / 'report.md').write_text(render_markdown(report, lang), encoding='utf-8')
        check_output_paths(output_dir, protected)
        for filename in ('contact.jpg', 'report.json', 'report.md'):
            os.replace(staging / filename, output_dir / filename)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Offline reference video analysis: candidate cuts and transparent keyword rules.')
    parser.add_argument('video', type=Path, help='local video file (read-only)')
    parser.add_argument('--output-dir', type=Path, default=Path('analysis-output'))
    parser.add_argument('--transcript', type=Path, help='UTF-8 SRT or JSON [{start,end,text}]')
    parser.add_argument('--manual', type=Path, help='manual numbers JSON: metrics / structure_percent (0–100%%)')
    parser.add_argument('--scene-threshold', type=float, default=.3)
    parser.add_argument('--silence-noise-db', type=float, default=-35)
    parser.add_argument('--silence-min-duration', type=float, default=.3)
    parser.add_argument('--lang', choices=('en', 'zh'), default='zh', help='Markdown report language')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.video, args.output_dir, args.transcript, args.manual,
                         args.scene_threshold, args.silence_noise_db, args.silence_min_duration, args.lang)
    except (AnalysisError, OSError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    print(f"{args.output_dir.resolve()}: {report['metadata']['duration_seconds']:.3f}s, "
          f"{report['cuts']['count']} candidate cuts, {report['contact_sheet']['frame_count']} contact frames.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
