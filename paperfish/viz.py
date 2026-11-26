"""星丛：把 fish.db 投影成一张可交互的星图。

论文 → 恒星/行星（位置来自卡片向量的 PCA 二维投影，大小来自 activation）
概念 → 星云（位置是所属论文的质心）
引用 → 连线
"""
from __future__ import annotations

import json
import os
import re
import math
import random
import subprocess
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from . import config, db
from .insight import ZH2EN

TEMPLATE = Path(__file__).resolve().parent / "static" / "memory_sea.template.html"


def _cname(name: str) -> str:
    import re as _re
    t = (name or "").strip().lower().replace("-", " ")
    t = _re.sub(r"[^a-z0-9\u4e00-\u9fff ]+", "", t)
    t = _re.sub(r"\s+", " ", t)
    if t.endswith("ies"):
        t = t[:-3] + "y"
    elif t.endswith("s") and len(t) > 3:
        t = t[:-1]
    t = ZH2EN.get(t, t)
    t = {"svm": "support vector machine", "cnn": "convolutional neural network",
         "rf": "random forest", "xgb": "xgboost", "xgboost": "xgboost",
         "ann": "artificial neural network", "lstm": "long short-term memory",
         "shap": "shap", "deep learning": "deep learning"}.get(t, t)
    return t.replace(" ", "")


def _pca2(mat: np.ndarray) -> List[List[float]]:
    """把 768 维卡片向量压到二维。论文越多，投影越像真实的知识地形。"""
    if mat is None or len(mat) == 0:
        return []
    if len(mat) == 1:
        return [[0.0, 0.0]]
    X = mat - mat.mean(axis=0, keepdims=True)
    U, S, _ = np.linalg.svd(X, full_matrices=False)
    coords = U[:, :2] * S[:2]
    span = float(np.abs(coords).max()) or 1.0
    coords = coords / span * 0.92
    return [[float(x), float(y)] for x, y in coords]


def _golden(i: int, n: int, rmax: float = 0.78) -> tuple:
    """黄金角螺旋，但半径收在 rmax 内——旧版半径随序号无限增长，会把节点甩到屏幕外。"""
    ang = i * 2.399963
    rad = rmax * math.sqrt((i + 0.5) / max(1, n))
    return math.cos(ang) * rad, math.sin(ang) * rad


