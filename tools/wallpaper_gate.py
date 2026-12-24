#!/usr/bin/env python3
"""Offline quality gate for interactive/live wallpaper videos; see README.md."""
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

ROOT = Path(__file__).resolve().parent
PRESETS = ROOT.parent / 'examples' / 'wallpaper_presets.json'
SIZE = (256, 256)
FRAME_BYTES = SIZE[0] * SIZE[1] * 3
THRESHOLDS = {'loop_mae': [0.02, 0.06], 'match_mae': [0.04, 0.12],
              'clock_edge_density': [0.03, 0.10], 'clock_stddev': [0.08, 0.18]}
FIELDS = ('width', 'height', 'fps', 'duration', 'codec', 'bitrate')
RANGE_FIELDS = ('bitrate_min', 'bitrate_max')


def grade(value, pass_max, warn_max):
    return 'PASS' if value <= pass_max else 'WARN' if value <= warn_max else 'FAIL'


def worst(grades):
    return max(grades, key={'PASS': 0, 'WARN': 1, 'FAIL': 2}.get, default='PASS')


def normalized(path):
    """Decode a static PNG to a fixed RGB raster using FFmpeg Lanczos scaling."""
    with Path(path).open('rb') as source:
        if source.read(8) != b'\x89PNG\r\n\x1a\n':
            raise ValueError('Static input must be a PNG')
    if not shutil.which('ffmpeg'):
        raise ValueError('Static image checks require ffmpeg')
    proc = subprocess.run(
        ['ffmpeg', '-nostdin', '-v', 'error', '-threads', '1',
         '-filter_threads', '1', '-noautorotate', '-i', str(Path(path).resolve()),
         '-map', '0:v:0', '-an', '-sn', '-dn', '-vf', 'scale=256:256:flags=lanczos',
         '-frames:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'],
        capture_output=True, timeout=60)
    if proc.returncode or proc.stderr.strip() or len(proc.stdout) != FRAME_BYTES:
        raise ValueError('ffmpeg static decode failed: ' +
                         (proc.stderr.decode(errors='replace').strip() or 'no complete frame'))
    return proc.stdout


def difference(a, b):
    """Normalized RGB MAE for two already normalized RGB byte rasters."""
    if len(a) != FRAME_BYTES or len(b) != FRAME_BYTES:
        raise ValueError('Expected a 256 by 256 RGB raster')
    return sum(abs(x - y) for x, y in zip(a, b)) / (FRAME_BYTES * 255)


def clock_metrics(im, ratio=0.42):
    """Top-area neighboring-pixel edge density and grayscale standard deviation."""
    if len(im) != FRAME_BYTES:
        raise ValueError('Expected a 256 by 256 RGB raster')
    if not 0 < ratio <= 1:
        raise ValueError('clock_ratio must be in (0, 1]')
    width, height = SIZE[0], max(2, round(SIZE[1] * ratio))
    # Rounded BT.601 luminance, matching RGB-to-L conversion coefficients.
    gray = [(19595 * im[i] + 38470 * im[i + 1] + 7471 * im[i + 2] + 32768) >> 16
            for i in range(0, width * height * 3, 3)]
    edges = sum(abs(gray[y * width + x] - gray[y * width + x - 1]) > 20
                for y in range(height) for x in range(1, width))
    edges += sum(abs(gray[i] - gray[i - width]) > 20
                 for i in range(width, len(gray)))
    pairs = height * (width - 1) + (height - 1) * width
    mean = sum(gray) / len(gray)
    variance = sum(value * value for value in gray) / len(gray) - mean * mean
    return {'edge_density': edges / pairs,
            'stddev': math.sqrt(max(0.0, variance)) / 255}


def number(value):
    try:
        n = float(Fraction(str(value)))
        return n if math.isfinite(n) and n > 0 else None
    except (ValueError, ZeroDivisionError, TypeError):
        return None


def probe(path):
    proc = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                           '-show_streams', '-show_format', '-of', 'json', str(Path(path).resolve())],
                          capture_output=True, text=True, timeout=60)
    if proc.returncode:
        raise ValueError('ffprobe: ' + proc.stderr.strip())
    data = json.loads(proc.stdout)
    if not data.get('streams'):
        raise ValueError('No video stream found')
    s = data['streams'][0]
    return {'width': s.get('width'), 'height': s.get('height'),
            'fps': number(s.get('avg_frame_rate')),
            'duration': number(s.get('duration')) or number(data.get('format', {}).get('duration')),
            'codec': s.get('codec_name'), 'bitrate': number(s.get('bit_rate'))}


