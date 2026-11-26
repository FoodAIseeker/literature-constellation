"""科研用法层共用件：选文、卡片摘要、BibTeX、缓存与报告落盘。"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config, db

REPORT_ROOT = config.ROOT.parent / "分析报告"


# ---------- 缓存（LLM 结果不必每次重算） ----------

def cache_get(conn, key: str) -> Optional[Any]:
    row = conn.execute("SELECT payload FROM cache WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload"])
    except json.JSONDecodeError:
        return None


def cache_put(conn, key: str, payload: Any) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO cache(key, payload, ts) VALUES (?,?,?)",
        (key, json.dumps(payload, ensure_ascii=False), db.now()),
    )


# ---------- 论文卡 ----------

def brief(conn, pid: int) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT id,title,year,venue,doi,abstract,card_json FROM papers WHERE id=?", (pid,)
    ).fetchone()
    if not row:
        return {}
    try:
        card = json.loads(row["card_json"] or "{}")
    except json.JSONDecodeError:
        card = {}
    card.update({
        "id": int(row["id"]), "title": row["title"], "year": row["year"],
        "venue": row["venue"], "doi": row["doi"],
        "abstract": (row["abstract"] or "")[:900],
    })
    return card


def brief_line(card: Dict[str, Any], width: int = 40) -> str:
    """压成一行，喂给 LLM 时省 token。"""
    if not card:
        return ""
    methods = "、".join((m.get("name") or "") for m in (card.get("methods") or [])[:3])
    finds = "；".join((f.get("claim") or "") for f in (card.get("findings") or [])[:2])
    lims = "；".join((card.get("limitations") or [])[:2])
    return (
        f"P{card['id']} 《{card['title']}》{card.get('year') or ''} {(card.get('venue') or '')[:24]}\n"
        f"  问题：{card.get('problem') or '-'}\n"
        f"  对象：{card.get('object') or '-'}\n"
        f"  方法：{methods or '-'}\n"
        f"  结论：{finds or '-'}\n"
        f"  局限：{lims or '-'}"
    )


def short_cite(conn, pid: int) -> str:
    row = conn.execute("SELECT title,year,venue,doi FROM papers WHERE id=?", (pid,)).fetchone()
    if not row:
        return f"P{pid}"
    return f"P{pid} {row['title'][:50]}（{row['year'] or '?'}, {(row['venue'] or '')[:20]}）"


# ---------- 选文 ----------


# 中文口语/论文常用词 → 库里常见的英文概念名；用于中文提问命中英文概念
ZH2EN = {
    "李斯特菌": "listeria", "单增李斯特菌": "listeria monocytogenes",
    "单核细胞增生李斯特菌": "listeria monocytogenes", "沙门氏菌": "salmonella",
    "大肠杆菌": "coli", "金黄色葡萄球菌": "staphylococcus aureus",
    "蜡样芽胞杆菌": "bacillus cereus", "机器学习": "machine learning",
    "深度学习": "deep learning", "迁移学习": "transfer learning",
    "随机森林": "random forest", "神经网络": "neural network",
    "卷积": "convolutional", "预测微生物学": "predictive microbiology",
    "生长预测": "growth prediction", "生长动力学": "growth",
    "食品安全": "food safety", "风险评估": "risk assessment",
    "定量风险评估": "quantitative risk", "蒙特卡洛": "monte carlo",
    "电子鼻": "electronic nose", "光谱": "spectral", "近红外": "near infrared",
    "冷链": "cold chain", "即食": "ready-to-eat", "乳制品": "dairy",
    "肉制品": "meat", "鲜切": "fresh-cut", "食源性疾病": "foodborne",
    "抗菌": "antimicrobial", "耐药": "resistance", "生物膜": "biofilm",
    "大数据": "big data", "物联网": "internet of things",
}


def expand_terms(topic: str) -> List[str]:
    """把中文词映射成库里的英文概念名，避免中文提问在老外文献里检索不到。"""
    extra = []
    for zh, en in ZH2EN.items():
        if zh in topic:
            extra.append(en)
    return extra


def _tokens(topic: str) -> List[str]:
    return [t for t in re.split(r"[^\w\u4e00-\u9fff]+", topic) if len(t) >= 2]


def concepts_hit(conn, topic: str, limit: int = 40) -> List[Dict[str, Any]]:
    out, seen = [], set()
    terms = _tokens(topic) + expand_terms(topic)
    for t in terms:
        for row in conn.execute(
            "SELECT id,name,kind,paper_count FROM concepts WHERE name LIKE ? "
            "ORDER BY paper_count DESC LIMIT ?", (f"%{t}%", limit),
        ):
            if row["id"] not in seen:
                seen.add(row["id"])
                out.append(dict(row))
    return out


def papers_for_concepts(conn, concept_ids: List[int]) -> Dict[int, int]:
    if not concept_ids:
        return {}
    ph = ",".join("?" * len(concept_ids))
    rows = conn.execute(
        f"SELECT src_id pid, COUNT(*) n FROM edges WHERE rel='MENTIONS' AND src_type='paper' "
        f"AND dst_type='concept' AND dst_id IN ({ph}) GROUP BY src_id",
        tuple(concept_ids),
    ).fetchall()
    return {int(r["pid"]): int(r["n"]) for r in rows}


def hit_dict(conn, pid: int) -> Dict[str, Any]:
    from . import db as _db, retrieve as _rt
    row = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if not row:
        return {}
    return {"paper_id": pid, "score": 0.0, "routes": ["concept"], "title": row["title"],
            "year": row["year"], "venue": row["venue"], "doi": row["doi"],
            "activation": row["activation"], "card": _db.get_card(conn, pid),
            "authors": _rt._authors(conn, pid)}


def rank_papers(conn, text: str, limit: int = 12) -> List[Dict[str, Any]]:
    """概念命中优先 + FTS 名次 + 激活度；比纯向量更贴“我知道我要哪篇”。"""
    from . import retrieve as _rt
    cs = concepts_hit(conn, text)
    by = papers_for_concepts(conn, [c["id"] for c in cs])
    fts = _rt.fts_search(conn, text, limit=60)
    score = {}
    for pid, n in by.items():
        score[pid] = score.get(pid, 0.0) + 2.8 * min(n, 4)
    for rank, pid in enumerate(fts):
        score[pid] = score.get(pid, 0.0) + 2.2 / (1 + rank / 8)
    for pid in score:
        act = conn.execute("SELECT activation FROM papers WHERE id=?", (pid,)).fetchone()
        if act and act["activation"]:
            score[pid] += 0.35 * min(act["activation"], 5)
    order = sorted(score.items(), key=lambda kv: -kv[1])[:limit]
    out = []
    for pid, sc in order:
        h = hit_dict(conn, pid)
        if h:
            h["score"] = round(sc, 3)
            out.append(h)
    return out

def select_topic(conn, topic: str, limit: int = 12,
                 min_year: int = 0) -> List[Dict[str, Any]]:
    """按概念命中、全文命中、激活度与新颖度综合选文，并限制同刊扎堆。"""
    from . import retrieve

    cs = concepts_hit(conn, topic)
    by_concept = papers_for_concepts(conn, [c["id"] for c in cs])
    fts = retrieve.fts_search(conn, topic, limit=60)

    # 主题里点了具体对象（菌/物种/材料）时，先按对象筛一遍，避免“机器学习”这种大词把别的领域拖进来
    obj_ids = [c["id"] for c in cs if c["kind"] in ("organism", "object", "material")
               and (c["paper_count"] or 0) <= 80]
    must = papers_for_concepts(conn, obj_ids) if obj_ids else {}

    scored = {}
    for pid, n in by_concept.items():
        scored[pid] = scored.get(pid, 0.0) + 2.6 * min(n, 4)
    for rank, pid in enumerate(fts):
        scored[pid] = scored.get(pid, 0.0) + 1.2 / (1 + rank / 8)

    if must and len(must) >= 4:
        scored = {pid: sc + 1.0 for pid, sc in scored.items() if pid in must}

    rows = conn.execute("SELECT id,title,year,venue,activation,cited_by FROM papers").fetchall()
    meta = {int(r["id"]): r for r in rows}

    out = []
    for pid, sc in scored.items():
        m = meta.get(pid)
        if not m:
            continue
        if min_year and (m["year"] or 0) < min_year:
            continue
        score = sc + 0.35 * float(m["activation"] or 1.0) + 0.02 * min(m["cited_by"] or 0, 50)
        if (m["year"] or 0) >= 2022:
            score += 0.4
        if not m["title"]:
            continue
        out.append({"id": pid, "score": round(score, 3), "title": m["title"],
                    "year": m["year"], "venue": m["venue"]})

    out.sort(key=lambda d: -d["score"])
    picked, venue_count = [], {}
    for item in out:
        v = (item.get("venue") or "")[:28]
        if v and venue_count.get(v, 0) >= 3:
            continue
        picked.append(item)
        venue_count[v] = venue_count.get(v, 0) + 1
        if len(picked) >= limit:
            break
    return picked


# ---------- BibTeX ----------

def bibtex(conn, pid: int, key: Optional[str] = None) -> str:
    row = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if not row:
        return ""
    authors = [r["name"] for r in conn.execute(
        "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
        "WHERE pa.paper_id=? ORDER BY pa.position", (pid,))]
    first = (authors[0].split()[-1] if authors else "anon")
    year = row["year"] or ""
    key = key or f"{re.sub(r'[^A-Za-z]', '', first).lower() or 'anon'}{year}"
    fields = [
        f"  title = {{{row['title']}}}",
        f"  author = {{{' and '.join(authors[:12])}}}",
        f"  journal = {{{row['venue'] or ''}}}",
        f"  year = {{{year}}}",
    ]
    if row["doi"]:
        fields.append(f"  doi = {{{row['doi']}}}")
    return "@article{" + key + ",\n" + ",\n".join(fields) + "\n}"


# ---------- 报告落盘 ----------

def slug(text: str, limit: int = 24) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-")
    return (s or "report")[:limit]


def save_report(name: str, body: str, subdir: str = "") -> Path:
    target = REPORT_ROOT / subdir if subdir else REPORT_ROOT
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    path.write_text(body, encoding="utf-8")
    return path


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")
