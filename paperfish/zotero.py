"""Zotero 导出导入：BibTeX / RIS / CSV / JSON，按 DOI 与标题把 PDF 自动配对。

Zotero 的元数据比自己从 PDF 首页猜要准得多，所以这条通道优先。
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import meta
from .pdfx import DOI_RE

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore


# ---------------- 各格式解析 ----------------

def parse_bib(text: str) -> List[Dict[str, Any]]:
    entries, i = [], 0
    while True:
        at = text.find("@", i)
        if at < 0:
            break
        brace = text.find("{", at)
        if brace < 0:
            break
        etype = text[at + 1:brace].strip().lower()
        depth, j = 0, brace
        while j < len(text):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        body = text[brace + 1:j]
        i = j + 1
        if etype in ("comment", "preamble", "string"):
            continue
        fields = _parse_bib_fields(body)
        if not fields:
            continue
        entries.append(_from_bib(fields, etype))
    return entries


def _parse_bib_fields(body: str) -> Dict[str, str]:
    fields, k = {}, 0
    body = body[body.find(",") + 1:] if "," in body else body
    while k < len(body):
        m = re.match(r"\s*([A-Za-z][A-Za-z\-]*)\s*=\s*", body[k:])
        if not m:
            k += 1
            continue
        name, k = m.group(1).lower(), k + m.end()
        if k >= len(body):
            break
        if body[k] == "{":
            depth, k, start = 1, k + 1, k + 1
            while k < len(body) and depth:
                if body[k] == "{":
                    depth += 1
                elif body[k] == "}":
                    depth -= 1
                k += 1
            val = body[start:k - 1]
        elif body[k] == '"':
            k += 1
            start = k
            while k < len(body) and body[k] != '"':
                k += 1
            val = body[start:k]
        else:
            start = k
            while k < len(body) and body[k] not in ",\n":
                k += 1
            val = body[start:k]
        fields[name] = re.sub(r"\s+", " ", val).strip()
    return fields


def _year_of(*vals) -> Optional[int]:
    for v in vals:
        if not v:
            continue
        m = re.search(r"(19|20)\d{2}", str(v))
        if m:
            return int(m.group(0))
    return None


def _clean_doi(doi: str) -> str:
    doi = (doi or "").strip()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi, flags=re.I)
    return doi.rstrip(".,;").lower()


def _split_authors(raw: str, sep: str = " and ") -> List[str]:
    if not raw:
        return []
    parts = [p.strip() for p in raw.split(sep)] if sep in raw else [raw.strip()]
    return [p for p in parts if p]


def _from_bib(f: Dict[str, str], etype: str) -> Dict[str, Any]:
    authors = _split_authors(f.get("author", "") or f.get("editor", ""))
    return {
        "key": f.get("key", ""),
        "title": re.sub(r"[{}]", "", f.get("title", "")),
        "authors": [{"name": _bib_name(a), "position": i, "institutions": []}
                    for i, a in enumerate(authors)],
        "year": _year_of(f.get("year"), f.get("date")),
        "venue": re.sub(r"[{}]", "", f.get("journal", "") or f.get("booktitle", "") or f.get("publisher", "")),
        "doi": _clean_doi(f.get("doi", "")),
        "abstract": f.get("abstract", ""),
        "tags": [t.strip() for t in re.split(r"[,;]", re.sub(r"[{}]", "", f.get("keywords", ""))) if t.strip()],
        "type": etype,
    }


def _bib_name(raw: str) -> str:
    raw = re.sub(r"[{}]", "", raw).strip()
    if "," in raw:
        last, first = raw.split(",", 1)
        return f"{first.strip()} {last.strip()}"
    return raw


def parse_ris(text: str) -> List[Dict[str, Any]]:
    entries, cur = [], {}
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])\s{1,2}-?\s(.*)$", line.strip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {"type": val, "authors": [], "tags": []}
        elif tag == "ER":
            if cur:
                entries.append(_from_ris(cur))
            cur = {}
        elif tag == "AU":
            cur.setdefault("authors", []).append({"name": _bib_name(val), "position": 0,
                                                  "institutions": []})
        elif tag in ("TI", "T1"):
            cur["title"] = val
        elif tag in ("PY", "Y1"):
            cur["year"] = _year_of(val)
        elif tag in ("JO", "T2", "JF"):
            cur.setdefault("venue", val)
        elif tag == "DO":
            cur["doi"] = _clean_doi(val)
        elif tag == "AB":
            cur["abstract"] = val
        elif tag == "KW":
            cur.setdefault("tags", []).append(val)
    return entries


def _from_ris(cur: Dict[str, Any]) -> Dict[str, Any]:
    for i, a in enumerate(cur.get("authors") or []):
        a["position"] = i
    cur.setdefault("title", "")
    cur.setdefault("doi", "")
    cur.setdefault("venue", "")
    cur.setdefault("abstract", "")
    return cur


def parse_csv(path: Path) -> List[Dict[str, Any]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        row = {(k or "").strip().lower(): (v or "") for k, v in r.items()}
        authors = []
        for i, a in enumerate([x.strip() for x in re.split(r";", row.get("author", "")) if x.strip()]):
            authors.append({"name": _bib_name(a), "position": i, "institutions": []})
        year = row.get("publication year") or row.get("date") or row.get("year")
        out.append({
            "title": row.get("title", ""),
            "authors": authors,
            "year": _year_of(year),
            "venue": row.get("publication title", ""),
            "doi": _clean_doi(row.get("doi", "")),
            "abstract": row.get("abstract note", ""),
            "tags": [t.strip() for t in re.split(r"[,;]", row.get("manual tags", "")) if t.strip()],
            "type": row.get("item type", ""),
            "file": row.get("file attachments", ""),
        })
    return out


def parse_json(path: Path) -> List[Dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("items", data) if isinstance(data, dict) else data
    out = []
    for it in items:
        d = it.get("data", it)
        creators = d.get("creators") or []
        authors = []
        for i, c in enumerate(creators):
            if c.get("creatorType") not in ("author", None):
                continue
            name = c.get("name") or f"{c.get('firstName','')} {c.get('lastName','')}".strip()
            authors.append({"name": name, "position": len(authors), "institutions": []})
        out.append({
            "title": d.get("title", ""),
            "authors": authors,
            "year": _year_of(d.get("date"), d.get("dateAdded")),
            "venue": d.get("publicationTitle") or d.get("bookTitle") or d.get("publisher", ""),
            "doi": _clean_doi(d.get("DOI", "")),
            "abstract": d.get("abstractNote", ""),
            "tags": [t.get("tag", "") for t in d.get("tags") or []],
            "type": d.get("itemType", ""),
        })
    return out


def load_entries(path: Path) -> List[Dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".bib":
        return parse_bib(path.read_text(encoding="utf-8", errors="ignore"))
    if suffix == ".ris":
        return parse_ris(path.read_text(encoding="utf-8", errors="ignore"))
    if suffix == ".csv":
        return parse_csv(path)
    if suffix == ".json":
        return parse_json(path)
    if suffix == ".rdf":
        return parse_zotero_rdf(path)
    raise ValueError(f"不认的导出格式：{suffix}（支持 .bib/.ris/.csv/.json/.rdf）")


# ---------------- Zotero RDF ----------------

NS = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "z": "http://www.zotero.org/namespaces/export#",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "bib": "http://purl.org/net/biblio#",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "link": "http://purl.org/rss/1.0/modules/link/",
    "prism": "http://prismstandard.org/namespaces/1.2/basic/",
}

ITEM_TAGS = ("Article", "Book", "BookSection", "Document", "Thesis", "Report",
             "Manuscript", "ConferencePaper", "Patent", "Memo")


def _q(prefix: str, tag: str) -> str:
    return f"{{{NS[prefix]}}}{tag}"


def _text(el, prefix: str, tag: str) -> str:
    if el is None:
        return ""
    child = el.find(_q(prefix, tag))
    return (child.text or "").strip() if child is not None and child.text else ""


def parse_zotero_rdf(path: Path) -> List[Dict[str, Any]]:
    """Zotero 的 "Zotero RDF" 导出。

    结构：条目 <link:link rdf:resource="#item_30"/> → <z:Attachment rdf:about="#item_30">
         → <z:path rdf:resource="files/30/xxx.pdf"/>
    附件路径直接给出，比文件名模糊匹配可靠得多。
    """
    import xml.etree.ElementTree as ET

    tree = ET.parse(str(path))
    root = tree.getroot()
    base = path.parent

    attachments: Dict[str, Dict[str, str]] = {}
    journals: Dict[str, str] = {}
    for el in root:
        if el.tag == _q("z", "Attachment"):
            key = el.get(_q("rdf", "about")) or ""
            p = el.find(_q("z", "path"))
            rel = p.get(_q("rdf", "resource")) if p is not None else ""
            mime = _text(el, "link", "type")
            if rel:
                attachments[key] = {"path": rel, "mime": mime}
        elif el.tag.endswith("Journal"):
            about = el.get(_q("rdf", "about")) or ""
            journals[about] = _text(el, "dc", "title")

    entries: List[Dict[str, Any]] = []
    for el in root:
        if not any(el.tag == _q("bib", t) for t in ITEM_TAGS):
            continue

        files = []
        links = el.findall(_q("link", "link"))
        for link in links:
            att = attachments.get(link.get(_q("rdf", "resource")) or "")
            if not att:
                continue
            full = base / att["path"]
            if full.suffix.lower() == ".pdf":
                files.append(str(full))

        title = _text(el, "dc", "title")
        if not title:
            continue

        # Zotero RDF 导出会把不相干附件挂到同一条目上（实测一条挂了 6 个）。
        # 只接受文件名与标题对得上的；宁可不入库，也不把别人的 PDF 记成这篇。
        pdf_file, file_reason = "", ""
        if files:
            scored = sorted(((_sim(title, Path(f).stem), f) for f in files), reverse=True)
            if scored[0][0] >= 0.35:
                pdf_file = scored[0][1]
            elif len(files) == 1 and len(links) <= 2:
                pdf_file = files[0]  # 单附件、命名又不透明，按正常条目处理
            else:
                file_reason = f"附件疑似错配（{len(files)} 个候选，最高相似度 {scored[0][0]:.2f}）"

        authors = []
        seq = el.find(f"{_q('bib','authors')}/{_q('rdf','Seq')}")
        if seq is not None:
            for li in seq.findall(_q("rdf", "li")):
                person = li.find(_q("foaf", "Person"))
                if person is None:
                    continue
                last = _text(person, "foaf", "surname")
                first = _text(person, "foaf", "givenName")
                name = f"{first} {last}".strip() or last
                if name:
                    authors.append({"name": name, "position": len(authors), "institutions": []})

        venue = ""
        part = el.find(_q("dcterms", "isPartOf"))
        if part is not None:
            res = part.get(_q("rdf", "resource"))
            if res:
                venue = journals.get(res, "")
            else:
                inner = part.find(_q("bib", "Journal"))
                if inner is not None:
                    venue = _text(inner, "dc", "title")

        doi = ""
        candidates = [el.get(_q("rdf", "about")) or ""]
        for ident in el.findall(_q("dc", "identifier")):
            if ident.text:
                candidates.append(ident.text.strip())
            uri = ident.find(f"{_q('dcterms','URI')}/{_q('rdf','value')}")
            if uri is not None and uri.text:
                candidates.append(uri.text.strip())
        for c in candidates:
            m = re.search(r"10\.\d{4,9}/[^\s\"'<>]+", c or "")
            if m:
                doi = _clean_doi(m.group(0))
                break

        entries.append({
            "title": title,
            "authors": authors,
            "year": _year_of(_text(el, "dc", "date")),
            "venue": venue,
            "doi": doi,
            "abstract": _text(el, "dcterms", "abstract"),
            "tags": [t.text.strip() for t in el.findall(_q("dc", "subject")) if t.text],
            "type": _text(el, "z", "itemType"),
            "file": pdf_file,
            "file_reason": file_reason,
        })
    return entries


# ---------------- PDF 索引与配对 ----------------

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (s or "").lower()).strip()


def _sim(a: str, b: str) -> float:
    sa, sb = set(_norm(a).split()), set(_norm(b).split())
    if not sa or not sb:
        return 0.0
    score = len(sa & sb) / len(sa | sb)
    na, nb = _norm(a).replace(" ", ""), _norm(b).replace(" ", "")
    if na and nb and (na in nb or nb in na):  # 中文标题在文件名里整段出现
        score = max(score, 0.8)
    return score


def quick_pdf_info(path: Path) -> Dict[str, Any]:
    """只读前两页，拿到 DOI 和标题线索，避免整库解析。"""
    info = {"path": path, "name_norm": _norm(path.stem), "doi": "", "title": ""}
    try:
        doc = fitz.open(str(path))
        text = "\n".join(doc[i].get_text("text") for i in range(min(2, len(doc))))
        doc.close()
        m = DOI_RE.search(text)
        if m:
            info["doi"] = _clean_doi(m.group(0))
        info["title"] = _title_from_text(text)
    except Exception:  # noqa: BLE001
        pass
    return info


def _title_from_text(text: str) -> str:
    for line in text.splitlines()[:12]:
        s = line.strip()
        if 15 <= len(s) <= 220 and not re.match(r"(arxiv|doi|http|www|preprint|issn|copyright)", s, re.I):
            return s
    return ""


def build_pdf_index(root: Path, cache_path: Path = None) -> List[Dict[str, Any]]:
    """扫描 PDF 目录建索引。带 mtime 缓存，几千个文件分批跑时不用每次重扫。"""
    cache: Dict[str, Any] = {}
    if cache_path and cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cache = {}
    out = []
    for p in sorted(Path(root).rglob("*.pdf")):
        key = str(p)
        mtime = p.stat().st_mtime
        hit = cache.get(key)
        if hit and abs(hit.get("mtime", 0) - mtime) < 1:
            out.append({"path": p, "name_norm": hit["name_norm"], "doi": hit.get("doi", ""),
                        "title": hit.get("title", "")})
            continue
        info = quick_pdf_info(p)
        out.append(info)
        cache[key] = {"mtime": mtime, "name_norm": info["name_norm"],
                      "doi": info["doi"], "title": info["title"]}
    if cache_path:
        try:
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return out


def match(entries: List[Dict[str, Any]], pdfs: List[Dict[str, Any]]) -> Tuple[List[Tuple], int]:
    pool = list(pdfs)
    matched, unmatched = [], 0
    for e in entries:
        best, best_score = None, 0.0
        for p in pool:
            score = 0.0
            if e.get("doi") and p.get("doi") and e["doi"].lower() == p["doi"].lower():
                score = 1.0
            else:
                score = max(_sim(e.get("title", ""), p["name_norm"]),
                            _sim(e.get("title", ""), p.get("title", "")))
                year = str(e.get("year") or "")
                if e.get("authors") and year and year in p["name_norm"]:
                    fam = meta._family(e["authors"][0]["name"]) if e["authors"] else ""
                    if fam and fam in p["name_norm"]:
                        score = max(score, 0.65)
            if score > best_score:
                best, best_score = p, score
        if best and best_score >= 0.55:
            matched.append((e, best["path"], round(best_score, 2)))
            pool.remove(best)
        else:
            unmatched += 1
            matched.append((e, None, round(best_score, 2)))
    return matched, unmatched
