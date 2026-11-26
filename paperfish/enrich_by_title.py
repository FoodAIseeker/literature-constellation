#!/usr/bin/env python3
"""给没有 DOI 的论文按标题在 Crossref 找回 DOI，供机构补全使用。"""
import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "paperfish_data" / "fish.db"
MAILTO = "literature-memory@local"


def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = s.lower()
    s = re.sub(r"[\W_]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def crossref(title):
    qs = urllib.parse.urlencode({
        "query.bibliographic": title,
        "rows": "3",
        "select": "DOI,title",
        "mailto": MAILTO,
    })
    req = urllib.request.Request("https://api.crossref.org/works?" + qs,
                                 headers={"User-Agent": "literature-memory/1.0 (mailto:%s)" % MAILTO})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, title FROM papers WHERE (doi IS NULL OR doi='') "
        "AND (affiliations_json IS NULL OR affiliations_json='') ORDER BY id"
    ).fetchall()
    print("待查标题：", len(rows), "篇")
    found = 0
    for i, r in enumerate(rows, 1):
        title = clean(r["title"])
        if len(title) < 12:
            continue
        try:
            data = crossref(title)
        except Exception as e:
            print("查询失败", r["id"], e)
            time.sleep(1.0)
            continue
        best = None
        for it in (data.get("message", {}).get("items") or []):
            doi = (it.get("DOI") or "").strip()
            ct = ((it.get("title") or [""])[0])
            ratio = SequenceMatcher(None, title, clean(ct)).ratio()
            if doi and ratio >= 0.82 and (best is None or ratio > best[0]):
                best = (ratio, doi)
        if best:
            conn.execute("UPDATE papers SET doi=? WHERE id=? AND (doi IS NULL OR doi='')", (best[1], r["id"]))
            conn.commit()
            found += 1
        if i % 25 == 0:
            print("进度 %d/%d，找回 %d" % (i, len(rows), found))
        time.sleep(0.15)
    print("完成，找回 DOI", found, "篇")
    conn.close()


if __name__ == "__main__":
    main()
