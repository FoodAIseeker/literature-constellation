"""论文卡：固定槽位抽取 + 校验 + 概念规范化。

槽位是这套系统真正的"记忆单元"，不是 chunk。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from . import llm

KINDS = {"method", "object", "material", "metric", "dataset", "theory", "task", "organism"}

SYSTEM = (
    "你是严谨的文献信息抽取器。只依据用户给出的论文文本抽取，不得编造；"
    "文本里没有的信息留空或空数组。只输出一个 JSON 对象，不要解释、不要 markdown 代码块。"
    " /no_think"
)

TEMPLATE = """论文标题：{title}
期刊/年份：{venue} {year}

文本：
{body}

请输出如下 JSON（字段必须齐全，值尽量短，每条不超过 60 字）：
{{
  "problem": "这篇要解决的科学问题（一句话）",
  "gap": "前人做不到什么 / 空白在哪",
  "object": "研究对象（菌株/食品基质/人群/样本等）",
  "methods": [{{"name": "方法名", "category": "实验|模型|统计|组学|仿真|问卷", "novelty": "相对常规做法新在哪"}}],
  "data": {{"type": "数据类型", "scale": "样本量/数据量", "source": "数据来源"}},
  "innovation": [{{"what": "创新点", "vs": "相对哪篇/哪种做法"}}],
  "findings": [{{"claim": "结论", "value": "关键数值或方向（如降低 2.4 log CFU/cm2）"}}],
  "limitations": ["作者承认或显而易见的局限"],
  "reusable": ["别人可以直接复用的协议/参数/代码/模型/引物"],
  "keywords": ["检索关键词，中英文均可"],
  "claims": ["可被证伪的断言，用于日后矛盾检测"],
  "concepts": [{{"name": "规范化的概念名", "kind": "method|object|material|metric|dataset|theory|task|organism"}}]
}}"""


def _s(v: Any, limit: int = 90) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "；".join(_s(x, limit) for x in v if x)
    return str(v).strip().replace("\n", " ")[:limit]


def _list(v: Any, limit: int = 12) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [x.strip() for x in re.split(r"[；;\n]", v) if x.strip()]
    out = []
    for item in list(v)[:limit]:
        s = _s(item)
        if s:
            out.append(s)
    return out


def normalize_card(raw: Dict[str, Any]) -> Dict[str, Any]:
    methods = []
    for m in (raw.get("methods") or [])[:8]:
        if isinstance(m, str):
            methods.append({"name": _s(m, 40), "category": "", "novelty": ""})
        elif isinstance(m, dict):
            methods.append({"name": _s(m.get("name"), 40), "category": _s(m.get("category"), 12),
                            "novelty": _s(m.get("novelty"), 60)})
    innovation = []
    for i in (raw.get("innovation") or [])[:5]:
        if isinstance(i, str):
            innovation.append({"what": _s(i, 60), "vs": ""})
        elif isinstance(i, dict):
            innovation.append({"what": _s(i.get("what"), 60), "vs": _s(i.get("vs"), 40)})
    findings = []
    for f in (raw.get("findings") or [])[:8]:
        if isinstance(f, str):
            findings.append({"claim": _s(f, 60), "value": ""})
        elif isinstance(f, dict):
            findings.append({"claim": _s(f.get("claim"), 60), "value": _s(f.get("value"), 40)})

    data = raw.get("data") or {}
    if isinstance(data, str):
        data = {"type": _s(data, 40), "scale": "", "source": ""}

    concepts = []
    seen = set()
    for c in (raw.get("concepts") or [])[:30]:
        if isinstance(c, str):
            name, kind = c, "object"
        elif isinstance(c, dict):
            name, kind = c.get("name"), (c.get("kind") or "object").lower()
        else:
            continue
        name = canonical(name)
        if not name or len(name) > 60 or name in seen:
            continue
        seen.add(name)
        concepts.append({"name": name, "kind": kind if kind in KINDS else "object"})

    return {
        "problem": _s(raw.get("problem"), 120),
        "gap": _s(raw.get("gap"), 120),
        "object": _s(raw.get("object"), 100),
        "methods": [m for m in methods if m["name"]],
        "data": {"type": _s(data.get("type"), 40), "scale": _s(data.get("scale"), 30),
                 "source": _s(data.get("source"), 40)},
        "innovation": [i for i in innovation if i["what"]],
        "findings": [f for f in findings if f["claim"]],
        "limitations": _list(raw.get("limitations")),
        "reusable": _list(raw.get("reusable")),
        "keywords": _list(raw.get("keywords"), 15),
        "claims": _list(raw.get("claims")),
        "concepts": concepts,
    }


def canonical(name: str) -> str:
    """MVP 级的规范化：去标点、压空格、统一全角。同义合并留到 P1 用向量聚类做。"""
    name = (name or "").strip()
    name = name.replace("（", "(").replace("）", ")").replace("－", "-")
    name = re.sub(r"\s+", " ", name)
    return name.strip(" .,;:，。；：")  # 不动括号，否则 "(GRNN)" 会被削成 "(GRNN"


def completeness(card: Dict[str, Any]) -> float:
    checks = [
        bool(card.get("problem")),
        bool(card.get("object")),
        bool(card.get("methods")),
        bool(card.get("innovation")),
        bool(card.get("findings")),
        bool(card.get("concepts")),
    ]
    return sum(checks) / len(checks)


def extract(title: str, venue: str, year: Any, body: str, model: str = None) -> Dict[str, Any]:
    user = TEMPLATE.format(title=title, venue=venue, year=year, body=body)
    try:
        raw = llm.chat_json(SYSTEM, user, model=model, max_tokens=2200)
    except ValueError:
        # JSON 被截断（思考模式吃 token）时，给足预算重试一次
        raw = llm.chat_json(SYSTEM + " 上一次输出被截断，这次务必输出完整、简短的 JSON。",
                            user, model=model, max_tokens=3000)
    card = normalize_card(raw)
    card["completeness"] = round(completeness(card), 2)
    return card
