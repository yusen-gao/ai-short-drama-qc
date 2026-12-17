"""Synthetic unit and FFmpeg integration tests for reference video analysis."""
import contextlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import benchmark_deconstruct as a


class StatisticsTests(unittest.TestCase):
    def test_empty_distribution_is_unavailable_not_zero(self):
        result = a.distribution([])
        self.assertEqual(result['count'], 0)
        self.assertIsNone(result['mean'])
        self.assertIsNone(result['p90'])

    def test_interpolated_quantiles(self):
        result = a.distribution([10, 0, 20])
        self.assertEqual(result['mean'], 10)
        self.assertEqual(result['median'], 10)
        self.assertEqual(result['p10'], 2)
        self.assertEqual(result['p90'], 18)

    def test_singleton_distribution(self):
        result = a.distribution([4])
        for name in ('mean', 'median', 'p10', 'p90', 'min', 'max'):
            self.assertEqual(result[name], 4)

    def test_cut_statistics_includes_opening_and_tail(self):
        result = a.cut_statistics([8, 4], 10)
        self.assertEqual(result['dwell_values_seconds'], [4, 4, 2])
        self.assertEqual(result['count'], 2)
        self.assertEqual(result['cuts_per_minute'], 12)
        self.assertEqual(sum(result['dwell_values_seconds']), 10)

    def test_cut_boundaries_duplicates_and_nonfinite_filtered(self):
        result = a.cut_statistics([0, 4, 4, 10, -1, 20, math.nan, math.inf], 10)
        self.assertEqual(result['times_seconds'], [4])

    def test_static_video_has_one_dwell_interval(self):
        result = a.cut_statistics([], 8)
        self.assertEqual(result['count'], 0)
        self.assertEqual(result['dwell_values_seconds'], [8])


class TranscriptTests(unittest.TestCase):
    def test_srt_bom_multiline_markup_and_hours(self):
        text = '\ufeff1\r\n01:02:03,004 --> 01:02:04,500\r\n<b>你好</b>\r\n世界\r\n'
        result = a.parse_srt(text)
        self.assertEqual(result[0]['start'], 3723.004)
        self.assertEqual(result[0]['end'], 3724.5)
        self.assertEqual(result[0]['text'], '你好 世界')

    def test_srt_period_milliseconds_without_index(self):
        result = a.parse_srt('00:00:00.000 --> 00:00:01.200\n你好')
        self.assertEqual(result[0]['end'], 1.2)

    def test_malformed_srt_and_invalid_clock_rejected(self):
        for text in ('hello', '1\n00:70:00,000 --> 00:70:01,000\n坏时钟', '1\n00:00:00,000 --> 00:00:01,000'):
            with self.subTest(text=text), self.assertRaises(a.AnalysisError):
                a.parse_srt(text)

    def test_load_json_and_srt_are_equivalent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            entries = [{'start': 0, 'end': 1.5, 'text': 'My name is Character A。'}]
            (path / 'a.json').write_text(json.dumps(entries), encoding='utf-8')
            (path / 'a.srt').write_text('1\n00:00:00,000 --> 00:00:01,500\nMy name is Character A。', encoding='utf-8')
            self.assertEqual(a.load_transcript(path / 'a.json', 2), a.load_transcript(path / 'a.srt', 2))

    def test_empty_and_unsorted_transcripts(self):
        self.assertEqual(a.validate_transcript([], 2), [])
        result = a.validate_transcript([{'start': 1, 'end': 2, 'text': '后'}, {'start': 0, 'end': 1, 'text': '前'}], 2)
        self.assertEqual([e['text'] for e in result], ['前', '后'])

    def test_overlap_rejected_before_double_counting(self):
        with self.assertRaisesRegex(a.AnalysisError, 'overlap'):
            a.validate_transcript([{'start': 0, 'end': 1.5, 'text': '前'}, {'start': 1, 'end': 2, 'text': '后'}], 2)

    def test_timestamps_invalid_and_outside_video(self):
        for start, end in [(-1, 1), (1, 1), (2, 1), (0, 3), (0, math.inf), (math.nan, 1), (False, 1), ('0', 1)]:
            with self.subTest(start=start, end=end), self.assertRaises(a.AnalysisError):
                a.validate_transcript([{'start': start, 'end': end, 'text': '文本'}], 2)

    def test_invalid_entries_rejected(self):
        for entries in ({}, [1], [{'start': 0, 'end': 1}], [{'start': 0, 'end': 1, 'text': ''}], [{'start': 0, 'end': 1, 'text': 7}]):
            with self.subTest(entries=entries), self.assertRaises(a.AnalysisError):
                a.validate_transcript(entries, 2)

    def test_roundoff_is_absorbed_but_real_overrun_rejected(self):
        result = a.validate_transcript([{'start': 0, 'end': 1.0000001, 'text': '文本'}], 1)
        self.assertEqual(result[0]['end'], 1)
        with self.assertRaises(a.AnalysisError):
            a.validate_transcript([{'start': 0, 'end': 1.001, 'text': '文本'}], 1)

    def test_character_count_excludes_symbols_and_counts_latin_letters(self):
        self.assertEqual(a.character_count('你好，ABC 12！🙂'), 7)

    def test_speed_denominators_and_sentence_lengths(self):
        speech, _, _ = a.analyze_transcript([{'start': 5, 'end': 15, 'text': '你好。明天再来！'}], 60)
        self.assertEqual(speech['character_count'], 6)
        self.assertEqual(speech['characters_per_minute'], 6)
        self.assertEqual(speech['characters_per_minute_transcript'], 36)
        self.assertEqual(speech['sentence_length_chars']['count'], 2)
        self.assertEqual(speech['sentence_length_chars']['mean'], 3)

    def test_unsupported_transcript_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.ass'
            path.write_text('not supported', encoding='utf-8')
            with self.assertRaisesRegex(a.AnalysisError, 'supports only'):
                a.load_transcript(path, 10)


