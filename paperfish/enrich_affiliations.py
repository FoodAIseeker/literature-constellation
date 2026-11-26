#!/usr/bin/env python3
"""用 OpenAlex 补全每篇论文的作者与机构（含通讯作者标记）。

只在本地库新增 affiliations_json 字段，不改动论文正文和卡片。
批量为 50 个 DOI 查询一次，失败不影响已有数据。
"""
import json
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "paperfish_data" / "fish.db"
API = "https://api.openalex.org/works"
MAILTO = "literature-memory@local"


def norm_doi(s):
    s = (s or "").strip().lower()
    for p in ("https://doi.org/", "http://doi.org/", "http://dx.doi.org/", "doi:"):
        if s.startswith(p):
            s = s[len(p):]
    return s.strip()


def fetch(batch):
    filt = "doi:" + "|".join(batch)
    qs = urllib.parse.urlencode({
        "filter": filt,
        "per-page": "50",
        "select": "doi,title,authorships",
        "mailto": MAILTO,
    })
    req = urllib.request.Request(API + "?" + qs, headers={"User-Agent": "literature-memory/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(papers)")]
    if "affiliations_json" not in cols:
        conn.execute("ALTER TABLE papers ADD COLUMN affiliations_json TEXT")
        conn.commit()

    rows = conn.execute(
        "SELECT id, doi FROM papers WHERE doi IS NOT NULL AND doi != '' "
        "AND (affiliations_json IS NULL OR affiliations_json='') ORDER BY id"
    ).fetchall()
    print("待补全：", len(rows), "篇")
    todo = [(int(r["id"]), norm_doi(r["doi"])) for r in rows if norm_doi(r["doi"])]
    print("有 DOI：", len(todo), "篇")

    done = 0
    for i in range(0, len(todo), 50):
        batch = todo[i:i + 50]
        # 保留 DOI 里的 / : .，只编码必要字符
        try:
            data = fetch([d for _, d in batch])
        except Exception as e:
            print("批次失败", i, e)
            continue
        by_doi = {}
        for w in data.get("results", []):
            d = norm_doi(w.get("doi"))
            if not d:
                continue
            authors = []
            for pos, a in enumerate(w.get("authorships") or []):
                name = ((a.get("author") or {}).get("display_name") or "").strip()
                insts = [x.get("display_name") for x in (a.get("institutions") or []) if x.get("display_name")]
                inst = insts[0] if insts else ""
                country = ""
                if a.get("institutions"):
                    country = (a["institutions"][0].get("country_code") or "")
                authors.append({
                    "name": name,
                    "inst": inst,
                    "insts": insts,
                    "country": country,
                    "corresponding": bool(a.get("is_corresponding")),
                    "pos": pos,
                })
            by_doi[d] = authors

        updates = []
        for pid, doi in batch:
            authors = by_doi.get(doi)
            if authors:
                updates.append((json.dumps(authors, ensure_ascii=False), pid))
                done += 1
        if updates:
            conn.executemany("UPDATE papers SET affiliations_json=? WHERE id=?", updates)
            conn.commit()
        print("进度 %d/%d，命中 %d" % (min(i + 50, len(todo)), len(todo), done))
        time.sleep(0.25)

    conn.close()
    print("完成，写入", done, "篇")


if __name__ == "__main__":
    main()
