#!/usr/bin/env python3
"""Read a tender document (PDF or DOCX) into location-tagged lines.

Every output line carries a locator so that each checklist item can cite
exactly where it came from:
  PDF : p<page>:L<line-in-page>
  DOCX: P<paragraph-index> or T<table>.R<row>  (DOCX has no stable pages)

Checkbox glyphs stored as w:sym are restored to [V] (checked) / [_] (unchecked)
/ [?XXXX] (unknown code point) because tender data sheets encode decisions such
as "max bid price: no/yes" only through these symbols.

Usage:
  python3 read_tender.py <file.pdf|file.docx> --out <dir> [--prefix A1]
Outputs:
  <dir>/lines.jsonl   one JSON object per non-empty line: {loc, text, kind}
                      kind=header marks running headers (kept so line numbers
                      match the page, but excluded from text.txt)
  <dir>/text.txt      "loc<TAB>text" -- cite from this
  <dir>/read_raw.txt  (PDF) content-stream order per page -- read tables here,
                      because -layout may print a clause number several lines
                      away from its content
  <dir>/headings.txt  detected chapter headings with locators
  <dir>/checkboxes.txt  lines containing restored checkboxes
"""
import argparse
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Wingdings-family code points seen in Chinese tender templates.
CHECKED = {"F0FE", "F052", "F0FD", "F0FC", "F078", "F054", "00FE"}
UNCHECKED = {"F0A8", "F06F", "F0A1", "F071", "00A8", "F0A3"}
# Wingdings 2 uses plain ASCII-range codes, so they are only safe to map when
# the symbol font is known: 0052 = ballot box with check, 0050 = check mark,
# 0051/0053 = crossed ballot box (a chosen option), 00A3 = empty box.
# (Verified against a real tender data sheet, 2026-12-28.)
FONT_CHECKED = {"wingdings 2": {"0052", "0050", "0051", "0053"}}
FONT_UNCHECKED = {"wingdings 2": {"00A3"}}
# Checked marks seen in real tenders include ballot boxes and bare ticks
# (√ ∨ ✓ ✔) typed in front of the chosen option.
UNICODE_BOXES = {"\u2611": "[V]", "\u2612": "[V]", "\u25a0": "[V]",
                 "\u221a": "[V]", "\u2228": "[V]", "\u2713": "[V]", "\u2714": "[V]",
                 "\u2610": "[_]", "\u25a1": "[_]"}

HEADING_RE = re.compile(r"^\s*第[一二三四五六七八九十百]+章\s*\S")
# In-sentence references such as 按第八章“投标文件格式”规定 are not headings.
NOT_HEADING_RE = re.compile(r"[“”\"「」《》]|规定|要求的|进行")
TOC_TAIL_RE = re.compile(r"(\.{4,}|…{2,}|\s)\d+\s*$")


def norm(s: str) -> str:
    s = s.replace("\u3000", " ").replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", s).strip()


def boxes(s: str) -> str:
    for k, v in UNICODE_BOXES.items():
        s = s.replace(k, v)
    return s


def pdftotext(path, p, mode):
    return subprocess.run(["pdftotext", mode, "-f", str(p), "-l", str(p), str(path), "-"],
                          capture_output=True, text=True).stdout


def read_pdf(path: Path):
    res = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True)
    m = re.search(r"Pages:\s+(\d+)", res.stdout)
    if not m:
        sys.exit(f"[X] pdfinfo failed: {res.stderr.strip()}")
    pages = int(m.group(1))
    out = []
    raw_pages = []
    empty_pages = 0
    for p in range(1, pages + 1):
        # -layout keeps a stable line grid for citations; table cells may be
        # vertically misaligned, so a -raw copy (content-stream order, clause
        # number before its content) is kept for reading tables.
        lines = [boxes(norm(x)) for x in pdftotext(path, p, "-layout").splitlines()]
        lines = [x for x in lines if x]
        if not lines:
            empty_pages += 1
        for i, t in enumerate(lines, 1):
            out.append({"loc": f"p{p}:L{i}", "page": p, "text": t, "kind": "line"})
        raw = [boxes(norm(x)) for x in pdftotext(path, p, "-raw").splitlines()]
        raw_pages.append((p, [x for x in raw if x]))
    meta = {"format": "pdf", "pages": pages, "empty_pages": empty_pages}
    if pages and empty_pages / pages > 0.3:
        meta["warning"] = ("over 30% of pages have no text layer; this is likely a "
                           "scanned PDF and needs OCR before reliable extraction")
    return out, meta, raw_pages


def mark_headers(lines):
    """Flag running headers/footers as kind=header (kept so locators stay stable)."""
    by_page = {}
    for x in lines:
        by_page.setdefault(x.get("page"), []).append(x)
    n = len(by_page)
    if n < 4:
        return 0
    first = {}
    for ls in by_page.values():
        key = re.sub(r"\s", "", ls[0]["text"])
        first[key] = first.get(key, 0) + 1
    common = {k for k, c in first.items() if c >= n * 0.5}
    marked = 0
    for ls in by_page.values():
        for x in (ls[0], ls[-1]):
            t = re.sub(r"\s", "", x["text"])
            if t in common or re.fullmatch(r"[-—–]?\d{1,4}[-—–]?|第\d+页(共\d+页)?", t):
                x["kind"] = "header"
                marked += 1
    return marked