def build_real(conn) -> Dict[str, Any]:
    # 主星图只放有全文的论文（status 为空或 ok）。'meta' 是自动抓来的最新题录层，
    # 单独导出到 meta 数组，免得几千条无牌无摘要的题录把 858 这个基准和星图布局搅乱。
    rows = conn.execute("SELECT * FROM papers WHERE COALESCE(status,'') NOT IN ('dup','meta') "
                        "ORDER BY id").fetchall()
    ids = [int(r["id"]) for r in rows]
    deep: Dict[int, Dict[str, Any]] = {}
    try:
        for r in conn.execute(
                "SELECT paper_id, note_json, model, updated_at FROM deep_notes WHERE status='ok'"):
            try:
                note = json.loads(r["note_json"] or "{}")
            except Exception:
                note = {}
            if note:
                note["_model"] = r["model"]
                note["_updated_at"] = r["updated_at"]
                deep[int(r["paper_id"])] = note
    except Exception:
        # 旧库还没有 deep_notes 表时，星图仍然要能生成
        deep = {}
    vec_ids, mat = db.load_matrix(conn, "card")
    vec_ids = [int(i) for i in vec_ids]

    # 有向量的论文才参与 PCA，其余落到螺旋上
    coords = _pca2(mat) if mat is not None else []
    # PCA 的径向分布天然偏中心，直接缩放会把九成论文堆在中间。
    # 保角度、按名次做等面积拉伸，让恒星均匀铺满可视带。
    pos: Dict[int, tuple] = {}
    if coords:
        n = len(coords)
        rs = [math.hypot(c[0], c[1]) for c in coords]
        order = sorted(range(n), key=lambda i: rs[i])
        for rank, i in enumerate(order):
            ang = math.atan2(coords[i][1], coords[i][0])
            rad = 0.74 * math.sqrt((rank + 0.5) / n)
            pos[vec_ids[i]] = (math.cos(ang) * rad, math.sin(ang) * rad)
    for k, pid in enumerate([i for i in ids if i not in pos]):
        pos[pid] = _golden(k + len(pos), max(1, len(ids)), 0.55)
    # 防止多篇完全重合（同一批论文向量相近时会挤成一点）
    used = []
    for pid in ids:
        x, y = pos.get(pid, (0.0, 0.0))
        for _ in range(6):
            if all(math.hypot(x - ux, y - uy) > 0.012 for ux, uy in used):
                break
            x, y = x + 0.02, y + 0.012
        pos[pid] = (x, y)
        used.append((x, y))

    # 同一作者在别的论文里出现过机构时，可用来补全当前论文
    inst_by_author: Dict[str, str] = {}
    for a in conn.execute(
        """SELECT a.name, i.name AS inst FROM paper_authors pa
           JOIN authors a ON a.id=pa.author_id
           JOIN institutions i ON i.id=pa.inst_id
           WHERE i.name IS NOT NULL AND i.name != ''"""):
        inst_by_author.setdefault(a["name"], a["inst"])

    # 摘要层：优先 papers.abstract，缺的用首页切片顶上。
    # 卡片是模型提炼的，摘要才是原文，检索要能直接比到摘要里的句子。
    abs_map: Dict[int, str] = {}
    try:
        for a in conn.execute("SELECT paper_id, text FROM chunks WHERE page=1 ORDER BY LENGTH(text) DESC"):
            pid0 = int(a["paper_id"])
            if pid0 not in abs_map:
                abs_map[pid0] = a["text"] or ""
    except Exception:
        abs_map = {}

    papers: List[Dict[str, Any]] = []
    for r in rows:
        pid = int(r["id"])
        try:
            _cr = json.loads(r["cr_json"]) if r["cr_json"] else {}
        except Exception:
            _cr = {}
        if _cr.get("err"):
            _cr = {}
        card = db.get_card(conn, pid)
        author, inst = _first_author(conn, pid)
        authors = _paper_authors(conn, pid, r, inst_by_author)
        if not author and authors:
            author = authors[0].get("name", "")
        if not inst and authors:
            inst = next((a.get("inst") for a in authors if a.get("inst")), "")
        corr = next((a for a in authors if a.get("corresponding")), None)
        if not corr and authors:
            corr = authors[-1]
        _doi_new = str(_cr.get("doi") or "").strip()
        title_low = (r["title"] or "").lower()
        is_review = any(w in title_low for w in
                        ("review", "advances", "progress", "perspective", "meta-analysis", "systematic"))
        papers.append({
            "id": pid,
            "x": round(pos.get(pid, (0, 0))[0], 4),
            "y": round(pos.get(pid, (0, 0))[1], 4),
            "title": r["title"] or "未命名",
            "year": r["year"],
            "venue": r["venue"] or "",
            "doi": _doi_new or (r["doi"] or ""),
            "act": float(r["activation"] or 1.0),
            "cited": int(r["cited_by"] or 0),
            "author": author,
            "inst": inst,
            "authors": authors,
            "vol": str(_cr.get("v") or ""),
            "iss": str(_cr.get("i") or ""),
            "pg": str(_cr.get("p") or ""),
            "art": str(_cr.get("art") or ""),
            "ptype": (r["ptype"] or ""),
            "au": _cr.get("au") or [],
            "corresponding": (corr or {}).get("name", ""),
            "corresponding_inst": (corr or {}).get("inst", "") or inst,
            "corresponding_country": (corr or {}).get("country", ""),
            "review": is_review,
            "problem": card.get("problem", ""),
            "gap": card.get("gap", ""),
            "object": card.get("object", ""),
            "methods": [m.get("name", "") for m in card.get("methods", []) if m.get("name")],
            "innovation": [i.get("what", "") for i in card.get("innovation", []) if i.get("what")],
            "findings": [f"{f.get('claim','')} {f.get('value','')}".strip() for f in card.get("findings", [])],
            "limits": card.get("limitations", []),
            "reuse": card.get("reusable", []),
            "tags": card.get("keywords", []),
            "abs": _abs_text(r, abs_map),
            # 检索用全文：展示版截到 720 字省体积，但关键词常落在摘要后半段，
            # 截断会让「单增李斯特菌」这种单词查询漏召回（实测 89 篇里漏 10 篇）
            "absf": _abs_text(r, abs_map, limit=10 ** 9, keep_all=True),
            "deep": deep.get(pid),
            "star": False,
        })

    concepts = []
    concept_rows = conn.execute("SELECT * FROM concepts ORDER BY paper_count DESC, id").fetchall()
    member_map: Dict[int, List[int]] = {}
    for e in conn.execute("SELECT src_id, dst_id FROM edges WHERE rel='MENTIONS' AND src_type='paper'"):
        member_map.setdefault(int(e["dst_id"]), []).append(int(e["src_id"]))

    merged: Dict[str, Dict[str, Any]] = {}
    for c in concept_rows:
        cid = int(c["id"])
        key = _cname(c["name"]) or f"id{cid}"
        g = merged.setdefault(key, {"ids": [], "members": set(), "name": c["name"],
                                    "kind": c["kind"] or "object", "kinds": {},
                                    "count": 0, "_pc": -1})
        k = c["kind"] or "object"
        g["kinds"][k] = g["kinds"].get(k, 0) + 1
        g["ids"].append(cid)
        g["members"].update(member_map.get(cid, []))
        pc = int(c["paper_count"] or 0)
        if pc > g["_pc"]:
            g["_pc"], g["name"], g["kind"] = pc, c["name"], c["kind"] or "object"
        g["count"] = max(g["count"], pc)

    METHOD_LIKE = {"machinelearning", "deeplearning", "randomforest", "xgboost",
                   "supportvectormachine", "convolutionalneuralnetwork",
                   "artificialneuralnetwork", "shap", "hyperspectralimaging",
                   "nearinfraredspectroscopy", "transferlearning", "qmra"}
    for idx, (key, g) in enumerate(merged.items()):
        # 类型取多数票；已知方法名强制归到 method，避免同名概念一会儿 task 一会儿 method
        if g["kinds"]:
            g["kind"] = max(g["kinds"].items(), key=lambda kv: kv[1])[0]
        if key in METHOD_LIKE:
            g["kind"] = "method"
        cid = g["ids"][0]
        members = [pid for pid in g["members"] if pid in pos]
        if members:
            cx = sum(pos[p][0] for p in members) / len(members)
            cy = sum(pos[p][1] for p in members) / len(members)
        else:
            cx, cy = 0.0, 0.0
        ox, oy = _golden(idx, max(1, len(merged)), 1.0)
        count = int(g["count"] or len(members) or 1)
        concepts.append({
            "id": cid,
            "name": g["name"],
            "kind": g["kind"],
            "count": count,
            "x": round(cx + ox * 0.42, 4),
            "y": round(cy + oy * 0.42, 4),
            "r": round(min(0.34, 0.10 + 0.06 * math.log1p(count)), 4),
        })

    id_map: Dict[int, int] = {}
    for key, g in merged.items():
        for old in g["ids"]:
            id_map[old] = g["ids"][0]
    mentions = []
    for e in conn.execute("SELECT src_id, dst_id FROM edges WHERE rel='MENTIONS' AND src_type='paper'"):
        cid = id_map.get(int(e["dst_id"]))
        if cid is not None:
            mentions.append({"p": int(e["src_id"]), "c": cid})
    cites = [{"s": int(e["src_id"]), "t": int(e["dst_id"])}
             for e in conn.execute("SELECT src_id, dst_id FROM edges WHERE rel='CITES' AND src_type='paper'")]

    # ---- 星轨席位：只放真实论文，每条都有明确入选理由 ----
    own_ids = {int(x[0]) for x in conn.execute(
        "SELECT DISTINCT p.id FROM papers p JOIN paper_authors pa ON pa.paper_id=p.id "
        "JOIN authors a ON a.id=pa.author_id WHERE lower(a.name)='ziwen zhou'")}
    paper_by_id = {p["id"]: p for p in papers}
    con_of_paper = {}
    for m in mentions:
        con_of_paper.setdefault(m["p"], set()).add(m["c"])
    own_con = set()
    for pid in own_ids:
        own_con |= con_of_paper.get(pid, set())

    def is_review(p):
        t = (p.get("title") or "").lower()
        return any(w in t for w in ("review", "advances", "progress", "perspective", "meta-analysis"))

    orbit = []
    used = set()

    # 自著：取激活度最高的三篇
    own_sorted = sorted((paper_by_id[i] for i in own_ids if i in paper_by_id),
                        key=lambda x: (x["act"], x["cited"]), reverse=True)[:3]
    for i, pp in enumerate(own_sorted):
        orbit.append({"id": pp["id"], "role": "own", "ring": 0, "ang": 1.9 + i * 2.1})
        used.add(pp["id"])

    # 最贴合：与自著概念重合最多
    best_fit, best_score = None, -1
    for pp in papers:
        if pp["id"] in used or not own_con:
            continue
        score = len(own_con & con_of_paper.get(pp["id"], set()))
        if score > best_score:
            best_fit, best_score = pp, score
    if best_fit:
        orbit.append({"id": best_fit["id"], "role": "fit", "ring": 1, "ang": 2.4})
        used.add(best_fit["id"])

    # 综述：被引最高的综述
    rev = [pp for pp in papers if pp["id"] not in used and is_review(pp)]
    if rev:
        rp = max(rev, key=lambda x: (x["cited"], x["act"]))
        orbit.append({"id": rp["id"], "role": "review", "ring": 1, "ang": 4.6})
        used.add(rp["id"])

    # 高被引：库外被引最高的两篇
    cited = [pp for pp in papers if pp["id"] not in used]
    for i, pp in enumerate(sorted(cited, key=lambda x: x["cited"], reverse=True)[:2]):
        orbit.append({"id": pp["id"], "role": "cited", "ring": 2, "ang": 3.4 + i * 2.4})
        used.add(pp["id"])

    # ---- 空白候选：微生物 × 方法，稀疏共现 ----
    try:
        from . import gaps as gaps_mod
        gd = gaps_mod.build(conn)
        objs = {k: g for k, g in gd["objects"].items()
                if g["kind"] == "organism" and len(g["papers"]) >= 8}
        mets = {k: g for k, g in gd["methods"].items()
                if g["kind"] == "method" and len(g["papers"]) >= 8}
        raw = []
        for ok, og in objs.items():
            for mk, mg in mets.items():
                co = len(gd["pairs"].get((ok, gaps_mod.root(mk)), ()))
                if co > 1:
                    continue
                raw.append({
                    "obj": og["name"], "met": mg["name"],
                    "no": len(og["papers"]), "nm": len(mg["papers"]), "co": co,
                    "score": round(len(og["papers"]) * len(mg["papers"]) / (co + 1), 1),
                    "obj_ids": sorted(og["papers"])[:3],
                    "met_ids": sorted(mg["papers"])[:3],
                })
        raw.sort(key=lambda d: -d["score"])
        seen, gap_list = set(), []
        for g in raw:
            key = (g["obj"].lower().replace(" ", ""), g["met"].lower().replace(" ", ""))
            if key in seen:
                continue
            seen.add(key)
            gap_list.append(g)
            if len(gap_list) >= 12:
                break
    except Exception:
        gap_list = []

    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    for p in papers:
        p["star"] = False

    # 题录层：自动抓来、还没拿到全文的最新文献。带着标题、刊、年、DOI 和已知摘要，
    # 供页面单独检索与引用；不参与星图布局与段落匹配的强判定。
    meta_list = []
    try:
        for r in conn.execute("SELECT id, title, year, venue, doi, abstract, cr_json FROM papers "
                              "WHERE COALESCE(status,'')='meta' ORDER BY COALESCE(year,0) DESC, id DESC"):
            try:
                cr = json.loads(r["cr_json"] or "{}")
            except Exception:
                cr = {}
            meta_list.append({
                "id": int(r["id"]),
                "title": r["title"] or "未命名",
                "year": r["year"],
                "venue": r["venue"] or "",
                "doi": r["doi"] or "",
                "abs": (r["abstract"] or "")[:900],
                "src": (cr.get("source") or ""),
                "vol": str(cr.get("volume") or ""),
                "iss": str(cr.get("issue") or ""),
                "pg": str(cr.get("page") or ""),
                "au": cr.get("authors") or [],
            })
    except Exception:
        meta_list = []

    return {"papers": papers, "concepts": concepts, "mentions": mentions,
            "cites": cites, "chunks": int(chunks), "orbit": orbit,
            "gaps": gap_list, "deep_count": len(deep),
            "meta": meta_list, "ok_count": len(papers),
            "profile": _researcher_profile(papers, concepts, own_ids, paper_by_id)}