class StructureTests(unittest.TestCase):
    def test_all_categories_and_time_gates(self):
        cases = [('My name is Character A', 0, 5, 'hook'), ('Prepare a plan', 5, 10, 'setup'),
                 ('A strange warning', 10, 20, 'foreshadowing'), ('A crisis begins', 20, 30, 'escalation'),
                 ('An enemy threatens', 30, 40, 'conflict'), ('To be continued', 90, 100, 'cliffhanger'),
                 ('Walking along the road', 40, 50, 'other'), ('My name is Character A', 40, 50, 'other'),
                 ('next episode', 10, 20, 'other')]
        for text, start, end, expected in cases:
            with self.subTest(text=text, start=start):
                self.assertEqual(a.classify(text, start, end, 100)[0], expected)

    def test_ambiguous_text_uses_documented_priority(self):
        self.assertEqual(a.classify('A warning about a threat', 0, 10, 100)[0], 'conflict')
        self.assertEqual(a.classify('Next episode: a conflict', 95, 100, 100)[0], 'cliffhanger')

    def test_structure_partition_includes_gaps(self):
        _, structure, _ = a.analyze_transcript([{'start': 2, 'end': 6, 'text': 'Prepare the journey'}], 10)
        self.assertEqual(structure['percent']['setup'], 40)
        self.assertEqual(structure['percent']['other'], 60)
        self.assertEqual(structure['uncovered_seconds'], 6)
        self.assertAlmostEqual(sum(structure['percent'].values()), 100)
        self.assertEqual([(e['start'], e['end']) for e in structure['timeline']], [(0, 2), (2, 6), (6, 10)])

    def test_empty_transcript_does_not_claim_speech(self):
        speech, structure, first = a.analyze_transcript([], 10)
        self.assertEqual(speech['status'], 'empty_transcript')
        self.assertIsNone(speech['characters_per_minute_transcript'])
        self.assertEqual(structure['percent']['other'], 100)
        self.assertFalse(any(e['hit'] for e in first['elements'].values()))

    def test_first30_elements_and_exact_boundary(self):
        entries = [{'start': 0, 'end': 10, 'text': 'My name is Character B, a doctor. I discover a chance, prepare a plan and face an enemy.'},
                   {'start': 30, 'end': 40, 'text': 'An enemy arrives'}]
        _, _, first = a.analyze_transcript(entries, 60)
        self.assertTrue(all(e['hit'] for e in first['elements'].values()))
        self.assertEqual(len(first['elements']['obstacle']['evidence']), 1)

    def test_first30_late_only_words_do_not_hit(self):
        _, _, first = a.analyze_transcript([{'start': 30, 'end': 40, 'text': 'My name is the doctor, I discover a chance, prepare a plan and face an enemy.'}], 60)
        self.assertFalse(any(e['hit'] for e in first['elements'].values()))


