#!/usr/bin/env python3
"""文献海 · 体检脚本：换电脑、换环境后先跑这个，逐项确认能不能用。

用法：python3 tools/体检.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PAPERFISH_HOME", ROOT / "paperfish_data"))
PAGE = ROOT / "意识海可视化" / "文献意识海.html"
PAGE_SAMPLE = ROOT / "意识海可视化" / "示例星图.html"


def ok(msg): print("  [通过] " + msg)
def warn(msg): print("  [提醒] " + msg)
def bad(msg): print("  [失败] " + msg)


def main() -> int:
    fails = 0
    print("文献海 体检")
    print("  目录：%s" % ROOT)

    print("\n一、运行环境")
    v = sys.version_info
    if v >= (3, 10):
        ok("Python %d.%d.%d" % (v[0], v[1], v[2]))
    else:
        bad("Python 版本过低（%d.%d），需要 3.10 以上" % (v[0], v[1])); fails += 1
    try:
        import fitz  # noqa: F401
        ok("PyMuPDF 已装，可以解析 PDF")
    except Exception:
        bad("缺 PyMuPDF，跑 pip install -r requirements.txt"); fails += 1
    try:
        import numpy  # noqa: F401
        ok("numpy 已装，向量检索可用")
    except Exception:
        warn("缺 numpy，向量检索会退化为关键词检索")

    print("\n二、数据")
    db_path = DATA / "fish.db"
    if db_path.exists():
        ok("数据库 %.0f MB：%s" % (db_path.stat().st_size / 1048576, db_path))
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            full = conn.execute(
                "SELECT COUNT(*) FROM papers WHERE COALESCE(status,'') NOT IN ('dup','meta')"
            ).fetchone()[0]
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            cites = conn.execute(
                "SELECT COUNT(*) FROM edges WHERE rel IN ('CITES','CITED_BY')"
            ).fetchone()[0]
            ok("论文 %d 篇（有全文 %d，题录层 %d）· 段落 %d · 引用边 %d"
               % (papers, full, papers - full, chunks, cites))
        except Exception as exc:
            bad("库能打开但读不动：%s" % exc); fails += 1
    else:
        if (DATA / "sample" / "fish.db").exists():
            warn("还没有自己的 fish.db；先跑 python3 -m paperfish init，再投喂 PDF（自带的 13 篇库在 paperfish_data/sample 里）")
        else:
            bad("没有 fish.db，可先跑 python3 -m paperfish init 再投喂 PDF"); fails += 1

    print("\n三、页面")
    # 首次安装只有自带文献的页面；自己的库要跑 viz 才有主页面
    page = PAGE if PAGE.exists() else PAGE_SAMPLE
    if page.exists():
        html = page.read_text(encoding="utf-8", errors="ignore")
        ok("%s %.1f MB" % (page.name, page.stat().st_size / 1048576))
        if "const RAW = " in html:
            ok("页面内嵌数据完整")
        else:
            bad("页面里找不到数据块，重跑 python3 -m paperfish viz"); fails += 1
        if not PAGE.exists():
            warn("现在看的是自带 13 篇文献的页面；导入自己的文献后跑 python3 -m paperfish viz 生成自己的星图")
    else:
        bad("页面不存在，跑 python3 -m paperfish viz"); fails += 1

    print("\n四、模型（可选，不连也能看星图）")
    try:
        import urllib.request
        base = os.environ.get("PF_LM_BASE", "http://127.0.0.1:1234/v1")
        req = urllib.request.Request(base.rstrip("/") + "/models")
        key = os.environ.get("PF_API_KEY", "")
        if key:
            req.add_header("Authorization", "Bearer " + key)
        models = json.loads(urllib.request.urlopen(req, timeout=8).read())["data"]
        ok("模型端点可达：%s，共 %d 个模型" % (base, len(models)))
    except Exception as exc:
        warn("模型端点没连上（%s）。看星图不受影响，导入新 PDF 和问答需要它" % exc)

    print("\n结论：%s" % ("全部通过，可以正常使用" if fails == 0 else "有 %d 项失败，按上面提示处理" % fails))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