def _researcher_profile(papers, concepts, own_ids, paper_by_id) -> dict:
    """研究者画像从库里长出来，不再写死某个人的方向。

    开源版用户导的是自己的文献，画像就该跟着自己的库走：研究对象取高频
    概念，方法取 method 类概念，年份跨度与自著篇数照实报。
    """
    objs: List[str] = []
    mets: List[str] = []
    for c in concepts:
        name = (c.get("name") or "").strip()
        if not name or len(name) > 20:
            continue
        if c.get("kind") == "method":
            if name not in mets:
                mets.append(name)
        elif name not in objs:
            objs.append(name)
        if len(objs) >= 6 and len(mets) >= 6:
            break
    years = [p["year"] for p in papers
             if isinstance(p.get("year"), int) and p["year"] > 1900]
    own_n = len([pid for pid in own_ids if pid in paper_by_id])
    parts = []
    if objs[:4]:
        parts.append("主要研究对象为" + "、".join(objs[:4]))
    if mets[:4]:
        parts.append("常用方法为" + "、".join(mets[:4]))
    if not parts:
        return {"text": "", "objects": objs, "methods": mets}
    span = f"库内 {len(papers)} 篇文献"
    if years:
        span += f"，年份跨度 {min(years)}–{max(years)}"
    if own_n:
        span += f"，其中本人自著 {own_n} 篇"
    text = "研究者：" + "；".join(parts) + "。" + span + "。目标是以可发表、可落地、与现有团队有差异的工作为主。"
    return {"text": text, "objects": objs, "methods": mets}


