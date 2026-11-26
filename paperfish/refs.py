"""从 PDF 正文的参考文献段反推库内引用关系。

为什么不用 Crossref：`cr_json` 里根本没有 `references` 字段（当初请求时没带），
而 785 篇有 DOI 的论文里，光靠 PDF 内出现的 DOI 只能命中 2/10 篇——
中文刊、老论文、多数 Elsevier 排版都只写「期刊, 年, 卷(期): 页」。
所以走标题词覆盖率匹配，DOI 只当第一优先的精确通道。

用法：
    python3 -m paperfish.refs --limit 30 --dry-run
    python3 -m paperfish.refs --all
    python3 -m paperfish.refs --id 464
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import config, db

# 参考文献段的标题：找最后一次出现的位置，前面的是正文里引用的「见参考文献」
# 必须整行只有这几个词，否则正文里「see References」这样的句子也会被当成段首
_REF_HEAD = re.compile(
    r"(?m)^[ \t]*(?:[0-9]{1,2}[.\s]+)?(?:References|REFERENCES|Reference\s+list|"
    r"REFERENCES AND NOTES|参考文献|参\s*考\s*文\s*献)\s*[:：]?[ \t]*$",
)
# 参考文献后面常还跟着 Methods / Acknowledgements，正文段落不能算条目
_REF_END = re.compile(
    r"(?m)^[ \t]*(?:Methods?|Materials and methods|Experimental section|Acknowledg|"
    r"Appendix|Supplementary|Data availability|Author contributions|"
    r"Conflicts? of interest|Funding|Declaration of competing)\b",
)
_DOI = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.I)
_YEAR = re.compile(r"(?<!\d)(19|20)\d{2}(?!\d)")
_LATIN = re.compile(r"[a-z][a-z0-9\-]+")
_CJK = re.compile(r"[\u4e00-\u9fa5]{4,}")
# 条目起点：编号「[12]」「12.」，或「作者… 年」的开头
_ENTRY_SPLIT = re.compile(
    r"\n(?=\s*(?:\[\d{1,3}\]|\d{1,3}[\.\)]\s|[A-Z\u4e00-\u9fa5][^\n]{0,60}(?:19|20)\d{2}[a-z]?[\),]))"
)
# 参考文献段里常见的噪声：期刊页眉、DOI 版权行
_NOISE = re.compile(r"^(?:downloaded|©|copyright|all rights reserved|https?://|elsevier|springer|wiley)", re.I)


def _norm_doi(d: str) -> str:
    d = str(d or "").strip().lower()
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d)
    d = re.sub(r"^doi:\s*", "", d)
    return d.strip(" .,;:)")


def _tokens(s: str) -> set:
    return {w for w in _LATIN.findall(str(s or "").lower()) if len(w) >= 4}


def _cjk_key(s: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5]", "", str(s or ""))


def _refs_block(text: str) -> str:
    hits = list(_REF_HEAD.finditer(text))
    if not hits:
        return ""
    block = text[hits[-1].end():]
    end = _REF_END.search(block)
    if end and end.start() > 400:
        block = block[:end.start()]
    return block


def _split_refs(block: str) -> List[str]:
    out: List[str] = []
    for part in _ENTRY_SPLIT.split(block):
        e = " ".join(part.split())
        if len(e) < 30 or _NOISE.match(e):
            continue
        out.append(e)
    return out[:400]


def _build_index(rows) -> Tuple[List[dict], Dict[str, int]]:
    lib = []
    doi_map: Dict[str, int] = {}
    for r in rows:
        if not r["title"]:
            continue
        lib.append({
            "id": int(r["id"]),
            "tok": _tokens(r["title"]),
            "cjk": _cjk_key(r["title"]),
            "year": r["year"],
        })
        d = _norm_doi(r["doi"] or "")
        if d:
            doi_map[d] = int(r["id"])
    return lib, doi_map


def _year_ok(entry: str, py: Optional[int]) -> bool:
    if not py:
        return True
    ys = [int(m.group(0)) for m in _YEAR.finditer(entry)]
    if not ys:
        return True
    # 条目里通常只有一个年份；取最接近库内年份的那个，差超过一年就算对不上
    return min(abs(y - int(py)) for y in ys) <= 1


def _match(entry: str, lib: List[dict], doi_map: Dict[str, int], pid: int,
           min_cov: float) -> Optional[Tuple[int, str]]:
    for d in _DOI.findall(entry):
        t = doi_map.get(_norm_doi(d))
        if t and t != pid:
            return t, "doi"
    et = _tokens(entry)
    if len(et) < 3:
        return None
    best_cov, best_id = 0.0, None
    for x in lib:
        if x["id"] == pid:
            continue
        lt = x["tok"]
        if len(lt) < 4:
            continue
        cov = len(et & lt) / len(lt)
        if cov > best_cov:
            best_cov, best_id = cov, x["id"]
        if cov >= 0.99:
            break
    if best_id is not None and best_cov >= min_cov:
        if _year_ok(entry, next((x["year"] for x in lib if x["id"] == best_id), None)):
            return best_id, "title:%.2f" % best_cov
        return None
    # 中文条目：库内标题去掉标点后，前 12 字整段出现在条目里就算
    cjk_text = _cjk_key(entry)
    if len(cjk_text) >= 12:
        for x in lib:
            if x["id"] == pid:  # 中文分支漏了这条判断，会写出「论文引用自己」的自环
                continue
            k = x["cjk"]
            if len(k) >= 8 and k[:12] in cjk_text:
                if _year_ok(entry, x["year"]):
                    return x["id"], "cjk"
    return None


def _has_edge(conn: sqlite3.Connection, src: int, dst: int) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM edges WHERE rel='CITES' AND src_type='paper' AND dst_type='paper'"
        " AND src_id=? AND dst_id=?", (src, dst)).fetchone())


def _write_edge(conn: sqlite3.Connection, src: int, dst: int, evidence: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    ev = evidence[:160]
    conn.execute(
        "INSERT INTO edges(src_type,src_id,dst_type,dst_id,rel,weight,evidence,created_at)"
        " VALUES('paper',?,'paper',?,'CITES',1.0,?,?)", (src, dst, ev, now))
    conn.execute(
        "INSERT INTO edges(src_type,src_id,dst_type,dst_id,rel,weight,evidence,created_at)"
        " VALUES('paper',?,'paper',?,'CITED_BY',1.0,?,?)", (dst, src, ev, now))


def _read_pdf(path: str, max_pages: int = 60) -> str:
    import pymupdf  # 延迟导入：只有抽引用时才需要
    from . import config
    try:
        doc = pymupdf.open(config.resolve_path(path))
    except Exception:
        return ""
    try:
        return "\n".join(doc[i].get_text() for i in range(min(len(doc), max_pages)))
    finally:
        doc.close()


def link_one(conn: sqlite3.Connection, pid: int, lib: List[dict], doi_map: Dict[str, int],
             min_cov: float = 0.72, dry: bool = False) -> dict:
    row = conn.execute("SELECT id,title,year,doi,pdf_path FROM papers WHERE id=?", (pid,)).fetchone()
    stat = {"paper": pid, "refs": 0, "matched": 0, "new": 0, "samples": []}
    if not row or not row["pdf_path"]:
        return stat
    text = _read_pdf(row["pdf_path"])
    if not text:
        return stat
    entries = _split_refs(_refs_block(text))
    stat["refs"] = len(entries)
    seen = set()
    for e in entries:
        m = _match(e, lib, doi_map, pid, min_cov)
        if not m:
            continue
        dst, why = m
        if dst in seen:
            continue
        seen.add(dst)
        stat["matched"] += 1
        if _has_edge(conn, pid, dst):
            continue
        stat["new"] += 1
        if len(stat["samples"]) < 3:
            stat["samples"].append((dst, why, e[:110]))
        if not dry:
            _write_edge(conn, pid, dst, e)
    return stat


def link_many(conn: sqlite3.Connection, limit: Optional[int] = None,
              ids: Optional[List[int]] = None, min_cov: float = 0.72,
              dry: bool = False, verbose: bool = True) -> dict:
    rows = conn.execute("SELECT id,title,year,doi,pdf_path FROM papers WHERE pdf_path IS NOT NULL AND pdf_path!=''"
                        " AND COALESCE(status,'')!='dup' ORDER BY id").fetchall()
    if ids:
        rows = [r for r in rows if int(r["id"]) in set(ids)]
    if limit:
        rows = rows[:limit]
    lib, doi_map = _build_index(rows_all(conn))
    total = {"papers": 0, "refs": 0, "matched": 0, "new": 0, "no_refs": 0}
    for r in rows:
        st = link_one(conn, int(r["id"]), lib, doi_map, min_cov=min_cov, dry=dry)
        total["papers"] += 1
        total["refs"] += st["refs"]
        total["matched"] += st["matched"]
        total["new"] += st["new"]
        if st["refs"] == 0:
            total["no_refs"] += 1
        if verbose and (st["new"] or st["refs"] == 0):
            print("P%-4d 参考文献 %3d 条 → 命中 %2d，新增 %2d %s"
                  % (st["paper"], st["refs"], st["matched"], st["new"],
                     "（抽不到参考文献段）" if st["refs"] == 0 else ""))
            for dst, why, ev in st["samples"]:
                print("      → P%-4d %-12s %s" % (dst, why, ev))
    if not dry:
        conn.commit()
    return total


def rows_all(conn: sqlite3.Connection):
    # 重复入库的条目（status='dup'）不能再作为引用目标，否则导出的双链会指向不存在的笔记
    return conn.execute(
        "SELECT id,title,year,doi FROM papers WHERE COALESCE(status,'')!='dup'").fetchall()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="从 PDF 参考文献抽库内引用边")
    ap.add_argument("--id", type=int, action="append", help="只处理指定论文，可重复")
    ap.add_argument("--limit", type=int, help="只处理前 N 篇")
    ap.add_argument("--min-cov", type=float, default=0.72, help="标题词覆盖率阈值")
    ap.add_argument("--dry-run", action="store_true", help="只报告不写库")
    args = ap.parse_args(argv)
    conn = db.connect()
    db.init_db(conn)
    t = link_many(conn, limit=args.limit, ids=args.id, min_cov=args.min_cov, dry=args.dry_run)
    print("\n合计：处理 %d 篇，参考文献 %d 条，命中 %d，新增 %d 条引用边，抽不到参考文献段 %d 篇"
          % (t["papers"], t["refs"], t["matched"], t["new"], t["no_refs"]))
    if not args.dry_run:
        print("重绘星图：python3 -m paperfish viz")
    return 0


if __name__ == "__main__":
    sys.exit(main())
