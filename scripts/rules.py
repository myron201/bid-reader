#!/usr/bin/env python3
"""Rule library manager: the only sanctioned way to change the rule library.

Source of truth is knowledge/rules.json. knowledge/答疑处理规则.md is generated
from it -- never edit the Markdown by hand. Every change appends one line to
knowledge/history/changelog.jsonl and saves a full snapshot first, so any
change can be reverted.

Lifecycle:  propose -> (accept | reject)      proposal  -> rule / rejected
            retire                            rule      -> 停用 (kept, not applied)
            revert <change-no>                restore the snapshot taken before that change

Usage:
  rules.py list [--all]
  rules.py propose --scene S --handling H --source SRC [--extends R-xx]
  rules.py accept P-xx [--as-rule]          # new rule R-yy, or merged into --extends target
  rules.py reject P-xx --reason TEXT
  rules.py retire R-xx --reason TEXT
  rules.py validate R-xx --sample S5        # record that a rule was applied soundly on a sample
  rules.py history
  rules.py revert N                         # N = change number shown by `history`
  rules.py render                           # regenerate the Markdown
  rules.py check                            # fail if Markdown is out of sync or a rule leaks project data
"""
import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

KDIR = Path(__file__).resolve().parent.parent / "knowledge"
DB = KDIR / "rules.json"
MD = KDIR / "答疑处理规则.md"
HIST = KDIR / "history"
LOG = HIST / "changelog.jsonl"

# Rules describe how to judge, never a project's facts. These patterns catch
# the usual leaks: money, exact dates, tender numbers, absolute paths.
LEAK_PATTERNS = [
    (r"\d+(\.\d+)?\s*(万元|元|亿元)", "金额"),
    (r"20\d\d\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日", "具体日期"),
    (r"[A-Z]{2,}[-_]?\d{6,}", "招标编号"),
    (r"/Users/|C:\\\\", "本机路径"),
]

HEADER = """# 答疑处理规则库

> 本文件由 `scripts/rules.py render` 从 `rules.json` 自动生成，**不要手工修改**。
> 修改规则只能用 `rules.py`（propose / accept / reject / retire / revert），每次修改都有记录、可回退。
>
> 招标文件经常前后矛盾、引用错误、内容缺失。系统遇到这类问题时按下面的顺序处理。
> 规则只记录“怎么判”，不记录任何项目的具体数字、章节号、单位名称。
> 判据：**把项目名去掉，这条还成立吗？** 成立才能进规则库。

## 处理顺序

1. **招标文件自己的优先规定**：先找“以……为准”“不一致时执行……”这类原话，有就照办。备注必须写“招标文件自身优先规定：有（出处）”。
2. **规则库**：招标文件没有规定，才查本库，只套用状态为“生效”的规则。备注写“招标文件自身优先规定：无；按规则 R-xx”。
3. **答疑池**：规则库也没有的，进答疑池等人裁决；必要时建议在提问截止前书面澄清。遇到与某条“提案”相符的情况，也进答疑池，并注明“建议按提案 P-xx”。
4. **澄清/补遗**：招标人发出的澄清、修改、答疑文件，优先级高于原文。被修改的条目以澄清为准，主出处写澄清文件，备注写“已被 A1 第 X 条修改”，原文出处保留在后面。收到新的澄清文件后，整份清单重新生成。

## 状态说明

| 状态 | 含义 |
|---|---|
| 生效 | 编制员已确认，可以自动套用 |
| 提案 | 系统根据样本提出，**编制员确认前不得自动套用** |
| 不采纳 | 编制员否决的提案，保留记录，不得套用 |
| 停用 | 曾经生效、后被证明有问题，保留记录，不再套用 |

“验证情况”记录规则在哪些样本上套用合理。至少两个不同项目，才算“已验证”。
"""

FOOTER = """
## 新规则怎么进来

1. 编制员在答疑池里写下裁决（`rulings.py export` 生成待裁决表，填好后 `rulings.py import` 写回清单）。
2. 系统对每条裁决判断：把项目名去掉，这条还成立吗？成立的，用 `rules.py propose` 提出提案。
3. 编制员确认后 `rules.py accept`，状态变为“生效”；不同意的 `rules.py reject`，保留记录。
4. 规则被证明有问题时 `rules.py retire` 改为“停用”，不删除；改错了用 `rules.py revert` 回退到改动前。
5. 每次改动都记在 `history/changelog.jsonl`，改动前的完整规则库存在 `history/` 里。
"""


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def today():
    return dt.date.today().isoformat()


