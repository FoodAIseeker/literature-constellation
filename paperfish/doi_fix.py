"""库里存成预印本 DOI 的篇目，用标题反查正式版 DOI 与卷期。"""
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import difflib
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "paperfish_data" / "fish.db"
SEARCH = "https://api.crossref.org/works"
UA = "paperfish/1.0 (literature atlas; contact: local user)"
PRE = ("10.21203/", "10.2139/", "10.31219/", "10.48550/", "10.24433/")
SEL = "DOI,volume,issue,page,article-number,container-title,author,title,issued,published-print,type"


def norm(s):
    s = re.sub(r"<[^>]+>", " ", str(s or "")).lower()
    s = re.sub(r"[^a-z0-9\u4e00-\u9fa5]+", " ", s)
    return s.strip()


def ratio(a, b):
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def family(name):
    n = (name or "").strip()
    if not n:
        return ""
    if re.search(r"[\u4e00-\u9fa5]", n):
        return n
    parts = re.split(r"\s+", n)
    return parts[-1].lower() if parts else ""


def main(argv=None):
    conn = sqlite3.connect(DB, timeout=30)
    rows = conn.execute(
        """SELECT p.id, p.doi, p.title, p.year, p.cr_json,
                  (SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id
                    WHERE pa.paper_id=p.id ORDER BY pa.position LIMIT 1) AS author
           FROM papers p"""
    ).fetchall()
    todo = [(pid, doi, title, year, cr, au) for pid, doi, title, year, cr, au in rows
            if (doi or "").startswith(PRE)]
    print("待换正式 DOI %d 篇" % len(todo), flush=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ok = miss = 0
    for pid, doi, title, year, cr, au in todo:
        params = {"query.bibliographic": re.sub(r"<[^>]+>", " ", str(title))[:300],
                  "rows": 4, "select": SEL}
        fam = family(au)
        if len(fam) >= 2:
            params["query.author"] = fam
        url = SEARCH + "?" + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with opener.open(req, timeout=25) as r:
                body = json.loads(r.read().decode("utf-8", "ignore"))
            items = (body.get("message") or {}).get("items") or []
        except Exception as e:
            print("  P%d 请求失败 %s" % (pid, str(e)[:40]), flush=True)
            miss += 1
            time.sleep(1.2)
            continue
        best, best_sc, best_why = None, 0.0, ""
        for it in items:
            cd = (it.get("DOI") or "").lower()
            if cd.startswith(PRE):
                continue
            r = ratio(title, (it.get("title") or [""])[0])
            cy = None
            for k in ("published-print", "published-online", "issued"):
                dp = (it.get(k) or {}).get("date-parts") or []
                if dp and dp[0] and dp[0][0]:
                    cy = int(dp[0][0])
                    break
            ok_yr = bool(cy and year and abs(int(year) - cy) <= 1)
            ok_au = fam and fam == family((it.get("author") or [{}])[0].get("family") or "")
            sc = r + (0.12 if ok_au else 0) + (0.06 if ok_yr else 0)
            good = (r >= 0.95 and ok_yr) or (r >= 0.85 and ok_au and ok_yr)
            if good and sc > best_sc:
                best, best_sc = it, sc
                best_why = "r=%.2f 作者%s 年份%s" % (r, "对" if ok_au else "未对", "对" if ok_yr else "未对")
        if not best:
            miss += 1
            print("  P%d 未命中" % pid, flush=True)
            time.sleep(1.0)
            continue
        old = {}
        if cr:
            try:
                old = json.loads(cr)
            except Exception:
                old = {}
        if old.get("err"):
            old = {}
        b = best
        page = (b.get("page") or "").strip() or (b.get("article-number") or "").strip()
        au2 = []
        for a in (b.get("author") or []):
            fam2 = (a.get("family") or "").strip()
            giv2 = (a.get("given") or "").strip()
            if fam2 or giv2:
                au2.append([fam2, giv2])
        meta = {
            "v": old.get("v") or (b.get("volume") or ""),
            "i": old.get("i") or (b.get("issue") or ""),
            "p": old.get("p") or page,
            "art": old.get("art") or (b.get("article-number") or ""),
            "j": old.get("j") or ((b.get("container-title") or [""])[0]),
            "y": old.get("y") or year,
            "au": old.get("au") or au2,
            "t": old.get("t") or ((b.get("title") or [""])[0]),
            "type": b.get("type") or old.get("type") or "",
            "doi": (b.get("DOI") or "").strip(),
            "doi_old": doi,
            "src": old.get("src") or "",
            "why": best_why,
        }
        conn.execute("UPDATE papers SET cr_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), pid))
        conn.commit()
        ok += 1
        print("  P%d -> %s  %s" % (pid, meta["doi"], best_why), flush=True)
        time.sleep(1.0)
    print("完成：换到正式 DOI %d 篇，未命中 %d 篇" % (ok, miss), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