def _ids_of(conn) -> List[int]:
    return [int(r["owner_id"]) for r in conn.execute("SELECT owner_id FROM vec WHERE kind='card'")]


_ABS_MARK = re.compile(r"(?:A\s?B\s?S\s?T\s?R\s?A\s?C\s?T|Abstract|ABSTRACT|摘\s?要)")
_ABS_TAIL = re.compile(r"(?:Key\s?words|KEYWORDS|Keywords|关键词)")
_ABS_HEAD = re.compile(
    r"(available online|journal homepage|www\.|https?://|doi\b|©|published by|contents lists|"
    r"volume\s?\d|issn|elsevier|springer|wiley|mdpi|frontiers media|edited by|open access|"
    r"type (article|opinion|review)|received|accepted|science ?direct|"
    r"conference|proceedings|symposium|congress|workshop)",
    re.I,
)


def _strip_leading_header(raw: str) -> str:
    """首页切成片时，正文前常压着期刊页眉。按句子跳过命中的页眉句，避免期刊名污染检索。"""
    if len(raw) < 160 or not _ABS_HEAD.search(raw[:170]):
        return raw
    parts = re.split(r"(?<=[.;|])\s+", raw[:500])
    cut = 0
    for part in parts:
        if not _ABS_HEAD.search(part) and len(part) >= 60:
            return raw[cut:] or raw
        cut += len(part) + 1
    return raw


