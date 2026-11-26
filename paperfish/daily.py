"""每日落位：新文献进来后，报告它落在哪、和谁互补、和谁打架、带来什么新词。"""
from __future__ import annotations

from typing import Any, Dict, List

from . import insight, llm

SYSTEM = (
    "你是科研助手，负责给“今天新入库的论文”写落位报告。只能用给定材料，"
    "不要编造文献或数据；每条判断带 P 编号。只输出 JSON。 /no_think"
)

TEMPLATE = """今天新入库 {n} 篇论文，以及它们在库里的最近邻。

{new_block}

最近邻（老文献）：
{neighbor_block}

请输出 JSON：
{{
  "clusters": [{{"name": "这批新文主要落在哪个研究方向", "papers": [1,2], "what": "它们在做什么"}}],
  "complements": [{{"new": 1, "old": 2, "why": "新文补了老文的哪个缺口"}}],
  "conflicts": [{{"new": 1, "old": 2, "point": "冲突点"}}],
  "new_terms": ["库里此前没有的概念/方法"],
  "actions": ["接下来一周该做的 3 件事，例如精读某篇、补某组数据、改某个模型假设"]
}}"""


def _neighbors(conn, pid: int, limit: int = 4) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """SELECT e2.src_id pid, COUNT(*) n
           FROM edges e1
           JOIN edges e2 ON e2.dst_type='concept' AND e2.dst_id=e1.dst_id
                        AND e2.rel='MENTIONS' AND e2.src_type='paper'
           WHERE e1.rel='MENTIONS' AND e1.src_type='paper' AND e1.src_id=? AND e2.src_id<>?
           GROUP BY e2.src_id ORDER BY n DESC LIMIT ?""",
        (pid, pid, limit),
    ).fetchall()
    return [{"id": int(r["pid"]), "shared": int(r["n"])} for r in rows]


def _new_concepts(conn, since: str) -> List[str]:
    rows = conn.execute(
        """SELECT DISTINCT c.name FROM edges e JOIN concepts c ON c.id=e.dst_id
           WHERE e.dst_type='concept' AND e.created_at>=?
             AND NOT EXISTS (SELECT 1 FROM edges e0 WHERE e0.dst_type='concept'
                             AND e0.dst_id=e.dst_id AND e0.created_at<?)
           LIMIT 20""",
        (since, since),
    ).fetchall()
    return [r["name"] for r in rows]


def run(conn, since: str, limit: int = 12, use_llm: bool = True) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT id FROM papers WHERE created_at>=? AND title IS NOT NULL ORDER BY created_at DESC LIMIT ?",
        (since, limit),
    ).fetchall()
    ids = [int(r["id"]) for r in rows]
    if not ids:
        return {"ok": False, "error": f"{since} 之后没有新入库文献", "markdown": ""}

    new_block, neighbor_block, nbr_map = [], [], {}
    for pid in ids:
        card = insight.brief(conn, pid)
        new_block.append(insight.brief_line(card))
        nbrs = _neighbors(conn, pid)
        nbr_map[pid] = nbrs
        for nb in nbrs[:3]:
            neighbor_block.append(f"P{nb['id']}（与新文 P{pid} 共享 {nb['shared']} 个概念）"
                                  f" {insight.short_cite(conn, nb['id'])}")

    terms = _new_concepts(conn, since)
    synth: Dict[str, Any] = {}
    note = ""
    if use_llm:
        try:
            synth = llm.chat_json(SYSTEM, TEMPLATE.format(
                n=len(ids), new_block="\n\n".join(new_block),
                neighbor_block="\n".join(neighbor_block) or "（暂无）"), max_tokens=2600)
        except Exception as exc:  # noqa: BLE001
            note = f"> 模型归纳失败：{type(exc).__name__}: {str(exc)[:80]}\n\n"

    lines = [f"# 每日落位 · {insight.today()}", "",
             f"新入库 {len(ids)} 篇（自 {since} 起）。", ""]
    if synth.get("clusters"):
        lines += ["## 落在哪里", ""]
        for c in synth["clusters"]:
            refs = "、".join(f"P{i}" for i in c.get("papers") or [])
            lines.append(f"- **{c.get('name','')}**：{c.get('what','')} [{refs}]")
        lines.append("")
    if synth.get("complements"):
        lines += ["## 补了什么缺口", ""]
        for c in synth["complements"]:
            lines.append(f"- P{c.get('new')} 补 P{c.get('old')}：{c.get('why','')}")
        lines.append("")
    if synth.get("conflicts"):
        lines += ["## 潜在冲突", ""]
        for c in synth["conflicts"]:
            lines.append(f"- P{c.get('new')} vs P{c.get('old')}：{c.get('point','')}")
        lines.append("")
    if terms:
        lines += ["## 新概念（库里第一次出现）", "", "、".join(terms), ""]
    if synth.get("actions"):
        lines += ["## 本周动作", ""]
        for a in synth["actions"]:
            lines.append(f"- {a}")
        lines.append("")

    lines += ["## 新文清单与最近邻", ""]
    for pid in ids:
        lines.append(f"- {insight.short_cite(conn, pid)}")
        for nb in nbr_map.get(pid, [])[:3]:
            lines.append(f"  - 邻近：{insight.short_cite(conn, nb['id'])}（共享 {nb['shared']} 概念）")
    lines.append("")

    md = note + "\n".join(lines)
    path = insight.save_report(f"每日_{since}_{insight.today()}.md", md, subdir="每日落位")
    conn.commit()
    return {"ok": True, "path": str(path), "markdown": md, "papers": ids, "new_terms": terms}
