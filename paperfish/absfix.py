"""把 PDF 首页里那段摘要抽出来，补进 papers.abstract。

原来的问题不在切片粒度。chunks 按段落切得够细，59328 条也都进了 FTS。
真正缺的是「规范摘要」这一层：859 篇里只有 314 篇有 OpenAlex 给的 abstract，
其余 545 篇只能拿 page=1 的首页切片顶替，而首页前面压着期刊名、版权行、
作者单位，抽出来的一段常常不是摘要。

这个脚本按 Abstract 标记定位，切到 Keywords 或 Introduction 之前收尾，
清洗页眉页脚，写回 papers.abstract。只覆盖空值，不动已有的。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import List, Optional

from . import config

# 摘要起点。中文期刊写「摘要」，英文常见 Abstract，双栏排版常被拆成 A B S T R A C T
START = re.compile(r"(?:A\s?B\s?S\s?T\s?R\s?A\s?C\s?T|Abstract|ABSTRACT|摘\s?要)")
# 摘要终点
END = re.compile(
    r"(?:Key\s?words?|KEYWORDS|Keywords|关键词|索引词|"
    r"1\s*\.\s*Introduction|INTRODUCTION|Introduction|引言|前言|"
    r"Received|Accepted|Revised)\b"
)
# 页眉页脚：期刊名、卷期、页码、版权、doi、投稿日期
JUNK = re.compile(
    r"(available online|journal homepage|www\.|https?://|\bdoi\b|doi:|©|copyright|"
    r"published by|contents lists|volume\s?\d|issn|elsevier|springer|wiley|mdpi|"
    r"frontiers|taylor\s?&\s?francis|all rights reserved|open access|this is an open access|"
    r"received\s?\d|accepted\s?\d|correspondence|e-?mail|tel\.|fax)",
    re.I,
)
ORG = re.compile(
    r"(univers|institut|department|faculty|laborator|college|school of|academy|"
    r"大学|学院|研究所|研究院|重点实验室|通讯作者)",
    re.I,
)


def _flat(s: str) -> str:
    return " ".join(str(s or "").split())


def _first_pages(conn: sqlite3.Connection, pid: int, pages: int = 2) -> str:
    rows = conn.execute(
        "SELECT page, section, text FROM chunks WHERE paper_id=? AND page<=? "
        "ORDER BY page, id",
        (pid, pages),
    ).fetchall()
    lines = []
    for r in rows:
        t = _flat(r["text"] if "text" in r.keys() else r[2])
        if t:
            lines.append(t)
    return " ".join(lines)


def _clean_body(text: str) -> str:
    """按句子删掉页眉、单位、版权那一类行，剩下的才算正文。"""
    parts = re.split(r"(?<=[.;|])\s+", text)
    keep = []
    for p in parts:
        if JUNK.search(p) and len(p) < 220:
            continue
        if ORG.search(p) and len(p) < 260:
            continue
        keep.append(p)
    return " ".join(keep).strip()


def extract(conn: sqlite3.Connection, pid: int, title: str) -> Optional[str]:
    raw = _first_pages(conn, pid, 2)
    if len(raw) < 200:
        return None
    m = START.search(raw)
    if not m or m.start() > len(raw) * 0.85:
        return None
    body = raw[m.end():].lstrip(" :：.．—-\u2014")
    e = END.search(body)
    if e and e.start() > 60:
        body = body[: e.start()]
    body = _clean_body(body)
    # 太短多半只切到一句标题，太长说明没截住终点
    if len(body) > 1800:
        # 没截住终点时按句子边界收尾，别把 Introduction 带进来
        cut = max(body.rfind(". ", 0, 1800), body.rfind("。", 0, 1800))
        body = body[: cut + 1] if cut > 400 else body[:1800]
    if not (200 <= len(body) <= 2400):
        return None
    if len(re.findall(r"[.。!?！？]", body)) < 3:
        return None
    # 与标题高度重合说明抓到的还是标题行
    nt = re.sub(r"[^a-z0-9\u4e00-\u9fa5]", "", (title or "").lower())
    nb = re.sub(r"[^a-z0-9\u4e00-\u9fa5]", "", body.lower())
    if nt and len(nt) > 25 and nb.startswith(nt[:40]):
        return None
    return body[:2600]


def run(conn: sqlite3.Connection, dry: bool = False, limit: int = 0) -> dict:
    rows = conn.execute(
        "SELECT id, title FROM papers WHERE LENGTH(TRIM(COALESCE(abstract,'')))<1 "
        "ORDER BY id"
    ).fetchall()
    if limit:
        rows = rows[:limit]
    stats = {"candidates": len(rows), "filled": 0, "skipped": 0}
    samples = []
    updates = []
    for r in rows:
        pid, title = (r["id"], r["title"]) if "id" in r.keys() else (r[0], r[1])
        body = extract(conn, pid, title)
        if not body:
            stats["skipped"] += 1
            continue
        stats["filled"] += 1
        updates.append((body, pid))
        if len(samples) < 12:
            samples.append({"id": pid, "title": title, "len": len(body), "text": body[:220]})
    if not dry and updates:
        conn.executemany("UPDATE papers SET abstract=? WHERE id=?", updates)
        conn.commit()
    stats["samples"] = samples
    return stats


def backup(conn: sqlite3.Connection, path: Path) -> int:
    rows = conn.execute("SELECT id, abstract FROM papers").fetchall()
    out = [{"id": (r["id"] if "id" in r.keys() else r[0]),
            "abstract": (r["abstract"] if "abstract" in r.keys() else r[1])} for r in rows]
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return len(out)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="从 PDF 首页抽取摘要，补进 papers.abstract")
    ap.add_argument("--dry-run", action="store_true", help="只统计与抽样，不写库")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇，调试用")
    ap.add_argument("--backup", default="", help="写库前把 abstract 列备份到这个 json")
    args = ap.parse_args(argv)

    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    if args.backup and not args.dry_run:
        n = backup(conn, Path(args.backup))
        print(f"备份 {n} 条 abstract 到 {args.backup}")
    stats = run(conn, dry=args.dry_run, limit=args.limit)
    print(f"候选 {stats['candidates']} 篇，抽出 {stats['filled']} 篇，跳过 {stats['skipped']} 篇"
          + ("（dry-run 未写库）" if args.dry_run else ""))
    for s in stats["samples"]:
        print(f"  P{s['id']} {str(s['title'])[:46]} | {s['len']}字 | {s['text'][:150]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