def specs(measured, expected):
    fields = {}
    for field in FIELDS:
        actual, target = measured.get(field), expected.get(field)
        row = {'measured': actual, 'expected': target}
        if field == 'bitrate' and target is None and 'bitrate_min' in expected:
            low, high = expected['bitrate_min'], expected['bitrate_max']
            center, tolerance = (low + high) / 2, (high - low) / 2
            row['expected'] = {'min': low, 'max': high}
            if actual is None:
                row.update(grade='FAIL', reason='Expected field unavailable')
            else:
                error = abs(actual - center)
                row.update(absolute_error=error, pass_tolerance=tolerance,
                           warn_tolerance=2 * tolerance,
                           grade=grade(error, tolerance, 2 * tolerance))
        elif target is None:
            row.update(grade='WARN', reason='No expectation supplied; not validated')
        elif actual is None:
            row.update(grade='FAIL', reason='Expected field unavailable')
        elif field in ('width', 'height', 'codec'):
            row['grade'] = 'PASS' if actual == target else 'FAIL'
        else:
            # Duration tolerance includes one expected (or measured) frame.
            tolerance = {'fps': max(0.01, target * 0.001),
                         'duration': max(0.05, 1 / (expected.get('fps') or measured.get('fps') or 24)),
                         'bitrate': target * 0.10}[field]
            error = abs(actual - target)
            row.update(absolute_error=error, pass_tolerance=tolerance,
                       warn_tolerance=2 * tolerance, grade=grade(error, tolerance, 2 * tolerance))
        fields[field] = row
    return {'grade': worst(r['grade'] for r in fields.values()), 'fields': fields}


def video_images(path, ratio):
    # Decode to EOF: selecting by estimated duration can miss the actual last frame.
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-threads', '1', '-filter_threads', '1', '-noautorotate', '-i', str(Path(path).resolve()),
               '-map', '0:v:0', '-an', '-sn', '-dn', '-vf', 'scale=256:256',
               '-fps_mode', 'passthrough', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']
    count, first, last = 0, None, None
    peaks = {'edge_density': 0.0, 'stddev': 0.0}
    peak_frames = dict.fromkeys(peaks, 0)
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as proc:
            while True:
                raw = proc.stdout.read(FRAME_BYTES)
                if not raw:
                    break
                if len(raw) != FRAME_BYTES:
                    proc.kill()
                    raise ValueError('Incomplete decoded video frame')
                last = raw
                if first is None:
                    first = last
                metrics = clock_metrics(last, ratio)
                for key, value in metrics.items():
                    if value > peaks[key]:
                        peaks[key], peak_frames[key] = value, count
                count += 1
            code = proc.wait()
        errors.seek(0)
        error = errors.read().decode(errors='replace')
    if code or error.strip() or not count:
        raise ValueError('ffmpeg decode failed: ' + (error.strip() or 'no frames'))
    return first, last, count, peaks, peak_frames


def failure(error):
    return {'grade': 'FAIL', 'error': str(error), 'metrics': {}}


def analyze(static, video, expected, ratio):
    checks = {}
    try:
        if not shutil.which('ffprobe'):
            raise ValueError('ffprobe is unavailable; install it before running the gate')
        checks['video_specs'] = specs(probe(video), expected)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        checks['video_specs'] = failure(exc)
    image_error, still = None, None
    try:
        still = normalized(static)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        image_error = exc
    try:
        if not shutil.which('ffmpeg'):
            raise ValueError('Video image checks require ffmpeg')
        first, last, count, peaks, peak_frames = video_images(video, ratio)
        value = difference(first, last)
        checks['loop_seamlessness'] = {'grade': grade(value, *THRESHOLDS['loop_mae']) if count > 1 else 'FAIL',
                                      'metrics': {'normalized_rgb_mae': value, 'decoded_frames': count},
                                      'note': 'First versus last decoded frame; fewer than two frames fails.'}
        static_metrics = clock_metrics(still, ratio) if still else None
        combined = {k: max(v, (static_metrics or {}).get(k, 0)) for k, v in peaks.items()}
        checks['clock_area_clean'] = {'grade': worst(grade(v, *THRESHOLDS['clock_' + k]) for k, v in combined.items()),
                                     'metrics': {'static': static_metrics, 'video_max': peaks,
                                                 'video_peak_frame_indices': peak_frames, 'top_ratio': ratio,
                                                 'decoded_frames': count}}
        if image_error:
            checks['clock_area_clean'].update(grade='FAIL', error=str(image_error))
            checks['static_video_match'] = failure(image_error)
        else:
            value = difference(still, first)
            checks['static_video_match'] = {'grade': grade(value, *THRESHOLDS['match_mae']),
                                            'metrics': {'normalized_rgb_mae': value}}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        for key in ('loop_seamlessness', 'clock_area_clean', 'static_video_match'):
            checks[key] = failure(exc)
    return {'overall': worst(c['grade'] for c in checks.values()),
            'inputs': {'static': str(static), 'video': str(video)},
            'expected': expected, 'thresholds': THRESHOLDS, 'analysis_size': list(SIZE), 'checks': checks}


