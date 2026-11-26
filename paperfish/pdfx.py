"""PDF 抽取与切段：优先 PyMuPDF，抽不出字符再走 OCR。"""
from __future__ import annotations

import bisect
import re
from pathlib import Path
from typing import Dict, List, Tuple

from . import config

try:  # PyMuPDF 1.24+ 推荐 pymupdf，老版本仍是 fitz
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>\]]+")

SECTION_PATTERNS = [
    ("abstract", r"^(abstract|摘\s*要)\b"),
    ("introduction", r"^(1\.?\s*)?(introduction|引\s*言|前\s*言|绪\s*论)\b"),
    ("methods", r"^(2\.?\s*)?(materials and methods|methods|methodology|材料与方法|材料和方法|方\s*法)\b"),
    ("results", r"^(3\.?\s*)?(results|结\s*果)\b"),
    ("discussion", r"^(4\.?\s*)?(discussion|讨\s*论)\b"),
    ("conclusion", r"^(5\.?\s*)?(conclusions?|结\s*论|总结)\b"),
    ("references", r"^(references|bibliography|参考文献)\b"),
    ("ack", r"^(acknowledge?ments?|致\s*谢)\b"),
]


def _ocr_page(page) -> str:
    try:  # 只有装了 pytesseract 才会走到这里
        import pytesseract
        from PIL import Image
        import io

        pix = page.get_pixmap(dpi=200)
        return pytesseract.image_to_string(Image.open(io.BytesIO(pix.tobytes("png"))), lang="eng+chi_sim")
    except Exception:  # noqa: BLE001
        return ""


def _title_by_font(page) -> str:
    """按字号找标题：首页最大字号的那几行通常就是标题，能避开 arXiv/DOI 页眉。"""
    try:
        blocks = page.get_text("dict").get("blocks", [])
    except Exception:  # noqa: BLE001
        return ""
    cands = []
    for b in blocks:
        for line in b.get("lines", []):
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            size = max((s.get("size", 0) for s in line.get("spans", [])), default=0)
            if 15 <= len(text) <= 250 and size > 0 and not re.match(
                    r"(arxiv|doi|http|www|preprint|issn|copyright)", text, flags=re.I):
                cands.append((size, text))
    if not cands:
        return ""
    top = max(c[0] for c in cands)
    for size, text in cands:
        if size >= top * 0.85 and len(text) >= 25:
            return text
    return ""


def extract_text(pdf_path: Path) -> Tuple[List[str], str, str]:
    """返回 (每页文本, 全文拼接文本, 标题线索)。页码从 1 开始。"""
    doc = fitz.open(config.resolve_path(str(pdf_path)))
    pages: List[str] = []
    title_hint = ""
    for idx, page in enumerate(doc):
        txt = page.get_text("text") or ""
        if len(txt.strip()) < 40:  # 扫描件兜底
            txt = _ocr_page(page) or txt
        pages.append(txt)
        if idx == 0 and not title_hint:
            title_hint = _title_by_font(page)
    doc.close()
    return pages, "\n".join(pages), title_hint


_REF_HEAD = re.compile(
    r"^\s*(references|bibliography|works\s+cited|literature\s+cited|参考文献|引用文献)\s*[:：]?\s*$",
    re.I)


def _before_references(text: str) -> str:
    """参考文献段里的 DOI 属于别人，抽本文 DOI 前先切掉这一段。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _REF_HEAD.match(line.strip()):
            return "\n".join(lines[:i])
    return text


def find_doi(text: str) -> str:
    head = _before_references(text[:4000])
    for line in head.splitlines():
        # 参考文献条目常以 [1] / 1. 开头，这类行里的 DOI 是引用的别人的
        if re.match(r"^\s*(\[\d+\]|\d+[.)])\s", line):
            continue
        m = DOI_RE.search(line)
        if m:
            return m.group(0).rstrip(".,;)")
    return ""


def _page_offsets(pages: List[str]) -> List[int]:
    offsets, acc = [], 0
    for p in pages:
        offsets.append(acc)
        acc += len(p) + 1
    return offsets


def _page_of(offset: int, offsets: List[int]) -> int:
    return bisect.bisect_right(offsets, offset)


def split_sections(full_text: str) -> Dict[str, str]:
    lines = full_text.splitlines()
    sections: Dict[str, List[str]] = {"body": []}
    current = "body"
    for line in lines:
        s = line.strip()
        if not s or len(s) > 90:
            sections[current].append(line)
            continue
        for name, pat in SECTION_PATTERNS:
            if re.match(pat, s, flags=re.I):
                current = name
                sections.setdefault(current, [])
                break
        else:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items() if v}


def chunks_with_pages(sections: Dict[str, str], pages: List[str]) -> List[Dict[str, object]]:
    full = "\n".join(pages)
    offsets = _page_offsets(pages)
    out: List[Dict[str, object]] = []
    for name, text in sections.items():
        if name in ("references", "ack") or len(text) < 80:
            continue
        pos = 0
        while pos < len(text):
            piece = text[pos:pos + config.CHUNK_SIZE]
            if piece.strip():
                found = full.find(piece[:60])
                page = _page_of(found, offsets) if found >= 0 else 0
                out.append({"section": name, "page": page, "text": piece})
            pos += config.CHUNK_SIZE - config.CHUNK_OVERLAP
    return out


def build_excerpt(sections: Dict[str, str], budget: int = None) -> str:
    """给 LLM 的输入：摘要 + 引言前半 + 方法首段 + 结论。控制在 token 预算内。"""
    budget = budget or config.EXTRACT_CHAR_BUDGET
    parts = []
    for name, limit in (("abstract", 2500), ("introduction", 4000), ("methods", 1500),
                        ("results", 2000), ("discussion", 2000), ("conclusion", 2500)):
        text = sections.get(name, "")
        if text:
            parts.append(f"## {name.upper()}\n{text[:limit]}")
    joined = "\n\n".join(parts) or "\n\n".join(sections.values())[:budget]
    return joined[:budget]
