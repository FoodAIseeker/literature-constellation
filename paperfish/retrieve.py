"""检索层：FTS5 + 向量 + 图扩散三路召回，RRF 融合，卡片级回答。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from . import config, db, llm

RRF_K = 60
ROUTE_WEIGHT = {"fts": 1.0, "vec": 1.0, "graph": 0.8}


def _fts_expr(q: str) -> str:
    terms = [t for t in re.split(r"[^\w\u4e00-\u9fff]+", q) if len(t) >= 2]
    if not terms:
        return ""
    return " OR ".join(f'"{t}"' for t in terms[:8])


def fts_search(conn, q: str, limit: int = 40) -> List[int]:
    expr = _fts_expr(q)
    if not expr:
        return []
    try:
        rows = conn.execute(
            "SELECT paper_id FROM fts_papers WHERE fts_papers MATCH ? ORDER BY bm25(fts_papers) LIMIT ?",
            (expr, limit),
        ).fetchall()
        return [int(r["paper_id"]) for r in rows]
    except Exception:  # noqa: BLE001
        return []


def vec_search(conn, q: str, limit: int = 40) -> List[int]:
    import numpy as np

    import numpy as _np
    if not conn.execute("SELECT 1 FROM vec WHERE kind='card' LIMIT 1").fetchone():
        return []                      # 库里还没写过向量，不必白跑一次请求
    qv = _np.asarray(llm.embed([q])[0], dtype=_np.float32)
    ids, mat = db.load_matrix(conn, "card", dim=int(qv.shape[0]))
    if not ids:
        return []                      # 库里是别的维度，说明换过嵌入模型，需要重建
    qv = _np.nan_to_num(qv, nan=0.0, posinf=0.0, neginf=0.0)
    norm = float(np.linalg.norm(qv)) or 1.0
    scores = mat @ (qv / norm)
    order = np.argsort(-scores)[:limit]
    return [ids[i] for i in order]


def graph_expand(conn, seeds: List[int], limit: int = 30) -> Dict[int, float]:
    seeds = [s for s in seeds if s][:15]
    if not seeds:
        return {}
    ph = ",".join("?" * len(seeds))
    rows = conn.execute(
        f"""SELECT e2.src_id AS pid, SUM(e1.weight * e2.weight) AS s
            FROM edges e1
            JOIN edges e2 ON e2.dst_type = e1.dst_type AND e2.dst_id = e1.dst_id
                          AND e2.rel = 'MENTIONS' AND e2.src_type = 'paper'
            WHERE e1.rel = 'MENTIONS' AND e1.src_type = 'paper' AND e1.src_id IN ({ph})
            GROUP BY e2.src_id ORDER BY s DESC LIMIT ?""",
        (*seeds, limit),
    ).fetchall()
    return {int(r["pid"]): float(r["s"]) for r in rows if int(r["pid"]) not in seeds}


_STOP = ("有哪些", "是什么", "什么", "如何", "怎么", "为什么", "是否", "哪些",
         "介绍一下", "研究", "文献", "论文", "综述", "进展", "方面", "相关",
         "的", "了", "与", "和", "及", "在", "对", "吗", "呢", "请", "帮我")


def rewrite_query(q: str) -> list:
    """长句拆成可检索的短片段：整句搜不到时按长度从长到短逐个试。"""
    t = re.sub(r"[^\w\u4e00-\u9fff]+", " ", str(q or ""))
    for w in _STOP:
        t = t.replace(w, " ")
    segs = [x for x in t.split() if len(x) >= 2]
    out = []
    for seg in segs:
        if re.search(r"[A-Za-z]", seg):
            out.append(seg)
            continue
        n = len(seg)
        for L in range(min(6, n), 1, -1):
            for i in range(n - L + 1):
                out.append(seg[i:i + L])
    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq[:40]


def search(conn, q: str, top_k: int = 8) -> List[Dict[str, Any]]:
    q = (q or "").strip()
    fts_ids = fts_search(conn, q)
    if not fts_ids and q:
        for term in rewrite_query(q):
            try:
                ids = fts_search(conn, term)
            except Exception:  # noqa: BLE001
                ids = []
            if ids:
                fts_ids = ids
                break
    routes: Dict[str, List[int]] = {"fts": fts_ids}
    try:
        routes["vec"] = vec_search(conn, q)
    except Exception:  # noqa: BLE001  没有向量端点就只走关键词 + 图扩散
        routes["vec"] = []
    seeds = routes["fts"][:8] + routes["vec"][:8]
    routes["graph"] = list(graph_expand(conn, seeds).keys())

    fused: Dict[int, float] = {}
    hits: Dict[int, List[str]] = {}
    for name, ids in routes.items():
        for rank, pid in enumerate(ids):
            fused[pid] = fused.get(pid, 0.0) + ROUTE_WEIGHT[name] / (RRF_K + rank + 1)
            hits.setdefault(pid, []).append(name)

    if not fused:
        return []

    papers = {r["id"]: r for r in conn.execute(
        f"SELECT * FROM papers WHERE id IN ({','.join('?' * len(fused))})", tuple(fused))}
    results = []
    for pid, score in fused.items():
        row = papers.get(pid)
        if not row:
            continue
        card = db.get_card(conn, pid)
        results.append({
            "paper_id": pid, "score": round(score, 4), "routes": hits.get(pid, []),
            "title": row["title"], "year": row["year"], "venue": row["venue"],
            "doi": row["doi"], "activation": row["activation"], "card": card,
            "authors": _authors(conn, pid),
        })
    results.sort(key=lambda r: -(r["score"] * (0.7 + 0.3 * min(r["activation"] or 0, 5))))
    return results[:top_k]


def _authors(conn, pid: int) -> str:
    rows = conn.execute(
        """SELECT a.name, i.name AS inst FROM paper_authors pa
           JOIN authors a ON a.id = pa.author_id
           LEFT JOIN institutions i ON i.id = pa.inst_id
           WHERE pa.paper_id=? ORDER BY pa.position""", (pid,)).fetchall()
    if not rows:
        return ""
    first = rows[0]["name"] + (f" ({rows[0]['inst']})" if rows[0]["inst"] else "")
    return first + (f" 等 {len(rows)} 人" if len(rows) > 1 else "")


def paper_brief(conn, pid: int) -> str:
    row = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if not row:
        return ""
    card = db.get_card(conn, pid)
    lines = [f"标题：{row['title']}", f"年份/期刊：{row['year']} {row['venue']}  DOI: {row['doi'] or '-'}",
             f"作者：{_authors(conn, pid)}"]
    for label, key in (("问题", "problem"), ("缺口", "gap"), ("对象", "object")):
        if card.get(key):
            lines.append(f"{label}：{card[key]}")
    if card.get("methods"):
        lines.append("方法：" + "；".join(f"{m['name']}({m['category']})" for m in card["methods"]))
    if card.get("innovation"):
        lines.append("创新：" + "；".join(f"{i['what']} vs {i['vs']}" for i in card["innovation"]))
    if card.get("findings"):
        lines.append("结论：" + "；".join(f"{f['claim']} {f['value']}" for f in card["findings"]))
    if card.get("limitations"):
        lines.append("局限：" + "；".join(card["limitations"]))
    if card.get("reusable"):
        lines.append("可复用：" + "；".join(card["reusable"]))
    return "\n".join(lines)


def answer(conn, q: str, top_k: int = 8, model: str = None) -> Tuple[str, List[Dict[str, Any]]]:
    hits = search(conn, q, top_k=top_k)
    if not hits:
        return "库里还没有能对上的论文。先投几篇试试：`python -m paperfish add <目录>`", []
    context = "\n\n".join(f"[P{i+1}] {paper_brief(conn, h['paper_id'])}" for i, h in enumerate(hits))
    system = (
        "你是科研文献助手。只依据给出的论文卡回答，不得补充卡片里没有的内容。"
        "每条结论后用 [P1] 这样的编号标注来源，可多个。若卡片信息不足以回答，直接说缺什么。"
    )
    user = f"问题：{q}\n\n论文卡：\n{context}"
    text = llm.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                    model=model, max_tokens=1200)
    for h in hits:
        conn.execute("UPDATE papers SET use_count=COALESCE(use_count,0)+1, last_used=? WHERE id=?",
                     (db.now(), h["paper_id"]))
    conn.commit()
    return text, hits


def stats(conn) -> Dict[str, Any]:
    def one(sql, *args):
        return conn.execute(sql, args).fetchone()[0]
    return {
        "论文总数": one("SELECT COUNT(*) FROM papers"),
        "待复核": one("SELECT COUNT(*) FROM papers WHERE status='needs_review'"),
        "概念节点": one("SELECT COUNT(*) FROM concepts"),
        "关系边": one("SELECT COUNT(*) FROM edges"),
        "段落块": one("SELECT COUNT(*) FROM chunks"),
        "有 DOI": one("SELECT COUNT(*) FROM papers WHERE doi IS NOT NULL AND doi<>''"),
        "有机构": one("SELECT COUNT(DISTINCT paper_id) FROM paper_authors WHERE inst_id IS NOT NULL"),
        "平均激活度": round(one("SELECT AVG(activation) FROM papers") or 0, 3),
        "top 概念": [dict(r) for r in conn.execute(
            "SELECT name, kind, paper_count FROM concepts ORDER BY paper_count DESC LIMIT 10")],
    }