def load():
    return json.loads(DB.read_text(encoding="utf-8"))


def save(db):
    DB.write_text(json.dumps(db, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def history():
    if not LOG.exists():
        return []
    return [json.loads(l) for l in LOG.read_text(encoding="utf-8").splitlines() if l.strip()]


def commit(db, action, target, detail):
    """Snapshot the current file, then save the new state and log the change."""
    HIST.mkdir(exist_ok=True)
    n = len(history()) + 1
    snap = HIST / f"{n:04d}-before.json"
    shutil.copy(DB, snap)
    save(db)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"no": n, "time": now(), "action": action, "target": target,
                            "detail": detail, "snapshot": snap.name}, ensure_ascii=False) + "\n")
    render(db)
    print(f"[ok] 改动 #{n}：{action} {target}（可用 rules.py revert {n} 回退）")


def leaks(text):
    return [name for pat, name in LEAK_PATTERNS if re.search(pat, text)]


def next_id(db, prefix):
    # IDs are never reused: a proposal merged into a rule (扩展（P-04）) or
    # rolled back still owns its number, so scan every text field and the
    # change log, not just the live entries.
    blob = json.dumps(db, ensure_ascii=False) + "".join(json.dumps(h, ensure_ascii=False) for h in history())
    used = [int(n) for n in re.findall(re.escape(prefix) + r"(\d+)", blob)]
    return f"{prefix}{max(used, default=0) + 1:02d}"


def find(db, rid):
    for k in ("rules", "proposals", "rejected"):
        for x in db[k]:
            if x["id"] == rid:
                return k, x
    sys.exit(f"[X] 找不到 {rid}")


def cell(s):
    return str(s).replace("|", "／").replace("\n", " ")


