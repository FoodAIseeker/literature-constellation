"""把文献海导出成一个 Obsidian vault。

为什么要这一步：Obsidian 真正有用的不是图谱，是「每个节点都有文本侧的反链」。
文献海里引用边、概念、段落都齐了，但都锁在 canvas 里；导出成 Markdown 之后，
`[[P45 …]]` 在 Obsidian 里自动生成反向链接，Dataview 一查就是动态表，
写综述时直接在 vault 里下笔，引用格式仍回文献海取。

用法：
    python3 -m paperfish.export --vault obsidian_vault
    python3 -m paperfish.export --vault ~/文献库 --min-chunk 120 --no-concepts
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List, Optional

from . import config, db

_BAD = re.compile(r'[\\/:*?"<>|#^\[\]]')
_HTML = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_CJK = re.compile(r"[\u4e00-\u9fa5]")
# 段落导出时要跳过的开头：题录、作者单位、摘要标签
_NOISE_HEAD = re.compile(
    r"^(?:\d+\s+[\u4e00-\u9fa5]{2,}|关键词|关键字|Key\s?words?|Abstract|摘\s*要|"
    r"中图分类号|DOI|Received|Accepted|Available online|©|Copyright|基金项目)",
    re.I)


def _clean(s: str, limit: int = 60) -> str:
    s = _HTML.sub("", str(s or ""))
    s = _BAD.sub(" ", s)
    s = _WS.sub(" ", s).strip(" .")
    return (s[:limit].strip() or "untitled")


def _yaml(v) -> str:
    """JSON 字符串同时是合法 YAML 标量，省得处理冒号、引号、反斜杠。"""
    return json.dumps(v, ensure_ascii=False)


def _file_name(pid: int, title: str) -> str:
    return "P%d %s" % (pid, _clean(title))


def _front_matter(pairs: List[tuple]) -> str:
    lines = ["---"]
    for k, v in pairs:
        if isinstance(v, (list, tuple)):
            if not v:
                lines.append("%s: []" % k)
            else:
                lines.append("%s:" % k)
                for x in v:
                    lines.append("  - %s" % _yaml(x))
        elif isinstance(v, bool):
            lines.append("%s: %s" % (k, "true" if v else "false"))
        elif isinstance(v, int):
            lines.append("%s: %d" % (k, v))
        else:
            lines.append("%s: %s" % (k, _yaml(v)))
    lines.append("---")
    return "\n".join(lines)


def _load(conn: sqlite3.Connection, min_chunk: int):
    papers = conn.execute("SELECT id,title,year,venue,doi,ptype,card_json,pdf_path,status FROM papers"
                       " WHERE COALESCE(status,'')!='dup'").fetchall()
    cites_out: Dict[int, List[int]] = {}
    cites_in: Dict[int, List[int]] = {}
    for e in conn.execute("SELECT src_id,dst_id FROM edges WHERE rel='CITES' AND src_type='paper'"):
        cites_out.setdefault(int(e["src_id"]), []).append(int(e["dst_id"]))
        cites_in.setdefault(int(e["dst_id"]), []).append(int(e["src_id"]))
    mentions: Dict[int, List[str]] = {}
    cname = {int(c["id"]): c["name"] for c in conn.execute("SELECT id,name FROM concepts")}
    for m in conn.execute("SELECT src_id,dst_id FROM edges WHERE rel='MENTIONS' AND src_type='paper'"):
        n = cname.get(int(m["dst_id"]))
        if n:
            mentions.setdefault(int(m["src_id"]), []).append(n)
    chunks: Dict[int, List[tuple]] = {}
    for c in conn.execute("SELECT id,paper_id,page,text FROM chunks WHERE length(text)>=?", (min_chunk,)):
        chunks.setdefault(int(c["paper_id"]), []).append((int(c["id"]), int(c["page"] or 0), str(c["text"])))
    deep = {}
    if _has_deep(conn):
        for d in conn.execute("SELECT paper_id,note_json FROM deep_notes"):
            try:
                v = json.loads(d["note_json"] or "{}")
                if isinstance(v, dict):
                    deep[int(d["paper_id"])] = v
            except Exception:
                pass
    return papers, cites_out, cites_in, mentions, chunks, deep


def _has_deep(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1 FROM deep_notes LIMIT 1")
        return True
    except sqlite3.Error:
        return False


def _tags(row) -> List[str]:
    """库里的关键词没有独立列，都在 card_json 的 keywords 里。"""
    try:
        card = json.loads(row["card_json"] or "{}")
        return [str(x) for x in (card.get("keywords") or []) if str(x).strip()]
    except Exception:
        return []


def export_vault(conn: sqlite3.Connection, out: Path, min_chunk: int = 100,
                 with_concepts: bool = True, limit: Optional[int] = None,
                 verbose: bool = True) -> dict:
    papers, cites_out, cites_in, mentions, chunks, deep = _load(conn, min_chunk)
    names = {int(r["id"]): _file_name(int(r["id"]), r["title"] or "") for r in papers}
    pdir = out / "papers"
    cdir = out / "concepts"
    pdir.mkdir(parents=True, exist_ok=True)
    if with_concepts:
        cdir.mkdir(parents=True, exist_ok=True)

    def link(pid: int) -> str:
        return "[[%s]]" % names.get(pid, "P%d" % pid)

    n = 0
    for r in papers:
        pid = int(r["id"])
        if limit and pid > limit:
            continue
        body: List[str] = []
        fm = _front_matter([
            ("pid", pid),
            ("title", _HTML.sub("", r["title"] or "")),
            ("year", int(r["year"] or 0)),
            ("venue", _HTML.sub("", r["venue"] or "")),
            ("type", r["ptype"] or ""),
            ("doi", r["doi"] or ""),
            ("tags", _tags(r)),
            ("concepts", sorted(set(mentions.get(pid, [])))[:40]),
            ("cites", sorted(set(cites_out.get(pid, [])))[:80]),
            ("cited_by", sorted(set(cites_in.get(pid, [])))[:80]),
            ("pdf", r["pdf_path"] or ""),
        ])
        body.append(fm)
        body.append("")
        body.append("# %s" % _HTML.sub("", r["title"] or "untitled"))
        body.append("")
        meta_line = " · ".join(x for x in [_HTML.sub("", r["venue"] or ""), str(r["year"] or ""), r["ptype"] or ""] if x)
        if meta_line:
            body.append("> %s" % meta_line)
            body.append("")
        if r["doi"]:
            body.append("DOI: https://doi.org/%s" % re.sub(r"^https?://(dx\.)?doi\.org/", "", str(r["doi"])))
            body.append("")
        body.append("## 摘要")
        body.append("")
        body.append(_abs_one(conn, pid) or "（库里没有摘要原文）")
        body.append("")
        if pid in deep:
            d = deep[pid]
            body.append("## 深读笔记")
            body.append("")
            for k, label in (("question", "问题"), ("design", "设计"), ("summary", "小结")):
                v = d.get(k)
                if v:
                    body.append("**%s**：%s" % (label, v))
                    body.append("")
        segs = sorted(chunks.get(pid, []), key=lambda x: (x[1], x[0]))
        if segs:
            body.append("## 原文段落")
            body.append("")
            body.append("> 段末 `^p<编号>` 是块锚点，可以 `![[%s#^p%d]]` 只嵌一句。" % (names.get(pid, ""), segs[0][0]))
            body.append("")
            seen = set()
            kept = 0
            for cid, page, text in segs:
                one = _WS.sub(" ", text).strip()
                # PDF 的文字块会把题录、作者单位、关键词、摘要全混在一段里，
                # 这些不是正文，嵌进笔记只会碍眼
                if len(one) < 80 or len(one) > 500:
                    continue
                if _NOISE_HEAD.match(one) or "@" in one or "基金项目" in one or "收稿日期" in one:
                    continue
                key = one[:60]
                if key in seen:
                    continue
                seen.add(key)
                body.append("- p%d ｜ %s ^p%d" % (page, one, cid))
                kept += 1
                if kept >= 40:
                    break
            body.append("")
        out_edges = sorted(set(cites_out.get(pid, [])))
        if out_edges:
            body.append("## 本文引用（%d）" % len(out_edges))
            body.append("")
            for d in out_edges[:80]:
                body.append("- %s" % link(d))
            body.append("")
        in_edges = sorted(set(cites_in.get(pid, [])))
        if in_edges:
            body.append("## 被这些引用（%d）" % len(in_edges))
            body.append("")
            for d in in_edges[:80]:
                body.append("- %s" % link(d))
            body.append("")
        (pdir / (names[pid] + ".md")).write_text("\n".join(body), encoding="utf-8")
        n += 1
        if verbose and n % 200 == 0:
            print("  已写 %d 篇…" % n)

    c = 0
    used_concept_names = set()
    if with_concepts:
        # 只导真被论文用到的概念；库里还有几千个只出现在一张卡片里的散词，导出来全是空页
        crows = conn.execute("SELECT id,name,kind,paper_count,aliases FROM concepts"
                             " WHERE paper_count>=3 ORDER BY paper_count DESC").fetchall()
        for r in crows:
            name = _HTML.sub("", str(r["name"] or "")).strip()
            if not name:
                continue
            fn = _clean(name, 60)
            # Mac 文件系统不区分大小写，Machine learning 和 Machine Learning 会互相覆盖
            if fn.lower() in used_concept_names:
                fn = "%s (%d)" % (fn, int(r["id"]))
            used_concept_names.add(fn.lower())
            members = [int(x["src_id"]) for x in conn.execute(
                "SELECT src_id FROM edges WHERE rel='MENTIONS' AND src_type='paper' AND dst_type='concept' AND dst_id=?",
                (int(r["id"]),))]
            members = [m for m in members if m in names][:120]
            body = [_front_matter([
                ("cid", int(r["id"])),
                ("name", name),
                ("kind", str(r["kind"] or "")),
                ("count", int(r["paper_count"] or 0)),
                ("aliases", [str(x) for x in json.loads(r["aliases"] or "[]")][:20] if _is_list(r["aliases"]) else []),
            ]), "", "# %s" % name, ""]
            body.append("属于 `%s` 类，库内 %d 篇提到。" % (r["kind"] or "?", int(r["paper_count"] or 0)))
            body.append("")
            body.append("## 动态清单（需装 Dataview）")
            body.append("")
            body.append("```dataview")
            body.append('list from "papers" where contains(concepts, %s)' % _yaml(name))
            body.append("```")
            body.append("")
            if members:
                body.append("## 静态清单（%d）" % len(members))
                body.append("")
                for m in members:
                    body.append("- %s" % link(m))
                body.append("")
            (cdir / (fn + ".md")).write_text("\n".join(body), encoding="utf-8")
            c += 1

    (out / "README.md").write_text(_readme(n, c), encoding="utf-8")
    moc = out / "MOC"
    moc.mkdir(exist_ok=True)
    sample = moc / "示例 阅读路径.md"
    if not sample.exists():
        sample.write_text(_moc_template(), encoding="utf-8")
    return {"papers": n, "concepts": c, "vault": str(out)}


def _is_list(raw) -> bool:
    try:
        return isinstance(json.loads(raw or "[]"), list)
    except Exception:
        return False


def _abs_one(conn: sqlite3.Connection, pid: int) -> str:
    r = conn.execute("SELECT abstract FROM papers WHERE id=?", (pid,)).fetchone()
    return " ".join(str(r["abstract"] or "").split())[:3000] if r else ""


def _readme(n: int, c: int) -> str:
    return """# 文献海 · Obsidian vault

