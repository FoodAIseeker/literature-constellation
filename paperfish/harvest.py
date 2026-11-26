"""按期刊 ISSN / 关键词，从开放接口抓最新题录，尽量补摘要与可合法获取的开放版 PDF。

链条：Crossref（权威题录 + ISSN 目录） → Semantic Scholar / Europe PMC（补摘要）
      → Unpaywall（查合法 OA 版，能下就下 PDF）

现实边界：出版商「早期在线（in press）」阶段，标题和 DOI 会同步到 Crossref，但摘要常
不进开放元数据，只有等到 PMC / 正式出版后才拿得到。所以本模块会产出两类记录：
  status='ok'   —— 拿到了 PDF 或摘要足够，能当正常文献用
  status='meta' —— 只有题录（标题/刊/年/DOI），页面标「仅题录」，引用可用、不参与深度判定
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

MAILTO = ""            # 想进 Crossref 的礼貌池，填自己的真实邮箱即可（不填也能跑）
UA = "paperfish/1.0" + (f" (mailto:{MAILTO})" if MAILTO else "")
TARGET_FILE = Path("paperfish_data/harvest_targets.json")

DEFAULT_TARGETS = {
    "issn": {
        "Food Control": "0956-7135",
        "Food Chemistry": "0308-8146",
        "Food Microbiology": "0740-0020",
        "International Journal of Food Microbiology": "0168-1605",
        "Journal of Food Protection": "0362-028X",
        "LWT": "0023-6438",
        "Food Research International": "0963-9969",
        "Trends in Food Science & Technology": "0924-2244",
        "Critical Reviews in Food Science and Nutrition": "1040-8398",
        "Comprehensive Reviews in Food Science and Food Safety": "1541-4337",
        "Journal of Food Engineering": "0260-8774",
        "Innovative Food Science & Emerging Technologies": "1466-8564",
        "Food and Bioprocess Technology": "1935-5130",
        "Journal of Food Science": "0022-1147",
        "Foodborne Pathogens and Disease": "1535-3141",
        "Microbial Risk Analysis": "2352-3522",
        "npj Science of Food": "2396-8370",
    },
    "cn_issn": {
        "食品科学": "1002-6630",
        "食品工业科技": "1002-0306",
        "现代食品科技": "1673-9078",
        "中国食品学报": "1009-7848",
        "食品与发酵工业": "0253-990X",
        "食品安全质量检测学报": "2095-0381",
        "食品科学技术学报": "2095-6002",
    },
    "queries": [
        "Listeria monocytogenes",
        "Salmonella food",
        "foodborne pathogen risk assessment",
        "machine learning food microbiology",
        "hyperspectral food authentication",
    ],
}

# 期刊名规范：EPMC / S2 常返回句首小写式，统一到正式写法
VENUE_FIX = {
    "food microbiology": "Food Microbiology",
    "international journal of food microbiology": "International Journal of Food Microbiology",
    "food control": "Food Control",
    "food chemistry": "Food Chemistry",
    "food chemistry: x": "Food Chemistry: X",
    "food research international": "Food Research International",
    "journal of food protection": "Journal of Food Protection",
    "lwt": "LWT",
    "lwt - food science and technology": "LWT",
    "trends in food science & technology": "Trends in Food Science & Technology",
    "critical reviews in food science and nutrition": "Critical Reviews in Food Science and Nutrition",
    "comprehensive reviews in food science and food safety": "Comprehensive Reviews in Food Science and Food Safety",
    "journal of food engineering": "Journal of Food Engineering",
    "innovative food science & emerging technologies": "Innovative Food Science & Emerging Technologies",
    "food and bioprocess technology": "Food and Bioprocess Technology",
    "journal of food science": "Journal of Food Science",
    "foodborne pathogens and disease": "Foodborne Pathogens and Disease",
    "npj science of food": "npj Science of Food",
    "biosensors & bioelectronics": "Biosensors and Bioelectronics",
    "synthetic and systems biotechnology": "Synthetic and Systems Biotechnology",
    "bioactive materials": "Bioactive Materials",
    "emerging microbes & infections": "Emerging Microbes & Infections",
    "forensic science international. synergy": "Forensic Science International: Synergy",
    "spectrochimica acta. part a, molecular and biomolecular spectroscopy":
        "Spectrochimica Acta Part A: Molecular and Biomolecular Spectroscopy",
}


def load_targets(path: Path = TARGET_FILE) -> Dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(DEFAULT_TARGETS, ensure_ascii=False, indent=2), encoding="utf-8")
    return DEFAULT_TARGETS


def _get(url: str, tries: int = 3, timeout: int = 25) -> bytes:
    """绕开系统代理直连（本机代理对这几个域名不通），失败退避重试。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            return opener.open(req, timeout=timeout).read()
        except Exception as e:
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def _clean(raw: str) -> str:
    """先解实体再删标签：EPMC 里常见 &lt;i&gt;，先删标签会残留 <i>。"""
    t = raw or ""
    t = (t.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
          .replace("&apos;", "'").replace("&#x2010;", "-").replace("&nbsp;", " ")
          .replace("&amp;", "&"))
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def venue_norm(v: str) -> str:
    """期刊名统一到正式写法。EPMC 常给句首小写式或缩写（Biosensors & bioelectron），
    同一本刊会在库里裂成两三份，引用格式也跟着错，所以入库前先归一。"""
    v = _clean(v)
    v = re.sub(r"\s*\(\s*(?:Ottawa,\s*Ont\.|print|online|electronic)\s*\)", "", v, flags=re.I).strip()
    key = v.lower().strip().rstrip(".")
    if key in VENUE_FIX:
        return VENUE_FIX[key]
    # 兜底：整串小写的，按刊名习惯做大写，of / and / the / in / for 保持小写
    if v and v == v.lower():
        small = {"of", "and", "the", "in", "for", "on", "to", "&"}
        words = [w if w in small else (w[:1].upper() + w[1:]) for w in v.split()]
        v = " ".join(words)
        v = v[:1].upper() + v[1:]
    return v