class AudioAndToolsTests(unittest.TestCase):
    def test_silence_terminal_interval_and_clipping(self):
        log = 'silence_start: -0.01\nsilence_end: 2\nsilence_start: 7\n'
        self.assertEqual(a.silence_intervals(log, 10), [[0, 2], [7, 10]])

    def test_silence_overlaps_are_not_double_counted(self):
        log = 'silence_start: 1\nsilence_end: 4\nsilence_start: 3\nsilence_end: 7\n'
        self.assertEqual(a.silence_intervals(log, 10), [[1, 7]])

    def test_no_audio_does_not_claim_zero_speaking(self):
        with patch.object(a, 'run_tool') as tool:
            result = a.analyze_audio(Path('x.mp4'), {'has_audio': False}, -35, .3)
        tool.assert_not_called()
        self.assertEqual(result['status'], 'no_audio')
        self.assertIsNone(result['speaking_ratio_estimate'])
        self.assertIn('No transcript: speech rate unavailable', result['note'])

    def test_audio_proxy_with_terminal_silence(self):
        result = subprocess.CompletedProcess([], 0, b'', b'silence_start: 0\nsilence_end: 2\nsilence_start: 8\n')
        with patch.object(a, 'run_tool', return_value=result):
            speech = a.analyze_audio(Path('x.mp4'), {'has_audio': True, 'duration_seconds': 10, 'audio_duration_seconds': 10}, -35, .3)
        self.assertEqual(speech['silence_seconds'], 4)
        self.assertEqual(speech['speaking_ratio_estimate'], .6)
        self.assertIsNone(speech['characters_per_minute'])

    def test_ffprobe_fractional_fps_and_missing_audio(self):
        data = {'streams': [{'codec_type': 'video', 'duration': '12.5', 'width': 1920, 'height': 1080,
                             'avg_frame_rate': '30000/1001', 'index': 0}], 'format': {}}
        with patch.object(a, 'run_tool', return_value=subprocess.CompletedProcess([], 0, json.dumps(data).encode(), b'')):
            result = a.probe_video(Path('x.mp4'))
        self.assertAlmostEqual(result['fps'], 29.97002997002997)
        self.assertFalse(result['has_audio'])
        self.assertEqual(result['duration_seconds'], 12.5)

    def test_ffprobe_without_video_rejected(self):
        with patch.object(a, 'run_tool', return_value=subprocess.CompletedProcess([], 0, b'{"streams": []}', b'')):
            with self.assertRaisesRegex(a.AnalysisError, 'no video'):
                a.probe_video(Path('x.wav'))

    def test_scene_times_parse_and_local_protocol_restriction(self):
        raw = b'[Parsed_showinfo] n: 0 pts: 40 pts_time:4.0\n[Parsed_showinfo] n: 1 pts: 80 pts_time:8e0\n'
        with patch.object(a, 'run_tool', return_value=subprocess.CompletedProcess([], 0, b'', raw)) as run:
            result = a.detect_cuts(Path('/tmp/x.mp4'), {'video_stream_index': 0, 'duration_seconds': 10}, .3)
        self.assertEqual(result['times_seconds'], [4, 8])
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-protocol_whitelist') + 1], 'file,pipe')
        self.assertIn("setpts=PTS-STARTPTS,select='gt(scene,0.3)',showinfo", args)

    def test_tool_failure_exposes_diagnostic(self):
        with patch.object(a.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'broken codec')):
            with self.assertRaisesRegex(a.AnalysisError, 'broken codec'):
                a.run_tool(['ffmpeg'])

    def test_usage_limit_preserves_original_error(self):
        raw = 'Usage limit reached. Please try again later.\n'
        with patch.object(a.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', raw.encode())):
            with self.assertRaises(a.AnalysisError) as caught:
                a.run_tool(['ffmpeg'])
        self.assertEqual(str(caught.exception), raw)

    def test_usage_limit_on_stdout_stops_even_with_success_exit(self):
        raw = 'Usage limit reached on stdout.\n'
        with patch.object(a.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, raw.encode(), b'')):
            with self.assertRaises(a.AnalysisError) as caught:
                a.run_tool(['ffprobe'])
        self.assertEqual(str(caught.exception), raw)


