"""Crossref 没登记的篇目（中文核心刊、学位论文、会议摘要），从 PDF 首页补卷期页。"""
import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "paperfish_data" / "fish.db"
FW = {ord(c): ord("0") + i for i, c in enumerate("０１２３４５６７８９")}

RE_CN_BOTH = re.compile(r"第\s*(\d{1,3})\s*卷\s*[，,、\s]*第\s*(\d{1,3})\s*期")
RE_CN_V = re.compile(r"第\s*(\d{1,3})\s*卷")
RE_CN_I = re.compile(r"第\s*(\d{1,3})\s*期")
RE_VOL_NO = re.compile(r"Vol\.?\s*(\d{1,3})\s*[,，]?\s*(?:No\.?\s*(\d{1,3}))?", re.I)
RE_NO = re.compile(r"No\.?\s*(\d{1,3})\b", re.I)
RE_ELSEVIER = re.compile(r"(\d{1,3})\s*\(\s*((?:19|20)\d{2})\s*\)\s*(\d{1,6})(?:\s*[-–—]\s*(\d{1,6}))?")
RE_MDPI = re.compile(r"((?:19|20)\d{2})\s*,\s*(\d{1,3})\s*,\s*(\d{1,5})")
RE_VIP = re.compile(r"(\d{1,3})\s*\(\s*(\d{1,3})\s*\)\s*[:：]\s*(\d{1,5})(?:\s*[-–—]\s*(\d{1,5}))?")
RE_PP = re.compile(r"\bpp?\.?\s*(\d{1,5})\s*[-–—]\s*(\d{1,5})", re.I)
RE_RANGE = re.compile(r"(?<![\d.])(\d{1,4})\s*[-–—]\s*(\d{1,4})(?![\d])")
RE_LONE = re.compile(r"^\d{1,4}$")


PUNCT = str.maketrans({"（": "(", "）": ")", "：": ":", "，": ",", "、": ",", "；": ";", "．": "."})


def norm(s):
    s = str(s or "").translate(FW).translate(PUNCT)
    return re.sub(r"\s+", " ", s).strip()


def page_lines(text):
    return [norm(l) for l in str(text or "").split("\n") if norm(l)]


def _pg(a):
    if not a:
        return ""
    a = a.strip()
    return a if a.isdigit() and 0 < int(a) <= 20000 else ""


def extract(text, venue="", year=None):
    """只在首页头九行和末四行里找，宁可留空也不猜。"""
    r = {"v": "", "i": "", "p": "", "art": "", "why": ""}
    L = [l.strip() for l in str(text or "").split("\n") if l.strip()]
    if not L:
        return r
    idx = list(range(min(9, len(L)))) + list(range(max(0, len(L) - 4), len(L)))
    band = [norm(L[i]) for i in idx]
    raw = [L[i] for i in idx]
    hit_norm, hit_raw = "", ""

    for k, ln in enumerate(band):
        m = RE_CN_BOTH.search(ln)
        if m:
            r["v"], r["i"], r["why"] = m.group(1), m.group(2), "第X卷第X期"
            hit_norm, hit_raw = ln, raw[k]
            break
    if not r["v"]:
        for k, ln in enumerate(band):
            m = RE_VOL_NO.search(ln)
            if m and int(m.group(1)) <= 1000:
                r["v"], r["why"] = m.group(1), "Vol"
                if m.group(2) and int(m.group(2)) <= 300:
                    r["i"] = m.group(2)
                hit_norm, hit_raw = ln, raw[k]
                break
    if not r["v"]:
        for ln in band:
            m = RE_ELSEVIER.search(ln)
            if m and int(m.group(1)) <= 1000:
                r["v"], r["why"] = m.group(1), "刊名卷(年)页"
                a, b = m.group(3), m.group(4)
                r["p"] = (a + "-" + b) if b else a
                if len(a) >= 5:
                    r["art"] = a
                break
    if not r["v"]:
        for ln in band:
            m = RE_MDPI.search(ln)
            if m and int(m.group(2)) <= 1000 and (not year or str(year) == m.group(1)):
                r["v"], r["why"] = m.group(2), "MDPI 年卷文章号"
                r["p"], r["art"] = m.group(3), m.group(3)
                break
    if not r["p"]:
        for ln in band:
            m = RE_VIP.search(ln)
            if m and int(m.group(1)) <= 1000:
                a, b = m.group(3), m.group(4)
                if not b and len(a) in (6, 7, 8):
                    half = len(a) // 2
                    if int(a[:half]) < int(a[half:]):
                        a, b = a[:half], a[half:]
                r["p"] = (a + "-" + b) if b else a
                if not r["v"]:
                    r["v"], r["i"], r["why"] = m.group(1), m.group(2), "卷(期):页"
                break
    if not r["v"]:
        m = RE_CN_V.search(" ".join(band))
        if m:
            r["v"], r["why"] = m.group(1), "中文第N卷"
    if not r["i"]:
        m = RE_NO.search(" ".join(band))
        if m and r["v"]:
            r["i"] = m.group(1)
        else:
            m = RE_CN_I.search(" ".join(band))
            if m and r["v"]:
                r["i"] = m.group(1)

    if not r["p"] and hit_raw:
        for pat, tag in ((r"\s{2,}(\d{1,5})\s*$", "行尾页"), (r"^(\d{1,5})\s+(?:19|20)\d{2}", "行首页")):
            m = re.search(pat, hit_raw)
            if not m:
                continue
            v = m.group(1)
            if 0 < int(v) <= 20000 and v != r["i"] and not (1900 <= int(v) <= 2035):
                r["p"], r["why"] = v, r["why"] + "·" + tag
                break
    if not r["p"] and hit_raw:
        k = raw.index(hit_raw)
        for back in (1, 2):
            if k - back >= 0 and re.fullmatch(r"\d{1,5}", raw[k - back]):
                v = raw[k - back]
                if not (1900 <= int(v) <= 2035):
                    r["p"], r["why"] = v, r["why"] + "·邻行页"
                    break
    if not r["p"]:
        for ln in band:
            m = RE_PP.search(ln)
            if m and int(m.group(2)) > int(m.group(1)) and int(m.group(2)) - int(m.group(1)) <= 400:
                r["p"], r["why"] = m.group(1) + "-" + m.group(2), r["why"] or "pp"
                break
    if not r["p"]:
        for ln in band[-4:]:
            if re.fullmatch(r"\d{1,4}", ln):
                v = ln
                if not (1900 <= int(v) <= 2035) and int(v) <= 20000:
                    r["p"], r["why"] = v, r["why"] + "·页脚"
                    break
    if not r["p"]:
        for ln in band:
            if not (re.search(r"(?:19|20)\d{2}", ln) or re.search(r"(?i)vol|pp?\.|页", ln)):
                continue
            for m in RE_RANGE.finditer(ln):
                a, b = m.group(1), m.group(2)
                ia, ib = int(a), int(b)
                if 0 < ia < ib <= 20000 and (ib - ia) <= 400 and not (1900 <= ia <= 2035 and 1900 <= ib <= 2035) and not re.search(r"(?i)jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|月", ln):
                    r["p"], r["why"] = a + "-" + b, r["why"] or "行内页码范围"
                    break
            if r["p"]:
                break
    return r


