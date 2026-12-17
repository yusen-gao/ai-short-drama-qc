"""Offline tests using disposable fake tools; never invoke the real registry."""

import json
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import textwrap
import unittest

from tools import tool_regression as regress


def help_entry(script="safe.py", **extra):
    return {
        "type": "help",
        "command": ["python3", "-B", script, "--help"],
        "reason": "Fixture: reviewed, offline help only.",
        **extra,
    }


def test_entry(module="test_fake", **extra):
    return {
        "type": "test",
        "command": ["python3", "-B", "-m", "unittest", module],
        "reason": "Fixture: explicit offline unittest module.",
        **extra,
    }


class WhitelistValidationTests(unittest.TestCase):
    def test_accept_help_forms(self):
        for command in (
            ["python3", "safe.py", "--help"],
            ["python3", "-B", "safe.py", "-h"],
        ):
            with self.subTest(command=command):
                self.assertIsNone(regress.validate_entry(help_entry(command=command)))

    def test_accept_explicit_unittest(self):
        self.assertIsNone(regress.validate_entry(test_entry()))

    def test_accept_explained_skip(self):
        self.assertIsNone(
            regress.validate_entry({"type": "skip", "reason": "Not reviewed."})
        )

    def test_reject_dangerous_words(self):
        for command in (
            ["python3", "publish.py", "--help"],
            ["python3", "send.py", "--help"],
            ["python3", "upload.py", "--help"],
            ["python3", "safe.py", "--real"],
            ["python3", "safe.py", "--help", "--real"],
            ["python3", "PuBlIsH.py", "--help"],
        ):
            with self.subTest(command=command):
                self.assertTrue(regress.validate_entry(help_entry(command=command)))

    def test_reject_arbitrary_execution_and_shell(self):
        for command in (
            "python3 safe.py --help",
            ["bash", "-c", "true"],
            ["python3", "-c", "print('help')"],
            ["python3", "safe.py"],
            ["python3", "safe.py", "--help", ";", "echo"],
            ["python3", "-m", "pip", "--help"],
            ["python3", "safe.py", "--help", "--output", "anything"],
        ):
            with self.subTest(command=command):
                self.assertTrue(regress.validate_entry(help_entry(command=command)))

    def test_reject_paths_escaping_tool(self):
        for script in ("../safe.py", "/tmp/safe.py", "sub/../../safe.py"):
            with self.subTest(script=script):
                self.assertTrue(regress.validate_entry(help_entry(script)))

    def test_reject_missing_reason_and_bad_type(self):
        for entry in ({}, {"type": "skip"}, {"type": "skip", "reason": ""},
                      help_entry(reason=" "), help_entry(type="run")):
            with self.subTest(entry=entry):
                self.assertTrue(regress.validate_entry(entry))

    def test_reject_invalid_timeout(self):
        for timeout in (0, -1, True, "60", float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                self.assertTrue(regress.validate_entry(help_entry(timeout=timeout)))

    def test_reject_unbounded_test_discovery(self):
        for command in (
            ["python3", "-B", "-m", "unittest"],
            ["python3", "-B", "-m", "unittest", "discover"],
            ["python3", "-m", "unittest", "test_fake"],
        ):
            with self.subTest(command=command):
                self.assertTrue(regress.validate_entry(test_entry(command=command)))


@unittest.skipUnless(os.name == "posix", "Runner requires POSIX process groups")
class RegressionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="regress-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tools_dir = self.root / "tools"
        self.tools_dir.mkdir()
        self.index = self.root / "config"
        self.index.mkdir()
        self.names = []
        self.whitelist = {}

    def add_tool(self, name="fixture", source=None, entry=None, filename="safe.py"):
        directory = self.tools_dir / name
        directory.mkdir()
        if source is None:
            source = "import argparse\nargparse.ArgumentParser(description='fixture help').parse_args()\n"
        (directory / filename).write_text(textwrap.dedent(source), encoding="utf-8")
        self.names.append(name)
        (self.index / "registry.json").write_text(
            json.dumps({"tools": [{"name": item} for item in self.names]}), encoding="utf-8"
        )
        self.whitelist[name] = entry if entry is not None else help_entry(filename)
        return directory

    def run_report(self, **kwargs):
        return regress.run_suite(self.tools_dir, self.whitelist, registry=self.index / "registry.json", **kwargs)

    def assert_status(self, report, status, name="fixture"):
        row = next(row for row in report["results"] if row["name"] == name)
        self.assertEqual(row["status"], status, row)
        return row

    def test_help_pass_has_command_and_duration(self):
        self.add_tool()
        report = self.run_report()
        row = self.assert_status(report, "PASS")
        self.assertEqual(report["summary"], {"total": 1, "PASS": 1, "FAIL": 0, "SKIP": 0})
        self.assertEqual(row["command"], self.whitelist["fixture"]["command"])
        self.assertGreaterEqual(row["duration_seconds"], 0)
        self.assertEqual(row["exit_code"], 0)
        self.assertEqual(report["tested_tools"], [])

    def test_help_stderr_only_is_output(self):
        self.add_tool(source="import sys\nprint('fixture help', file=sys.stderr)\n")
        self.assert_status(self.run_report(), "PASS")

    def test_empty_help_fails(self):
        self.add_tool(source="pass\n")
        self.assertTrue(self.assert_status(self.run_report(), "FAIL")["reason"])

    def test_nonzero_exit_fails_and_captures_stderr(self):
        self.add_tool(source="import sys\nprint('fixture failure', file=sys.stderr)\nsys.exit(7)\n")
        row = self.assert_status(self.run_report(), "FAIL")
        self.assertEqual(row["exit_code"], 7)
        self.assertIn("fixture failure", row["stderr_tail"])

    def test_unlisted_tool_is_skipped_without_import(self):
        self.add_tool(source="raise RuntimeError('must not execute')\n")
        del self.whitelist["fixture"]
        row = self.assert_status(self.run_report(), "SKIP")
        self.assertTrue(row["reason"])
        self.assertNotIn("must not execute", row["stderr_tail"])

    def test_explicit_skip_preserves_reason(self):
        reason = "Fixture has not been reviewed."
        self.add_tool(entry={"type": "skip", "reason": reason})
        self.assertIn(reason, self.assert_status(self.run_report(), "SKIP")["reason"])

    def test_invalid_whitelist_entry_is_skipped(self):
        self.add_tool(source="raise RuntimeError('must not execute')\n",
                      entry=help_entry(command=["python3", "safe.py", "--real"]))
        self.assert_status(self.run_report(), "SKIP")

    def test_only_selects_requested_registry_tool(self):
        self.add_tool("one")
        self.add_tool("two")
        report = self.run_report(only=["two"])
        self.assertEqual(report["summary"]["total"], 1)
        self.assertEqual([row["name"] for row in report["results"]], ["two"])

    def test_timeout_is_failure(self):
        self.add_tool(source="import time\ntime.sleep(5)\nprint('late help')\n")
        row = self.assert_status(self.run_report(timeout=0.15), "FAIL")
        self.assertLess(row["duration_seconds"], 4)
        self.assertTrue(row["reason"])

    def test_per_tool_timeout_overrides_default(self):
        self.add_tool(source="import time\ntime.sleep(5)\n",
                      entry=help_entry(timeout=0.15))
        row = self.assert_status(self.run_report(timeout=10), "FAIL")
        self.assertLess(row["duration_seconds"], 4)

    def test_offline_unittest_pass_is_recorded(self):
        self.add_tool(filename="test_fake.py", entry=test_entry(), source="""
            import unittest
            class Example(unittest.TestCase):
                def test_value(self):
                    self.assertEqual(2 + 2, 4)
        """)
        report = self.run_report()
        self.assert_status(report, "PASS")
        self.assertEqual(report["tested_tools"], ["fixture"])

    def test_failing_unittest_is_failure(self):
        self.add_tool(filename="test_fake.py", entry=test_entry(), source="""
            import unittest
            class Example(unittest.TestCase):
                def test_value(self):
                    self.fail('fixture assertion failure')
        """)
        row = self.assert_status(self.run_report(), "FAIL")
        self.assertIn("fixture assertion failure", row["stderr_tail"])

    def test_zero_tests_cannot_pass(self):
        self.add_tool(filename="test_fake.py", entry=test_entry(), source="value = 42\n")
        self.assert_status(self.run_report(), "FAIL")

    def test_help_write_attempt_is_blocked(self):
        directory = self.add_tool(source="from pathlib import Path\nPath('forbidden.txt').write_text('changed')\n")
        row = self.assert_status(self.run_report(), "SKIP")
        self.assertFalse((directory / "forbidden.txt").exists())
        self.assertTrue(row["reason"])

    def test_socket_attempt_is_blocked_before_connect(self):
        self.add_tool(source="import socket\nsocket.socket()\nprint('unexpected success')\n")
        row = self.assert_status(self.run_report(), "SKIP")
        self.assertNotIn("unexpected success", row["stdout_tail"])

    def test_child_process_attempt_is_blocked(self):
        self.add_tool(source="""
            import subprocess
            import sys
            subprocess.run([sys.executable, '-B', '-c', "print('unexpected child')"], check=True)
        """)
        row = self.assert_status(self.run_report(), "SKIP")
        self.assertNotIn("unexpected child", row["stdout_tail"])

    def test_usage_limit_stops_following_tools(self):
        # Deliberate fixture text, not an actual service quota error.
        self.add_tool("quota", source="print('usage limit: fixture quota exhausted')\n")
        self.add_tool("later", source="print('must not execute after quota')\n")
        report = self.run_report()
        self.assertTrue(report["aborted"])
        quota = next(row for row in report["results"] if row["name"] == "quota")
        self.assertIn("usage limit: fixture quota exhausted", quota["stdout_tail"])
        later = self.assert_status(report, "SKIP", name="later")
        self.assertNotIn("must not execute after quota", later["stdout_tail"])

    def test_readme_usage_is_never_executed(self):
        directory = self.add_tool()
        (directory / "README.md").write_text(
            "Typical usage: python3 forbidden.py --real\n", encoding="utf-8"
        )
        (directory / "forbidden.py").write_text("raise RuntimeError('must not execute')\n", encoding="utf-8")
        del self.whitelist["fixture"]
        self.assert_status(self.run_report(), "SKIP")

    def test_stderr_tail_is_bounded_and_keeps_end(self):
        self.add_tool(source="import sys\nprint('x' * 20000 + 'THE_END', file=sys.stderr)\nsys.exit(1)\n")
        row = self.assert_status(self.run_report(), "FAIL")
        self.assertLess(len(row["stderr_tail"]), 10000)
        self.assertIn("THE_END", row["stderr_tail"])

    def test_reports_are_written_in_both_formats(self):
        self.add_tool("good")
        self.add_tool("bad", source="import sys\nprint('reason | with <angle>', file=sys.stderr)\nsys.exit(4)\n")
        report = self.run_report()
        out = self.root / "reports"
        regress.write_reports(report, out)
        saved = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, report)
        markdown = (out / "report.md").read_text(encoding="utf-8")
        for token in ("good", "bad", "PASS", "FAIL", "SKIP", "safe.py"):
            self.assertIn(token, markdown)

    def cli(self, *extra):
        whitelist = self.index / "whitelist.json"
        whitelist.write_text(json.dumps({"version": 1, "tools": self.whitelist}), encoding="utf-8")
        args = ["--tools-dir", str(self.tools_dir), "--registry", str(self.index / "registry.json"),
                "--whitelist", str(whitelist), "--out", str(self.root / "reports"), *extra]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return regress.main(args)

    def test_cli_custom_configs_and_languages(self):
        self.add_tool()
        for lang, heading in (("en", "Offline tool regression report"), ("zh", "工具离线回归报告")):
            self.assertEqual(self.cli("--lang", lang), 0)
            self.assertIn(heading, (self.root / "reports/report.md").read_text())
            report = json.loads((self.root / "reports/report.json").read_text())
            self.assertEqual(report["lang"], lang)
            self.assertEqual(report["summary"]["PASS"], 1)

    def test_cli_safety_block_does_not_rewrite_whitelist(self):
        self.add_tool(source="from pathlib import Path\nPath('forbidden.txt').write_text('no')\n")
        self.assertEqual(self.cli(), 0)
        saved = json.loads((self.index / "whitelist.json").read_text())
        self.assertEqual(saved["tools"], self.whitelist)
        report = json.loads((self.root / "reports/report.json").read_text())
        self.assertEqual(report["results"][0]["failure_kind"], "safety_block")

    def test_cli_configuration_errors(self):
        self.add_tool()
        for extra in (("--only", ""), ("--only", "unknown")):
            self.assertEqual(self.cli(*extra), 2)

    def test_cli_failure_and_quota_exit_codes(self):
        self.add_tool(source="raise RuntimeError('fixture failure')\n")
        self.assertEqual(self.cli(), 1)
        (self.tools_dir / "fixture/safe.py").write_text("print('usage limit: synthetic fixture')\n")
        self.assertEqual(self.cli(), 3)

    def test_output_cannot_alias_configuration(self):
        self.add_tool()
        protected = self.index / "registry.json"
        original = protected.read_bytes()
        out = self.root / "reports"
        out.mkdir()
        report_file = out / "report.json"
        for link in ("hard", "symbolic"):
            if link == "hard":
                os.link(protected, report_file)
            else:
                report_file.symlink_to(protected)
            with self.assertRaises(ValueError):
                regress.write_reports(self.run_report(), out, protected=[protected])
            self.assertEqual(protected.read_bytes(), original)
            report_file.unlink()
        with self.assertRaises(ValueError):
            regress.check_output_paths(out, [report_file])

    def test_duplicate_and_invalid_registry_names_rejected(self):
        self.add_tool()
        for names in (("fixture", "fixture"), ("../fixture",)):
            (self.index / "registry.json").write_text(json.dumps({"tools": [{"name": n} for n in names]}))
            with self.assertRaises(ValueError):
                self.run_report()

    def test_script_symlink_outside_tool_is_skipped(self):
        directory = self.add_tool()
        script = directory / "safe.py"
        script.unlink()
        target = self.root / "outside.py"
        target.write_text("raise RuntimeError('must not execute')\n")
        script.symlink_to(target)
        row = self.assert_status(self.run_report(), "SKIP")
        self.assertFalse(row["executed"])

    def test_temporary_file_is_allowed_without_tool_directory_writes(self):
        directory = self.add_tool(source="""
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w') as stream:
                stream.write('synthetic fixture')
            print('fixture help')
        """)
        self.assert_status(self.run_report(), "PASS")
        self.assertEqual([p.name for p in directory.iterdir()], ["safe.py"])

    def test_caught_safety_exception_still_skips(self):
        self.add_tool(source="""
            import socket
            try:
                socket.socket()
            except PermissionError:
                pass
            print('fixture help')
        """)
        self.assert_status(self.run_report(), "SKIP")


if __name__ == "__main__":
    unittest.main()
