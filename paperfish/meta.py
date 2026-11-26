"""元数据：以 OpenAlex 为准（作者、机构、引用数、参考文献），Crossref 兜底。

原则：身份信息（作者/机构/年份/DOI）不许由 LLM 生成。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

OPENALEX = "https://api.openalex.org/works"
UA = {"User-Agent": "paperfish/0.1 (mailto:researcher@example.com)"}
SELECT = "id,doi,title,publication_year,cited_by_count,authorships,primary_location,referenced_works,type"


def _get(url: str, timeout: int = 25) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (t or "").lower()).strip()


def _similar(a: str, b: str) -> float:
    sa, sb = set(_norm_title(a).split()), set(_norm_title(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _to_record(w: Dict[str, Any]) -> Dict[str, Any]:
    venue = ""
    pl = w.get("primary_location") or {}
    src = pl.get("source") or {}
    venue = src.get("display_name") or ""
    authors = []
    for i, a in enumerate(w.get("authorships") or []):
        insts = a.get("institutions") or []
        authors.append({
            "name": (a.get("author") or {}).get("display_name", ""),
            "position": i,
            "institutions": [{"name": x.get("display_name", ""), "country": x.get("country_code", "")}
                             for x in insts],
        })
    return {
        "doi": (w.get("doi") or "").replace("https://doi.org/", "").lower(),
        "title": w.get("title") or "",
        "year": w.get("publication_year"),
        "venue": venue,
        "cited_by": w.get("cited_by_count") or 0,
        "type": w.get("type") or "article",
        "referenced_works": w.get("referenced_works") or [],
        "authors": authors,
        "openalex_id": (w.get("id") or "").rsplit("/", 1)[-1],
    }


def lookup(title: str, doi: str = "", expected_year: int = None) -> Optional[Dict[str, Any]]:
    if doi:
        try:
            return _to_record(_get(f"{OPENALEX}/https://doi.org/{urllib.parse.quote(doi)}?select={SELECT}"))
        except Exception:  # noqa: BLE001
            pass
    if title:
        try:
            q = urllib.parse.quote(title[:200])
            data = _get(f"{OPENALEX}?search={q}&per-page=5&select={SELECT}")
            best, best_score = None, 0.0
            for w in data.get("results", []):
                s = _similar(title, w.get("title") or "")
                if s > best_score:
                    best, best_score = w, s
            if best and best_score >= 0.62 and _year_ok(best.get("publication_year"), expected_year):
                return _to_record(best)
        except Exception:  # noqa: BLE001
            pass
    return _crossref(title, doi, expected_year)


def _year_ok(year: Any, expected_year: int = None) -> bool:
    if not expected_year or not year:
        return True
    try:
        return abs(int(year) - int(expected_year)) <= 1
    except Exception:  # noqa: BLE001
        return True


def _crossref(title: str, doi: str = "", expected_year: int = None) -> Optional[Dict[str, Any]]:
    try:
        if doi:
            url = f"https://api.crossref.org/works/{urllib.parse.quote(doi)}"
            msg = _get(url)["message"]
        else:
            url = "https://api.crossref.org/works?rows=3&query.bibliographic=" + urllib.parse.quote(title[:200])
            msg = (_get(url)["message"]["items"] or [None])[0]
        if not msg:
            return None
        if not doi:
            got_title = (msg.get("title") or [""])[0]
            if _similar(title, got_title) < 0.62:
                return None
        authors = []
        for i, a in enumerate(msg.get("author") or []):
            insts = [{"name": x.get("name", ""), "country": ""} for x in a.get("affiliation") or []]
            authors.append({"name": f"{a.get('given','')} {a.get('family','')}".strip(),
                            "position": i, "institutions": insts})
        year = None
        for key in ("issued", "published", "published-print"):
            parts = (msg.get(key) or {}).get("date-parts")
            if parts and parts[0] and parts[0][0]:
                year = parts[0][0]
                break
        if not doi and not _year_ok(year, expected_year):
            return None
        return {
            "doi": (msg.get("DOI") or "").lower(),
            "title": (msg.get("title") or [""])[0],
            "year": year,
            "venue": (msg.get("container-title") or [""])[0],
            "cited_by": msg.get("is-referenced-by-count") or 0,
            "type": msg.get("type") or "article",
            "referenced_works": [r.get("DOI", "") for r in msg.get("reference") or []],
            "authors": authors,
        }
    except Exception:  # noqa: BLE001
        return None


def primary_institution(record: Dict[str, Any]) -> str:
    for a in record.get("authors") or []:
        for inst in a.get("institutions") or []:
            if inst.get("name"):
                return inst["name"]
    return ""


def _family(name: str) -> str:
    name = (name or "").strip()
    if "," in name:
        return name.split(",")[0].strip().lower()
    return (name.split() or [""])[-1].lower()


def enrich(record: Dict[str, Any]) -> Dict[str, Any]:
    """用 Zotero 导出的元数据为主，向 OpenAlex 补齐引用数、机构、参考文献。

    Zotero 里作者名通常带逗号（Last, First），这里按姓氏匹配 OpenAlex 的机构。
    """
    ref = lookup(record.get("title") or "", record.get("doi") or "")
    if not ref:
        return record
    record.setdefault("cited_by", ref.get("cited_by") or 0)
    record.setdefault("referenced_works", ref.get("referenced_works") or [])
    record.setdefault("openalex_id", ref.get("openalex_id"))
    if not record.get("year"):
        record["year"] = ref.get("year")
    if not record.get("venue"):
        record["venue"] = ref.get("venue")
    by_family = {}
    for a in ref.get("authors") or []:
        by_family.setdefault(_family(a.get("name", "")), a.get("institutions") or [])
    for a in record.get("authors") or []:
        if not a.get("institutions"):
            a["institutions"] = by_family.get(_family(a.get("name", "")), [])
    return record