_ABS_BOILER = re.compile(
    r"(since\s(?:january\s)?2020\s?elsevier\s?has\s?created.{0,900}?for\s?a\s?free\s?by\s?elsevier)",
    re.I | re.S,
)


def _scrub_abs(s: str) -> str:
    """把流水线排版带进来的死内容清掉。目录点线、出版社声明、页脚声明都在这里处理。"""
    s = _ABS_BOILER.sub(" ", s)
    s = re.sub(r"A\s?B\s?S\s?T\s?R\s?A\s?C\s?T", " ", s)  # 双栏排版拆散的 Abstract 字样
    s = re.sub(r"(\w)- (\w)", r"\1-\2", s)  # 段行把单词劈开，接回去
    s = re.sub(r"(?:\u2022|\u00b7|\u2026)?(?:\.\s?){6,}", " ", s)  # 目录点线
    s = re.sub(r"\bAll\s?rights\s?reserved\b[^.]{0,120}\.", " ", s, flags=re.I)
    s = re.sub(r"\bThis\s?is\s?an\s?open\s?access\s?article\b[^.]{0,160}\.", " ", s, flags=re.I)
    s = re.sub(r"\bSupplementary\s?(?:material|information)\b[^.]{0,120}\.", " ", s, flags=re.I)
    # 两栏排版常把同一段抄两遍，按句去重，保留首次出现
    sents = re.split(r"(?<=[.。!?])\s+", s)
    if len(sents) > 3:
        seen, keep = set(), []
        for x in sents:
            k = x[:60].strip().lower()
            if k and k in seen:
                continue
            if k:
                seen.add(k)
            keep.append(x)
        s = " ".join(keep)
    # 整段重复但中间没有句号时，按开头片段定位第二次出现，截掉后半
    head = s[:90]
    if head and s.find(head, 90) > 0:
        s = s[: s.find(head, 90)].strip()
    s = " ".join(s.split())
    return s


