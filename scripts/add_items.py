#!/usr/bin/env python3
"""Append a small batch to checklist.json and check its citations immediately.

Use this after every chapter instead of editing checklist.json by hand. Writing
as you go means a timeout never loses more than the chapter being read.

  python3 add_items.py --checklist $W/checklist.json --lines <lines.jsonl[,..]> <<'EOF'
  {
    "project": {"name": "...", "tender_no": "...", "source_file": "..."},
    "pre_judgments": [{"key": "明标/暗标", "value": "...", "quote": "...", "source": "p19:L23"}],
    "items": [
      {"cat": "X", "title": "...", "level": "否决", "quote": "原文 … 原文", "source": "p64:L5~L9",
       "action": "...", "evidence": "", "position": "", "note": ""}
    ],
    "qa_pool": [{"issue": "...", "source": "p7:L8；p14:L27", "decision": "建议……", "rule": ""}]
  }
  EOF

Every key is optional; send only what this batch has. Missing ids are numbered
automatically per category (X-01, X-02 ...; D-01 ... for qa_pool). Items whose
quote is not found at the cited place are NOT added -- they are printed so you
can fix and resend them. Prints the running totals after each batch.

Correcting an item already written (later reading showed it was wrong):
  {"update": [{"id": "R-12", "note": "corrected text", "level": "必须"}],
   "remove": [{"id": "R-15", "reason": "与 R-09 重复"}]}
Updates replace only the fields given; a changed quote/source is re-checked.
Removed items are kept under "removed" with the reason, never silently lost.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_checklist import Index  # noqa: E402

CATS = "FQRSXT"
LEVELS = ("否决", "得分", "必须", "提示")
ITEM_DEFAULTS = {"score": "", "action": "", "evidence": "", "position": "", "status": "待响应", "note": ""}


def next_id(existing, prefix):
    n = [int(x["id"].split("-")[1]) for x in existing if x.get("id", "").startswith(prefix + "-")
         and x["id"].split("-")[1].isdigit()]
    return f"{prefix}-{max(n, default=0) + 1:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--checklist", required=True)
    ap.add_argument("--lines", required=True)
    ap.add_argument("batch", nargs="?", help="batch JSON file; omit to read from stdin")
    a = ap.parse_args()

    raw = Path(a.batch).read_text(encoding="utf-8") if a.batch else sys.stdin.read()
    try:
        batch = json.loads(raw)
    except json.JSONDecodeError as e:
        sys.exit(f"[X] 批次不是合法 JSON：{e}")

    p = Path(a.checklist)
    c = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    c.setdefault("project", {})
    c.setdefault("pre_judgments", [])
    c.setdefault("items", [])
    c.setdefault("qa_pool", [])
    idx = Index(a.lines)

    c["project"].update(batch.get("project", {}))
    for j in batch.get("pre_judgments", []):
        c["pre_judgments"] = [x for x in c["pre_judgments"] if x.get("key") != j.get("key")] + [j]

    added, rejected = [], []
    ids = {x["id"] for x in c["items"]}
    for x in batch.get("items", []):
        problems = []
        if x.get("cat") not in list(CATS):
            problems.append(f"cat 必须是 {'/'.join(CATS)} 之一")
        if x.get("level") not in LEVELS:
            problems.append(f"level 必须是 {'/'.join(LEVELS)} 之一")
        if not x.get("title") or not x.get("quote") or not x.get("source"):
            problems.append("title、quote、source 都不能为空")
        if not problems:
            res = idx.check(x["quote"], x["source"])
            if res != "通过":
                problems.append(f"出处校验：{res}")
        if x.get("id") in ids:
            problems.append(f"编号 {x['id']} 已存在")
        if problems:
            rejected.append((x.get("title", "?"), x.get("source", "?"), "；".join(problems)))
            continue
        item = {**ITEM_DEFAULTS, **x}
        item.setdefault("id", next_id(c["items"], x["cat"]))
        if not x.get("id"):
            item["id"] = next_id(c["items"], x["cat"])
        c["items"].append(item)
        ids.add(item["id"])
        added.append(item["id"])

    for q in batch.get("qa_pool", []):
        q = {"status": "待决", "decision": "", "rule": "", **q}
        if not q.get("id"):
            q["id"] = next_id(c["qa_pool"], "D")
        c["qa_pool"] = [y for y in c["qa_pool"] if y["id"] != q["id"]] + [q]
        added.append(q["id"])

    by_id = {x["id"]: x for x in c["items"]}
    changed = []
    for u in batch.get("update", []):
        x = by_id.get(u.get("id"))
        if not x:
            rejected.append((u.get("id", "?"), "-", "要修改的编号不存在"))
            continue
        new = {**x, **{k: v for k, v in u.items() if k != "id"}}
        if new["level"] not in LEVELS or new["cat"] not in list(CATS):
            rejected.append((x["id"], x["source"], "level 或 cat 不合法"))
            continue
        if (new["quote"], new["source"]) != (x["quote"], x["source"]):
            res = idx.check(new["quote"], new["source"])
            if res != "通过":
                rejected.append((x["id"], new["source"], f"出处校验：{res}"))
                continue
        x.update(new)
        changed.append(x["id"])
    for r in batch.get("remove", []):
        x = by_id.get(r.get("id"))
        if not x or not r.get("reason"):
            rejected.append((r.get("id", "?"), "-", "编号不存在，或没写删除理由"))
            continue
        c["items"].remove(x)
        c.setdefault("removed", []).append({**x, "removed_reason": r["reason"]})
        changed.append(f"-{x['id']}")

    p.write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    I = c["items"]
    print(f"[ok] 本批写入 {len(added)} 条：{' '.join(added) if added else '-'}")
    if changed:
        print(f"     修改/删除：{' '.join(changed)}")
    print(f"     累计：条目 {len(I)}（否决 {sum(x['level'] == '否决' for x in I)}），"
          f"答疑 {len(c['qa_pool'])}，前置判断 {len(c['pre_judgments'])}/3")
    if rejected:
        print(f"[!] 有 {len(rejected)} 条未写入，修正后重新发送这几条：")
        for t, s, why in rejected:
            print(f"    - {t[:30]}（{s}）：{why}")
        sys.exit(2)


if __name__ == "__main__":
    main()
