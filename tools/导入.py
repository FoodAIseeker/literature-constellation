"""把 paperfish_data/pdfs 里的 PDF 全部弄进库里，再重绘星图。

双击 导入我的文献.command / .bat 时调它，也可以手动跑：
    .venv/bin/python tools/导入.py

已经入库的会跳过，所以中途关掉、明天再双击，进度不会丢。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):  # Windows 控制台按 cp936 输出，个别字符容错
    try:
        _s.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from paperfish import config, llm  # noqa: E402

DATA = Path(os.environ.get("PAPERFISH_HOME") or config.ROOT)
PDFDIR = DATA / "pdfs"
SEA = ROOT / "意识海可视化" / "文献意识海.html"


def open_path(p: Path) -> None:
    try:
        if sys.platform == "darwin":
            subprocess.call(["open", str(p)])
        elif os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.call(["xdg-open", str(p)])
    except Exception:  # noqa: BLE001
        print(f"（没能自动打开，自己去点：{p}）")


def count_pdfs(folder: Path) -> int:
    if not folder.exists():
        return 0
    return sum(1 for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")


def count_papers() -> int:
    db = DATA / "fish.db"
    if not db.exists():
        return 0
    try:
        conn = sqlite3.connect(str(db))
        try:
            return int(conn.execute("select count(*) from papers").fetchone()[0])
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return 0


def main() -> int:
    PDFDIR.mkdir(parents=True, exist_ok=True)
    total = count_pdfs(PDFDIR)
    print(f"PDF 目录：{PDFDIR}")
    if total == 0:
        open_path(PDFDIR)
        print()
        print("里面还没有 PDF，已经帮你把目录打开了。")
        print("把要读的 PDF 全拖进去，子文件夹也认，然后重新双击本入口。")
        return 0

    done = count_papers()
    todo = max(total - done, 0)
    print(f"共 {total} 篇，库里已有 {done} 篇，这次处理 {todo} 篇。")
    if todo == 0:
        print("没有新的要处理，直接重绘星图。")
    print()

    picked = llm.current_model()
    if not picked:
        print("没找到能用的对话模型。导入这一步要靠模型抽概念，躲不开，按自己的情况选一条：")
        print()
        print("有 LM Studio，也下了 4B 或 9B")
        print("  去 My Models 点一次 Load，Developer 里 Start Server，再回来双击本入口。")
        print()
        print("有 LM Studio，但只有 27B 这类大模型")
        print("  也能跑，就是慢，每篇一两分钟，几百篇要跑一夜。建议先下个 4B 再导。")
        print()
        print("没有本地模型")
        print("  用在线的一家（DeepSeek 最省事）。终端里跑下面这行，把 key 换成自己的：")
        print("    .venv/bin/python -m paperfish setup --mode deepseek --key sk-xxx")
        print("  配好再双击本入口，导入一样走完。导完日常检索不需要模型，只有问答要。")
        print()
        print("什么模型都没有，也暂时不想配")
        print("  先双击 意识海可视化/示例星图.html 看成品长什么样，模型弄好再来导。")
        return 1

    light = llm.is_light_model(picked)
    local = config.LM_BASE.startswith(("http://127.0.0.1", "http://localhost", "http://192.168."))
    if not local:
        per, (lo, hi) = "几秒到二三十秒，看网络", (0.15, 0.6)
    elif light:
        per, (lo, hi) = "十几秒到半分钟", (0.3, 0.8)
    else:
        per, (lo, hi) = "半分钟到两分钟", (0.6, 2.0)
    print(f"对话模型：{picked}（{config.LM_BASE}），每篇约 {per}")
    if todo:
        low = max(1, round(todo * lo))
        high = round(todo * hi) + 1
        span = f"{low} 到 {high} 分钟" if high < 120 else f"{low / 60:.1f} 到 {high / 60:.1f} 小时"
        print(f"这 {todo} 篇粗估要 {span}，中途可以关，进度不会丢。")
    print()

    rc = subprocess.call([sys.executable, "-u", "-m", "paperfish", "add", str(PDFDIR)], cwd=str(ROOT))
    print()
    if rc != 0:
        print("中途出错了，上面最后几行写着原因。修好再双击一次，已入库的不会重做。")
        return rc

    print("入库完成，星图已经重绘。")
    if SEA.exists():
        print(f"页面：{SEA}")
        open_path(SEA)
    else:
        print("星图文件没找到，可以单独跑一次 .venv/bin/python -m paperfish viz")
        return 1
    print()
    print("要问答、拖入、系统状态这些要服务的功能，双击 星丛.app。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
