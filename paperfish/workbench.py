"""主题工作台：选文 → 证据表 → 共识 / 分歧 / 空白 → 可核查的综述骨架。"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from . import insight, llm

SYSTEM = (
    "你是严谨的科研综述助手。只能使用用户给出的论文卡内容，不得引入任何未提供的文献、"
    "数值或结论；无法判断时写“证据不足”。每一条判断都必须带 P 编号引用。"
    "只输出 JSON，不要 markdown 代码块。 /no_think"
)

TEMPLATE = """主题：{topic}

候选文献（共 {n} 篇，编号即引用标记）：
{briefs}

请输出 JSON：
{{
  "one_liner": "一句话判断：这个方向上大家到底在做什么、卡在哪",
  "consensus": [{{"claim": "已经被 ≥2 篇支持的共识", "papers": [1,2], "strength": "强|中|弱"}}],
  "conflicts": [{{"topic": "分歧点", "a": {{"paper": 1, "stance": "立场/数值"}},
                 "b": {{"paper": 2, "stance": "立场/数值"}}, "how_to_judge": "用什么实验或数据能判定谁对"}}],
  "gaps": [{{"gap": "没人做或做得很少的点", "why": "为什么值得做", "seeds": [1,2]}}],
  "reading_order": [{{"paper": 1, "reason": "先读它的理由"}}],
  "outline": [{{"section": "综述小节标题", "points": ["要点"], "papers": [1,2]}}],
  "cautions": ["数据/方法上的坑，例如样本量、菌株代表性、模型外推范围"]
}}"""


def _briefs(conn, ids: List[int]) -> str:
    parts = []
    for pid in ids:
        card = insight.brief(conn, pid)
        line = insight.brief_line(card)
        if not line:
            continue
        innov = "；".join((i.get("what") or "") for i in (card.get("innovation") or [])[:2])
        reuse = "；".join((card.get("reusable") or [])[:2])
        if innov:
            line += f"\n  创新：{innov}"
        if reuse:
            line += f"\n  可复用：{reuse}"
        parts.append(line)
    return "\n\n".join(parts)


def _render(topic: str, picked: List[Dict[str, Any]], conn, synth: Dict[str, Any]) -> str:
    n = len(picked)
    lines = [f"# 主题工作台 · {topic}", ""]
    lines.append(f"生成时间：{insight.today()}　选文 {n} 篇（按概念命中 + 全文命中 + 激活度排序）")
    lines.append("")
    if synth.get("one_liner"):
        lines.append(f"**一句话判断**：{synth['one_liner']}")
        lines.append("")

    def refs(ids):
        return "、".join(f"P{i}" for i in ids if i)

    if synth.get("consensus"):
        lines += ["## 共识", ""]
        for c in synth["consensus"]:
            lines.append(f"- {c.get('claim','')}　[{refs(c.get('papers') or [])}]（{c.get('strength','')}）")
        lines.append("")

    if synth.get("conflicts"):
        lines += ["## 分歧", ""]
        for c in synth["conflicts"]:
            a, b = c.get("a") or {}, c.get("b") or {}
            lines.append(f"- **{c.get('topic','')}**：P{a.get('paper')} 认为 {a.get('stance','')}；"
                         f"P{b.get('paper')} 认为 {b.get('stance','')}")
            lines.append(f"  - 判定方法：{c.get('how_to_judge','')}")
        lines.append("")

    if synth.get("gaps"):
        lines += ["## 空白与机会", ""]
        for g in synth["gaps"]:
            lines.append(f"- **{g.get('gap','')}**　为什么值得做：{g.get('why','')}　[依据 {refs(g.get('seeds') or [])}]")
        lines.append("")

    if synth.get("reading_order"):
        lines += ["## 建议阅读顺序", ""]
        for i, r in enumerate(synth["reading_order"], 1):
            lines.append(f"{i}. {insight.short_cite(conn, int(r.get('paper', 0)))} — {r.get('reason','')}")
        lines.append("")

    if synth.get("outline"):
        lines += ["## 综述提纲（可直接扩写）", ""]
        for sec in synth["outline"]:
            lines.append(f"### {sec.get('section','')}")
            for p in sec.get("points") or []:
                lines.append(f"- {p}")
            if sec.get("papers"):
                lines.append(f"- 支撑文献：{refs(sec.get('papers') or [])}")
            lines.append("")

    lines += ["## 证据表", ""]
    lines.append("| 引用 | 文献 | 对象 | 方法 | 关键结论 | 局限 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for pid in [p["id"] for p in picked]:
        card = insight.brief(conn, pid)
        methods = "、".join((m.get("name") or "") for m in (card.get("methods") or [])[:2])
        finds = "；".join((f.get("claim") or "") for f in (card.get("findings") or [])[:1])
        lims = "；".join((card.get("limitations") or [])[:1])
        title = (card.get("title") or "")[:46]
        lines.append(f"| P{pid} | {title}（{card.get('year') or '?'}） | {card.get('object') or '-'} "
                     f"| {methods or '-'} | {finds or '-'} | {lims or '-'} |")
    lines.append("")

    if synth.get("cautions"):
        lines += ["## 证据边界", ""]
        for c in synth["cautions"]:
            lines.append(f"- {c}")
        lines.append("")

    lines += ["## 参考文献", ""]
    for pid in [p["id"] for p in picked]:
        lines.append(f"- {insight.short_cite(conn, pid)}　doi: {_doi(conn, pid) or '—'}")
    return "\n".join(lines)


def _doi(conn, pid: int) -> str:
    row = conn.execute("SELECT doi FROM papers WHERE id=?", (pid,)).fetchone()
    return (row["doi"] or "") if row else ""


def run(conn, topic: str, limit: int = 12, min_year: int = 0,
        use_llm: bool = True) -> Dict[str, Any]:
    picked = insight.select_topic(conn, topic, limit=limit, min_year=min_year)
    if not picked:
        return {"ok": False, "error": f"库里没有和「{topic}」对得上的文献", "markdown": ""}
    ids = [p["id"] for p in picked]
    briefs = _briefs(conn, ids)

    synth: Dict[str, Any] = {}
    note = ""
    if use_llm:
        try:
            synth = llm.chat_json(SYSTEM, TEMPLATE.format(topic=topic, n=len(ids), briefs=briefs),
                                  max_tokens=3200)
        except Exception as exc:  # noqa: BLE001
            note = f"> 模型归纳失败（{type(exc).__name__}: {str(exc)[:80]}），以下只有证据表。\n\n"
    md = note + _render(topic, picked, conn, synth)
    path = insight.save_report(f"主题_{insight.slug(topic)}_{insight.today()}.md", md, subdir="主题工作台")
    conn.commit()
    return {"ok": True, "path": str(path), "markdown": md, "papers": ids, "synth": synth}
