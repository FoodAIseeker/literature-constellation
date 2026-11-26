"""SQLite 存储层：单文件 fish.db，包含论文卡、概念网、向量与全文索引。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers(
  id INTEGER PRIMARY KEY,
  sha256 TEXT UNIQUE,
  doi TEXT,
  openalex_id TEXT,
  title TEXT,
  year INTEGER,
  venue TEXT,
  cited_by INTEGER DEFAULT 0,
  abstract TEXT,
  card_json TEXT,
  pdf_path TEXT,
  status TEXT DEFAULT 'ok',
  activation REAL DEFAULT 1.0,
  use_count INTEGER DEFAULT 0,
  last_used TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_papers_doi ON papers(doi);
CREATE INDEX IF NOT EXISTS ix_papers_year ON papers(year);

CREATE TABLE IF NOT EXISTS authors(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE,
  orcid TEXT
);
CREATE TABLE IF NOT EXISTS institutions(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE,
  country TEXT
);
CREATE TABLE IF NOT EXISTS paper_authors(
  paper_id INTEGER,
  author_id INTEGER,
  position INTEGER,
  inst_id INTEGER,
  PRIMARY KEY(paper_id, author_id, position)
);
CREATE INDEX IF NOT EXISTS ix_pa_inst ON paper_authors(inst_id);

CREATE TABLE IF NOT EXISTS concepts(
  id INTEGER PRIMARY KEY,
  name TEXT,
  kind TEXT,
  aliases TEXT,
  paper_count INTEGER DEFAULT 0,
  maturity REAL DEFAULT 0.0,
  UNIQUE(name, kind)
);
CREATE INDEX IF NOT EXISTS ix_concepts_name ON concepts(name);

CREATE TABLE IF NOT EXISTS edges(
  id INTEGER PRIMARY KEY,
  src_type TEXT,
  src_id INTEGER,
  dst_type TEXT,
  dst_id INTEGER,
  rel TEXT,
  weight REAL DEFAULT 1.0,
  evidence TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(src_type, src_id, rel);
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(dst_type, dst_id, rel);

CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY,
  paper_id INTEGER,
  page INTEGER,
  section TEXT,
  text TEXT
);
CREATE INDEX IF NOT EXISTS ix_chunks_paper ON chunks(paper_id);

CREATE TABLE IF NOT EXISTS vec(
  id INTEGER PRIMARY KEY,
  owner_type TEXT,
  owner_id INTEGER,
  kind TEXT,
  dim INTEGER,
  vec BLOB
);
CREATE INDEX IF NOT EXISTS ix_vec_owner ON vec(owner_type, owner_id, kind);

CREATE TABLE IF NOT EXISTS conflicts(
  id INTEGER PRIMARY KEY,
  a_paper INTEGER,
  b_paper INTEGER,
  topic TEXT,
  detail TEXT,
  status TEXT DEFAULT 'open',
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS cache(
  key TEXT PRIMARY KEY,
  payload TEXT,
  ts TEXT
);

CREATE TABLE IF NOT EXISTS reviews(
  paper_id INTEGER PRIMARY KEY,
  level INTEGER DEFAULT 0,
  due TEXT,
  last TEXT,
  note TEXT
);

CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY,
  ts TEXT,
  kind TEXT,
  payload TEXT
);

CREATE TABLE IF NOT EXISTS deep_notes(
  paper_id INTEGER PRIMARY KEY,
  provider TEXT DEFAULT 'deepseek',
  model TEXT,
  status TEXT DEFAULT 'ok',
  note_json TEXT,
  error TEXT,
  created_at TEXT,
  updated_at TEXT
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(path=None) -> sqlite3.Connection:
    p = Path(path or config.DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)  # 首次运行时数据目录还不存在
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# 老库靠各模块自己 ALTER 补列，新库建表语句里没有这些列 —— 结果新库跑 enrich 直接
# 报 "no such column: cr_json"。这里统一兜底，任何库（新/老/别人的)打开即补齐。
_PAPERS_LATE_COLUMNS = (
    ("cr_json", "TEXT"),
    ("ptype", "TEXT"),
    ("affiliations_json", "TEXT"),
)


def ensure_columns(conn: sqlite3.Connection) -> None:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(papers)")]
    for name, decl in _PAPERS_LATE_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE papers ADD COLUMN {name} {decl}")
            cols.append(name)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    ensure_columns(conn)
    # FTS5 优先用 trigram（中文免分词），不支持则退回 unicode61
    for table, extra in (("fts_papers", "paper_id"), ("fts_chunks", "chunk_id")):
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists:
            continue
        try:
            conn.execute(
                f"CREATE VIRTUAL TABLE {table} USING fts5(body, {extra} UNINDEXED, tokenize='trigram')"
            )
        except sqlite3.OperationalError:
            conn.execute(
                f"CREATE VIRTUAL TABLE {table} USING fts5(body, {extra} UNINDEXED, tokenize='unicode61')"
            )
    conn.commit()


def log(conn: sqlite3.Connection, kind: str, payload: Any) -> None:
    conn.execute(
        "INSERT INTO events(ts, kind, payload) VALUES (?,?,?)",
        (now(), kind, json.dumps(payload, ensure_ascii=False)[:4000]),
    )


# ---------- 论文 ----------

def find_paper(conn, sha256: str = None, doi: str = None) -> Optional[sqlite3.Row]:
    if sha256:
        row = conn.execute("SELECT * FROM papers WHERE sha256=?", (sha256,)).fetchone()
        if row:
            return row
    if doi:
        return conn.execute("SELECT * FROM papers WHERE doi=?", (doi,)).fetchone()
    return None


def insert_paper(conn, p: Dict[str, Any]) -> int:
    cur = conn.execute(
        """INSERT INTO papers(sha256, doi, openalex_id, title, year, venue, cited_by, abstract,
                              card_json, pdf_path, status, activation, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            p.get("sha256"), p.get("doi"), p.get("openalex_id"), p.get("title"), p.get("year"),
            p.get("venue"), p.get("cited_by", 0), p.get("abstract"),
            json.dumps(p.get("card") or {}, ensure_ascii=False),
            p.get("pdf_path"), p.get("status", "ok"), p.get("activation", 1.0), now(),
        ),
    )
    return int(cur.lastrowid)