def pdf_first_page(path):
    try:
        import pymupdf
    except Exception:
        try:
            import fitz as pymupdf
        except Exception:
            return ""
    try:
        from . import config
        doc = pymupdf.open(config.resolve_path(path))
        txt = doc[0].get_text("text")
        doc.close()
        return txt
    except Exception:
        return ""


def chunk_text(conn, pid):
    rows = conn.execute(
        "SELECT text FROM chunks WHERE paper_id=? AND page=1 ORDER BY id", (pid,)
    ).fetchall()
    return "\n".join(t for (t,) in rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="连已有 pdf 提取的也重跑")
    ap.add_argument("--gap", action="store_true", help="只补有卷没页的")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(DB, timeout=30)
    rows = conn.execute("SELECT id, title, venue, year, pdf_path, cr_json FROM papers").fetchall()
    todo = []
    for pid, title, venue, year, pdf, cr in rows:
        old = {}
        if cr:
            try:
                old = json.loads(cr)
            except Exception:
                old = {}
        if old and not old.get("err"):
            if args.gap:
                if old.get("p"):
                    continue
            elif old.get("p") or (old.get("v") and not args.force) or (old.get("src") == "pdf" and not args.force):
                continue
        todo.append((pid, title or "", venue or "", year, pdf or ""))
    if args.limit:
        todo = todo[: args.limit]
    print("待提 %d 篇" % len(todo), flush=True)
    ok_v = ok_p = ok_both = 0
    for pid, title, venue, year, pdf in todo:
        txt = pdf_first_page(pdf) if pdf else ""
        if not txt.strip():
            txt = chunk_text(conn, pid)
        r = extract(txt, venue, year)
        if r["v"]:
            ok_v += 1
        if r["p"]:
            ok_p += 1
        if r["v"] and r["p"]:
            ok_both += 1
        if args.dry_run:
            print("  P%-4d v=%-4s i=%-3s p=%-11s %-12s | %s" % (
                pid, r["v"] or "-", r["i"] or "-", r["p"] or "-", r["why"] or "-",
                (venue or title)[:30]), flush=True)
            continue
        if not (r["v"] or r["p"]):
            continue
        old = {}
        cr = conn.execute("SELECT cr_json FROM papers WHERE id=?", (pid,)).fetchone()[0]
        if cr:
            try:
                old = json.loads(cr)
            except Exception:
                old = {}
        if old.get("err"):
            old = {}
        meta = {"v": r["v"] or old.get("v", ""), "i": r["i"] or old.get("i", ""),
                "p": r["p"] or old.get("p", ""), "art": r["art"] or old.get("art", ""),
                "j": old.get("j") or venue, "y": old.get("y") or year,
                "au": old.get("au") or [], "t": old.get("t") or title,
                "type": old.get("type") or "", "doi": old.get("doi") or "",
                "src": "pdf", "why": r["why"]}
        conn.execute("UPDATE papers SET cr_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), pid))
    conn.commit()
    print("完成：有卷 %d，有页 %d，卷页齐 %d" % (ok_v, ok_p, ok_both), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
