#!/usr/bin/env python3
"""Rulings round-trip: pending questions -> one sheet for the editor -> back into the checklist.

  rulings.py export --checklist checklist.json --out 待裁决.xlsx
      Collects every qa_pool entry still waiting for a person (待决 / 规则建议 /
      待确认) plus every item marked 待核, into one sheet with a yellow
      "你的裁决" column. The summary sheet states the counts, so nothing pending
      can hide inside a long checklist.

  rulings.py import --checklist checklist.json --sheet 待裁决.xlsx
      Writes each filled ruling back: the question becomes 已决 with the ruling
      text; 待核 items become 待响应 with the ruling in the note. Rows left blank
      stay pending. A backup of the checklist is written first.
      Then prints, for every ruling, whether it looks project-specific or
      general, so general ones can be proposed with rules.py propose.

Ruling shortcuts: "同意" / "按建议" = accept the system suggestion as written.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

PENDING_QA = ("待决", "规则建议", "待确认")
AGREE = re.compile(r"^\s*(同意|按建议|按系统建议|可以|对|是)[。！!.\s]*$")
# A ruling that names concrete numbers, dates or this project's documents is
# usually a project fact; one phrased as "when X, do Y" is a rule candidate.
SPECIFIC = re.compile(r"\d|本项目|这个项目|该项目|[第]\S{1,3}[章条页]")

HEAD = ["类型", "编号", "问题", "系统建议", "原文出处", "你的裁决（填“同意”或写出你的决定）"]


def export(a):
    c = json.load(open(a.checklist, encoding="utf-8"))
    rows = []
    for q in c.get("qa_pool", []):
        if q.get("status", "待决") in PENDING_QA:
            rows.append(["答疑", q["id"], q["issue"], q.get("decision", ""), q.get("source", ""), ""])
    for x in c.get("items", []):
        if x.get("status") == "待核":
            rows.append(["待核", x["id"], f"{x['title']}（{x.get('level', '')}）",
                         x.get("note", "") or x.get("action", ""), x.get("source", ""), ""])
    wb = Workbook()
    s = wb.active
    s.title = "说明"
    pj = c.get("project", {})
    for r in [["项目", pj.get("name", "")],
              ["待裁决答疑", sum(1 for r in rows if r[0] == "答疑")],
              ["待核条目", sum(1 for r in rows if r[0] == "待核")],
              ["填法", "在“待裁决”表的黄色列填写：同意系统建议就写“同意”；不同意就写出你的决定和理由。留空的保持待决。"],
              ["填完后", "保存文件，告诉智能体“填好了”。"]]:
        s.append(r)
    s.column_dimensions["A"].width = 14
    s.column_dimensions["B"].width = 90
    ws = wb.create_sheet("待裁决")
    ws.append(HEAD)
    for r in rows:
        ws.append(r)
    for cl in ws[1]:
        cl.font = Font(bold=True, color="FFFFFF")
        cl.fill = PatternFill("solid", fgColor="1F3864")
    for col, w in zip("ABCDEF", [7, 7, 55, 55, 24, 40]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows():
        for cl in row:
            cl.alignment = Alignment(wrap_text=True, vertical="top")
    for row in ws.iter_rows(min_row=2):
        row[5].fill = PatternFill("solid", fgColor="FFF2CC")
    ws.freeze_panes = "A2"
    wb.save(a.out)
    print(f"[ok] 待裁决 {len(rows)} 条 -> {a.out}")


def imp(a):
    c = json.load(open(a.checklist, encoding="utf-8"))
    ws = load_workbook(a.sheet, data_only=True)["待裁决"]
    qa = {q["id"]: q for q in c.get("qa_pool", [])}
    it = {x["id"]: x for x in c.get("items", [])}
    bak = Path(a.checklist).with_suffix(".before-rulings.json")
    shutil.copy(a.checklist, bak)
    done, left, candidates = 0, 0, []
    for kind, rid, issue, suggest, src, ruling in ws.iter_rows(min_row=2, max_col=6, values_only=True):
        ruling = (ruling or "").strip()
        if not ruling:
            left += 1
            continue
        text = suggest if AGREE.match(ruling) else ruling
        label = "编制员裁决：" + ("同意系统建议。" + (suggest or "") if AGREE.match(ruling) else ruling)
        if kind == "答疑" and rid in qa:
            qa[rid]["status"] = "已决"
            qa[rid]["decision"] = label
        elif kind == "待核" and rid in it:
            it[rid]["status"] = "待响应"
            it[rid]["note"] = (it[rid].get("note", "") + "；" + label).strip("；")
        else:
            print(f"[!] {kind} {rid} 在清单里找不到，跳过")
            continue
        done += 1
        if not AGREE.match(ruling):
            candidates.append((rid, issue, ruling, "项目事实" if SPECIFIC.search(ruling) else "可能是通用规则"))
    json.dump(c, open(a.checklist, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[ok] 写回 {done} 条，仍待裁决 {left} 条；原清单备份 {bak.name}")
    if candidates:
        print("\n以下裁决不是简单“同意”，请逐条判断：把项目名去掉还成立吗？成立的用 rules.py propose 提为规则：")
        for rid, issue, ruling, guess in candidates:
            print(f"  {rid} [{guess}] {str(issue)[:40]} -> {ruling[:60]}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("export"); s.add_argument("--checklist", required=True); s.add_argument("--out", required=True)
    s = sub.add_parser("import"); s.add_argument("--checklist", required=True); s.add_argument("--sheet", required=True)
    a = ap.parse_args()
    export(a) if a.cmd == "export" else imp(a)


if __name__ == "__main__":
    main()