def update_paper(conn, paper_id: int, **fields) -> None:
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE papers SET {keys} WHERE id=?", (*fields.values(), paper_id))


def get_card(conn, paper_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT card_json FROM papers WHERE id=?", (paper_id,)).fetchone()
    if not row or not row["card_json"]:
        return {}
    try:
        return json.loads(row["card_json"])
    except json.JSONDecodeError:
        return {}


# ---------- 作者与机构 ----------

def get_or_create(conn, table: str, name: str, extra_col: str = None, extra_val: str = None) -> int:
    if not name:
        return 0
    row = conn.execute(f"SELECT id FROM {table} WHERE name=?", (name,)).fetchone()
    if row:
        return int(row["id"])
    if extra_col:
        cur = conn.execute(f"INSERT INTO {table}(name, {extra_col}) VALUES (?,?)", (name, extra_val))
    else:
        cur = conn.execute(f"INSERT INTO {table}(name) VALUES (?)", (name,))
    return int(cur.lastrowid)


def link_author(conn, paper_id: int, author_name: str, position: int,
                institution: str = None, country: str = None) -> None:
    aid = get_or_create(conn, "authors", author_name)
    iid = get_or_create(conn, "institutions", institution, "country", country) if institution else None
    conn.execute(
        "INSERT OR REPLACE INTO paper_authors(paper_id, author_id, position, inst_id) VALUES (?,?,?,?)",
        (paper_id, aid, position, iid),
    )


# ---------- 概念与边 ----------

def get_or_create_concept(conn, name: str, kind: str) -> Optional[int]:
    name = (name or "").strip()
    if not name or len(name) > 80:
        return None
    # 先按名字找，避免同一个概念因 kind 标注不同而裂成两个节点
    row = conn.execute("SELECT id FROM concepts WHERE name=? LIMIT 1", (name,)).fetchone()
    if row:
        return int(row["id"])
    cur = conn.execute("INSERT OR IGNORE INTO concepts(name, kind) VALUES (?,?)", (name, kind))
    if cur.lastrowid:
        return int(cur.lastrowid)
    row = conn.execute("SELECT id FROM concepts WHERE name=? LIMIT 1", (name,)).fetchone()
    return int(row["id"]) if row else None


def add_edge(conn, src_type: str, src_id: int, dst_type: str, dst_id: int,
             rel: str, weight: float = 1.0, evidence: str = "") -> None:
    if not src_id or not dst_id:
        return
    exists = conn.execute(
        """SELECT id FROM edges WHERE src_type=? AND src_id=? AND dst_type=? AND dst_id=? AND rel=?""",
        (src_type, src_id, dst_type, dst_id, rel),
    ).fetchone()
    if exists:
        conn.execute("UPDATE edges SET weight=MAX(weight, ?) WHERE id=?", (weight, exists["id"]))
        return
    conn.execute(
        "INSERT INTO edges(src_type, src_id, dst_type, dst_id, rel, weight, evidence, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (src_type, src_id, dst_type, dst_id, rel, weight, evidence, now()),
    )


# ---------- 向量 ----------

def add_vec(conn, owner_type: str, owner_id: int, kind: str, vector: "list") -> None:
    import numpy as np

    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr)) or 1.0
    arr = arr / norm
    conn.execute("DELETE FROM vec WHERE owner_type=? AND owner_id=? AND kind=?", (owner_type, owner_id, kind))
    conn.execute(
        "INSERT INTO vec(owner_type, owner_id, kind, dim, vec) VALUES (?,?,?,?,?)",
        (owner_type, owner_id, kind, len(arr), arr.tobytes()),
    )


def load_matrix(conn, kind: str = "card", dim: int = 0) -> Tuple[List[int], "Any"]:
    """返回 (owner_id 列表, 归一化向量矩阵)。

    dim 给了就只取这个维度：换了嵌入模型（768 → 1024）之后，
    老向量还在库里，混着算会直接崩，宁可这次不用。
    """
    import numpy as np

    if dim:
        rows = conn.execute("SELECT owner_id, vec FROM vec WHERE kind=? AND dim=?", (kind, dim)).fetchall()
    else:
        rows = conn.execute("SELECT owner_id, vec FROM vec WHERE kind=?", (kind,)).fetchall()
    if not rows:
        return [], None
    ids = [int(r["owner_id"]) for r in rows]
    mat = np.stack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows])
    return ids, mat