def render(db=None):
    db = db or load()
    L = [HEADER, "## 规则", "", "| 编号 | 场景 | 处理方式 | 来源 | 状态 | 验证情况 |", "|---|---|---|---|---|---|"]
    for r in db["rules"]:
        v = r.get("validated_on", "")
        if isinstance(v, list):
            v = "、".join(v) + (" → 已验证" if len(v) >= 2 else "")
        L.append(f"| {r['id']} | {cell(r['scene'])} | {cell(r['handling'])} | {cell(r['source'])} | "
                 f"{r['status']} | {cell(v)} |")
    L += ["", "## 规则提案（待编制员确认，确认前不得自动套用）", ""]
    if db["proposals"]:
        L += ["| 编号 | 场景 | 建议处理 | 来源 | 扩展的规则 |", "|---|---|---|---|---|"]
        L += [f"| {p['id']} | {cell(p['scene'])} | {cell(p['handling'])} | {cell(p['source'])} | "
              f"{p.get('extends', '')} |" for p in db["proposals"]]
    else:
        L.append("暂无。")
    L += ["", "## 不采纳的提案", "", "| 编号 | 原提案 | 不采纳原因 |", "|---|---|---|"]
    L += [f"| {x['id']} | {cell(x['scene'])} | {cell(x['reason'])} |" for x in db["rejected"]]
    MD.write_text("\n".join(L) + "\n" + FOOTER, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list"); s.add_argument("--all", action="store_true")
    s = sub.add_parser("propose")
    s.add_argument("--scene", required=True); s.add_argument("--handling", required=True)
    s.add_argument("--source", required=True); s.add_argument("--extends", default="")
    s = sub.add_parser("accept"); s.add_argument("pid")
    s = sub.add_parser("reject"); s.add_argument("pid"); s.add_argument("--reason", required=True)
    s = sub.add_parser("retire"); s.add_argument("rid"); s.add_argument("--reason", required=True)
    s = sub.add_parser("validate"); s.add_argument("rid"); s.add_argument("--sample", required=True)
    sub.add_parser("history")
    s = sub.add_parser("revert"); s.add_argument("no", type=int)
    sub.add_parser("render")
    sub.add_parser("check")
    a = ap.parse_args()
    db = load()

    if a.cmd == "list":
        for r in db["rules"]:
            if a.all or r["status"] == "生效":
                print(f"{r['id']} [{r['status']}] {r['scene'][:60]}")
        for p in db["proposals"]:
            print(f"{p['id']} [提案] {p['scene'][:60]}")
        if a.all:
            for x in db["rejected"]:
                print(f"{x['id']} [不采纳] {x['scene'][:60]}")

    elif a.cmd == "propose":
        bad = leaks(a.scene + a.handling)
        if bad:
            sys.exit(f"[X] 提案含项目数据（{'、'.join(bad)}），规则只能写“怎么判”。请去掉后重试")
        if a.extends:
            find(db, a.extends)
        pid = next_id(db, "P-")
        db["proposals"].append({"id": pid, "scene": a.scene, "handling": a.handling,
                                "source": a.source, "extends": a.extends, "proposed": today()})
        commit(db, "propose", pid, a.scene[:40])

    elif a.cmd == "accept":
        kind, p = find(db, a.pid)
        if kind != "proposals":
            sys.exit(f"[X] {a.pid} 不是待确认的提案")
        db["proposals"].remove(p)
        if p.get("extends"):
            _, r = find(db, p["extends"])
            r["scene"] += f"；扩展：{p['scene']}"
            r["handling"] += f"；扩展情形：{p['handling']}"
            r["source"] += f"；扩展（{a.pid}）编制员确认 {today()}"
            target = r["id"]
        else:
            rid = next_id(db, "R-")
            db["rules"].append({"id": rid, "scene": p["scene"], "handling": p["handling"],
                                "source": f"编制员确认 {a.pid}，{p['source']}，{today()}",
                                "status": "生效", "validated_on": []})
            target = rid
        commit(db, "accept", f"{a.pid}->{target}", p["scene"][:40])

    elif a.cmd == "reject":
        kind, p = find(db, a.pid)
        if kind != "proposals":
            sys.exit(f"[X] {a.pid} 不是待确认的提案")
        db["proposals"].remove(p)
        db["rejected"].append({"id": a.pid, "scene": p["scene"], "reason": a.reason})
        commit(db, "reject", a.pid, a.reason[:40])

    elif a.cmd == "retire":
        kind, r = find(db, a.rid)
        if kind != "rules":
            sys.exit(f"[X] {a.rid} 不是规则")
        r["status"] = "停用"
        r["source"] += f"；{today()} 停用：{a.reason}"
        commit(db, "retire", a.rid, a.reason[:40])

    elif a.cmd == "validate":
        kind, r = find(db, a.rid)
        v = r.get("validated_on")
        if not isinstance(v, list):
            v = [x for x in re.findall(r"\b[SH]\d+\b", str(v or ""))]
        if a.sample not in v:
            v.append(a.sample)
        r["validated_on"] = v
        commit(db, "validate", a.rid, a.sample)

    elif a.cmd == "history":
        for h in history():
            print(f"#{h['no']} {h['time']} {h['action']} {h['target']}  {h['detail']}")

    elif a.cmd == "revert":
        h = next((x for x in history() if x["no"] == a.no), None)
        if not h:
            sys.exit(f"[X] 没有改动 #{a.no}")
        old = json.loads((HIST / h["snapshot"]).read_text(encoding="utf-8"))
        commit(old, "revert", f"#{a.no}", f"回退到改动 #{a.no} 之前（{h['action']} {h['target']}）")

    elif a.cmd == "render":
        render(db)
        print("[ok] 已重新生成", MD.name)

    elif a.cmd == "check":
        problems = []
        for k in ("rules", "proposals"):
            for x in db[k]:
                bad = leaks(x["scene"] + x["handling"])
                if bad:
                    problems.append(f"{x['id']} 含项目数据：{'、'.join(bad)}")
        tmp = MD.read_text(encoding="utf-8") if MD.exists() else ""
        render(db)
        if MD.read_text(encoding="utf-8") != tmp:
            problems.append("Markdown 曾被手工修改或未同步，已按 rules.json 重新生成")
        print("\n".join(problems) if problems else "[ok] 规则库一致，无项目数据")
        sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
