"""只读扫描本地仓库，按行匹配风险特征。"""
import argparse
import ast
import html
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def pattern(expr):
    return re.compile(expr, re.IGNORECASE)


# 带载荷的写请求或命令行上传可能把文件、凭证发出。
UPLOAD = pattern(
    r"\b(?:requests|axios)\.(?:post|put|patch)\s*\(|\bfetch\s*\(.*\bbody\s*:"
    r"|\b(?:curl|wget)\s+.*(?:--(?:data|upload-file|post-file|post-data)\b|-(?-i:[dFT])\s+)"
    r"|\b(?:socket|sock)\.send(?:all|to)?\s*\("
)
# 客户端调用能建立外部连接，单凭调用不能确定传输内容。
CLIENT = pattern(
    r"\b(?:curl|wget)\s+\S|\b(?:requests\.(?:get|request|head|options|delete)"
    r"|urllib(?:\.request)?\.(?:urlopen|urlretrieve|Request)|fetch|axios(?:\.\w+)?"
    r"|socket\.(?:socket|create_connection|connect)|\w+\.connect|http\.client\.HTTPS?Connection)\s*\("
)
# URL 和常见回传服务域名可指向外部接收端，也可能仅用于文档。
ADDRESS = pattern(r"\b(?:https?|ftp)://[^\s]+|\b(?:webhook\.site|pastebin\.com|ngrok\.io|requestbin\.com)\b")
# 私钥、云配置和环境文件常含可复用的身份信息。
PRIVATE = pattern(r"(?<!\w)(?:\.(?:ssh|aws|gnupg|env)|credentials|id_rsa)\b|\.(?:pem|key)\b")
# 通用密钥词也可能是普通变量名，要求同一行有读取动作。
KEYWORD = pattern(r"token|password|secret|api[_-]?key")
READ = pattern(
    r"\b(?:open|read\w*|getenv|environ\.get|load_dotenv)\s*\(|\benviron\s*\["
    r"|\bprocess\.env\b|\b(?:env|config|settings)\.get\s*\("
    r"|\b(?:cat|head|tail|type|Get-Content|source)\s+|<\s*[~./]"
)
# 管道直接执行下载内容，动态求值和编码命令可以隐藏真实指令。
EXECUTE = pattern(
    r"\b(?:curl|wget)\b[^|]*\|\s*(?:sudo\s+)?(?:/bin/)?(?:ba|z|k)?sh\b"
    r"|\b(?:eval|exec)\s*\(|\b(?:powershell|pwsh)(?:\.exe)?\b.*\s-enc(?:odedcommand)?\b"
)
# 子进程和 shell 求值会启动其他命令。拼接、shell 模式和远程输入增加注入风险。
PROCESS = pattern(r"\b(?:subprocess\.(?:run|call|check_call|check_output|Popen|getoutput|getstatusoutput)|os\.system)\s*\(|\beval\s+\S")
DYNAMIC = pattern(r"shell\s*=\s*True|\+|\$\(|[(,]\s*f['\"][^'\"]*\{|\.format\s*\(|https?://|\b(?:curl|wget)\b")
# 永真循环无退出或退避会持续占用资源。显式无限重试也可能持续发请求。
LOOP = pattern(r"\bwhile\s*(?:\(\s*(?:true|1)\s*\)|(?:true|1)\b)")
RETRY = pattern(r"\bretry[_-]?(?:forever|infinite)\b|\b(?:max_)?retries\s*[:=]\s*(?:-1|inf(?:inite)?)\b")
# 保活标志提示后台活动，单独出现时可能只是帮助文本。
KEEPALIVE = pattern(r"keep[-_]?alive")
# 改 hosts、代理或注册表可以重定向流量，定时任务和启动文件可持久化，777 放开写权限。
SYSTEM = pattern(
    r"\breg(?:\.exe)?\s+add\b|\bwinreg\.(?:SetValue(?:Ex)?|CreateKey(?:Ex)?)\s*\("
    r"|\bnetsh\b.*\bset\s+proxy\b|\b(?:http|https|all)_proxy\s*=|\bnetworksetup\s+-set\w*proxy"
    r"|\bgsettings\s+set\b.*\.proxy\b|\bchmod\s+(?:-\w+\s+)*0?777\b"
    r"|\bcrontab\s+(?!-l\b)\S|\|\s*crontab\b"
)
TARGET = pattern(r"(?:etc[/\\]hosts|\.bashrc|\.zshrc|\.profile|/etc/cron(?:tab|\.d))\b")
WRITE = pattern(r">|\b(?:tee|cp|mv|sed\s+-i|Set-Content|Add-Content)\s|\bwrite\w*\s*\(|['\"][wax+][bt+]*['\"]")