def _abs_soft(s: str) -> str:
    """检索用全文：只清排版噪声，不做 tail 截断、不做句去重、不做重复头截断。

    展示版敢截是因为只给人看前 720 字；检索版一截就会把关键词挡在外面。
    实测「单增李斯特菌」有 11 篇的关键词落在摘要第 1000 字之后，甚至整段落在参考文献里。
    """
    s = _ABS_BOILER.sub(" ", s)
    s = re.sub(r"A\s?B\s?S\s?T\s?R\s?A\s?C\s?T", " ", s)
    s = re.sub(r"(\w)- (\w)", r"\1-\2", s)
    s = re.sub(r"(?:\u2022|\u00b7|\u2026)?(?:\.\s?){6,}", " ", s)
    s = re.sub(r"\bAll\s?rights\s?reserved\b[^.]{0,120}\.", " ", s, flags=re.I)
    return " ".join(s.split())


def _abs_text(row, abs_map: Dict[int, str], limit: int = 720, keep_all: bool = False) -> str:
    """摘要优先取 papers.abstract，没有再退回首页切片。

    首页切片前面常压着期刊名、版权行、doi，真正摘要从 Abstract 标记之后才开始，
    所以切到标记之后，再在 Keywords 之前收尾，拿到的是正文摘要而不是页眉。
    """
    raw = ""
    try:
        raw = row["abstract"] or ""
    except Exception:
        raw = ""
    from_db = bool(str(raw).strip())
    if not from_db:
        raw = abs_map.get(int(row["id"]), "")
    raw = " ".join(str(raw).split())
    if not from_db:
        # 页眉可能很长，标记出现在前九成位置且后面还剩正文才算数，避免切到参考文献里的 abstract
        for m in _ABS_MARK.finditer(raw):
            if m.start() < len(raw) * 0.9 and len(raw) - m.end() > 200:
                raw = raw[m.end():].lstrip(" :.\u2014-")
                break
    if not from_db:
        raw = _strip_leading_header(raw)
    if keep_all:
        return _abs_soft(raw)[:limit]
    t = _ABS_TAIL.search(raw)
    if t and t.start() > 40:
        raw = raw[:t.start()]
    return _scrub_abs(raw).strip()[:limit]


