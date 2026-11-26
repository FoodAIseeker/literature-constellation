"""入库流水线：收件 → 取文 → 认身份 → 切段 → 抽卡 → 校验 → 建网 → 建索引。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cards, config, db, llm, meta, pdfx


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _guess_title(text: str, fallback: str) -> str:
    for line in text.splitlines()[:25]:
        s = line.strip()
        if 15 <= len(s) <= 220 and not s.lower().startswith(("doi", "http", "www")):
            return s
    return fallback


def _norm_doi(value: str) -> str:
    value = (value or "").strip().lower()
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value)
    return value.rstrip(".,;) ").strip()


def _norm_title(value: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (value or "").lower()).strip()


def _title_similar(a: str, b: str) -> float:
    sa, sb = set(_norm_title(a).split()), set(_norm_title(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _find_duplicate(conn, doi: str = "", title: str = ""):
    """按 DOI 优先、标题兜底查重；只用于入库前拦截，不合并旧记录。"""
    target_doi = _norm_doi(doi)
    rows = conn.execute("SELECT id, title, doi FROM papers").fetchall()
    if target_doi:
        for row in rows:
            if _norm_doi(row["doi"]) == target_doi:
                return row
    target_title = _norm_title(title)
    if not target_title:
        return None
    for row in rows:
        existing_title = _norm_title(row["title"])
        if not existing_title:
            continue
        if existing_title == target_title and len(target_title) >= 8:
            return row
        if len(target_title) >= 30 and len(existing_title) >= 30 \
                and _title_similar(target_title, existing_title) >= 0.92:
            return row
    return None


_GENERIC_TITLE_NORMS = {
    "journal pre proof", "journal pre proofs", "nature food",
    "critical reviews in microbiology", "international journal of food microbiology",
    "expert systems with applications", "preventive veterinary medicine",
    "trends in food science technology", "journal of food protection",
    "of the global burden", "exposure burden control",
}


def _filename_title(path: Path) -> str:
    """从下载文件名里尽量还原完整标题，供元数据检索兜底。"""
    s = path.stem
    s = re.sub(r"\s*\(\d+\)\s*$", "", s)
    s = re.sub(r"^((?:19|20)\d{2})-[A-Z][A-Za-z]+-", "", s)
    s = re.sub(r"^\d{6,}_", "", s)
    s = re.sub(r"^\d{8}[\s_-]+", "", s)
    s = re.sub(r"^\d{4}[-_]\d{1,2}[-_]\d{1,2}[\s_-]+", "", s)
    s = re.sub(r"^\d{4}[\s_-]+", "", s)
    s = re.sub(r"^Manuscript\s+", "", s, flags=re.I)
    s = re.sub(r"^iMeta\s*-\s*\d{4}\s*-\s*[A-Za-z]+\s*-\s*", "", s, flags=re.I)
    s = re.sub(r"^FQS_", "", s, flags=re.I)
    s = re.sub(r"\s+-\s+(?:FIM|FRI|FM|PREVET|CRM|Micro Res|Next Res|TIFS|JFP|ASM Food Micro)(?:\s+.*)?$",
               "", s, flags=re.I)
    s = re.sub(r"\s+(?:ASM Food Micro|FIM|FRI|FM|PREVET|CRM|Micro Res|Next Res|TIFS|JFP)(?:\s+.*)?$",
               "", s, flags=re.I)
    s = re.sub(r"\s+审稿$", "", s)
    if re.search(r"[A-Za-z]{3}", s):
        s = re.sub(r"\s+(?:NC\s+|ASM Food Micro\s+)?[\u4e00-\u9fff]{2,4}"
                   r"(?:\s+[\u4e00-\u9fff]{2,4})?(?:\s*院士)?$", "", s)
        s = re.sub(r"\s+-\s+[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?$", "", s)
    s = re.sub(r"\s*文献$", "", s)
    s = re.sub(r"\s+[a-z]{2,}\d{3,}$", "", s, flags=re.I)
    s = s.replace("_", " ").strip(" -_")
    return re.sub(r"\s+", " ", s)


def _filename_year(path: Path) -> Optional[int]:
    m = re.match(r"^((?:19|20)\d{2})", path.stem)
    if not m:
        return None
    year = int(m.group(1))
    return year if 1990 <= year <= 2100 else None


def _is_generic_title(title: str) -> bool:
    norm = _norm_title(title)
    return (not norm) or norm in _GENERIC_TITLE_NORMS or norm.startswith("中图分类号") \
        or (len(norm) < 12 and ":" not in title)


def _choose_guess_title(title_hint: str, filename_title: str) -> str:
    hint = (title_hint or "").strip()
    stem = (filename_title or "").strip()
    if not hint:
        return stem
    if _is_generic_title(hint):
        return stem or hint
    if not stem:
        return hint
    # 中文文件名 + 英文标题线索时，优先英文线索（Crossref/OpenAlex 更认英文标题）
    if re.search(r"[A-Za-z]", hint) and not re.search(r"[A-Za-z]", stem):
        return hint
    if len(hint) < 35 and len(stem) >= 25:
        return stem
    if re.search(r"(?:^|\s)(of|for|in|and|the|to|with|on|from|by|using|between|among|under|"
                 r"across|within|during|a|an)$", hint, re.I):
        return stem
    if len(stem) >= len(hint) + 20 and not hint.rstrip().endswith((":", "?", ".")):
        return stem
    return hint


def compute_activation(cited_by: int, year: Optional[int], use_count: int, ptype: str = "article") -> float:
    base = 1 + 0.5 * math.log1p(int(cited_by or 0))
    age = max(0, datetime.now().year - (year or datetime.now().year))
    half = config.DECAY_HALFLIFE.get("review" if "review" in str(ptype or "") else "default", 6.0)
    recency = max(config.ACTIVATION_FLOOR, 0.5 ** (age / half))
    usage = 1 + 0.3 * min(use_count or 0, 10)
    return round(base * recency * usage, 4)


def _card_text(title: str, card: Dict[str, Any], keywords: List[str]) -> str:
    """给向量和 FTS 用的卡片摘要，必须是"能被人搜到"的自然语言。"""
    bits = [title]
    for key in ("problem", "gap", "object"):
        if card.get(key):
            bits.append(str(card[key]))
    for m in card.get("methods", []):
        bits.append(f"方法:{m.get('name','')} {m.get('novelty','')}")
    for i in card.get("innovation", []):
        bits.append(f"创新:{i.get('what','')} 相对:{i.get('vs','')}")
    for f in card.get("findings", []):
        bits.append(f"结论:{f.get('claim','')} {f.get('value','')}")
    for r in card.get("reusable", []):
        bits.append(f"可复用:{r}")
    if keywords:
        bits.append("关键词:" + " ".join(keywords))
    return "\n".join(b for b in bits if b)[:6000]


def link_citations(conn, paper_id: int, ref_ids: List[str]) -> int:
    if not ref_ids:
        return 0
    local = {r["openalex_id"]: r["id"] for r in conn.execute(
        "SELECT id, openalex_id FROM papers WHERE openalex_id IS NOT NULL")}
    hit = 0
    for rid in ref_ids:
        target = local.get(str(rid).rsplit("/", 1)[-1])
        if target and target != paper_id:
            db.add_edge(conn, "paper", paper_id, "paper", target, "CITES", 1.0)
            db.add_edge(conn, "paper", target, "paper", paper_id, "CITED_BY", 1.0)
            hit += 1
    return hit


def _purge_paper(conn, paper_id: int) -> None:
    """--force 时先把这篇的旧记录清干净，避免 UNIQUE 冲突和脏索引。"""
    chunk_ids = [r["id"] for r in conn.execute("SELECT id FROM chunks WHERE paper_id=?", (paper_id,))]
    conn.execute("DELETE FROM fts_papers WHERE paper_id=?", (paper_id,))
    for cid in chunk_ids:
        conn.execute("DELETE FROM fts_chunks WHERE chunk_id=?", (cid,))
    conn.execute("DELETE FROM vec WHERE owner_type='paper' AND owner_id=?", (paper_id,))
    for cid in chunk_ids:
        conn.execute("DELETE FROM vec WHERE owner_type='chunk' AND owner_id=?", (cid,))
    conn.execute("DELETE FROM chunks WHERE paper_id=?", (paper_id,))
    conn.execute("DELETE FROM edges WHERE (src_type='paper' AND src_id=?) OR (dst_type='paper' AND dst_id=?)",
                 (paper_id, paper_id))
    conn.execute("DELETE FROM paper_authors WHERE paper_id=?", (paper_id,))
    conn.execute("DELETE FROM papers WHERE id=?", (paper_id,))


def ingest_file(conn, path: Path, model: str = None, force: bool = False,
                embed_chunks: bool = False, pre_meta: Dict[str, Any] = None,
                enrich: bool = True) -> Dict[str, Any]:
    path = Path(path)
    sha = sha256_of(path)
    existing = db.find_paper(conn, sha256=sha)
    if existing and not force:
        return {"status": "skip", "paper_id": existing["id"], "title": existing["title"]}
    if existing:
        _purge_paper(conn, existing["id"])
        conn.commit()

    pages, full_text, title_hint = pdfx.extract_text(path)
    if len(full_text.strip()) < 200:
        return {"status": "fail", "reason": "PDF 抽不出有效文本（可能是扫描件且未装 OCR）", "file": str(path)}

    doi = pdfx.find_doi(full_text)
    filename_title = _filename_title(path)
    expected_year = _filename_year(path)
    guess_title = _choose_guess_title(
        title_hint or _guess_title(pages[0] if pages else "", path.stem), filename_title)
    if not force:
        dup = _find_duplicate(conn, doi, guess_title)
        if not dup and filename_title and filename_title != guess_title:
            dup = _find_duplicate(conn, doi, filename_title)
        if dup:
            return {"status": "skip", "paper_id": dup["id"], "title": dup["title"],
                    "reason": "duplicate doi/title", "file": str(path)}
    if pre_meta:  # Zotero 导出优先，OpenAlex 只用来补引用数与机构
        record = (meta.enrich(pre_meta) if enrich else pre_meta) or {}
        record.setdefault("doi", doi)
    else:
        record = meta.lookup(guess_title, doi, expected_year=expected_year) or {}
        if not record and filename_title and filename_title != guess_title:
            record = meta.lookup(filename_title, doi, expected_year=expected_year) or {}
    title = record.get("title") or guess_title
    if not record and filename_title and len(filename_title) >= len(title) + 15:
        title = filename_title
    year = record.get("year")
    venue = record.get("venue") or ""
    abstract = pdfx.split_sections(full_text).get("abstract", "")
    if not force:
        dup = _find_duplicate(conn, record.get("doi") or doi, title)
        if dup:
            return {"status": "skip", "paper_id": dup["id"], "title": dup["title"],
                    "reason": "duplicate doi/title", "file": str(path)}

    config.ensure_dirs()
    stored_pdf = config.PDF_DIR / f"{sha[:12]}_{path.name}"
    if not stored_pdf.exists():
        shutil.copy2(path, stored_pdf)

    paper_id = db.insert_paper(conn, {
        "sha256": sha, "doi": record.get("doi") or doi or None, "title": title, "year": year,
        "venue": venue, "cited_by": record.get("cited_by", 0), "abstract": abstract,
        "pdf_path": (str(stored_pdf.relative_to(config.ROOT))
                     if config.ROOT in stored_pdf.parents else str(stored_pdf)),
        "status": "processing",
        "openalex_id": record.get("openalex_id"),
    })
    conn.commit()

    for i, a in enumerate(record.get("authors") or []):
        inst = (a.get("institutions") or [{}])[0]
        db.link_author(conn, paper_id, a.get("name") or "", i,
                       inst.get("name") or "", inst.get("country") or "")

    sections = pdfx.split_sections(full_text)
    chunk_rows = pdfx.chunks_with_pages(sections, pages)
    for ch in chunk_rows:
        conn.execute("INSERT INTO chunks(paper_id, page, section, text) VALUES (?,?,?,?)",
                     (paper_id, ch["page"], ch["section"], ch["text"]))
    conn.commit()

    card = cards.extract(title, venue, year, pdfx.build_excerpt(sections), model=model)
    db.update_paper(conn, paper_id, card_json=json.dumps(card, ensure_ascii=False),
                    status="ok" if card.get("completeness", 0) >= 0.66 else "needs_review")
    conn.commit()

    # 建网：论文 -> 概念
    for c in card.get("concepts", []):
        cid = db.get_or_create_concept(conn, c["name"], c["kind"])
        if cid:
            db.add_edge(conn, "paper", paper_id, "concept", cid, "MENTIONS", 1.0)
    for kw in card.get("keywords", []):
        cid = db.get_or_create_concept(conn, cards.canonical(kw), "task")
        if cid:
            db.add_edge(conn, "paper", paper_id, "concept", cid, "MENTIONS", 0.6, evidence="keyword")
    conn.commit()

    for row in conn.execute(
            "SELECT c.id, COUNT(DISTINCT e.src_id) AS n FROM concepts c "
            "JOIN edges e ON e.dst_type='concept' AND e.dst_id=c.id AND e.rel='MENTIONS' "
            "GROUP BY c.id"):
        conn.execute("UPDATE concepts SET paper_count=? WHERE id=?", (row["n"], row["id"]))

    # 建索引
    body = _card_text(title, card, card.get("keywords", []))
    try:
        db.add_vec(conn, "paper", paper_id, "card", llm.embed([body])[0])
    except Exception:  # noqa: BLE001  没有向量端点就跳过，FTS 仍可检索
        pass
    conn.execute("DELETE FROM fts_papers WHERE paper_id=?", (paper_id,))
    conn.execute("INSERT INTO fts_papers(body, paper_id) VALUES (?,?)", (body, paper_id))
    conn.execute("DELETE FROM fts_chunks WHERE chunk_id IN (SELECT id FROM chunks WHERE paper_id=?)",
                 (paper_id,))
    for row in conn.execute("SELECT id, text FROM chunks WHERE paper_id=?", (paper_id,)):
        conn.execute("INSERT INTO fts_chunks(body, chunk_id) VALUES (?,?)", (row["text"], row["id"]))

    if embed_chunks and chunk_rows:
        ids = [r["id"] for r in conn.execute("SELECT id FROM chunks WHERE paper_id=?", (paper_id,))]
        texts = [r["text"] for r in conn.execute("SELECT text FROM chunks WHERE paper_id=?", (paper_id,))]
        try:
            for cid, vec in zip(ids, llm.embed(texts)):
                db.add_vec(conn, "chunk", cid, "text", vec)
        except Exception:  # noqa: BLE001
            pass

    cites = link_citations(conn, paper_id, record.get("referenced_works") or [])
    act = compute_activation(record.get("cited_by", 0), year, 0, record.get("type") or "article")
    db.update_paper(conn, paper_id, activation=act)
    db.log(conn, "ingest", {"paper_id": paper_id, "title": title, "completeness": card.get("completeness")})
    conn.commit()

    return {
        "status": "ok" if card.get("completeness", 0) >= 0.66 else "needs_review",
        "paper_id": paper_id, "title": title, "year": year, "venue": venue,
        "authors": len(record.get("authors") or []), "chunks": len(chunk_rows),
        "concepts": len(card.get("concepts", [])), "citations_linked": cites,
        "completeness": card.get("completeness"),
    }


def ingest_dir(conn, folder: Path, model: str = None, force: bool = False,
               embed_chunks: bool = False) -> List[Dict[str, Any]]:
    results = []
    pdfs = [p for p in Path(folder).rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"]
    total = len(pdfs)
    for idx, pdf in enumerate(sorted(pdfs), 1):
        try:
            r = ingest_file(conn, pdf, model=model, force=force, embed_chunks=embed_chunks)
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            r = {"status": "error", "file": str(pdf), "reason": str(exc)[:200]}
        r["file"] = r.get("file") or str(pdf)
        results.append(r)
        print(f"[{idx}/{total}] [{r['status']}] {pdf.name} {r.get('title', r.get('reason',''))[:60]}", flush=True)
    return results