由 `python3 -m paperfish.export` 生成，**不要手改这里的内容**，改了下次导出会被覆盖。
手工内容请放在 `MOC/` 下——那里不会被覆盖。

- `papers/`：%d 篇，每篇一个 note。frontmatter 里的 `cites` / `cited_by` 是库内引用关系，正文里已经写成 `[[双链]]`。
- `concepts/`：%d 个概念，每页一条 Dataview 查询，装了 Dataview 插件就是动态表。
- `MOC/`：放你自己的阅读路径，格式见示例。

## 在 Obsidian 里怎么用

1. 打开这个文件夹作为 vault。
2. 装两个插件：**Dataview**（概念页动态表）、**Templater**（可选，做综述草稿模板）。
3. 写正文时想引哪篇，输入 `[[` 就有补全；想引一句原话，用 `![[P45 …#^p1234]]` 嵌入块。
4. 反向链接面板（右侧）会自动列出「谁引用了这篇」，不用手动维护。

## 两边分工

- 文献海：检索、段落找引用、七种引用格式、星图。
- Obsidian：成稿、重排论证、写综述、导出 Word。

数据是单向的：文献海 → vault。在 Obsidian 里改 `papers/` 不会回流到库里。
""" % (n, c)


def _moc_template() -> str:
    return """---
type: MOC
topic: 示例主题
---

# 示例 阅读路径

一条路径就是一串按论证顺序排的论文。每篇后面写一句「为什么在这」，写给三个月后的自己看。

1. [[P5 Foodborne Illness Acquired in the United States—Major Pathog]] — 起点，给规模
2. [[P154 WHO estimates of the global burden of foodborne diseases]] — 全球口径
3. 
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="导出 Obsidian vault")
    ap.add_argument("--vault", default="obsidian_vault", help="输出目录")
    ap.add_argument("--min-chunk", type=int, default=100, help="段落少于此字数不导出")
    ap.add_argument("--no-concepts", action="store_true", help="不生成概念页")
    ap.add_argument("--limit", type=int, help="只导出 id 不超过 N 的论文")
    args = ap.parse_args(argv)
    out = Path(args.vault).expanduser()
    if not out.is_absolute():
        out = Path.cwd() / out
    conn = db.connect()
    db.init_db(conn)
    t = export_vault(conn, out, min_chunk=args.min_chunk,
                     with_concepts=not args.no_concepts, limit=args.limit)
    print("导出完成：论文 %d 篇，概念 %d 个 → %s" % (t["papers"], t["concepts"], t["vault"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