def _paper_authors(conn, pid: int, row, inst_by_author: Dict[str, str]) -> List[Dict[str, Any]]:
    raw = row["affiliations_json"] if "affiliations_json" in row.keys() else None
    authors: List[Dict[str, Any]] = []
    if raw:
        try:
            data = json.loads(raw)
            for a in data:
                if not (a.get("name") or "").strip():
                    continue
                inst = (a.get("inst") or "").strip()
                if not inst:
                    inst = inst_by_author.get(a["name"], "")
                authors.append({
                    "name": a["name"].strip(),
                    "inst": inst,
                    "country": a.get("country", ""),
                    "corresponding": bool(a.get("corresponding")),
                    "pos": int(a.get("pos", len(authors))),
                })
        except Exception:
            authors = []
    if authors:
        return authors
    for a in conn.execute(
        """SELECT a.name, i.name AS inst, i.country AS country, pa.position
           FROM paper_authors pa JOIN authors a ON a.id=pa.author_id
           LEFT JOIN institutions i ON i.id=pa.inst_id
           WHERE pa.paper_id=? ORDER BY pa.position""", (pid,)):
        name = (a["name"] or "").strip()
        if not name:
            continue
        inst = (a["inst"] or "").strip() or inst_by_author.get(name, "")
        authors.append({"name": name, "inst": inst,
                        "country": a["country"] or "",
                        "corresponding": False,
                        "pos": int(a["position"] or len(authors))})
    return authors


def _first_author(conn, pid: int) -> tuple:
    row = conn.execute(
        """SELECT a.name, i.name AS inst FROM paper_authors pa
           JOIN authors a ON a.id = pa.author_id
           LEFT JOIN institutions i ON i.id = pa.inst_id
           WHERE pa.paper_id=? ORDER BY pa.position LIMIT 1""", (pid,)).fetchone()
    if not row:
        return "", ""
    return row["name"] or "", row["inst"] or ""


# ---------------- 自带数据 ----------------

DEMO_TOPICS = [
    ("食品安全预警", "#8fe9ff"),
    ("预测微生物学", "#79e6c8"),
    ("迁移学习建模", "#8aa0ff"),
    ("光谱快速检测", "#ffcf8a"),
    ("定量风险评估", "#b89dff"),
    ("冷链与保鲜", "#7fd3ff"),
]

DEMO_TITLES = [
    "基于{method}的{object}生长预测模型",
    "{object}在{condition}下的失活动力学与{method}拟合",
    "融合{method}的{object}风险预警系统",
    "{method}驱动的{object}快速识别与验证",
    "面向{object}的{method}迁移学习框架",
    "{condition}胁迫下{object}的响应与{method}解析",
]
DEMO_METHODS = ["长短期记忆网络", "随机森林", "偏最小二乘回归", "卷积神经网络", "贝叶斯网络", "梯度提升树"]
DEMO_OBJECTS = ["单增李斯特菌", "沙门氏菌", "蜡样芽胞杆菌", "金黄色葡萄球菌", "即食肉制品", "预制菜"]
DEMO_COND = ["低温冷藏", "亚致死消毒", "高湿储运", "真空包装"]
DEMO_VENUES = ["Food Control", "International Journal of Food Microbiology", "Foods",
               "食品科学", "中国食品学报", "Food Research International"]


THEMES_DIR = Path(__file__).resolve().parent / "static" / "themes"


