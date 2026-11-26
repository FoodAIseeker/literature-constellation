"""记忆曲线：按遗忘曲线把“重要但快忘”的文献捞出来，强制回看。"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List

from . import db, insight

INTERVALS = [1, 3, 7, 16, 35, 60]


def seed(conn, n: int = 20) -> int:
    """首次运行时，按重要度给一批文献排期。"""
    have = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    if have:
        return 0
    rows = conn.execute(
        """SELECT p.id, COUNT(e.id) AS deg, p.cited_by
           FROM papers p JOIN edges e ON e.src_type='paper' AND e.src_id=p.id AND e.rel='MENTIONS'
           WHERE p.title IS NOT NULL GROUP BY p.id
           ORDER BY deg DESC, COALESCE(p.cited_by,0) DESC LIMIT ?""", (n,)
    ).fetchall()
    today = date.today().isoformat()
    for r in rows:
        conn.execute("INSERT OR REPLACE INTO reviews(paper_id, level, due, last) VALUES (?,?,?,NULL)",
                     (int(r["id"]), 0, today))
    conn.commit()
    return len(rows)


def due(conn, n: int = 5) -> List[Dict[str, Any]]:
    today = date.today().isoformat()
    rows = conn.execute(
        """SELECT r.paper_id, r.level, r.due, p.title, p.year, p.venue, p.card_json, p.activation
           FROM reviews r JOIN papers p ON p.id=r.paper_id
           WHERE r.due<=? ORDER BY r.level ASC, COALESCE(p.activation,1) DESC LIMIT ?""",
        (today, n),
    ).fetchall()
    out = []
    for r in rows:
        card = db.get_card(conn, int(r["paper_id"]))
        out.append({
            "id": int(r["paper_id"]), "level": int(r["level"]), "due": r["due"],
            "title": r["title"], "year": r["year"], "venue": r["venue"],
            "question": card.get("problem") or "",
            "finding": "；".join((f.get("claim") or "") for f in (card.get("findings") or [])[:2]),
            "limit": "；".join((card.get("limitations") or [])[:1]),
        })
    return out


def mark(conn, ids: List[int]) -> int:
    today = date.today()
    done = 0
    for pid in ids:
        row = conn.execute("SELECT level FROM reviews WHERE paper_id=?", (pid,)).fetchone()
        level = int(row["level"]) if row else 0
        nxt = INTERVALS[min(level, len(INTERVALS) - 1)]
        conn.execute("UPDATE reviews SET level=?, due=?, last=? WHERE paper_id=?",
                     (level + 1, (today + timedelta(days=nxt)).isoformat(), today.isoformat(), pid))
        done += 1
    conn.commit()
    return done


def render(items: List[Dict[str, Any]]) -> str:
    if not items:
        return "今天没有到期的复习。"
    lines = [f"# 今日复习 · {insight.today()}", "",
             "顺序：先看问题自己回忆，再核对结论；想不起来就点开原文对应段落。", ""]
    for i, it in enumerate(items, 1):
        lines.append(f"## {i}. {it['title']}")
        lines.append(f"　{it['year'] or '?'} · {(it['venue'] or '')[:34]} · 第 {it['level']+1} 轮")
        lines.append(f"- 问题：{it['question'] or '（卡片缺问题字段）'}")
        lines.append(f"- 它给出的答案：{it['finding'] or '（无总结论）'}")
        if it["limit"]:
            lines.append(f"- 别忘了它的局限：{it['limit']}")
        lines.append(f"- 标记已复习：`python -m paperfish review --done {it['id']}`")
        lines.append("")
    return "\n".join(lines)


def stats(conn) -> Dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    today = date.today().isoformat()
    due_n = conn.execute("SELECT COUNT(*) FROM reviews WHERE due<=?", (today,)).fetchone()[0]
    levels = {int(r["level"]): int(r["n"]) for r in conn.execute(
        "SELECT level, COUNT(*) n FROM reviews GROUP BY level")}
    return {"排期总数": total, "今日到期": due_n, "各轮次": levels,
            "已完成": conn.execute("SELECT COUNT(*) FROM reviews WHERE last IS NOT NULL").fetchone()[0]}
