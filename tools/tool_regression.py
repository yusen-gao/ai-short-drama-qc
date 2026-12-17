#!/usr/bin/env python3
"""Offline, manually allowlisted smoke checks. Uses only the standard library."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import runpy
import selectors
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = BASE_DIR.parent / "examples"
REGISTRY_PATH = EXAMPLES_DIR / "tool_regression_registry.json"
WHITELIST_PATH = EXAMPLES_DIR / "tool_regression_whitelist.json"
TAIL_LIMIT = 6000
DANGEROUS = ("publish", "send", "upload", "--real", "transcribe-real",
             "download", "deploy", "purchase", "curl", "wget", "ssh", "scp", "rsync")
USAGE_LIMIT = re.compile(r"usage[ _-]+limit|quota\s+exceeded|insufficient_quota|"
                         r"额度(?:已)?(?:耗尽|用尽|不足|超限)|exceeded.{0,30}(?:quota|usage limit)", re.I)
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
MODULE = re.compile(r"(?:[A-Za-z_]\w*\.)*test[A-Za-z0-9_]*\Z")


def positive_timeout(value):
    if isinstance(value, bool):
        raise ValueError("timeout must be finite and positive")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("timeout must be finite and positive")
    return number


def validate_entry(entry):
    """Return an explanation on rejection; never derive commands from registry/README."""
    if not isinstance(entry, dict):
        return "Whitelist entry must be an object"
    if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
        return "Whitelist entry requires a review reason or SKIP explanation"
    kind = entry.get("type")
    if kind not in ("help", "test", "skip"):
        return "Only help/test/skip types are allowed"
    if "timeout" in entry:
        if not isinstance(entry["timeout"], (int, float)):
            return "timeout must be finite and positive"
        try:
            positive_timeout(entry["timeout"])
        except (ValueError, TypeError, OverflowError):
            return "timeout must be finite and positive"
    if kind == "skip":
        return "SKIP entries cannot contain a command" if "command" in entry else None
    cmd = entry.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
        return "command must be a nonempty argv string list"
    if any(any(word in arg.lower() for word in DANGEROUS) for arg in cmd):
        return "Dangerous command keyword rejected"
    if any(any(c in arg for c in ";&|`$\n\r<>\x00") for arg in cmd):
        return "Shell metacharacters are forbidden"
    if cmd[0] != "python3":
        return "Only python3 is allowed"
    if kind == "help":
        rest = cmd[1:]
        if rest and rest[0] == "-B":
            rest = rest[1:]
        if len(rest) != 2 or rest[-1] not in ("--help", "-h"):
            return "help requires python3 [-B] <script.py> --help/-h"
        script = Path(rest[0])
        if script.is_absolute() or ".." in script.parts or not re.fullmatch(r"[\w./-]+\.py", rest[0]):
            return "Script must be a relative .py path inside its tool directory"
    else:
        if cmd[:4] != ["python3", "-B", "-m", "unittest"]:
            return "test requires python3 -B -m unittest with explicit modules"
        modules = [x for x in cmd[4:] if x not in ("-v", "-q")]
        if not modules or any(not MODULE.fullmatch(x) for x in modules):
            return "Only explicit test modules are allowed; no discover or other arguments"
    return None


def inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, TypeError, OSError):
        return False


def _child(config_path):
    """Defense in depth for reviewed Python code; not an OS security sandbox."""
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    scratch = Path(cfg["scratch"]).resolve()
    marker = scratch / "violation.json"
    directory = Path(cfg["directory"]).resolve()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(directory))
    tempfile.tempdir = str(scratch)
    os.environ["TMPDIR"] = str(scratch)
    recording = False

    def block(event, detail):
        nonlocal recording
        if not recording:
            recording = True
            try:
                marker.write_text(json.dumps({"event": event, "detail": str(detail)}, ensure_ascii=False), encoding="utf-8")
            finally:
                recording = False
        raise PermissionError(f"REGRESSION_SAFETY_BLOCK: {event}: {detail}")

    def writable(path):
        # File-descriptor mutations cannot be resolved reliably: reject them.
        return not isinstance(path, int) and inside(path, scratch)

    def audit(event, args):
        if recording:
            return
        if event.startswith("socket.") or event in {
            "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
            "os.fork", "os.forkpty", "pty.spawn", "os.startfile", "os.startfile/2",
        }:
            block(event, "Network and subprocess operations are forbidden")
        if event == "open":
            path, mode, flags = args
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
            if writing and not writable(path):
                block(event, path)
        if event in {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.utime", "os.truncate", "os.setxattr", "os.removexattr"}:
            if not writable(args[0]):
                block(event, args[0])
            # Relative dir_fd operations may resolve elsewhere; refuse them.
            if event in {"os.remove", "os.rmdir"} and args[-1] not in (-1, None):
                block(event, "dir_fd")
            if event == "os.mkdir" and args[-1] not in (-1, None):
                block(event, "dir_fd")
        if event in {"os.rename", "os.link", "os.symlink"}:
            src, dst = args[:2]
            if event == "os.symlink" and not Path(src).is_absolute():
                src = Path(dst).parent / src
            if not writable(src) or not writable(dst):
                block(event, f"{src} -> {dst}")
            if any(fd not in (-1, None) for fd in args[2:]):
                block(event, "dir_fd")

    sys.addaudithook(audit)
    command = cfg["command"]
    if cfg["type"] == "help":
        rest = command[1:]
        if rest[0] == "-B":
            rest = rest[1:]
        sys.argv = rest
        runpy.run_path(str(directory / rest[0]), run_name="__main__")
    else:
        sys.argv = ["unittest"] + command[4:]
        runpy.run_module("unittest", run_name="__main__", alter_sys=True)


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _execute(directory, entry, timeout):
    started = time.monotonic()
    tails = {"stdout": "", "stderr": ""}
    why = None
    violation = None
    limit_text = None
    with tempfile.TemporaryDirectory(prefix="tool-regression-") as temp:
        scratch = Path(temp)
        cfg = {"directory": str(directory), "scratch": temp, "type": entry["type"], "command": entry["command"]}
        config = scratch / "config.json"
        config.write_text(json.dumps(cfg), encoding="utf-8")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=temp)
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--_child", str(config)],
                                cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, start_new_session=True)
        marker = scratch / "violation.json"
        with selectors.DefaultSelector() as sel:
            for stream, name in ((proc.stdout, "stdout"), (proc.stderr, "stderr")):
                os.set_blocking(stream.fileno(), False)
                sel.register(stream, selectors.EVENT_READ, name)
            while sel.get_map():
                if marker.exists() and why is None:
                    why = "safety"
                    _stop(proc)
                if time.monotonic() - started > timeout and why is None:
                    why = "timeout"
                    _stop(proc)
                for key, _ in sel.select(0.05):
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        sel.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    text = data.decode("utf-8", errors="replace")
                    combined = tails[key.data] + text
                    if USAGE_LIMIT.search(combined) and why != "usage_limit":
                        why = "usage_limit"
                        limit_text = combined[-TAIL_LIMIT:]
                        _stop(proc)
                    tails[key.data] = combined[-TAIL_LIMIT:]
            remaining = max(0.001, timeout - (time.monotonic() - started))
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                why = why or "timeout"
                _stop(proc)
        if marker.exists():
            try:
                violation = json.loads(marker.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                violation = {"event": "unknown", "detail": "Incomplete safety violation record"}
            if why != "usage_limit":
                why = "safety"
    return {"exit_code": proc.returncode, "stdout_tail": tails["stdout"], "stderr_tail": tails["stderr"],
            "duration_seconds": round(time.monotonic() - started, 4), "stop_reason": why,
            "safety_violation": violation, "usage_limit_original": limit_text}


def _result(name, kind=None):
    return {"name": name, "status": "SKIP", "type": kind, "command": [], "duration_seconds": 0.0,
            "reason": "", "stderr_tail": "", "stdout_tail": "", "exit_code": None,
            "failure_kind": None, "executed": False}


def run_suite(tools_dir, whitelist, only=None, timeout=60, registry=None):
    timeout = positive_timeout(timeout)
    tools_dir = Path(tools_dir).resolve()
    registry = Path(registry) if registry is not None else REGISTRY_PATH
    data = json.loads(registry.read_text(encoding="utf-8"))
    records = data.get("tools") if isinstance(data, dict) else None
    if not isinstance(records, list):
        raise ValueError("registry.tools must be a list")
    names = []
    for item in records:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in (".", ".."):
            raise ValueError("registry contains an invalid tool name")
        if name in names:
            raise ValueError(f"Duplicate registry name: {name}")
        names.append(name)
    if not isinstance(whitelist, dict):
        raise ValueError("whitelist.tools must be an object")
    if only is not None:
        unknown = set(only) - set(names)
        if unknown:
            raise ValueError("Unknown --only tools: " + ", ".join(sorted(unknown)))
        selected = [n for n in names if n in only]
    else:
        selected = names
    report = {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
              "tools_dir": str(tools_dir), "registry_path": str(registry), "default_timeout": timeout,
              "registry_total": len(names), "selection": only, "aborted": False,
              "usage_limit_original": None, "tested_tools": [], "results": [],
              "coverage": {"missing": sorted(set(names) - set(whitelist)), "extra": sorted(set(whitelist) - set(names))},
              "safety_note": "Manually reviewed help/offline unittest only. Python audit hooks block network, subprocesses and writes outside scratch space. This is not an OS sandbox; native extensions may bypass it. Never run unreviewed code."}
    for name in selected:
        entry = whitelist.get(name)
        result = _result(name, entry.get("type") if isinstance(entry, dict) else None)
        report["results"].append(result)
        if report["aborted"]:
            result["reason"] = "Earlier usage limit stopped subsequent execution"
            continue
        if entry is None:
            result["reason"] = "Not allowlisted; no command is inferred from registry or README"
            continue
        error = validate_entry(entry)
        if error:
            result["reason"] = "Whitelist validation rejected: " + error
            continue
        result["reason"] = entry["reason"]
        if entry["type"] == "skip":
            continue
        result["command"] = entry["command"]
        directory = tools_dir / name
        if not directory.is_dir() or not inside(directory, tools_dir):
            result["reason"] = "Tool directory is missing or resolves outside the library"
            continue
        if entry["type"] == "help":
            target = directory / entry["command"][-2]
            if not target.is_file() or not inside(target, directory):
                result["reason"] = "Script is missing or resolves outside its tool directory"
                continue
        else:
            modules = [m for m in entry["command"][4:] if not m.startswith("-")]
            if any(not (directory.joinpath(*m.split(".")).with_suffix(".py").is_file()
                        and inside(directory.joinpath(*m.split(".")).with_suffix(".py"), directory)) for m in modules):
                result["reason"] = "Test module is missing or resolves outside its tool directory"
                continue
        result["timeout_seconds"] = positive_timeout(entry.get("timeout", timeout))
        try:
            result.update(_execute(directory, entry, result["timeout_seconds"]))
            result["executed"] = True
        except OSError as exc:
            result.update(status="FAIL", reason=f"Smoke runner failed to start: {exc}", failure_kind="runner_error")
            continue
        if entry["type"] == "test":
            report["tested_tools"].append(name)
        stop = result["stop_reason"]
        if stop == "usage_limit":
            report["aborted"] = True
            report["usage_limit_original"] = result["usage_limit_original"]
            result.update(status="FAIL", reason="Usage limit detected; all execution stopped; see usage_limit_original", failure_kind="usage_limit")
        elif stop == "safety":
            detail = result["safety_violation"]
            result.update(status="SKIP", reason=f"Side effect blocked; review whitelist entry before reusing it: {detail['event']}: {detail['detail']}", failure_kind="safety_block")
        elif stop == "timeout":
            result.update(status="FAIL", reason=f"Exceeded {result['timeout_seconds']:g} seconds; process group terminated (timeout alone does not prove a tool defect)", failure_kind="timeout")
        elif result["exit_code"] != 0:
            missing = "ModuleNotFoundError" in result["stderr_tail"] or "ImportError" in result["stderr_tail"]
            result.update(status="FAIL", reason=f"Exit code {result['exit_code']}; " + ("Dependency/import environment error" if missing else "Tool entry or test failed; see stderr"),
                          failure_kind="dependency_error" if missing else "tool_or_test_error")
        elif entry["type"] == "help":
            if (result["stdout_tail"] + result["stderr_tail"]).strip():
                result.update(status="PASS", reason="Help exited 0 with output (only the help entry was checked)")
            else:
                result.update(status="FAIL", reason="Help exited 0 without output", failure_kind="empty_help")
        else:
            output = result["stdout_tail"] + "\n" + result["stderr_tail"]
            matches = re.findall(r"Ran\s+(\d+)\s+tests?\s+in\b", output)
            count = int(matches[-1]) if matches else 0
            result["test_count"] = count
            if count and re.search(r"^OK\s*(?:\([^\n]*\))?\s*$", output, re.M):
                result.update(status="PASS", reason=f"Offline unittest passed: {count} tests")
            else:
                result.update(status="FAIL", reason="unittest did not report a positive test count and OK", failure_kind="no_tests")
    report["summary"] = {"total": len(report["results"]), **{s: sum(r["status"] == s for r in report["results"]) for s in ("PASS", "FAIL", "SKIP")}}
    return report


def _cell(value):
    return str(value).replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def check_output_paths(output_dir, protected=()):
    """Reject output aliases of inputs before launching any smoke command."""
    for name in ("report.json", "report.md"):
        target = Path(output_dir) / name
        if target.is_symlink():
            raise ValueError("Report files cannot be symbolic links")
        for path in protected:
            path = Path(path)
            if target.resolve() == path.resolve() or (
                    target.exists() and path.exists() and target.samefile(path)):
                raise ValueError("Report output would overwrite an input file")


def write_reports(report, output_dir, lang="zh", protected=()):
    check_output_paths(output_dir, protected)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    summary = report["summary"]
    en = lang == "en"
    lines = ["# Offline tool regression report" if en else "# 工具离线回归报告", "",
             ("Generated: " if en else "生成时间：") + report.get("generated_at", ""), "",
             f"{('Total' if en else '总数')} {summary['total']} · PASS {summary['PASS']} · FAIL {summary['FAIL']} · SKIP {summary['SKIP']}", "",
             report.get("safety_note", ""), "",
             ("Tools that ran tests: " if en else "实际运行测试的工具：") + (", ".join(report.get("tested_tools", [])) or ("None" if en else "无")), "",
             "| Tool | Status | Type | Command | Seconds | Reason |" if en else "| 工具 | 状态 | 类型 | 命令 | 秒 | 原因 |",
             "| --- | --- | --- | --- | ---: | --- |"]
    for result in report["results"]:
        lines.append("| " + " | ".join(_cell(x) for x in (result["name"], result["status"], result.get("type") or "—",
                     shlex.join(result.get("command", [])) or "—", result["duration_seconds"], result["reason"])) + " |")
    for result in report["results"]:
        if result["status"] == "FAIL" or result.get("safety_violation"):
            lines += ["", f"## {result['name']}: {result['status']}", "", result["reason"], "",
                      "stderr tail (up to 6000 characters):" if en else "stderr 尾部（最多 6000 字符）：", ""]
            lines += ["    " + line for line in (result["stderr_tail"] or "(empty)").splitlines()]
    if report.get("aborted"):
        lines += ["", "## Usage limit: stopped" if en else "## usage limit：已停止", ""]
        lines += ["    " + line for line in (report.get("usage_limit_original") or "").splitlines()]
    # Replace staged files instead of truncating existing hard-linked targets.
    with tempfile.TemporaryDirectory(prefix=".reports-", dir=output_dir) as tmp:
        staging = Path(tmp)
        (staging / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (staging / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        check_output_paths(output_dir, protected)
        for name in ("report.json", "report.md"):
            os.replace(staging / name, output_dir / name)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Allowlisted offline smoke checks / 白名单离线冒烟检查")
    parser.add_argument("--tools-dir", type=Path, default=Path("."), help="Directory containing one subdirectory per registered tool (default: .)")
    parser.add_argument("--registry", type=Path, default=REGISTRY_PATH, help="Registry JSON (default: bundled fictional example)")
    parser.add_argument("--whitelist", type=Path, default=WHITELIST_PATH, help="Reviewed whitelist JSON (default: bundled fictional example)")
    parser.add_argument("--only", help="Comma-separated registry names")
    parser.add_argument("--timeout", type=positive_timeout, default=60, help="Per-tool timeout in seconds (default: 60)")
    parser.add_argument("--out", type=Path, default=Path("reports/tool-regression"), help="Report directory (default: reports/tool-regression)")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="Report headings; diagnostic reasons remain English")
    args = parser.parse_args(argv)
    try:
        if os.name != "posix":
            raise ValueError("This runner requires POSIX process groups and signals")
        protected = [args.registry, args.whitelist]
        check_output_paths(args.out, protected)
        document = json.loads(args.whitelist.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or document.get("version") != 1:
            raise ValueError("whitelist version must be 1")
        whitelist = document["tools"]
        only = None if args.only is None else [x.strip() for x in args.only.split(",") if x.strip()]
        if only == []:
            raise ValueError("--only cannot be empty")
        report = run_suite(args.tools_dir, whitelist, only, args.timeout, args.registry)
        report["whitelist_path"] = str(args.whitelist.resolve())
        report["lang"] = args.lang
        write_reports(report, args.out, args.lang, protected)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Configuration/report error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report["summary"], ensure_ascii=False))
    if report["aborted"]:
        print(report["usage_limit_original"], file=sys.stderr, end="")
        return 3
    return 1 if report["summary"]["FAIL"] else 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--_child":
        _child(sys.argv[2])
    else:
        raise SystemExit(main())
