"""入库后的元数据接力：Crossref 补全 → PDF 首页补卷期页 → 判文献类型。

新 PDF 投喂进来时由 `paperfish add` 自动调用，也可以单篇补：
    python3 -m paperfish.enrich --id 812
    python3 -m paperfish.enrich --missing --limit 20
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request

from .config import DB_PATH
from .meta_fix import _clean_doi, _fetch, _fetch_filter
from . import pdfmeta, typetag

_OPENER = None


def _opener():
    """Crossref 走直连。系统代理在本机是坏的，绕开它才不会每次 8 秒超时。"""
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return _OPENER


def _load(cr):
    if not cr:
        return {}
    try:
        m = json.loads(cr)
    except Exception:  # noqa: BLE001
        return {}
    return m if isinstance(m, dict) else {}


def _save(conn, pid, meta):
    conn.execute("UPDATE papers SET cr_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), pid))


def _crossref(doi):
    d = _clean_doi(doi)
    if not d:
        return None
    try:
        return _fetch(d, _opener())
    except Exception:  # noqa: BLE001
        pass
    try:
        return _fetch_filter(d, _opener())
    except Exception:  # noqa: BLE001
        return None


def enrich_one(conn, pid, delay=0.5, crossref=True, pdf=True, tag=True):
    row = conn.execute(
        "SELECT doi, title, venue, year, pdf_path, cr_json FROM papers WHERE id=?", (pid,)
    ).fetchone()
    if not row:
        return None
    doi, title, venue, year, pdf_path, cr_raw = row
    meta = _load(cr_raw)
    out = {"id": pid, "crossref": 0, "pdf": 0, "ptype": "", "src": []}

    if meta.get("err"):
        meta = {}

    # 1. Crossref：有 DOI 且还没补过（或上次报过错）
    if crossref and doi and not (meta.get("v") and meta.get("p")):
        got = _crossref(doi)
        if got:
            merged = dict(meta)
            merged.update(got)
            merged.pop("err", None)
            merged["src"] = "crossref"
            meta = merged
            _save(conn, pid, meta)
            out["crossref"] = 1
            out["src"].append("crossref")
        time.sleep(delay)

    # 2. PDF 首页：Crossref 没给的卷期页，从原文封面抠
    if pdf and not (meta.get("v") and meta.get("p")):
        txt = ""
        if pdf_path:
            try:
                txt = pdfmeta.pdf_first_page(pdf_path)
            except Exception:  # noqa: BLE001
                txt = ""
        if not txt.strip():
            try:
                txt = pdfmeta.chunk_text(conn, pid)
            except Exception:  # noqa: BLE001
                txt = ""
        if txt.strip():
            r = pdfmeta.extract(txt, venue or "", year)
            if r.get("v") or r.get("p"):
                merged = dict(meta)
                for k in ("v", "i", "p", "art"):
                    if r.get(k) and not merged.get(k):
                        merged[k] = r[k]
                merged.setdefault("j", venue or "")
                merged.setdefault("y", year)
                merged.setdefault("src", "pdf")
                meta = merged
                _save(conn, pid, meta)
                out["pdf"] = 1
                out["src"].append("pdf")

    # 3. 文献类型：有卷期就是期刊论文，没卷期再判书、学位论文、报告、预印本
    if tag:
        try:
            t = typetag.decide(venue or "", pdf_path or "", json.dumps(meta, ensure_ascii=False))
            conn.execute("UPDATE papers SET ptype=? WHERE id=?", (t, pid))
            out["ptype"] = t
        except Exception:  # noqa: BLE001
            pass
    return out


def enrich_many(conn, pids, delay=0.5, crossref=True, pdf=True, tag=True, verbose=True):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(papers)")]
    if "ptype" not in cols:
        conn.execute("ALTER TABLE papers ADD COLUMN ptype TEXT")
        conn.commit()
    stat = {"n": 0, "crossref": 0, "pdf": 0, "err": 0}
    for pid in pids:
        try:
            r = enrich_one(conn, pid, delay=delay, crossref=crossref, pdf=pdf, tag=tag)
        except Exception as e:  # noqa: BLE001
            stat["err"] += 1
            if verbose:
                print(f"  P{pid} 补全失败：{str(e)[:80]}", flush=True)
            continue
        if not r:
            continue
        stat["n"] += 1
        stat["crossref"] += r["crossref"]
        stat["pdf"] += r["pdf"]
        if verbose and (r["crossref"] or r["pdf"]):
            print(f"  P{pid} 补全：{' + '.join(r['src'])}  类型 {r['ptype']}", flush=True)
        conn.commit()
    return stat


def _missing_ids(conn, limit=0):
    rows = conn.execute("SELECT id, cr_json FROM papers").fetchall()
    ids = []
    for pid, cr in rows:
        m = _load(cr)
        if m.get("err") or not (m.get("v") and m.get("p")):
            ids.append(pid)
    return ids[:limit] if limit else ids


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", type=int, action="append", default=[], help="要补的论文编号，可给多次")
    ap.add_argument("--missing", action="store_true", help="扫全库，补缺卷期页或缺类型的")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--no-crossref", action="store_true")
    ap.add_argument("--no-pdf", action="store_true")
    args = ap.parse_args(argv)

    conn = sqlite3.connect(DB_PATH, timeout=30)
    pids = list(args.id)
    if args.missing or not pids:
        pids = _missing_ids(conn, args.limit)
    if not pids:
        print("没有要补的篇目")
        return 0
    print(f"待补 {len(pids)} 篇", flush=True)
    stat = enrich_many(conn, pids, delay=args.delay,
                       crossref=not args.no_crossref, pdf=not args.no_pdf)
    print(f"完成：处理 {stat['n']} 篇，Crossref 补 {stat['crossref']}，PDF 补 {stat['pdf']}，失败 {stat['err']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
