"""空白探测：对象 × 方法 共现矩阵里的空格子，就是可选题。

概念名先做归一化（大小写、单复数、中英同义、连字符），否则
“Machine Learning / Machine learning / 机器学习”会被算成三个节点，矩阵全是假空白。
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List

from . import insight, llm

OBJ_KINDS = ("organism", "object", "material")
MET_KINDS = ("method", "task", "theory")

ALIAS = {
    "机器学习": "machine learning", "深度学习": "deep learning",
    "随机森林": "random forest", "神经网络": "neural network",
    "人工智能": "artificial intelligence", "食品安全": "food safety",
    "李斯特菌": "listeria monocytogenes", "单核细胞增生李斯特菌": "listeria monocytogenes",
    "单增李斯特菌": "listeria monocytogenes", "沙门氏菌": "salmonella",
    "大肠杆菌": "e coli", "金黄色葡萄球菌": "staphylococcus aureus",
    "蜡样芽胞杆菌": "bacillus cereus", "预测微生物学": "predictive microbiology",
    "高光谱成像": "hyperspectral imaging", "高光谱": "hyperspectral imaging",
    "近红外光谱": "near infrared spectroscopy", "近红外": "near infrared spectroscopy",
    "电子鼻": "electronic nose", "电子舌": "electronic tongue",
    "支持向量机": "support vector machine", "人工神经网络": "artificial neural network",
    "卷积神经网络": "convolutional neural network", "偏最小二乘": "partial least squares",
    "主成分分析": "principal component analysis", "光谱": "spectroscopy",
}

GENERIC = {
    "food safety", "food", "microorganism", "bacteria", "model", "prediction",
    "machine learning", "artificial intelligence", "foodborne disease", "food security",
    "risk assessment", "public health", "food microbiology",
}

# 方法层级：子方法命中时把父类也算上共现，否则「深度学习×X」会把用机器学习做的研究漏掉
UP = {
    "deep learning": "machine learning",
    "卷积神经网络": "deep learning", "cnn": "deep learning",
    "random forest": "machine learning", "xgboost": "machine learning",
    "neural network": "machine learning", "支持向量机": "machine learning",
    "svm": "machine learning", "gradient boosting": "machine learning",
    "support vector machine": "machine learning",
    "artificial neural network": "machine learning",
    "bp neural network": "machine learning",
    "long short-term memory": "deep learning", "lstm": "deep learning",
    "transformer": "deep learning",
    "convolutional neural network": "deep learning",
    "hyperspectral imaging": "machine learning",
}

JUDGE_SYSTEM = (
    "你是科研选题评审。基于给定的对象、方法和两侧已有文献标题，判断这个组合是不是值得做、"
    "最大的风险是什么。不得编造文献；信息不足就说“证据不足”。只输出 JSON。 /no_think"
)

JUDGE_TEMPLATE = """待评估组合：{obj} × {met}

对象侧已有文献：
{obj_papers}

方法侧已有文献：
{met_papers}

