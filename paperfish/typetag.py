"""给每篇判文献类型，决定 GB/T 里挂 [J]/[D]/[R]/[C]/[M]/[Z]。"""
import json
import re
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "paperfish_data" / "fish.db"

CR_MAP = {
    "journal-article": "J",
    "proceedings-article": "C",
    "book-chapter": "M",
    "book": "M",
    "edited-book": "M",
    "monograph": "M",
    "reference-book": "M",
    "report": "R",
    "standard": "S",
    "dissertation": "D",
    "posted-content": "Z",
    "dataset": "Z",
    "peer-review": "J",
}


def first_chars(path, n=900):
    try:
        import pymupdf as pm
    except Exception:
        try:
            import fitz as pm
        except Exception:
            return ""
    try:
        doc = pm.open(path)
        txt = doc[0].get_text("text")[:n]
        doc.close()
        return txt
    except Exception:
        return ""


def decide(venue, pdf, cr):
    """类型只看显著位置：封面标题区、刊名、文件路径。正文里提一句的不算。"""
    m = {}
    if cr:
        try:
            m = json.loads(cr)
        except Exception:
            m = {}
    if m.get("err"):
        m = {}
    ct = (m.get("type") or "").lower()
    if ct in ("posted-content", "dataset") and (m.get("v") or m.get("p")):
        ct = "journal-article"
    if ct and CR_MAP.get(ct):
        return CR_MAP[ct]
    low = ((venue or "") + " " + (pdf or "")).lower()
    if re.search(r"arxiv|biorxiv|medrxiv|ssrn|preprint|research square", low):
        return "Z"
    head = first_chars(pdf) if pdf else ""
    if re.search(r"硕士学位论文|博士学位论文|\bDissertation\b|\bThesis\b|Doctoral dissertation", head):
        return "D"
    if re.search(r"Proceedings of|Conference Proceedings|Symposium|Workshop", head[:400]):
        return "C"
    if re.search(r"eBook|\bFAO\b|\bWHO\b|\bOECD\b|\bRAND\b|World Bank|Technical Report", venue or ""):
        return "R"
    return "J"


def main(argv=None):
    conn = sqlite3.connect(DB, timeout=30)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(papers)")]
    if "ptype" not in cols:
        conn.execute("ALTER TABLE papers ADD COLUMN ptype TEXT")
        conn.commit()
    rows = conn.execute("SELECT id, venue, pdf_path, cr_json FROM papers").fetchall()
    stat = {}
    for pid, venue, pdf, cr in rows:
        t = decide(venue, pdf, cr)
        stat[t] = stat.get(t, 0) + 1
        conn.execute("UPDATE papers SET ptype=? WHERE id=?", (t, pid))
    conn.commit()
    print("类型分布", stat, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