def run_text(r):
    parts = []
    for el in r.iter():
        tag = el.tag
        if tag == W + "t":
            parts.append(el.text or "")
        elif tag == W + "tab":
            parts.append(" ")
        elif tag == W + "sym":
            code = (el.get(W + "char") or "").upper()
            font = (el.get(W + "font") or "").strip().lower()
            if code in CHECKED or code in FONT_CHECKED.get(font, ()):
                parts.append("[V]")
            elif code in UNCHECKED or code in FONT_UNCHECKED.get(font, ()):
                parts.append("[_]")
            else:
                parts.append(f"[?{code}]")
    return "".join(parts)


def para_text(p):
    return boxes("".join(run_text(r) for r in p.iter(W + "r")))


def read_docx(path: Path):
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(W + "body")
    out = []
    pi = 0
    ti = 0
    for el in body:
        if el.tag == W + "p":
            pi += 1
            t = norm(para_text(el))
            if t:
                out.append({"loc": f"P{pi}", "text": t, "kind": "para"})
        elif el.tag == W + "tbl":
            ti += 1
            for ri, tr in enumerate(el.findall(W + "tr"), 1):
                cells = []
                for tc in tr.findall(W + "tc"):
                    ct = norm(" ".join(para_text(p) for p in tc.iter(W + "p")))
                    if not cells or ct != cells[-1]:  # collapse merged duplicates
                        cells.append(ct)
                row = " | ".join(cells).strip(" |")
                if row:
                    out.append({"loc": f"T{ti}.R{ri}", "text": row, "kind": "row"})
    return out, {"format": "docx", "paragraphs": pi, "tables": ti}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("src")
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="",
                    help="locator prefix for secondary files, e.g. A1 for 澄清1 -> A1/p3:L5")
    a = ap.parse_args()
    src = Path(a.src)
    if not src.exists():
        sys.exit(f"[X] not found: {src}")
    ext = src.suffix.lower()
    raw_pages = None
    if ext == ".pdf":
        lines, meta, raw_pages = read_pdf(src)
        meta["header_lines"] = mark_headers(lines)
    elif ext == ".docx":
        lines, meta = read_docx(src)
    else:
        sys.exit(f"[X] unsupported format {ext}; convert .doc to .docx first")
    if a.prefix:
        for x in lines:
            x["loc"] = f"{a.prefix}/{x['loc']}"

    od = Path(a.out)
    od.mkdir(parents=True, exist_ok=True)
    with open(od / "lines.jsonl", "w", encoding="utf-8") as f:
        for x in lines:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    with open(od / "text.txt", "w", encoding="utf-8") as f:
        for x in lines:
            if x["kind"] != "header":
                f.write(f"{x['loc']}\t{x['text']}\n")
    if raw_pages:
        with open(od / "read_raw.txt", "w", encoding="utf-8") as f:
            for p, ls in raw_pages:
                f.write(f"===== p{p} =====\n" + "\n".join(ls) + "\n")
    heads = [x for x in lines if x["kind"] != "header" and HEADING_RE.match(x["text"])]
    body_heads = [x for x in heads if not TOC_TAIL_RE.search(x["text"])
                  and not NOT_HEADING_RE.search(x["text"]) and len(x["text"]) <= 40]
    # Some bodies drop the 第X章 prefix (e.g. a bare "合同条款及格式" line).
    # Recover them from the TOC: chapter title alone on its own line after the TOC.
    found = {re.sub(r"^\s*第[一二三四五六七八九十百]+章\s*", "", x["text"]) for x in body_heads}
    toc = [x for x in heads if TOC_TAIL_RE.search(x["text"])]
    last_toc = max((lines.index(x) for x in toc), default=-1)
    for x in toc:
        m = re.match(r"^\s*(第[一二三四五六七八九十百]+章)\s*(.+?)(?:\.{4,}|…{2,}|\s)+\d+\s*$", x["text"])
        if not m or m.group(2) in found:
            continue
        hit = next((y for y in lines[last_toc + 1:] if y["text"] == m.group(2)), None)
        if hit:
            body_heads.append({**hit, "text": f"{m.group(1)} {m.group(2)}（正文无章号，按目录还原）"})
    pos = {x["loc"]: i for i, x in enumerate(lines)}
    body_heads.sort(key=lambda x: pos[x["loc"]])
    with open(od / "headings.txt", "w", encoding="utf-8") as f:
        for x in body_heads:
            f.write(f"{x['loc']}\t{x['text']}\n")
    # A tick quoted inside an instruction (在相应表格处划“√”) is a symbol being
    # described, not a chosen option; drop lines whose only marks are quoted.
    def real_box(t):
        unquoted = re.sub(r"[“\"'‘]\s*\[(V|_)\]\s*[”\"'’]", "", t)
        return re.search(r"\[(V|_|\?[0-9A-F]*)\]", unquoted)
    boxes = [x for x in lines if x["kind"] != "header" and real_box(x["text"])]
    with open(od / "checkboxes.txt", "w", encoding="utf-8") as f:
        for x in boxes:
            f.write(f"{x['loc']}\t{x['text']}\n")
    unknown = sorted({m for x in boxes for m in re.findall(r"\[\?([0-9A-F]*)\]", x["text"])})
    meta.update({"source": str(src), "lines": len(lines),
                 "headings": len(body_heads), "checkbox_lines": len(boxes),
                 "unknown_checkbox_codes": unknown})
    if unknown:
        # A data-sheet decision (guarantee form, qualification, binding) may
        # hide behind an unmapped glyph; never guess it.
        meta["checkbox_warning"] = (
            f"unknown checkbox codes {unknown}: open the source document and "
            "visually confirm each [?XXXX] location before extracting; "
            "do not guess checked/unchecked")
    (od / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