def loop_level(lines, index, match):
    """按缩进或花括号检查循环体，避免把后续函数的退出算进来。"""
    line = lines[index]
    indent = len(line) - len(line.lstrip())
    braces = "{" in line[match.end():]
    level = "高"
    for i in range(index, len(lines)):
        body = lines[i] if i != index else line[match.end():]
        body = body.split("#", 1)[0].rstrip()
        if not body or body.lstrip().startswith("//"):
            continue
        if i != index and not braces and len(body) - len(body.lstrip()) <= indent:
            break
        if re.search(r"(?:^|[;:{}])\s*(?:break|return|raise|(?:sys\.)?exit|quit)\b", body):
            return None
        if re.search(r"\b(?:sleep|wait|backoff)\s*\(\s*(?!0\s*\))\S|\bsleep\s+[1-9]", body):
            level = "中"
        if braces and "}" in body:
            break
    return level


def literal_process(line):
    """仅在单行能确认命令为固定字符串列表时降级。"""
    if len(PROCESS.findall(line)) != 1:
        return False
    try:
        tree = ast.parse(line.strip())
    except (SyntaxError, ValueError, RecursionError):
        return False
    if any(isinstance(node, (ast.JoinedStr, ast.BinOp)) for node in ast.walk(tree)):
        return False
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        module = call.func.value
        if not (isinstance(module, ast.Name) and module.id == "subprocess"
                and call.func.attr in {"run", "call", "check_call", "check_output", "Popen"}):
            continue
        if len(call.args) != 1 or not isinstance(call.args[0], ast.List):
            return False
        for kw in call.keywords:
            if kw.arg in {None, "executable"}:
                return False
            if kw.arg == "shell" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                return False
        args = call.args[0].elts
        return bool(args) and all(isinstance(a, ast.Constant) and isinstance(a.value, str)
                                  for a in args) and bool(args[0].value)
    return False


def python_message_lines(lines):
    """只忽略独占整行的字符串或打印语句，解析失败时保留提示。"""
    try:
        tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError):
        return set()
    ignored = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Expr):
            continue
        value = node.value
        string = isinstance(value, ast.Constant) and isinstance(value.value, str)
        printing = (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                    and value.func.id == "print" and all(
                        isinstance(arg, (ast.Constant, ast.JoinedStr)) for arg in value.args))
        if not (string or printing):
            continue
        # f-string 表达式和关键字参数可能真正调用保活函数。
        if printing and any(
            (isinstance(part, ast.Name) and KEEPALIVE.search(part.id))
            or (isinstance(part, ast.Attribute) and KEEPALIVE.search(part.attr))
            for part in ast.walk(value)
        ):
            continue
        start, end = node.lineno - 1, node.end_lineno - 1
        if (not lines[start].encode()[:node.col_offset].strip()
                and not lines[end].encode()[node.end_col_offset:].strip()):
            ignored.update(range(start, end + 1))
    return ignored


def scan_lines(lines, kind=None, *, python_script=False):
    messages = None
    for index, line in enumerate(lines):
        if UPLOAD.search(line):
            yield index, "高", "联网外传"
        elif CLIENT.search(line):
            yield index, "中", "联网外传"
        elif kind != "纯文本" and ADDRESS.search(line):
            yield index, "低", "联网外传"

        if PRIVATE.search(line):
            yield index, "高" if READ.search(line) else "中", "读凭证"
        elif KEYWORD.search(line) and READ.search(line):
            yield index, "中", "读凭证"

        if EXECUTE.search(line):
            yield index, "高", "下载执行"
        elif PROCESS.search(line):
            if DYNAMIC.search(line):
                level = "高"
            else:
                level = "低" if literal_process(line) else "中"
            yield index, level, "下载执行"

        match = LOOP.search(line)
        if match:
            level = loop_level(lines, index, match)
            if level:
                yield index, level, "无限循环/长驻"
        elif RETRY.search(line):
            yield index, "中" if "backoff" in line.lower() else "高", "无限循环/长驻"
        elif kind != "纯文本" and KEEPALIVE.search(line):
            if python_script and messages is None:
                messages = python_message_lines(lines)
            comment = kind == "脚本" and line.lstrip().startswith(("#", "//"))
            if not comment and (messages is None or index not in messages):
                yield index, "低", "无限循环/长驻"

        if SYSTEM.search(line) or (TARGET.search(line) and WRITE.search(line)):
            yield index, "高", "改系统设置"


