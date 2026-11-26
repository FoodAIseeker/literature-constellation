"""按 DOI 从 Crossref 补卷期页与规范作者名，写进 papers.cr_json。

用法
    python3 -m paperfish.meta_fix --limit 20 --dry-run
    python3 -m paperfish.meta_fix            # 全量，断点续跑，只处理还没有 cr_json 的
    python3 -m paperfish.meta_fix --retry-err   # 把上次报错的再试一遍
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "paperfish_data" / "fish.db"
API = "https://api.crossref.org/works/"
UA = "paperfish/1.0 (literature atlas; contact: local user)"


def _open() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(papers)")]
    if "cr_json" not in cols:
        conn.execute("ALTER TABLE papers ADD COLUMN cr_json TEXT")
        conn.commit()
    return conn


def _clean_doi(d: str) -> str:
    """DOI 字段常有前端尾巴和不可见字符，请求前统一清洗。"""
    d = (d or "").strip()
    for ch in ("\u200b", "\uffff", "\ufeff", "\u00a0", "\u3000"):
        d = d.replace(ch, "")
    d = d.replace("\u2013", "-").replace("\u2014", "-")
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", d, flags=re.I)
    d = re.sub(r"/(full|pdf|abstract|epdf|html)$", "", d, flags=re.I)
    d = d.split("?")[0].split("#")[0]
    return d.strip().strip(".")


def _iter_meta(m: dict) -> dict:
    """把 Crossref 单条记录压成引用串要用的最小字段集。"""
    au = []
    for a in (m.get("author") or []):
        fam = (a.get("family") or "").strip()
        giv = (a.get("given") or "").strip()
        if fam or giv:
            au.append([fam, giv])
    page = (m.get("page") or "").strip() or (m.get("article-number") or "").strip()
    jt = (m.get("container-title") or [""])[0]
    yr = None
    for k in ("published-print", "published-online", "issued", "created"):
        dp = (m.get(k) or {}).get("date-parts") or []
        if dp and dp[0] and dp[0][0]:
            yr = int(dp[0][0])
            break
    return {
        "v": m.get("volume") or "",
        "i": m.get("issue") or "",
        "p": page,
        "art": (m.get("article-number") or ""),
        "j": jt,
        "y": yr,
        "au": au,
        "t": (m.get("title") or [""])[0],
        "type": m.get("type") or "",
        "doi": m.get("DOI") or "",
    }


def _fetch(doi: str, opener: urllib.request.OpenerDirector, timeout: float = 15) -> dict:
    url = API + urllib.parse.quote(doi, safe="/;()<>")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        body = json.loads(r.read().decode("utf-8", "ignore"))
    return _iter_meta(body.get("message") or {})


def _fetch_filter(doi: str, opener: urllib.request.OpenerDirector, timeout: float = 20) -> dict:
    """直连 DOI 偶尔给个假 404，改用 filter=doi: 精确检索兜底。"""
    q = urllib.parse.quote("doi:" + doi, safe="")
    url = "%s?filter=%s&rows=1" % (SEARCH, q)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        body = json.loads(r.read().decode("utf-8", "ignore"))
    items = (body.get("message") or {}).get("items") or []
    if not items:
        raise LookupError("filter 无结果")
    return _iter_meta(items[0])


SEARCH = "https://api.crossref.org/works"
SEL = "DOI,volume,issue,page,article-number,container-title,author,title,issued,published-print,type"


def _norm(s):
    s = re.sub(r"<[^>]+>", " ", str(s or "")).lower()
    s = re.sub(r"[^a-z0-9\\u4e00-\u9fa5]+", " ", s)
    return s.strip()


def _ratio(a, b):
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _first_family(items):
    for a in (items or []):
        f = (a.get("family") or "").strip().lower()
        if f:
            return f
    return ""


def _db_family(author):
    s = _norm(author)
    return s.split()[-1] if s else ""


def _search_title(title, author, opener, timeout=20.0):
    params = {"query.bibliographic": re.sub(r"<[^>]+>", " ", str(title))[:300], "rows": 5, "select": SEL}
    fam = _db_family(author)
    if fam and len(fam) >= 2:
        params["query.author"] = fam
    url = SEARCH + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with opener.open(req, timeout=timeout) as r:
        body = json.loads(r.read().decode("utf-8", "ignore"))
    return ((body.get("message") or {}).get("items") or [])


def _pack(m):
    au = []
    for a in (m.get("author") or []):
        fam = (a.get("family") or "").strip()
        giv = (a.get("given") or "").strip()
        if fam or giv:
            au.append([fam, giv])
    page = (m.get("page") or "").strip() or (m.get("article-number") or "").strip()
    yr = None
    for k in ("published-print", "published-online", "issued", "created"):
        dp = (m.get(k) or {}).get("date-parts") or []
        if dp and dp[0] and dp[0][0]:
            yr = int(dp[0][0])
            break
    return {
        "v": m.get("volume") or "",
        "i": m.get("issue") or "",
        "p": page,
        "art": (m.get("article-number") or ""),
        "j": (m.get("container-title") or [""])[0],
        "y": yr,
        "au": au,
        "t": (m.get("title") or [""])[0],
        "type": m.get("type") or "",
        "doi": (m.get("DOI") or "").strip(),
        "rev": 1,
    }


def reverse(argv=None):
    """对 404 和无 DOI 的篇目，用标题加作者反查 Crossref，靠标题相似度和年份、姓氏做二次校验。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--delay", type=float, default=0.7)
    ap.add_argument("--min", type=float, default=0.95, help="仅标题相似度就通过的门槛")
    ap.add_argument("--min-au", type=float, default=0.85, help="靠作者加年份补足时的标题门槛")
    args = ap.parse_args(argv)
    conn = _open()
    rows = conn.execute(
        """SELECT p.id, p.doi, p.title, p.year, p.cr_json,
                  (SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id
                    WHERE pa.paper_id=p.id ORDER BY pa.position LIMIT 1) AS author
           FROM papers p"""
    ).fetchall()
    todo = []
    for pid, doi, title, year, cr, author in rows:
        if cr and '"err"' not in cr:
            continue
        if cr and '"rev"' in cr:
            continue
        if not title:
            continue
        todo.append((pid, (doi or "").strip(), title, year, author or ""))
    if args.limit:
        todo = todo[: args.limit]
    print(f"待反查 {len(todo)} 篇", flush=True)
    if args.dry_run or not todo:
        return 0

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    hit = miss = 0
    t0 = time.time()
    for n, (pid, doi, title, year, author) in enumerate(todo, 1):
        items, err = [], ""
        for attempt in range(3):
            try:
                items = _search_title(title, author, opener)
                break
            except Exception as e:  # noqa: BLE001
                err = str(e)[:80]
                time.sleep(1.2 * (attempt + 1))
        best, best_sc, best_why = None, 0.0, ""
        for it in items:
            cand_title = (it.get("title") or [""])[0]
            r = _ratio(title, cand_title)
            cy = None
            for k in ("published-print", "published-online", "issued", "created"):
                dp = (it.get(k) or {}).get("date-parts") or []
                if dp and dp[0] and dp[0][0]:
                    cy = int(dp[0][0])
                    break
            ok_yr = (cy is not None and year is not None and abs(int(year) - cy) <= 1)
            fam_db = _db_family(author)
            fam_cr = _first_family(it.get("author"))
            ok_au = bool(fam_db and fam_cr and fam_db == fam_cr)
            sc = r + (0.12 if ok_au else 0) + (0.06 if ok_yr else 0)
            good = (r >= args.min and ok_yr) or (r >= args.min_au and ok_au and ok_yr) or (r >= 0.985 and not year)
            if good and sc > best_sc:
                best, best_sc = it, sc
                best_why = f"r={r:.2f} 作者{'对' if ok_au else '未对'} 年份{'对' if ok_yr else '未对'}"
        if best:
            meta = _pack(best)
            meta["sc"] = round(best_sc, 3)
            meta["why"] = best_why
            if doi and meta["doi"] and meta["doi"].lower() != doi.lower():
                meta["doi_old"] = doi
            hit += 1
            conn.execute("UPDATE papers SET cr_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), pid))
            print(f"  P{pid} 命中 {meta['doi']}  {best_why}", flush=True)
        else:
            miss += 1
            conn.execute(
                "UPDATE papers SET cr_json=? WHERE id=?",
                (json.dumps({"err": "rev", "sc": round(best_sc, 3), "why": best_why}, ensure_ascii=False), pid),
            )
        if n % 10 == 0:
            conn.commit()
            print(f"  {n}/{len(todo)} 命中 {hit} 未命中 {miss}  {n / max(1e-6, time.time() - t0):.2f} 篇/秒", flush=True)
        time.sleep(args.delay)
    conn.commit()
    print(f"反查完成：命中 {hit}，未命中 {miss}，用时 {time.time() - t0:.0f}s", flush=True)
    return 0

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--retry-err", action="store_true")
    ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--delay", type=float, default=0.7)
    args = ap.parse_args(argv)
    if args.reverse:
        argv2 = ["--delay", str(args.delay)]
        if args.limit:
            argv2 += ["--limit", str(args.limit)]
        if args.dry_run:
            argv2 += ["--dry-run"]
        return reverse(argv2)

    conn = _open()
    q = "SELECT id, doi, cr_json FROM papers WHERE doi IS NOT NULL AND doi<>''"
    rows = conn.execute(q).fetchall()
    todo = []
    for pid, doi, cr in rows:
        if cr:
            if not (args.retry_err and '"err"' in cr):
                continue
        todo.append((pid, _clean_doi(doi)))
    if args.limit:
        todo = todo[: args.limit]
    print(f"待补 {len(todo)} 篇，共 {len(rows)} 篇有 DOI", flush=True)
    if args.dry_run or not todo:
        return 0

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ok = bad = 0
    t0 = time.time()
    for n, (pid, doi) in enumerate(todo, 1):
        meta, err = None, ""
        for attempt in range(2):
            try:
                meta = _fetch(doi, opener)
                break
            except Exception as e:  # noqa: BLE001
                err = str(e)[:80]
                if "400" in err:
                    break
                try:
                    meta = _fetch_filter(doi, opener)
                    break
                except Exception as e2:  # noqa: BLE001
                    err = str(e2)[:80]
                    time.sleep(1.0 * (attempt + 1))
        if meta:
            ok += 1
        else:
            bad += 1
            meta = {"err": err or "fail"}
            print("  fail", pid, doi[:45], err, flush=True)
        if not args.dry_run:
            conn.execute(
                "UPDATE papers SET cr_json=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), pid),
            )
            every = 20
            if n % every == 0:
                conn.commit()
                rate = n / max(1e-6, time.time() - t0)
                print(f"  {n}/{len(todo)}  成功 {ok} 失败 {bad}  {rate:.2f} 篇/秒", flush=True)
        time.sleep(args.delay)
    conn.commit()
    print(f"完成：成功 {ok}，失败 {bad}，用时 {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
