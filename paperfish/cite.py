"""写作支撑：给一段论点，挑出最该引的几篇，并生成可粘贴的句子与 BibTeX。"""
from __future__ import annotations

from typing import Any, Dict, List

from . import insight, llm, retrieve

SYSTEM = (
    "你是论文写作助手。只依据给出的论文卡判断引用关系，不得编造文献、数值或结论。"
    "如果某篇只是主题相近但不支持该论点，标为“对照”或“反例”，不要硬说支持。只输出 JSON。 /no_think"
)

TEMPLATE = """我准备写进论文的句子/论点：
{text}

候选文献：
{cands}

请输出 JSON：
{{
  "judgement": "这句话目前有没有文献支撑（有/部分/没有），一句话说明",
  "picks": [{{"paper": 3, "role": "支持|方法依据|对照|反例", "why": "为什么该引它",
              "sentence": "可写进论文的一句话（中文，结尾带 [P3]）"}}],
  "missing": ["要让这句话站得住，库里还缺哪类证据"]
}}"""


def _cands(conn, hits: List[Dict[str, Any]]) -> str:
    parts = []
    for h in hits:
        card = h.get("card") or {}
        methods = "、".join((m.get("name") or "") for m in (card.get("methods") or [])[:2])
        finds = "；".join((f.get("claim") or "") for f in (card.get("findings") or [])[:2])
        lims = "；".join((card.get("limitations") or [])[:1])
        parts.append(
            f"P{h['paper_id']} 《{h['title']}》（{h['year'] or '?'}, {(h['venue'] or '')[:24]}）\n"
            f"  对象：{card.get('object') or '-'}　方法：{methods or '-'}\n"
            f"  结论：{finds or '-'}　局限：{lims or '-'}"
        )
    return "\n\n".join(parts)


def run(conn, text: str, k: int = 6, bib_path: str = None,
        use_llm: bool = True) -> Dict[str, Any]:
    hits = insight.rank_papers(conn, text, limit=k)
    if not hits:
        hits = retrieve.search(conn, text, top_k=k)
    if not hits:
        return {"ok": False, "error": "库里没找到相关文献，先换关键词或补文献", "markdown": ""}

    synth: Dict[str, Any] = {}
    note = ""
    if use_llm:
        try:
            synth = llm.chat_json(SYSTEM, TEMPLATE.format(text=text, cands=_cands(conn, hits)),
                                  max_tokens=1200)
        except Exception as exc:  # noqa: BLE001
            note = f"> 模型判断失败：{type(exc).__name__}: {str(exc)[:80]}\n\n"

    lines = [f"# 引用建议 · {insight.today()}", "", f"**待支撑的句子**：{text}", ""]
    if synth.get("judgement"):
        lines += [f"**判断**：{synth['judgement']}", ""]

    if synth.get("picks"):
        lines += ["| 引用 | 角色 | 理由 |", "| --- | --- | --- |"]
        for p in synth["picks"]:
            lines.append(f"| P{p.get('paper')} | {p.get('role','')} | {p.get('why','')} |")
        lines += ["", "**可直接用的一句话**：", ""]
        for p in synth["picks"]:
            if p.get("sentence"):
                lines.append(f"- {p['sentence']}")
        lines.append("")

    lines += ["## 候选文献", ""]
    for h in hits:
        lines.append(f"- **P{h['paper_id']}** {h['title']}（{h['year'] or '?'}, {(h['venue'] or '')[:28]}）"
                     f"　{h.get('authors') or ''}")
    lines.append("")

    if synth.get("missing"):
        lines += ["## 库里还缺什么", ""]
        for m in synth["missing"]:
            lines.append(f"- {m}")
        lines.append("")

    bib = "\n\n".join(insight.bibtex(conn, h["paper_id"]) for h in hits)
    lines += ["## BibTeX", "", "```bibtex", bib, "```", ""]

    md = note + "\n".join(lines)
    path = insight.save_report(f"引用_{insight.slug(text)}_{insight.today()}.md", md, subdir="写作支撑")
    if bib_path:
        with open(bib_path, "w", encoding="utf-8") as f:
            f.write(bib + "\n")
    return {"ok": True, "path": str(path), "markdown": md, "hits": hits, "synth": synth}
