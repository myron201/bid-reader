#!/usr/bin/env python3
"""Build the response-checklist workbook and verify every citation.

Each item's quote is split on " … " into fragments. A fragment passes when,
after removing whitespace, it is found in the concatenated text of the cited
locator range (with a small tolerance window, because PDF table cells are
often emitted a few lines away from their row label).

Usage:
  python3 build_checklist.py <checklist.json> --lines <lines.jsonl> --out <xlsx>
Exit code 1 if any citation fails, so this can gate delivery.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SEP = " … "
WINDOW = 3  # lines of slack on each side of a cited PDF range


def squash(s):
    return re.sub(r"\s+", "", s)


LOC_RE = re.compile(r"^((?:[A-Za-z]+\d*/)?)(p\d+(?::L\d+)?|P\d+|T\d+\.R\d+)$")


class Index:
    """Locator index over one or more lines.jsonl files (comma-separated).

    Secondary files (clarifications, appendices) carry a prefix such as A1/,
    added by read_tender.py --prefix, so their locators never collide with
    the main file's.
    """

    def __init__(self, lines_path):
        self.lines = []
        for p in lines_path.split(","):
            self.lines += [json.loads(l) for l in open(p.strip(), encoding="utf-8")]
        self.pos = {x["loc"]: i for i, x in enumerate(self.lines)}
        self.full = squash("".join(x["text"] for x in self.lines))

    def _bound(self, loc, end):
        if loc in self.pos:
            return self.pos[loc]
        m = re.fullmatch(r"((?:[A-Za-z]+\d*/)?)p(\d+)", loc)  # page-only locator
        if m:
            pre, pg = m.group(1), int(m.group(2))
            idx = [i for i, x in enumerate(self.lines)
                   if x.get("page") == pg and x["loc"].startswith(pre)
                   and (pre or "/" not in x["loc"])]
            if idx:
                return idx[-1] if end else idx[0]
        return None

    def span_text(self, source):
        """Concatenated text for ranges like 'p5:L39~p6:L7；A1/p3:L2~L9；T4.R2~T4.R5'."""
        chunks = []
        for part in re.split(r"[；;]", source):
            part = part.strip()
            a, _, b = part.partition("~")
            m = LOC_RE.match(a)
            if not m:
                continue
            pre = m.group(1)
            if b:
                if re.match(r"^L\d+$", b):  # shorthand p10:L52~L56
                    b = a.split(":")[0] + ":" + b
                elif not b.startswith(pre):  # A1/p3:L2~p4:L5
                    b = pre + b
            i = self._bound(a, False)
            j = self._bound(b or a, True)
            if i is None or j is None:
                return None
            i, j = max(0, i - WINDOW), min(len(self.lines) - 1, j + WINDOW)
            chunks.append("".join(x["text"] for x in self.lines[i:j + 1]))
        return squash("".join(chunks)) if chunks else None

    def check(self, quote, source):
        if not quote:
            return "无摘录"
        span = self.span_text(source)
        if span is None:
            return "出处无法定位"
        bad = [f for f in quote.split(SEP) if squash(f) and squash(f) not in span]
        if not bad:
            return "通过"
        elsewhere = all(squash(f) in self.full for f in bad)
        return ("摘录在别处" if elsewhere else "摘录不存在") + "：" + bad[0][:30]


HEAD_FILL = PatternFill("solid", fgColor="1F3864")
HEAD_FONT = Font(color="FFFFFF", bold=True)
LEVEL_FILL = {"否决": "F8CBAD", "得分": "DDEBF7", "必须": "FFF2CC", "提示": "EDEDED"}
BAD_FILL = PatternFill("solid", fgColor="FF7C80")
WRAP = Alignment(wrap_text=True, vertical="top")


def sheet(wb, title, header, rows, widths):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.fill, c.font, c.alignment = HEAD_FILL, HEAD_FONT, WRAP
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = WRAP
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    return ws


COLS = ["编号", "类别", "条目", "硬性等级", "分值", "原文摘录", "出处", "需要的响应",
        "证明材料", "投标文件位置", "状态", "备注", "出处校验"]
WID = [7, 5, 24, 8, 12, 48, 18, 32, 24, 16, 8, 32, 18]
CAT = {"F": "形式", "Q": "资格", "R": "响应", "S": "评分", "X": "否决", "T": "时间"}


def row_of(x):
    return [x["id"], CAT.get(x["cat"], x["cat"]), x["title"], x["level"], x.get("score", ""),
            x["quote"], x["source"], x.get("action", ""), x.get("evidence", ""),
            x.get("position", ""), x.get("status", ""), x.get("note", ""), x["_check"]]


def color(ws):
    for row in ws.iter_rows(min_row=2):
        lvl = row[3].value
        if lvl in LEVEL_FILL:
            row[3].fill = PatternFill("solid", fgColor=LEVEL_FILL[lvl])
        if row[-1].value != "通过":
            row[-1].fill = BAD_FILL


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("checklist")
    ap.add_argument("--lines", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    data = json.loads(Path(a.checklist).read_text(encoding="utf-8"))
    idx = Index(a.lines)

    for x in data["items"]:
        x["_check"] = idx.check(x["quote"], x["source"])
    for p in data["pre_judgments"]:
        p["_check"] = idx.check(p["quote"], p["source"]) if p["quote"] else "全文检索"

    items = data["items"]
    wb = Workbook()
    wb.remove(wb.active)

    pj = data["project"]
    counts = {c: sum(1 for x in items if x["cat"] == c) for c in CAT}
    summary = [["项目名称", pj["name"], ""], ["招标编号", pj.get("tender_no", ""), ""],
               ["状态", pj.get("status", ""), ""], ["", "", ""], ["【三个前置判断】", "", "出处"]]
    summary += [[p["key"], p["value"], p["source"]] for p in data["pre_judgments"]]
    summary += [["", "", ""], ["【条目统计】", "", ""]]
    summary += [[f"{CAT[c]}（{c}）", counts[c], ""] for c in CAT]
    summary += [["合计", len(items), ""],
                ["否决级", sum(1 for x in items if x["level"] == "否决"), ""],
                ["待核（见“待核”表）", sum(1 for x in items if x["status"] == "待核"), ""],
                ["答疑池合计", len(data.get("qa_pool", [])), ""],
                ["答疑待你裁决", sum(1 for q in data.get("qa_pool", [])
                                if q.get("status", "待决") in ("待决", "规则建议")), ""],
                ["出处校验未通过", sum(1 for x in items if x["_check"] != "通过"), ""]]
    sheet(wb, "摘要", ["项目", "内容", "出处"], summary, [18, 70, 24])

    color(sheet(wb, "响应清单", COLS, [row_of(x) for x in items], WID))
    color(sheet(wb, "否决项", COLS, [row_of(x) for x in items if x["level"] == "否决"], WID))
    color(sheet(wb, "评分项", COLS, [row_of(x) for x in items if x["cat"] == "S"], WID))
    color(sheet(wb, "时间节点", COLS, [row_of(x) for x in items if x["cat"] == "T"], WID))
    pending = [x for x in items if x["status"] == "待核"]
    color(sheet(wb, "待核", COLS, [row_of(x) for x in pending], WID))
    qa = data.get("qa_pool", [])
    ws = sheet(wb, "答疑池", ["编号", "问题", "出处", "状态", "处理决定", "依据规则"],
               [[q["id"], q["issue"], q["source"], q.get("status", "待决"),
                 q.get("decision", ""), q.get("rule", "")] for q in qa], [7, 60, 24, 10, 50, 10])
    for row in ws.iter_rows(min_row=2):
        if row[3].value in ("待决", "规则建议"):
            row[3].fill = PatternFill("solid", fgColor="FFC000")

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    wb.save(a.out)

    bad = [x for x in items if x["_check"] != "通过"]
    print(f"items={len(items)} veto={sum(1 for x in items if x['level']=='否决')} "
          f"qa={len(data.get('qa_pool', []))} citation_fail={len(bad)}")
    for x in bad:
        print(f"  [X] {x['id']} {x['source']} -> {x['_check']}")
    for p in data["pre_judgments"]:
        if p["_check"] not in ("通过", "全文检索"):
            print(f"  [X] 前置判断 {p['key']} -> {p['_check']}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
