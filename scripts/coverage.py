#!/usr/bin/env python3
"""Keyword coverage gate: every strong-consequence phrase in the tender must be
either covered by a checklist item or explicitly excluded with a reason.

Why: a reader (human or model) skims; consequence words such as 否决/无效/
不予认可 are where vetoes hide. Scanning is done on whole-page joined text so a
keyword split across two lines (e.g. "投标保证金无 / 效") is still found.

Usage:
  # 1) list hits, to read while extracting
  python3 coverage.py hits --lines <lines.jsonl>[,<lines2.jsonl>...] --out hits.tsv
  # 2) gate: check a checklist against the hits
  python3 coverage.py check --lines ... --checklist checklist.json [--exclusions excl.json]

A hit is covered when its line range overlaps (±3 lines) any item source, or
any qa_pool source. Exclusions file: [{"loc":"p20:L5","reason":"..."}].
Exit 1 if any strong hit is uncovered.
"""
import argparse
import json
import re
import sys

STRONG = ["否决", "废标", "无效", "拒收", "不予受理", "不予认可", "不予接受", "不予认定",
          "视为放弃", "视为撤销", "视为自动放弃", "视为无效", "视为不满足", "视为未响应",
          "取消中标", "取消其中标", "不得参加", "不得参与", "不予退还", "实质性", "★", "▲",
          # seen in real tenders as bid-level consequences without the word 否决
          "作废", "评审不通过", "不予通过", "不予评审", "投标失效"]
# Strong obligations without a veto word: a missed 必须/不得 clause is how
# "must" items used to slip through with no machine backstop. Reported as
# their own tier; enforced when --enforce-must is passed (the SKILL workflow
# runs it that way, exclusions with reasons allowed).
MUST = ["必须", "不得", "应当", "须提供", "应提供", "须具有", "须具备", "不允许", "严禁"]
# Score-level consequences: reported for reading, not enforced by the gate.
SOFT = ["视为", "为准", "不得分", "不计分", "得0分", "得 0 分", "扣分"]


def load(paths):
    lines = []
    for p in paths.split(","):
        lines += [json.loads(l) for l in open(p, encoding="utf-8")]
    return [x for x in lines if x.get("kind") != "header"]


def page_key(loc):
    m = re.match(r"^(?:(\w+)/)?(p\d+|P|T)", loc)
    pre = (m.group(1) or "") if m else ""
    if m and m.group(2).startswith("p"):
        return pre + m.group(2)
    return pre + "doc"  # DOCX: treat whole file as one stream


def scan(lines, words):
    """Return [(word, loc_start, loc_end, snippet)] over page-joined text."""
    groups = {}
    for i, x in enumerate(lines):
        groups.setdefault(page_key(x["loc"]), []).append(i)
    hits = []
    for idxs in groups.values():
        buf, owner = "", []
        for i in idxs:
            t = re.sub(r"\s", "", lines[i]["text"])
            buf += t
            owner += [i] * len(t)
        for w in words:
            for m in re.finditer(re.escape(w), buf):
                a, b = owner[m.start()], owner[m.end() - 1]
                s = buf[max(0, m.start() - 30): m.end() + 30]
                hits.append((w, a, b, s))
    hits.sort(key=lambda h: h[1])
    # merge hits on the same line span
    out, seen = [], set()
    for h in hits:
        k = (h[1], h[2])
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out