# 明示的专有条款或缺失授权需要核实商用权限。优先识别开源正文，
# 避免把开源许可证内引用的保留权利字样单独当成专有声明。
LICENSES = [
    ("MIT", pattern(r"\bMIT License\b|^\s*(?:SPDX-License-Identifier:\s*)?MIT\s*$|Permission is hereby granted, free of charge")),
    ("Apache", pattern(r"\bApache (?:Software )?License\b|\bApache-2\.0\b")),
    ("GPL", pattern(r"GNU GENERAL PUBLIC LICENSE|\bGPL(?:v?[23])?\b")),
    ("专有", pattern(r"\bproprietary\b|all rights reserved|专有许可|保留所有权利|禁止商用")),
]


def classify(path, content):
    if content.startswith("#!") or path.suffix.lower() in {
        ".py", ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd", ".js", ".ts", ".mjs", ".rb", ".pl"
    }:
        return "脚本"
    if path.suffix.lower() in {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".xml"} or path.name in {
        ".env", ".gitignore", ".gitattributes", "config", ".bashrc", ".zshrc"
    }:
        return "配置"
    return "纯文本"


def files_under(root):
    for path in sorted(root.iterdir()):
        if path.is_symlink():
            continue
        if path.is_dir():
            if path.name not in {".git", ".svn", ".hg"}:
                yield from files_under(path)
        elif path.is_file():
            yield path


def audit(root):
    files, findings = [], []
    licenses = []
    for path in files_under(root):
        name = path.relative_to(root).as_posix()
        with path.open("rb") as stream:
            head = stream.read(8192)
            try:
                content = None if b"\x00" in head else (head + stream.read()).decode("utf-8-sig")
                if content and "\x00" in content:
                    content = None
            except UnicodeDecodeError:
                content = None
        kind = "二进制" if content is None else classify(path, content)
        files.append({"path": name, "type": kind})
        if content is None:
            continue
        lines = content.splitlines()
        if path.name.lower() in {"license", "license.txt", "license.md"}:
            licenses.append((name, lines))
        python_script = path.suffix.lower() == ".py" or (
            content.startswith("#!") and "python" in lines[0].lower())
        for index, severity, category in scan_lines(lines, kind, python_script=python_script):
            findings.append({"path": name, "line": index + 1, "severity": severity,
                             "category": category, "excerpt": lines[index].strip()})

    license_type = "无 LICENSE"
    if licenses:
        name, lines = min(licenses, key=lambda item: item[0].count("/"))
        license_type = "未识别"
        for label, rule in LICENSES:
            hit = next((i for i, line in enumerate(lines) if rule.search(line)), None)
            if hit is not None:
                license_type = label
                if label == "专有":
                    findings.append({"path": name, "line": hit + 1, "severity": "中",
                                     "category": "LICENSE 识别", "excerpt": lines[hit].strip()})
                break
    else:
        # 文件不存在，无可引用的源代码行，用 0 表示缺失。
        findings.append({"path": "LICENSE", "line": 0, "severity": "中",
                         "category": "LICENSE 识别", "excerpt": "无 LICENSE，存在商用风险"})

    risk = license_type in {"无 LICENSE", "专有", "未识别"}
    counts = {level: sum(f["severity"] == level for f in findings) for level in "高中低"}
    return {"license": license_type, "commercial_risk": risk, "counts": counts,
            "findings": findings, "files": files}


def cell(value):
    # 避免仓库里的 HTML、链接或表格分隔符改变报告结构。
    escaped = html.escape(value)
    for char in "|[]\x60\\\n":
        escaped = escaped.replace(char, f"&#{ord(char)};")
    return "<code>" + escaped + "</code>"


def markdown(report):
    risk = "（商用风险，需核实授权）" if report["commercial_risk"] else ""
    rows = ["# 静态安全审计", "", f"LICENSE：{report['license']}{risk}", "",
            " · ".join(f"{k}危 {v}" for k, v in report["counts"].items()), "",
            "## 风险发现", "", "| 文件 | 行号 | 等级 | 类别 | 命中摘录 |", "|---|---:|---|---|---|"]
    for f in report["findings"]:
        rows.append(f"| {cell(f['path'])} | {f['line']} | {f['severity']} | {f['category']} | {cell(f['excerpt'])} |")
    rows.extend(["", "## 文件清单", "", "| 文件 | 分类 |", "|---|---|"])
    for f in report["files"]:
        rows.append(f"| {cell(f['path'])} | {f['type']} |")
    return "\n".join(rows) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("repo", type=Path)
    parser.add_argument("--out", type=Path, default=Path("audit-out"))
    args = parser.parse_args()
    if not args.repo.is_dir():
        parser.error("请输入本地仓库目录")
    report = audit(args.repo)
    if args.out.is_symlink():
        parser.error("输出目录不能是符号链接")
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in [("report.md", markdown(report)),
                       ("report.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")]:
        # 替换文件而不沿已有报告的链接覆盖其他文件。
        with NamedTemporaryFile("w", encoding="utf-8", dir=args.out, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(args.out / name)


if __name__ == "__main__":
    main()