def write_reports(report, out):
    out.mkdir(parents=True, exist_ok=True)
    (out / 'report.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    lines = ['# Interactive wallpaper gate', '', '**Overall: ' + report['overall'] + '**', '',
             'Metrics and grading definitions: see README.md. Missing expectations are WARN.', '']
    for key, check in report['checks'].items():
        lines += ['## ' + key + ': ' + check['grade'], '', '```json',
                  json.dumps(check, indent=2, allow_nan=False), '```', '']
    lines += ['## Run settings', '', '```json', json.dumps({k: v for k, v in report.items() if k != 'checks'}, indent=2), '```', '']
    (out / 'report.md').write_text('\n'.join(lines), encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('static', type=Path)
    parser.add_argument('video', type=Path)
    parser.add_argument('--out', type=Path, default=Path('reports/wallpaper-gate'))
    parser.add_argument('--config', type=Path)
    parser.add_argument('--preset', help='Named expectation preset (example-1080p is synthetic)')
    parser.add_argument('--presets-file', type=Path, default=PRESETS,
                        help='Preset JSON file; defaults to examples/wallpaper_presets.json')
    parser.add_argument('--clock-ratio', type=float)
    for field in FIELDS:
        parser.add_argument('--' + field, type=str if field == 'codec' else float)
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding='utf-8')) if args.config else {}
        if not isinstance(config, dict) or set(config) - {'expected', 'clock_ratio'}:
            raise ValueError('Config must contain only expected and/or clock_ratio')
        configured = config.get('expected', {})
        if not isinstance(configured, dict) or set(configured) - set(FIELDS):
            raise ValueError('Unknown expected field')
        expected = {}
        if args.preset is not None:
            presets = json.loads(args.presets_file.read_text(encoding='utf-8'))
            if not isinstance(presets, dict) or args.preset not in presets:
                raise ValueError('Unknown preset: ' + args.preset)
            preset = presets[args.preset]
            if not isinstance(preset, dict) or set(preset) != (set(FIELDS) - {'bitrate'}) | set(RANGE_FIELDS):
                raise ValueError('Preset must contain width/height/fps/duration/codec/bitrate_min/bitrate_max')
            expected.update(preset)
        expected.update(configured)
        expected.update({f: getattr(args, f) for f in FIELDS if getattr(args, f) is not None})
        for key, val in expected.items():
            if key == 'codec':
                if not isinstance(val, str) or not val.strip():
                    raise ValueError('codec must be a nonempty string')
            elif isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
                raise ValueError(key + ' must be a positive finite number')
            elif key in ('width', 'height') and int(val) != val:
                raise ValueError(key + ' must be an integer')
        if args.preset is not None:
            if expected['bitrate_min'] > expected['bitrate_max']:
                raise ValueError('bitrate_min must not exceed bitrate_max')
            if 'bitrate' in expected:
                for key in RANGE_FIELDS:
                    del expected[key]
        ratio = args.clock_ratio if args.clock_ratio is not None else config.get('clock_ratio', 0.42)
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1:
            raise ValueError('clock_ratio must be in (0, 1]')
        out = args.out.resolve()
        inputs = {args.static.resolve(), args.video.resolve()}
        if args.config:
            inputs.add(args.config.resolve())
        if args.preset is not None:
            inputs.add(args.presets_file.resolve())
        if out in inputs:
            raise ValueError('Output directory would overwrite an input')
        for name in ('report.json', 'report.md'):
            target = out / name
            if target.resolve() in inputs or (target.exists() and any(
                    source.exists() and target.samefile(source) for source in inputs)):
                raise ValueError('Report target would overwrite an input')
        report = analyze(args.static, args.video, expected, ratio)
        write_reports(report, out)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        parser.error(str(exc))
    print(report['overall'] + ': ' + str(out / 'report.md'))
    return 1 if report['overall'] == 'FAIL' else 0


if __name__ == '__main__':
    sys.exit(main())