def spans(source, pos):
    res = []
    for part in re.split(r"[；;]", source or ""):
        part = part.strip()
        m = re.match(r"^((?:[A-Za-z]+\d*/)?)(p\d+:L\d+|P\d+|T\d+\.R\d+)(?:~(.+))?$", part)
        if not m:
            continue
        pre, a, b = m.group(1), m.group(2), m.group(3)
        if b and re.match(r"^L\d+$", b):
            b = a.split(":")[0] + ":" + b
        if b and pre and not b.startswith(pre):
            b = pre + b
        a = pre + a
        b = b or a
        if a in pos and b in pos:
            res.append((pos[a], pos[b]))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["hits", "check"])
    ap.add_argument("--lines", required=True)
    ap.add_argument("--checklist")
    ap.add_argument("--exclusions")
    ap.add_argument("--out")
    ap.add_argument("--enforce-must", action="store_true",
                    help="also gate MUST-tier hits (必须/不得/应当...): each must be "
                         "covered by an item/qa_pool source or excluded with a reason")
    a = ap.parse_args()
    lines = load(a.lines)
    pos = {x["loc"]: i for i, x in enumerate(lines)}

    strong = scan(lines, STRONG)
    if a.mode == "hits":
        must = scan(lines, MUST)
        soft = scan(lines, SOFT)
        rows = [("强", *h) for h in strong] + [("必须", *h) for h in must] + [("弱", *h) for h in soft]
        rows.sort(key=lambda r: r[2])
        with open(a.out, "w", encoding="utf-8") as f:
            f.write("级别\t关键词\t出处\t上下文\n")
            for lv, w, i, j, s in rows:
                loc = lines[i]["loc"] + ("" if i == j else "~" + lines[j]["loc"])
                f.write(f"{lv}\t{w}\t{loc}\t{s}\n")
        # Where the strong hits cluster tells a reader what to read first.
        from collections import Counter
        dens = Counter(re.sub(r":L\d+$", "", lines[i]["loc"]) for _, i, _, _ in strong)
        top = ", ".join(f"{pg}({n})" for pg, n in sorted(dens.items(), key=lambda kv: -kv[1])[:8])
        print(f"strong={len(strong)} must={len(must)} soft={len(rows) - len(strong) - len(must)} -> {a.out}")
        print(f"强命中最密集的页（先读这些）：{top}")
        print("覆盖门槛检查强命中；「必须」级命中用 check --enforce-must 一并把关；弱命中只作参考。")
        return

    d = json.load(open(a.checklist, encoding="utf-8"))
    cov = []
    for x in d.get("items", []) + d.get("qa_pool", []):
        cov += spans(x.get("source", ""), pos)
    excl = {}
    if a.exclusions:
        for e in json.load(open(a.exclusions, encoding="utf-8")):
            excl[e["loc"]] = e["reason"]
    # A veto-word hit may not be excluded as "not applicable to this project":
    # conditional vetoes (joint-venture records, special equipment, branch
    # bids...) must stay in the checklist marked 仅在……时适用, because whether
    # the condition applies is the bidder's call, not the reader's.
    VETO = ("否决", "废标", "无效", "拒收", "不予受理", "不予认可", "取消")
    # Only reject reasons that claim non-applicability of the clause itself.
    # "评标程序：……不涉及投标人义务" states where the consequence falls, which is
    # a valid exclusion, so the phrase must be anchored to the whole reason.
    NA_RE = re.compile(r"(本项目|该项目|此项)?(不适用|用不上|不涉及本|无关本项目|本项目没有|不适用于本)")
    # A veto word used inside a form/table name (无效投标情况说明表) or a document
    # list is a label, not a clause imposing a consequence on the bid.
    LABEL_RE = re.compile(r"(无效投标|否决投标|废标)(情况)?(说明|情况)?(表|单|书|清单|报告)")
    bad_excl = []
    for w, i, j, s in strong:
        loc = lines[i]["loc"]
        if loc in excl and w in VETO and NA_RE.search(excl[loc]) and not LABEL_RE.search(s):
            bad_excl.append((w, loc, excl.pop(loc)))
    bad = []
    for w, i, j, s in strong:
        if any(i - 3 <= cb and ca - 3 <= j for ca, cb in cov):
            continue
        if lines[i]["loc"] in excl:
            continue
        bad.append((w, lines[i]["loc"], s))
    print(f"strong_hits={len(strong)} covered={len(strong) - len(bad) - sum(1 for w,i,j,s in strong if lines[i]['loc'] in excl)} "
          f"excluded={sum(1 for w,i,j,s in strong if lines[i]['loc'] in excl)} uncovered={len(bad)}")
    for w, loc, s in bad:
        print(f"  [!] {loc}\t{w}\t{s}")
    for w, loc, r in bad_excl:
        print(f"  [排除无效] {loc}\t{w}\t理由“{r[:40]}”：否决类命中不能以“本项目不适用”排除，"
              f"须写成条目并在备注注明“仅在……时适用”")
    bad_must = []
    if a.enforce_must:
        # Same coverage rule as strong hits; exclusions need a reason in the
        # exclusions file (e.g. 合同履约条款/评标程序/格式说明文字).
        for w, i, j, s in scan(lines, MUST):
            if any(i - 3 <= cb and ca - 3 <= j for ca, cb in cov):
                continue
            if lines[i]["loc"] in excl:
                continue
            bad_must.append((w, lines[i]["loc"], s))
        must_total = len(scan(lines, MUST))
        print(f"must_hits={must_total} uncovered={len(bad_must)}")
        for w, loc, s in bad_must:
            print(f"  [必须未覆盖] {loc}\t{w}\t{s}")
    sys.exit(1 if bad or bad_excl or bad_must else 0)


if __name__ == "__main__":
    main()