class OutputAndManualTests(unittest.TestCase):
    def test_contact_cap_samples_both_ends(self):
        times = list(range(1, 151))
        result = a.select_contact_times(times)
        self.assertEqual(len(result), 60)
        self.assertEqual(len(set(result)), 60)
        self.assertEqual((result[0], result[-1]), (1, 150))
        self.assertEqual(a.select_contact_times([]), [0])

    def test_contact_invalid_cap(self):
        for limit in (0, 61):
            with self.subTest(limit=limit), self.assertRaises(a.AnalysisError):
                a.select_contact_times([1], limit)

    def test_manual_percentage_points_and_zero_baseline(self):
        report = {'structure': {'available': True, 'percent': {'setup': 31.5}}, 'cuts': {'count': 2}}
        rows = a.compare_manual(report, {'structure_percent': {'setup': 32}, 'metrics': {'cut_count': 0}})
        self.assertIsNone(rows[0]['relative_error_percent'])
        self.assertEqual(rows[1]['error'], -.5)
        self.assertEqual(rows[1]['absolute_error'], .5)
        self.assertEqual(rows[1]['unit'], 'percentage points')

    def test_manual_unavailable_not_zero_error(self):
        rows = a.compare_manual({'structure': {'available': False}}, {'structure_percent': {'foreshadowing': 86}})
        self.assertEqual(rows[0]['status'], 'unavailable')
        self.assertIsNone(rows[0]['actual'])
        self.assertIsNone(rows[0]['error'])

    def test_invalid_manual_is_not_silently_ignored(self):
        for manual in ({}, {'unknown': 2}, {'metrics': {'unknown': 1}}, {'structure_percent': {'foreshadowing': 101}},
                       {'metrics': {'cut_count': math.nan}}, {'metrics': []}, {'metrics': {}}):
            with self.subTest(manual=manual), self.assertRaises(a.AnalysisError):
                a.validate_manual(manual)

    def test_output_input_collision_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / 'report.json'
            source.write_text('source', encoding='utf-8')
            with self.assertRaisesRegex(a.AnalysisError, 'collision'):
                a.check_output_paths(path, [source])
            self.assertEqual(source.read_text(), 'source')

    def test_output_symlink_rejected_and_source_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / 'source.mp4'
            source.write_bytes(b'source')
            (path / 'contact.jpg').symlink_to(source)
            with self.assertRaisesRegex(a.AnalysisError, 'symlink'):
                a.check_output_paths(path, [source])
            self.assertEqual(source.read_bytes(), b'source')

    def test_output_hardlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / 'source.mp4'
            source.write_bytes(b'source')
            os.link(source, path / 'contact.jpg')
            with self.assertRaisesRegex(a.AnalysisError, 'hardlink'):
                a.check_output_paths(path, [source])

    def test_bad_threshold_and_missing_file_exit_cleanly(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(a.main(['/nonexistent/video.mp4', '--scene-threshold', 'nan']), 2)
        self.assertIn('finite number', stderr.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(a.main(['/nonexistent/video.mp4']), 2)
        self.assertIn('Local file missing', stderr.getvalue())


class PublicInterfaceTests(unittest.TestCase):
    def test_chinese_generic_categories_and_elements(self):
        text = '我叫角色甲，是医生，发现机会，准备计划，应对威胁。'
        _, structure, first = a.analyze_transcript([{'start': 0, 'end': 4, 'text': text}], 10)
        self.assertEqual(structure['percent']['conflict'], 40)
        self.assertTrue(all(item['hit'] for item in first['elements'].values()))
        self.assertEqual(a.classify('危机爆发', 0, 4, 10)[0], 'escalation')

    def test_help_without_pillow_exits_zero(self):
        with patch.object(a, 'Image', None), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as caught:
                a.main(['--help'])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn('0–100%', output.getvalue())

    def test_missing_pillow_has_actionable_error(self):
        with patch.object(a, 'Image', None), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(a.main(['missing.mp4']), 2)
        self.assertIn('Install Pillow', output.getvalue())

    def test_no_artifacts_written_on_invalid_transcript(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video, transcript = root / 'source.mp4', root / 'captions.json'
            video.write_bytes(b'placeholder')
            transcript.write_text('[{"start": 0, "end": 50, "text": "text"}]', encoding='utf-8')
            with patch.object(a, 'probe_video', return_value={'duration_seconds': 3}), self.assertRaises(a.AnalysisError):
                a.analyze(video, root / 'output', transcript)
            self.assertFalse((root / 'output').exists())
            self.assertEqual(video.read_bytes(), b'placeholder')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe') and a.Image is not None,
                     'FFmpeg/ffprobe and Pillow are required for synthetic video tests')
class SyntheticVideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video = self.root / 'reference.mp4'
        command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                   '-f', 'lavfi', '-i', 'color=black:s=96x64:r=10:d=1',
                   '-f', 'lavfi', '-i', 'color=white:s=96x64:r=10:d=1',
                   '-f', 'lavfi', '-i', 'color=black:s=96x64:r=10:d=1',
                   '-filter_complex', '[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]',
                   '-map', '[v]', '-c:v', 'mpeg4', '-threads', '1', '-y', str(self.video)]
        subprocess.run(command, check=True, capture_output=True)

    def test_cuts_transcript_manual_and_contact_sheet(self):
        transcript = self.root / 'captions.json'
        transcript.write_text(json.dumps([{'start': 0, 'end': 1, 'text': 'My name is Character A.'},
                                          {'start': 1, 'end': 2, 'text': 'Prepare a plan.'},
                                          {'start': 2, 'end': 3, 'text': 'To be continued.'}]), encoding='utf-8')
        manual = self.root / 'manual.json'
        manual.write_text(json.dumps({'metrics': {'cut_count': 2}, 'structure_percent': {'setup': 100 / 3}}), encoding='utf-8')
        original = {path: path.read_bytes() for path in (self.video, transcript, manual)}
        out = self.root / 'report'
        report = a.analyze(self.video, out, transcript, manual, lang='en')
        self.assertEqual(report['cuts']['count'], 2)
        self.assertEqual(report['cuts']['times_seconds'], [1.0, 2.0])
        self.assertEqual(report['cuts']['cuts_per_minute'], 40)
        self.assertEqual(report['contact_sheet']['frame_count'], 2)
        self.assertEqual(sum(report['structure']['percent'].values()), 100)
        self.assertTrue(all(row['absolute_error'] == 0 for row in report['manual_comparison']))
        self.assertEqual(json.loads((out / 'report.json').read_text()), report)
        self.assertIn('Reference video analysis', (out / 'report.md').read_text())
        self.assertIn('not a substitute for manual shot analysis', (out / 'report.md').read_text())
        with a.Image.open(out / 'contact.jpg') as sheet:
            self.assertEqual(sheet.size, (480, 186))
        for path, content in original.items():
            self.assertEqual(path.read_bytes(), content)

    def test_no_transcript_no_audio_and_chinese_report(self):
        out = self.root / 'report'
        report = a.analyze(self.video, out)
        self.assertEqual(report['speech']['status'], 'no_audio')
        self.assertIsNone(report['speech']['characters_per_minute'])
        self.assertFalse(report['structure']['available'])
        self.assertFalse(report['first_30_seconds']['available'])
        self.assertIn('参考视频分析', (out / 'report.md').read_text())
        self.assertIn('动态画面可能反复触发', (out / 'report.md').read_text())

    def test_cli_with_srt(self):
        transcript = self.root / 'captions.srt'
        transcript.write_text('1\n00:00:00,000 --> 00:00:01,000\nPrepare a plan.\n', encoding='utf-8')
        out = self.root / 'cli-report'
        result = subprocess.run([sys.executable, '-B', str(Path(a.__file__).resolve()), str(self.video),
                                 '--transcript', str(transcript), '--lang', 'en', '--output-dir', str(out)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((out / 'report.json').read_text())
        self.assertAlmostEqual(report['structure']['percent']['setup'], 100 / 3)
        self.assertAlmostEqual(report['structure']['percent']['other'], 200 / 3)
        self.assertIn('candidate cuts', result.stdout)

    def test_silent_audio_proxy_is_not_speech_rate(self):
        video = self.root / 'with-audio.mp4'
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(self.video),
                        '-f', 'lavfi', '-i', 'anullsrc=r=16000:cl=mono', '-c:v', 'copy', '-c:a', 'aac',
                        '-t', '3', '-y', str(video)], check=True, capture_output=True)
        report = a.analyze(video, self.root / 'silent-report', lang='en')
        self.assertEqual(report['speech']['status'], 'no_transcript')
        self.assertIsNone(report['speech']['characters_per_minute'])
        self.assertAlmostEqual(report['speech']['speaking_ratio_estimate'], 0, places=3)
        self.assertFalse(report['structure']['available'])


if __name__ == '__main__':
    unittest.main()