def theme_manifest() -> dict:
    idx = THEMES_DIR / "index.json"
    if not idx.exists():
        return {}
    try:
        j = json.loads(idx.read_text(encoding="utf-8"))
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def _b64_asset(path: Path) -> str:
    """资产可以是纯 base64 的 .txt，也可以是 png/webp/jpg 原件。"""
    import base64
    if not path or not path.exists():
        return ""
    if path.suffix.lower() == ".txt":
        return "data:image/png;base64," + path.read_text(encoding="utf-8").strip()
    mime = {".webp": "image/webp", ".png": "image/png",
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(path.suffix.lower(), "image/png")
    return "data:%s;base64,%s" % (mime, base64.b64encode(path.read_bytes()).decode())


def load_theme(name: str = None) -> dict:
    """主题包只决定「世界树 / 人物 / 红眼」三件装饰资产，不动星海本身。

    优先级：显式参数 > 环境变量 PF_THEME > model.json 的 theme > index.json 的 default > starry
    """
    man = theme_manifest()
    name = (name or os.environ.get("PF_THEME") or config.THEME
            or man.get("default") or "starry").strip()
    tdir = THEMES_DIR / name
    meta = {}
    if (tdir / "theme.json").exists():
        try:
            meta = json.loads((tdir / "theme.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    red = "[]"
    if meta.get("red"):
        f = tdir / meta["red"]
        if f.exists():
            red = f.read_text(encoding="utf-8").strip() or "[]"
    return {
        "id": name,
        "label": meta.get("name") or name,
        "scene": _b64_asset(tdir / meta["scene"]) if meta.get("scene") else "",
        "pair": _b64_asset(tdir / meta["pair"]) if meta.get("pair") else "",
        "red": red,
    }


def theme_catalog(current: str, exclude: tuple = ()) -> List[Dict[str, Any]]:
    """给页面用的主题清单，背景与缩略图都转成 data URI 内嵌。

    为什么不用相对路径：file:// 打开时，跨目录的 <img> 会污染画布，bakeFigure
    里的 getImageData 直接被浏览器拒绝；只内嵌才能保证单文件拷走、换机器、
    断网都还能换背景。
    """
    man = theme_manifest()
    out: List[Dict[str, Any]] = []
    for item in man.get("list") or []:
        tid = str(item.get("id") or "").strip()
        if not tid or tid in exclude:
            continue
        tdir = THEMES_DIR / tid
        meta: Dict[str, Any] = {}
        if (tdir / "theme.json").exists():
            try:
                meta = json.loads((tdir / "theme.json").read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        merged = dict(item)
        merged.update({k: v for k, v in meta.items() if k != "id"})

        def asset_uri(key: str) -> str:
            name = str(merged.get(key) or "")
            if not name:
                return ""
            f = tdir / name
            if name.lower().endswith(".txt"):
                # base64 基座不能直接当图片 URL，退回同目录的实体图
                jpg = tdir / "scene.jpg"
                return _b64_asset(jpg) if jpg.exists() else ""
            return _b64_asset(f) if f.exists() else ""

        red: List[Any] = []
        if merged.get("red"):
            try:
                red = json.loads((tdir / str(merged["red"])).read_text(encoding="utf-8")) or []
            except Exception:
                red = []
        inline = tid == current
        out.append({
            "id": tid,
            "name": merged.get("name") or tid,
            "note": merged.get("note") or "",
            "group": merged.get("group") or "",
            "scene": "" if inline else asset_uri("scene"),
            "pair": "" if inline else asset_uri("pair"),
            "thumb": asset_uri("thumb") or asset_uri("scene"),
            "red": red,
            "inline": inline,
        })
    return out


def render(conn=None, out: Path = None, open_after: bool = False, theme: str = None,
           exclude_themes: tuple = ()) -> Path:
    out = Path(out) if out else config.ROOT.parent / "意识海可视化" / "文献意识海.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    template = TEMPLATE.read_text(encoding="utf-8")

    real = build_real(conn) if conn is not None else {"papers": [], "concepts": [], "mentions": [], "cites": [], "chunks": 0}
    data = {
        "meta": {"generated": date.today().isoformat(), "source": "fish.db"},
        "real": real,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = template.replace("/*__PAPERFISH_DATA__*/ null", payload)

    # 背景装饰走主题包：starry 就是纯星空，换主题不覆盖星海结构
    th = load_theme(theme)
    html = html.replace("/*__FIGURE_SRC__*/ null",
                        f'"{th["scene"]}"' if th["scene"] else "null")
    html = html.replace("/*__FIGURE_PAIR__*/ null",
                        f'"{th["pair"]}"' if th["pair"] else "null")
    html = html.replace("/*__FIGURE_RED__*/ []", th["red"] or "[]")
    # 背景主题清单：页面里点一下就换，不影响星海与任何交互
    catalog = theme_catalog(th["id"], exclude_themes)
    html = html.replace("/*__THEME_ID__*/ \"\"",
                        json.dumps(th["id"], ensure_ascii=False))
    html = html.replace("/*__THEME_LIST__*/ []",
                        json.dumps(catalog, ensure_ascii=False))
    out.write_text(html, encoding="utf-8")

    if open_after:
        subprocess.run(["open", str(out)], check=False)
    return out