def _year(item: Dict) -> Optional[int]:
    for key in ("issued", "published-print", "published-online", "created"):
        parts = ((item.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            return int(parts[0])
    return None


# ---------- 三个数据源 ----------

def crossref_by_issn(issn: str, since: str, rows: int) -> List[Dict]:
    sel = "DOI,title,abstract,issued,container-title,author,volume,issue,page,type,is-referenced-by-count"
    url = ("https://api.crossref.org/works?rows=%d&sort=published&order=desc"
           "&filter=issn:%s,from-pub-date:%s&select=%s" % (rows, issn, since, sel))
    data = json.loads(_get(url))
    return (data.get("message") or {}).get("items") or []


def europepmc_by_query(query: str, since: str, rows: int) -> List[Dict]:
    q = '%s AND (FIRST_PDATE:[%s TO 2030-12-31])' % (query, since)
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%s&format=json"
           "&pageSize=%d&resultType=core&sort=%s"
           % (urllib.parse.quote(q), rows, urllib.parse.quote("P_PDATE_D desc")))
    data = json.loads(_get(url))
    return ((data.get("resultList") or {}).get("result")) or []


def s2_abstract(doi: str) -> Optional[str]:
    """Semantic Scholar 补摘要，单条约 0.5 秒，无 key 时每分钟别超过 100 次。"""
    if not doi:
        return None
    try:
        d = json.loads(_get("https://api.semanticscholar.org/graph/v1/paper/DOI:%s"
                            "?fields=abstract,venue,year" % doi, tries=2, timeout=20))
        return _clean(d.get("abstract") or "") or None
    except Exception:
        return None


def unpaywall_pdf(doi: str) -> Optional[str]:
    """查合法开放版 PDF。Unpaywall 不收通用邮箱（示例域名会被 422 拒），
    所以改走 OpenAlex —— 它同样汇总 OA 位置，且不需要邮箱。"""
    if not doi:
        return None
    try:
        d = json.loads(_get("https://api.openalex.org/works/doi:%s" % doi, tries=2, timeout=15))
    except Exception:
        return None
    if not ((d.get("open_access") or {}).get("is_oa")):
        return None
    best = d.get("best_oa_location") or {}
    return best.get("pdf_url") or None


def download_pdf(url: str, out_dir: Path, name: str) -> Optional[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / (re.sub(r"[^\w\-.]", "_", name)[:80] + ".pdf")
    try:
        blob = _get(url, tries=2, timeout=45)
    except Exception:
        return None
    if not blob.startswith(b"%PDF"):
        return None
    target.write_bytes(blob)
    return str(target)


# ---------- 记录规整 ----------

def _sha(doi: str) -> str:
    return hashlib.sha256(("doi:" + doi.lower()).encode()).hexdigest()


def _blank_card() -> str:
    return json.dumps({"keywords": [], "problem": "", "gap": "", "object": "",
                       "methods": [], "innovation": [], "findings": [],
                       "limitations": [], "reusable": []}, ensure_ascii=False)


def _rec_from_crossref(item: Dict) -> Optional[Dict]:
    doi = (item.get("DOI") or "").strip().lower()
    title = _clean((item.get("title") or [""])[0])
    if not doi or not title:
        return None
    authors = []
    for a in (item.get("author") or [])[:12]:
        nm = " ".join(x for x in [a.get("given"), a.get("family")] if x).strip()
        if nm:
            authors.append(nm)
    return {
        "doi": doi, "title": title, "year": _year(item),
        "venue": venue_norm((item.get("container-title") or [""])[0]),
        "abstract": _clean(item.get("abstract") or ""),
        "cited_by": int(item.get("is-referenced-by-count") or 0),
        "volume": item.get("volume") or "", "issue": item.get("issue") or "",
        "page": item.get("page") or "", "authors": authors,
        "ptype": "J", "source": "crossref",
    }


def _rec_from_epmc(item: Dict) -> Optional[Dict]:
    doi = (item.get("doi") or "").strip().lower()
    title = _clean(item.get("title") or "")
    if not title:
        return None
    m = re.match(r"(\d{4})", str(item.get("pubYear") or item.get("firstPublicationDate") or ""))
    year = int(m.group(1)) if m else None
    ji = item.get("journalInfo") or {}
    authors = []
    for a in ((item.get("authorList") or {}).get("author") or [])[:12]:
        nm = a.get("fullName") or " ".join(x for x in [a.get("firstName"), a.get("lastName")] if x)
        if nm:
            authors.append(nm.strip())
    return {
        "doi": doi, "title": title, "year": year,
        "venue": venue_norm((ji.get("journal") or {}).get("title") or item.get("journalTitle") or ""),
        "abstract": _clean(item.get("abstractText") or ""),
        "cited_by": int(item.get("citedByCount") or 0),
        "volume": ji.get("volume") or "", "issue": ji.get("issue") or "",
        "page": item.get("pageInfo") or "", "authors": authors,
        "ptype": "J", "source": "epmc",
    }


def upsert(conn: sqlite3.Connection, rec: Dict, pdf: Optional[str] = None) -> str:
    """返回 new / has / updated。DOI 优先判重，没有 DOI 就用标题加年份。"""
    doi = rec.get("doi") or ""
    row = None
    if doi:
        row = conn.execute("SELECT id, pdf_path, abstract FROM papers WHERE lower(doi)=?", (doi,)).fetchone()
    if not row:
        row = conn.execute("SELECT id, pdf_path, abstract FROM papers WHERE lower(title)=lower(?) "
                           "AND COALESCE(year,0)=COALESCE(?,0)", (rec["title"], rec.get("year"))).fetchone()
    if row:
        pid, old_pdf, old_abs = row[0], row[1], row[2]
        changed = False
        if pdf and not old_pdf:
            conn.execute("UPDATE papers SET pdf_path=?, status='ok' WHERE id=?", (pdf, pid)); changed = True
        if rec.get("abstract") and len(rec["abstract"]) > len(old_abs or ""):
            conn.execute("UPDATE papers SET abstract=? WHERE id=?", (rec["abstract"], pid)); changed = True
        return "updated" if changed else "has"
    conn.execute(
        "INSERT INTO papers(sha256,doi,title,year,venue,cited_by,abstract,card_json,pdf_path,status,"
        "activation,use_count,created_at,cr_json,ptype) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_sha(doi or rec["title"]), doi, rec["title"], rec.get("year"), rec.get("venue"),
         rec.get("cited_by") or 0, rec.get("abstract") or "", _blank_card(),
         pdf or "", "ok" if pdf else "meta",
         1.0, 0, datetime.now().isoformat(timespec="seconds"),
         json.dumps({k: rec.get(k) for k in ("volume", "issue", "page", "authors", "source")},
                    ensure_ascii=False), rec.get("ptype") or "J"))
    return "new"


# ---------- 主流程 ----------

def _fetch_issn(issn: str, since: str, rows: int):
    """返回 (记录列表, 错误)。错误必须往上抛出来，不能吞掉 —— 之前 16 刊并发被限流，
    几本刊静默返回 0 条，看起来像「这本刊没新文章」。"""
    try:
        return [r for r in (_rec_from_crossref(x) for x in crossref_by_issn(issn, since, rows)) if r], None
    except Exception as e:
        return [], str(e)[:70]


def _fetch_query(q: str, since: str, rows: int):
    try:
        return [r for r in (_rec_from_epmc(x) for x in europepmc_by_query(q, since, rows)) if r], None
    except Exception as e:
        return [], str(e)[:70]


def harvest(conn: sqlite3.Connection, since: str = "2026-06-01", issns: Optional[List[str]] = None,
            queries: Optional[List[str]] = None, rows: int = 10, oa: bool = False, enrich: bool = True,
            dry: bool = False, pdf_dir: str = "paperfish_data/pdf_oa", workers: int = 3,
            verbose: bool = True) -> Dict:
    stats = {"new": 0, "has": 0, "updated": 0, "pdf": 0, "errors": 0, "items": 0, "abs_added": 0}
    targets = load_targets()
    pool = []
    if issns:
        pool = [(f"ISSN {x}", "issn", x) for x in issns]
    else:
        pool = [(k, "issn", v) for k, v in (targets.get("issn") or {}).items()]
    # 明确指定了 ISSN 就只抓这几本刊，不再顺带跑默认关键词
    qlist = queries if queries else ([] if issns else list(targets.get("queries") or []))
    for q in qlist:
        pool.append((q, "query", q))

    results: Dict[str, List[Dict]] = {}
    errs: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        fut = {}
        for label, kind, val in pool:
            f = (ex.submit(_fetch_issn, val, since, rows) if kind == "issn"
                 else ex.submit(_fetch_query, val, since, rows))
            fut[f] = label
        for f in as_completed(fut):
            label = fut[f]
            try:
                recs, err = f.result()
            except Exception as e:
                recs, err = [], str(e)[:70]
            results[label] = recs
            if err:
                errs[label] = err
                stats["errors"] += 1

    seen = set()
    out_dir = Path(pdf_dir)
    for label, kind, val in pool:
        recs = results.get(label) or []
        got = 0
        for rec in recs:
            key = rec.get("doi") or (rec["title"].lower() + str(rec.get("year")))
            if key in seen:
                continue
            seen.add(key)
            stats["items"] += 1
            # Crossref 来的没摘要，用 Semantic Scholar 补一次（约 0.5 秒）
            if enrich and not rec.get("abstract") and rec.get("doi"):
                ab = s2_abstract(rec["doi"])
                if ab and len(ab) >= 200:
                    rec["abstract"] = ab
                    stats["abs_added"] += 1
                time.sleep(0.45)
            pdf = None
            if oa and not dry:
                link = unpaywall_pdf(rec["doi"])
                if link:
                    pdf = download_pdf(link, out_dir, rec["doi"].replace("/", "_"))
                    if pdf:
                        stats["pdf"] += 1
            if dry:
                got += 1
                stats["dry"] = stats.get("dry", 0) + 1
                continue
            r = upsert(conn, rec, pdf)
            stats[r] = stats.get(r, 0) + 1
            if r in ("new", "updated"):
                got += 1
        if verbose:
            mark = ("  × " + errs[label][:44]) if label in errs else ""
            verb = "待入库" if dry else "入库"
            print("  %-46s 抓 %2d · %s %2d%s" % (label[:46], len(recs), verb, got, mark))

    if not dry:
        conn.commit()
    if verbose and dry:
        print("合计：抓 %d · 可入库 %d · --dry-run 只统计，没有写库"
              % (stats["items"], stats.get("dry", 0)))
    elif verbose:
        print("合计：抓 %d · 新 %d · 已有 %d · 补 %d · 补摘要 %d · PDF %d · 出错 %d"
              % (stats["items"], stats["new"], stats["has"], stats["updated"],
                 stats["abs_added"], stats["pdf"], stats["errors"]))
    return stats
