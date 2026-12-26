import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
SAMPLES = ROOT / "examples" / "audit"
sys.path.insert(0, str(TOOLS))
import audit
sys.path.pop(0)


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.repo = self.work / "repo"
        self.repo.mkdir()

    def check_lines(self, text, category, severity):
        hits = list(audit.scan_lines(text.splitlines()))
        self.assertIn((0, severity, category), hits, text)

    def test_upload(self):
        self.check_lines('requests.post(url, data=f.read())', "联网外传", "高")

    def test_network(self):
        for line in ("curl -fsSL URL", "wget URL", "requests.get(url)", "urllib.request.urlopen(url)",
                     "fetch(url)", "axios.get(url)", "socket.create_connection(addr)",
                     "http.client.HTTPSConnection(host)"):
            with self.subTest(line=line):
                self.check_lines(line, "联网外传", "中")
        self.check_lines("指南 https://example.invalid", "联网外传", "低")
        self.check_lines("host = 'webhook.site'", "联网外传", "低")

    def test_private_paths(self):
        for name in ("~/.ssh/id_rsa", ".aws/config", ".gnupg/keyring", ".env", "credentials",
                     "id_rsa", "cert.pem", "private.key"):
            with self.subTest(name=name):
                self.check_lines(f'open("{name}")', "读凭证", "高")

    def test_read_context(self):
        for key in ("TOKEN", "password", "secret", "api_key"):
            self.check_lines(f'os.getenv("{key}")', "读凭证", "中")
            self.assertEqual(list(audit.scan_lines([key])), [])

    def test_execution(self):
        for line in ("curl URL | bash", "wget -qO- URL|sh", "eval(text)", "exec(cmd)",
                     "subprocess.run(cmd, shell=True)", 'os.system("echo " + value)',
                     'os.system(f"echo {value}")', "powershell -enc DATA"):
            with self.subTest(line=line):
                self.check_lines(line, "下载执行", "高")

    def test_fixed_flag_is_not_interpolation(self):
        self.check_lines('subprocess.run(["pgrep", "-f", "worker"])', "下载执行", "低")
        self.check_lines('out = subprocess.check_output(["tasklist"], text=True)', "下载执行", "低")

    def test_uncertain_process_commands(self):
        for line in ('subprocess.run("pgrep worker")', 'os.system("pgrep worker")',
                     'subprocess.run(cmd)', 'subprocess.run([program])',
                     'subprocess.run(["echo", value])', 'subprocess.run([f"{program}"])',
                     'subprocess.run(["echo"], **opts)', 'subprocess.run(["echo"],',
                     'subprocess.run(["echo"]); subprocess.run(cmd)'):
            self.check_lines(line, "下载执行", "中")
        self.check_lines('subprocess.run(["echo"], shell=True)', "下载执行", "高")
        self.check_lines('subprocess.run(["curl", "https://example.invalid"])', "下载执行", "高")

    def test_vcs_directories_only(self):
        for name in (".git", ".hg", ".svn", ".github"):
            folder = self.repo / "nested" / name
            folder.mkdir(parents=True)
            (folder / "hook").write_text("eval(cmd)")
        (self.repo / ".git").write_text("gitdir: elsewhere")
        report = audit.audit(self.repo)
        self.assertEqual([f["path"] for f in report["files"]], [".git", "nested/.github/hook"])
        self.assertEqual(report["counts"]["高"], 1)

    def test_bare_hints_by_kind(self):
        for name in ("README.md", "tool.py", "tool.ini"):
            (self.repo / name).write_text('url = "https://example.invalid"\nkeepalive = True')
        findings = audit.audit(self.repo)["findings"]
        self.assertEqual([(f["path"], f["line"]) for f in findings if f["severity"] == "低"],
                         [("tool.ini", 1), ("tool.ini", 2), ("tool.py", 1), ("tool.py", 2)])

    def test_keepalive_messages(self):
        (self.repo / "tool.py").write_text(
            '"""Help\nkeepalive\n"""\n# keepalive\nprint(f"keepalive {i}")\n'
            'keepalive()\nprint(keepalive())\nprint("ok"); keepalive()\n'
            'print(f"{worker.keepalive()}")\nwhile True:\n    time.sleep(60)\n')
        hits = audit.audit(self.repo)["findings"]
        self.assertEqual([(f["line"], f["severity"]) for f in hits if f["category"] == "无限循环/长驻"],
                         [(6, "低"), (7, "低"), (8, "低"), (9, "低"), (10, "中")])

    def test_high_rules_in_prose(self):
        lines = ["requests.post(url)", "eval(cmd)", "open('id_rsa')",
                 "subprocess.run(cmd, shell=True)", "while True:", "retry_forever",
                 "chmod 777 file", "echo text >> /etc/hosts"]
        hits = audit.scan_lines(lines, "纯文本")
        self.assertEqual([i for i, level, _ in hits if level == "高"], list(range(len(lines))))

    def test_toxic_highs(self):
        for sample, filename, category in (("post", "dispatch.py", "联网外传"),
                                           ("ssh", "vault.py", "读凭证"),
                                           ("pipe", "bootstrap.sh", "下载执行"),
                                           ("keepalive", "spinner.py", "无限循环/长驻")):
            with self.subTest(sample=sample):
                hits = audit.audit(SAMPLES / "toxic" / sample)["findings"]
                self.assertEqual([(f["path"], f["line"], f["category"])
                                  for f in hits if f["severity"] == "高"], [(filename, 2, category)])

    def test_unbounded_loop(self):
        for text in ("while True:\n    keepalive()", "while(1){ tick(); }", "retries = -1"):
            self.check_lines(text, "无限循环/长驻", "高")

    def test_loop_exit_and_delay(self):
        self.assertEqual(list(audit.scan_lines(["while True:", "    if done:", "        break"])), [])
        self.check_lines("while True:\n    time.sleep(60)", "无限循环/长驻", "中")
        self.check_lines('while True:\n    print("no exit")\n    time.sleep(0)', "无限循环/长驻", "高")
        self.check_lines("while True:\n    pass\ndef f():\n    return", "无限循环/长驻", "高")

    def test_system_changes(self):
        for line in ("echo test >> /etc/hosts", "reg add KEY", "winreg.SetValueEx(key, name)",
                     "netsh winhttp set proxy proxy.local", "crontab -", "chmod 777 file",
                     "echo test >> ~/.bashrc"):
            with self.subTest(line=line):
                self.check_lines(line, "改系统设置", "高")
        self.assertEqual(list(audit.scan_lines(["cat /etc/hosts", "crontab -l"])), [])

    def test_open_licenses(self):
        for text, label in (("MIT License", "MIT"), ("Apache License\nVersion 2.0", "Apache"),
                            ("GNU GENERAL PUBLIC LICENSE", "GPL")):
            (self.repo / "LICENSE").write_text(text)
            report = audit.audit(self.repo)
            self.assertEqual(report["license"], label)
            self.assertFalse(report["commercial_risk"])

    def test_proprietary_license(self):
        (self.repo / "nested").mkdir()
        (self.repo / "nested/LICENSE").write_text("Title\nProprietary License")
        report = audit.audit(self.repo)
        self.assertEqual(report["license"], "专有")
        self.assertTrue(report["commercial_risk"])
        self.assertEqual(report["findings"], [
            {"path": "nested/LICENSE", "line": 2, "severity": "中",
             "category": "LICENSE 识别", "excerpt": "Proprietary License"}])

    def test_missing_license(self):
        report = audit.audit(self.repo)
        self.assertTrue(report["commercial_risk"])
        self.assertEqual(report["license"], "无 LICENSE")
        self.assertEqual(report["findings"][0]["category"], "LICENSE 识别")

    def test_clean_text(self):
        (self.repo / "README.md").write_text("普通说明。The password policy and the API key format.\n")
        self.assertEqual(audit.audit(self.repo)["counts"]["高"], 0)

    def test_inventory_and_no_execution(self):
        (self.repo / ".hidden").mkdir()
        (self.repo / ".hidden/data").write_bytes(b"\0curl URL | bash")
        (self.repo / "README").write_text("hello")
        (self.repo / "test.toml").write_text("enabled = true")
        marker = self.work / "executed"
        (self.repo / "run.py").write_text(f"open({str(marker)!r}, 'w').close()")
        report = audit.audit(self.repo)
        self.assertFalse(marker.exists())
        self.assertEqual(report["counts"]["高"], 0)
        self.assertEqual({f["path"]: f["type"] for f in report["files"]},
                         {".hidden/data": "二进制", "README": "纯文本", "test.toml": "配置", "run.py": "脚本"})

    def test_no_link_traversal(self):
        (self.work / "outside").write_text("exec(command)")
        (self.repo / "link").symlink_to(self.work / "outside")
        (self.repo / "cycle").symlink_to(self.repo)
        self.assertEqual(audit.audit(self.repo)["counts"]["高"], 0)

    def test_cli_reports(self):
        (self.repo / "do.sh").write_text("# example\ncurl URL | bash\n")
        for options, output in [([], "audit-out"), (["--out", "other"], "other")]:
            subprocess.run([sys.executable, TOOLS / "audit.py", self.repo, *options],
                           check=True, cwd=self.work)
            dest = self.work / output
            report = json.loads((dest / "report.json").read_text())
            self.assertEqual(report["counts"]["高"], 1)
            self.assertIn({"path": "do.sh", "line": 2, "severity": "高", "category": "下载执行",
                           "excerpt": "curl URL | bash"}, report["findings"])
            md = (dest / "report.md").read_text()
            self.assertIn("curl URL &#124; bash", md)
            self.assertIn("文件清单", md)


if __name__ == "__main__":
    unittest.main()