请输出 JSON：
{{"verdict": "值得做|谨慎|不建议", "reason": "理由",
   "risk": "最大风险（数据/机理/审稿人质疑）",
   "first_step": "第一步该做什么"}}"""


def _norm(name: str) -> str:
    s = (name or "").strip().lower().replace("-", " ")
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff ]+", "", s)
    s = re.sub(r"\s+", " ", s)
    if s.endswith("ies"):
        s = s[:-3] + "y"
    elif s.endswith("s") and len(s) > 3:
        s = s[:-1]
    s = re.sub(r"\s+", " ", s)
    return ALIAS.get(s, s).replace(" ", "")


GENERIC_N = None


def _generic() -> set:
    global GENERIC_N
    if GENERIC_N is None:
        GENERIC_N = {_norm(x) for x in GENERIC}
    return GENERIC_N


UP_N = None


def _up() -> dict:
    global UP_N
    if UP_N is None:
        UP_N = {_norm(k): _norm(v) for k, v in UP.items()}
    return UP_N


def root(key: str) -> str:
    up = _up()
    seen = set()
    while key in up and key not in seen:
        seen.add(key)
        key = up[key]
    return key


def _paper_concepts(conn) -> Dict[int, List[Dict[str, Any]]]:
    out = defaultdict(list)
    for row in conn.execute(
        """SELECT a.src_id pid, c.id cid, c.name, c.kind, c.paper_count
           FROM edges a JOIN concepts c ON c.id=a.dst_id
           WHERE a.rel='MENTIONS' AND a.src_type='paper' AND a.dst_type='concept'"""
    ):
        out[int(row["pid"])].append({
            "cid": int(row["cid"]), "name": row["name"], "kind": row["kind"],
            "pc": int(row["paper_count"] or 0),
        })
    return out


def build(conn) -> Dict[str, Any]:
    groups: Dict[str, Dict[str, Any]] = {}
    paper_groups: Dict[int, set] = {}
    for pid, items in _paper_concepts(conn).items():
        keys = set()
        for it in items:
            key = _norm(it["name"])
            if not key:
                continue
            g = groups.setdefault(key, {"key": key, "names": defaultdict(int),
                                        "kinds": defaultdict(int), "papers": set()})
            g["names"][it["name"]] += 1
            g["kinds"][it["kind"]] += 1
            g["papers"].add(pid)
            keys.add(key)
        expanded = set(keys)
        for k in list(keys):
            expanded.add(root(k))
        paper_groups[pid] = expanded

    for g in groups.values():
        g["name"] = max(g["names"].items(), key=lambda kv: kv[1])[0]
        g["kind"] = max(g["kinds"].items(), key=lambda kv: kv[1])[0]

    objects = {k: g for k, g in groups.items() if g["kind"] in OBJ_KINDS}
    methods = {k: g for k, g in groups.items() if g["kind"] in MET_KINDS}

    pairs: Dict[tuple, set] = defaultdict(set)
    for pid, keys in paper_groups.items():
        o = [k for k in keys if k in objects]
        m = [k for k in keys if k in methods]
        for a in o:
            for b in m:
                pairs[(a, b)].add(pid)
                pairs[(a, root(b))].add(pid)
                pairs[(a, "★" + b)].add(pid) if False else None

    return {"groups": groups, "objects": objects, "methods": methods,
            "papers": paper_groups, "pairs": pairs}


def rank(conn, min_obj: int = 4, min_met: int = 4, top: int = 15) -> Dict[str, Any]:
    data = build(conn)
    objects, methods, pairs = data["objects"], data["methods"], data["pairs"]

    gaps, crowded, overlap = [], [], []
    for okey, og in objects.items():
        if okey in _generic() or len(og["papers"]) < min_obj:
            continue
        for mkey, mg in methods.items():
            if mkey in _generic() or mkey in objects or len(mg["papers"]) < min_met:
                continue
            co = len(pairs.get((okey, root(mkey)), ()))
            if co >= 6:
                crowded.append({"obj": og["name"], "met": mg["name"], "co": co})
                continue
            if co > 1:
                overlap.append({"obj": og["name"], "met": mg["name"], "co": co})
                continue
            gaps.append({
                "obj": og["name"], "met": mg["name"],
                "no": len(og["papers"]), "nm": len(mg["papers"]), "co": co,
                "score": round((len(og["papers"]) * len(mg["papers"])) / (co + 1), 1),
                "obj_ids": sorted(og["papers"])[:2], "met_ids": sorted(mg["papers"])[:2],
            })

    seen, uniq = set(), []
    for g in sorted(gaps, key=lambda d: -d["score"]):
        key = (g["obj"].lower(), g["met"].lower())
        if key in seen:
            continue
        seen.add(key)
        uniq.append(g)
    crowded.sort(key=lambda d: -d["co"])
    overlap.sort(key=lambda d: d["co"])
    return {"gaps": uniq[:top], "crowded": crowded[:10], "overlap": overlap[:15]}


def run(conn, top: int = 12, use_llm: bool = False) -> Dict[str, Any]:
    data = rank(conn, top=top)
    gaps = data.get("gaps") or []
    if not gaps:
        return {"ok": False, "error": "概念还太少，凑不出足够的对象×方法矩阵"}

    lines = [f"# 空白探测 · {insight.today()}", "",
             "规则：对象侧 ≥4 篇、方法侧 ≥4 篇，但两者同篇出现 ≤1 次 → 空白格子；"
             "概念名已做中英与单复数归一。", ""]
    lines += ["| 空白组合 | 对象侧 | 方法侧 | 共现 | 空白度 |", "| --- | --- | --- | --- | --- |"]
    for g in gaps:
        lines.append(f"| {g['obj']} × {g['met']} | {g['no']} 篇 | {g['nm']} 篇 | {g['co']} | {g['score']} |")
    lines.append("")

    if use_llm:
        lines += ["## 逐条评估", ""]
        for g in gaps[:8]:
            obj_rows = "\n".join(f"- {insight.short_cite(conn, p)}" for p in g["obj_ids"]) or "（无）"
            met_rows = "\n".join(f"- {insight.short_cite(conn, p)}" for p in g["met_ids"]) or "（无）"
            try:
                judge = llm.chat_json(JUDGE_SYSTEM, JUDGE_TEMPLATE.format(
                    obj=g["obj"], met=g["met"], obj_papers=obj_rows, met_papers=met_rows),
                    max_tokens=420)
                lines.append(f"- **{g['obj']} × {g['met']}**：{judge.get('verdict','')}。"
                             f"{judge.get('reason','')}　风险：{judge.get('risk','')}　"
                             f"第一步：{judge.get('first_step','')}")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"- {g['obj']} × {g['met']}：评估失败（{type(exc).__name__}）")
        lines.append("")

    if data.get("overlap"):
        lines += ["## 已有零星交叉（可做增量）", ""]
        for c in data["overlap"]:
            lines.append(f"- {c['obj']} × {c['met']}：{c['co']} 篇")
        lines.append("")

    if data.get("crowded"):
        lines += ["### 已经很挤的方向（谨慎进入）", ""]
        for c in data["crowded"]:
            lines.append(f"- {c['obj']} × {c['met']}：{c['co']} 篇")
        lines.append("")

    md = "\n".join(lines)
    path = insight.save_report(f"空白_{insight.today()}.md", md, subdir="空白探测")
    return {"ok": True, "path": str(path), "markdown": md, "gaps": gaps}
