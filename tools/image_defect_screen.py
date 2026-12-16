#!/usr/bin/env python3
"""Prepare visual or script-based contact sheets and validate human review decisions."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ModuleNotFoundError:
    if __name__ != "__main__":
        raise
    print('FAIL  Install Pillow with python3 -m pip install ".[images]"', file=sys.stderr)
    sys.exit(2)

VISUAL = {"hands": "手部畸形", "face": "脸崩", "limbs": "肢体畸形", "age_gender": "性别或年龄错位",
          "subject": "主体异常", "text": "文字乱码", "composition": "构图崩坏"}
SEMANTIC = {"character": "人物错位", "action": "主体或动作错位", "prop_scene": "道具场景",
            "count_relation": "数量关系"}
LABEL = 26


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def groups(items, cols, rows):
    require(type(cols) is int and type(rows) is int and cols > 0 and rows > 0, "invalid grid")
    size = cols * rows
    return [items[i:i + size] for i in range(0, len(items), size)]


def inventory(source, script):
    names = sorted(p.name for p in source.iterdir() if p.is_file()
                   and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
    require(names, "no source images")
    rows = [{"file": name} for name in names]
    if script:
        rows = read(script)
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
                "expected a JSON array of script records")
        require(Counter(r.get("file") for r in rows) == Counter(names),
                "script must cover each source file exactly once")
        for row in rows:
            require(isinstance(row.get("sentence"), str) and row["sentence"].strip(),
                    f"{row['file']} / missing sentence")
        rows.sort(key=lambda r: r["file"])
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in names}
    return rows, hashes


def draw_sheet(source, batch, path, cols, width, height):
    # The cell number always maps to the same position in the UTF-8 sidecar.
    rows = (len(batch) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * width, rows * (height + LABEL)), "#18191c")
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
    for j, row in enumerate(batch):
        x, y = j % cols * width, j // cols * (height + LABEL)
        name = row["file"]
        with Image.open(source / name) as img:
            thumb = ImageOps.exif_transpose(img).convert("RGB")
            thumb.thumbnail((width, height), Image.Resampling.LANCZOS)
            canvas.paste(thumb, (x + (width-thumb.width)//2, y + (height-thumb.height)//2))
        label = f"{j + 1}  {name}"
        if not label.isascii() or not label.isprintable() or draw.textlength(label, font=font) > width - 8:
            label = f"#{j + 1}"
        draw.text((x + 4, y + height + 3), label, font=font, fill="white")
    canvas.save(path.with_suffix(".jpg"), quality=95, subsampling=0)
    save(path.with_suffix(".json"), batch)


def prepare(q, rows, hashes):
    default = (10, 4, 148, 259) if q.script else (4, 4, 360, 630)
    cols, nrows, width, height = [v if v is not None else d for v, d in
                                 zip((q.cols, q.rows, q.width, q.height), default)]
    require(cols > 0 and nrows > 0 and width >= 100 and height > 0
            and cols * nrows * width * (height + LABEL) <= 50_000_000, "invalid or oversized grid")
    q.out.mkdir(parents=True, exist_ok=True)
    require(not any(q.out.iterdir()), "choose an empty --out for a new review")
    sheets, reviews = q.out / "sheets", q.out / "reviews"
    sheets.mkdir()
    reviews.mkdir()
    pages = {}
    for i, batch in enumerate(groups(rows, cols, nrows), 1):
        key = f"sheet-{i:03d}"
        draw_sheet(q.source, batch, sheets / key, cols, width, height)
        pages[key] = [r["file"] for r in batch]
        decisions = [dict(file=name, status="pending", enlarged=False) for name in pages[key]]
        save(reviews / f"{key}.json", dict(sheet=key, decisions=decisions))
    save(q.out / "manifest.json", dict(mode="semantic" if q.script else "visual", sha256=hashes,
                                       cols=cols, rows=nrows, width=width, height=height, sheets=pages))
    return len(pages)


def collect(out, rows, hashes, semantic):
    manifest = read(out / "manifest.json")
    require(manifest["mode"] == ("semantic" if semantic else "visual"), "check --script and review mode")
    require(manifest["sha256"] == hashes, "source images changed")
    batches = groups(rows, manifest["cols"], manifest["rows"])
    pages = {f"sheet-{i:03d}": [r["file"] for r in batch] for i, batch in enumerate(batches, 1)}
    require(pages == manifest["sheets"], "manifest layout changed")
    reviews = out / "reviews"
    require({p.stem for p in reviews.glob("*.json")} == set(pages), "missing or extra review sheets")
    records = []
    for key, batch in zip(pages, batches):
        require(read(out / "sheets" / f"{key}.json") == batch, f"{key} / script or image order changed")
        page = read(reviews / f"{key}.json")
        require(page["sheet"] == key, f"{key} / wrong sheet")
        decisions = page["decisions"]
        require(isinstance(decisions, list) and all(isinstance(d, dict) for d in decisions)
                and Counter(d.get("file") for d in decisions) == Counter(pages[key]),
                f"{key} / missing, duplicate or unexpected files")
        by_file = {d["file"]: d for d in decisions}
        for row in batch:
            d = by_file[row["file"]]
            require(type(d.get("enlarged")) is bool and d.get("status") in
                    ("pending", "suspect", "ok", "candidate"), f"{row['file']} / invalid decision")
            records.append((key, row, d))
    return manifest, records


def zoom(q, records):
    suspects = [row for _, row, d in records if d["status"] in ("suspect", "candidate") or d["enlarged"]]
    require(suspects, "mark suspects in reviews first")
    directory = q.out / "zoom"
    require(not directory.is_symlink(), "zoom directory must not be a symlink")
    directory.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=q.out) as folder:
        work = Path(folder)
        for i, batch in enumerate(groups(suspects, 2, 2), 1):
            draw_sheet(q.source, batch, work / f"zoom-{i:03d}", 2, 720, 1260)
        for path in work.iterdir():
            path.replace(directory / path.name)
    return len(suspects)


def validate(records, semantic):
    types = SEMANTIC if semantic else VISUAL
    reviewed, candidates = [], []
    for key, row, d in records:
        name = row["file"]
        require(d["status"] in ("ok", "candidate"), f"{name} / unfinished review")
        reviewed.append(dict(file=name, status=d["status"], enlarged=d["enlarged"], sheet=key))
        if d["status"] == "ok":
            continue
        require(semantic or d["enlarged"], f"{name} / inspect the original first")
        require(d.get("type") in types, f"{name} / expected one of {', '.join(types)}")
        score, reason = d.get("confidence"), d.get("reason")
        require(type(score) in (int, float) and 0 <= score <= 1, f"{name} / invalid confidence")
        require(isinstance(reason, str) and reason.strip(), f"{name} / missing reason")
        if semantic:
            sentence = row["sentence"]
            require(sentence in reason and reason.replace(sentence, "").strip(),
                    f"{name} / quote the full sentence and describe the discrepancy")
        candidates.append(dict(file=name, type=d["type"], confidence=score, reason=reason))
    return reviewed, sorted(candidates, key=lambda c: (-c["confidence"], c["file"]))


def score(candidates, truth):
    names = {c["file"] for c in candidates}
    result = dict(candidates=len(names))
    if truth is not None:
        hits = len(names & truth)
        result.update(hits=hits, positives=len(truth), recall=hits / len(truth) if truth else None,
                      precision=hits / len(names) if names else None)
    return result


def cell(value):
    return str(value).replace("|", "｜").replace("\n", " ").replace("<", "&lt;")


def quantity(n, noun):
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def markdown(report, candidates, en):
    semantic = report["mode"] == "semantic"
    types = SEMANTIC if semantic else VISUAL
    title = ("Script comparison" if en else "剧本语义对照") if semantic else ("Visual review" if en else "视觉初筛")
    n, enlarged, total = report["reviewed"], report["enlarged"], len(candidates)
    bands = report["confidence"]
    grid = "{cols}×{rows} ({width}×{height} px)".format(**report["grid"])
    lines = [f"# {title} · {report['overall']}", "",
             (f"{n} reviewed, {enlarged} enlarged, {quantity(total, 'candidate')}. Grid {grid}." if en else
              f"共审查 {n} 张，放大 {enlarged} 张，候选 {total} 张。网格 {grid}。"), "",
             ("Review candidates manually. Confidence is subjective. Small or obscured details may be missed."
              if en else "请人工复核候选。置信度为主观判断，小物件或遮挡处可能漏检。"), "",
             (f"High (≥0.85) {bands['high']}, medium (≥0.70 to <0.85) {bands['medium']}, low (<0.70) {bands['low']}."
              if en else f"高（≥0.85）{bands['high']}，中（≥0.70 且 <0.85）{bands['medium']}，低（<0.70）{bands['low']}。"), "",
             " | ".join(f"{k if en else types[k]} {v}" for k, v in report["types"].items()), "",
             "| File | Type | Confidence | Reason |" if en else "| 文件 | 类型 | 置信度 | 理由 |",
             "|---|---|---:|---|"]
    for c in candidates:
        label = c["type"] if en else types[c["type"]]
        lines.append(f"| {cell(c['file'])} | {label} | {c['confidence']} | {cell(c['reason'])} |")
    lines += ["", "## Coverage" if en else "## 覆盖情况", ""]
    for key, count in report["sheets"].items():
        lines.append(f"- [{key}](sheets/{key}.jpg) · {count}")
    if "union" in report["scores"]:
        lines += ["", "[union.json](union.json)"]
    for mode, stats in report["scores"].items():
        label = mode if en else {"visual": "视觉", "semantic": "语义", "union": "并集"}[mode]
        lines += ["", f"**{label}** · {stats['candidates']}"]
        if "hits" in stats:
            recall, precision = ("—" if stats[k] is None else f"{stats[k]:.1%}" for k in ("recall", "precision"))
            lines.append(f" · {stats['hits']}/{stats['positives']} · " +
                         (f"Recall {recall} · Precision {precision}" if en else f"召回率 {recall} · 精确率 {precision}"))
    return "\n".join(lines) + "\n"


def merge(q, manifest, records):
    mode = manifest["mode"]
    reviewed, candidates = validate(records, bool(q.script))
    truth = None
    if q.truth:
        labels = read(q.truth)
        require(isinstance(labels, list) and len(set(labels)) == len(labels)
                and set(labels) <= set(manifest["sha256"]), "expected unique known filenames in --truth")
        truth = set(labels)
    scores = {mode: score(candidates, truth)}
    files = {"reviewed.json": reviewed, "candidates.json": candidates}
    status = "WARN" if candidates else "PASS"
    if q.visual:
        require(q.script, "--visual requires a semantic review")
        hashes = manifest["sha256"]
        _, other = collect(q.visual, [{"file": name} for name in sorted(hashes)], hashes, False)
        _, visual = validate(other, False)
        scores["visual"] = score(visual, truth)
        # Keep both reasons for overlaps and rank each file by its strongest flag.
        union = {}
        for source, items in (("visual", visual), ("semantic", candidates)):
            for c in items:
                item = union.setdefault(c["file"], dict(file=c["file"], confidence=0))
                item[source] = c
                item["confidence"] = max(item["confidence"], c["confidence"])
        files["union.json"] = sorted(union.values(), key=lambda c: (-c["confidence"], c["file"]))
        scores["union"] = score(files["union.json"], truth)
        if union:
            status = "WARN"
    high = sum(c["confidence"] >= .85 for c in candidates)
    low = sum(c["confidence"] < .70 for c in candidates)
    report = dict(mode=mode, overall=status, exit_code=int(status == "WARN"),
                  reviewed=len(reviewed), enlarged=sum(r["enlarged"] for r in reviewed),
                  grid={k: manifest[k] for k in ("cols", "rows", "width", "height")},
                  sheets={k: len(v) for k, v in manifest["sheets"].items()},
                  types=Counter(c["type"] for c in candidates), scores=scores,
                  confidence=dict(high=high, medium=len(candidates)-high-low, low=low))
    files["report.json"] = report
    targets = {q.out.resolve() / name for name in (*files, "report.md")}
    for path in (q.script, q.truth):
        require(not path or path.resolve() not in targets, "output would overwrite an input")
    with TemporaryDirectory(dir=q.out) as folder:
        work = Path(folder)
        for name, data in files.items():
            save(work / name, data)
        (work / "report.md").write_text(markdown(report, candidates, q.lang == "en"), encoding="utf-8")
        for name in (*files, "report.md"):
            (work / name).replace(q.out / name)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "zoom", "merge"):
        sub = subs.add_parser(command)
        sub.add_argument("--source", required=True, type=Path, help="directory of PNG, JPEG or WebP stills")
        sub.add_argument("--out", required=True, type=Path, help="separate directory for each review pass")
        sub.add_argument("--script", type=Path, help="semantic mode, JSON with file and sentence per still")
        sub.add_argument("--lang", choices=("zh", "en"), default="zh", help="report language")
        if command == "prepare":
            for option in ("cols", "rows", "width", "height"):
                sub.add_argument("--" + option, type=int)
        if command == "merge":
            sub.add_argument("--truth", type=Path, help="optional JSON list of known defective filenames")
            sub.add_argument("--visual", type=Path, help="include a visual review in the semantic union")
    q = parser.parse_args(argv)
    en = q.lang == "en"
    try:
        require(not q.out.resolve().is_relative_to(q.source.resolve()), "keep --out outside --source")
        rows, hashes = inventory(q.source, q.script)
        if q.command == "prepare":
            count = prepare(q, rows, hashes)
            print(f"PASS  {quantity(count, 'sheet')}, {quantity(len(rows), 'image')}" if en else
                  f"PASS  {count} 张联系表，共 {len(rows)} 张图")
            return 0
        manifest, records = collect(q.out, rows, hashes, bool(q.script))
        if q.command == "zoom":
            n = zoom(q, records)
            print(f"PASS  {quantity(n, 'image')} for review" if en else f"PASS  待放大复核 {n} 张")
            return 0
        report = merge(q, manifest, records)
        print(("Overall" if en else "总评"), report["overall"], q.out / "report.md")
        return report["exit_code"]
    except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError) as exc:
        print(("FAIL  Review incomplete" if en else "FAIL  未完成筛查"), exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
