"""命令行入口：init / add / ask / search / stats / decay / doctor。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import cards, cite, config, daily, db, export, gaps, harvest, insight, llm, pipeline, refs, retrieve, review, viz, workbench, zotero


def cmd_init(args) -> None:
    config.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)
    conn.commit()
    print(f"库已就绪：{config.DB_PATH}")
    print(f"PDF 仓库：{config.PDF_DIR}")


MODES = {
    "local": {
        "base": "http://127.0.0.1:1234/v1", "chat": "qwen/qwen3.8-27b",
        "embed_base": "", "embed": "text-embedding-nomic-embed-text-v1.5", "embed_mode": "auto",
    },
    "deepseek": {
        "base": "https://api.deepseek.com/v1", "chat": "deepseek-chat",
        "embed_base": "", "embed": "", "embed_mode": "off",
    },
    "hybrid": {
        "base": "https://api.deepseek.com/v1", "chat": "deepseek-chat",
        "embed_base": "http://127.0.0.1:1234/v1", "embed": "text-embedding-nomic-embed-text-v1.5",
        "embed_mode": "auto",
    },
}


def _mask(k: str) -> str:
    if not k:
        return "未设置"
    return k[:6] + "…" + k[-4:] if len(k) > 12 else "已设置"


def _ask(prompt: str, default: str = "") -> str:
    try:
        v = input(prompt).strip()
    except EOFError:
        return default
    return v or default


def _with_config(base: str, chat: str, key: str, fn):
    """临时把进程内配置换成待测的这套，测完还原。"""
    old = (config.LM_BASE, config.CHAT_MODEL, config.API_KEY)
    config.LM_BASE, config.CHAT_MODEL, config.API_KEY = base, chat, key
    try:
        return fn()
    finally:
        config.LM_BASE, config.CHAT_MODEL, config.API_KEY = old


def cmd_setup(args) -> None:
    cfg = dict(MODES["local"])
    if not args.test:
        mode = args.mode
        if not mode:
            pick = _ask("选模型方案：1 本地 LM Studio / 2 DeepSeek 在线 / 3 混合（1/2/3，回车默认 1）：", "1")
            mode = {"1": "local", "2": "deepseek", "3": "hybrid"}.get(pick, pick)
        if mode not in MODES:
            print(f"未知模式：{mode}，可选 local / deepseek / hybrid")
            return
        cfg = dict(MODES[mode])
        cfg["mode"] = mode
        if args.base:
            cfg["base"] = args.base
        if args.chat:
            cfg["chat"] = args.chat
        if args.embed_base:
            cfg["embed_base"] = args.embed_base
        if mode in ("deepseek", "hybrid"):
            key = args.key
            if key is None:
                key = _ask("粘贴 API key（sk- 开头，直接回车可跳过）：", "")
            cfg["key"] = key
            if not key:
                print("提醒：没填 key，在线端点会返回 401。之后可重跑 setup，或写进 paperfish_data/deepseek_key.txt。")
        path = config.save_model_config(cfg)
        print(f"已写入配置：{path}")
    else:
        cfg = {
            "base": config.LM_BASE, "chat": llm.current_model(),
            "embed_base": config.EMBED_BASE, "embed": config.EMBED_MODEL,
            "embed_mode": config.EMBED_MODE, "key": config.API_KEY,
        }

    print("\n测试连接…")
    ok, msg = _with_config(cfg["base"], cfg["chat"], cfg.get("key", ""), llm.probe_chat)
    print("  对话端点 %s：%s %s" % (cfg["base"], "通" if ok else "不通", msg))
    if cfg.get("embed_mode") == "off":
        print("  向量：已关闭（检索走关键词 + 图扩散，够用）")
    else:
        tb, tm = config.embed_target()
        if not tb:
            print("  向量：当前供应商没有向量接口，检索走关键词 + 图扩散")
            print("        想要语义召回：本地载入一个嵌入模型，或换 OpenAI / 智谱 / 通义 / 火山")
        else:
            try:
                llm.embed(["ping"], base=tb, model=tm or None)
                good = True
            except Exception:  # noqa: BLE001
                good = False
            print("  向量端点 %s（模型 %s）：%s" % (tb, tm or "服务默认",
                                             "可用" if good else "不可用（自动退化，不报错）"))

    if ok:
        print("\n下一步：\n  python3 -m paperfish init\n  python3 -m paperfish add <PDF 或目录>\n  python3 -m paperfish viz")
    else:
        print("\n先把端点修通再导入。本地模式请确认 LM Studio 已开启 Local Server；在线模式检查 key 与网络。")


def cmd_doctor(args) -> None:
    print("对话端点：%s" % config.LM_BASE)
    print("  模型=%s  密钥=%s" % (llm.current_model(), _mask(config.API_KEY)))
    models = llm.health()
    if models and "不可达" in str(models[0]):
        print("  " + models[0])
    else:
        print("  列出模型 %d 个：%s" % (len(models), ", ".join(models[:6])))
    if not getattr(args, "no_chat", False):
        ok, msg = llm.probe_chat()
        print("  实测对话：%s（%s）" % ("通" if ok else "不通", msg))
    tb, tm = config.embed_target()
    if not tb:
        print("向量端点：无（当前供应商不出向量）")
        print("  本地载入一个嵌入模型，或换 OpenAI / 智谱 / 通义 / 火山，再跑 python3 -m paperfish embed")
    else:
        print("向量端点：%s" % tb)
        print("  模型=%s  模式=%s" % (tm or "服务默认", config.EMBED_MODE))
        print("  实测向量：%s" % ("可用" if llm.embed_available() else "不可用（检索退化为关键词 + 图扩散，不影响使用）"))
        print("  库里已有的文献补向量：python3 -m paperfish embed")
    print("\n改配置：python3 -m paperfish setup")


def _require_model(action: str) -> bool:
    ok, msg = llm.probe_chat(timeout=10)
    if ok:
        return True
    print(f"\n{action}需要模型，但当前端点不通：{config.LM_BASE}")
    print(f"  {msg}")
    if "没有可用的对话模型" not in msg:
        print("  如果 LM Studio 开着、模型也下好了，多半是没点 Load，去 My Models 里点一次再试")
    print("\n三选一先把模型接上：")
    print("  python3 -m paperfish setup                       # 交互向导，支持本地 / DeepSeek 在线 / 混合")
    print("  python3 -m paperfish setup --mode deepseek --key sk-xxx")
    print("  export PF_LM_BASE=https://api.deepseek.com/v1 PF_CHAT_MODEL=deepseek-chat PF_API_KEY=sk-xxx")
    return False


def cmd_add(args) -> None:
    if not _require_model("导入"):
        return
    conn = db.connect()
    db.init_db(conn)
    target = Path(args.path).expanduser()
    results = (pipeline.ingest_dir(conn, target, model=args.model, force=args.force,
                                  embed_chunks=args.embed_chunks)
               if target.is_dir() else
               [pipeline.ingest_file(conn, target, model=args.model, force=args.force,
                                     embed_chunks=args.embed_chunks)])
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    ok = sum(1 for r in results if r["status"] in ("ok", "needs_review"))
    skip = sum(1 for r in results if r["status"] == "skip")
    fail = len(results) - ok - skip
    print(f"\n完成：入库 {ok}，跳过(已存在) {skip}，失败 {fail}")

    # 入库就把元数据补齐，不用再手动跑 Crossref / PDF 卷期页 / 类型判定
    ids = [r.get("paper_id") for r in results
           if r.get("status") in ("ok", "needs_review") and r.get("paper_id")]
    if ids and not args.no_enrich:
        from . import enrich
        print(f"\n补元数据（{len(ids)} 篇）…", flush=True)
        stat = enrich.enrich_many(conn, ids)
        print(f"补全：Crossref {stat['crossref']} 篇 · PDF 首页 {stat['pdf']} 篇 · 失败 {stat['err']} 篇")
    if ids:
        # 新入库的论文顺手补引用边，不然星图里的引用网络永远是旧的
        try:
            from . import refs
            rst = refs.link_many(conn, ids=ids, verbose=False)
            print(f"引用边：新增 {rst['new']} 条")
        except Exception as e:  # noqa: BLE001
            print(f"引用抽取跳过：{str(e)[:80]}")
    if ids:
        try:
            sea = config.ROOT.parent / "意识海可视化" / "文献意识海.html"
            if sea.parent.exists():
                viz.render(conn, out=str(sea), open_after=False)
                print(f"星图已重绘：{sea}")
        except Exception as e:  # noqa: BLE001
            print(f"星图重绘跳过：{str(e)[:80]}")


def cmd_ask(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    text, hits = retrieve.answer(conn, args.query, top_k=args.k, model=args.model)
    print("\n" + text + "\n")
    print("来源：")
    for i, h in enumerate(hits):
        print(f"  [P{i+1}] {h['authors']} | {h['year']} | {h['venue']} | DOI:{h['doi'] or '-'} | "
              f"routes={','.join(h['routes'])} score={h['score']}")


def cmd_search(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    hits = retrieve.search(conn, args.query, top_k=args.k)
    if not hits:
        total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        if total == 0:
            print("库里还没有文献。先投喂：python3 -m paperfish add <PDF 或目录>")
        else:
            print("没有命中。换个关键词试试，或去掉排除词 / 缩短短语。")
        return
    for i, h in enumerate(hits):
        card = h["card"]
        print(f"{i+1}. {h['title']} ({h['year']}) [{h['doi'] or '-'}]")
        print(f"   {h['authors']} | {h['venue']}")
        print(f"   routes={h['routes']} score={h['score']} act={h['activation']}")
        if card.get("object"):
            print(f"   对象：{card['object']}")
        if card.get("innovation"):
            print("   创新：" + "；".join(i["what"] for i in card["innovation"]))


def cmd_stats(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    print(json.dumps(retrieve.stats(conn), ensure_ascii=False, indent=2))


def cmd_embed(args) -> None:
    """补写或重建库内向量。换了嵌入模型、换了供应商，跑一次就够，不用整库重入库。"""
    config.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)
    base, model = config.embed_target()

    if not base:
        print("当前这套配置没有向量端点。三条路任选一条：")
        print("  1 本地 LM Studio 载入嵌入模型（nomic-embed、bge 都行，几百 MB，CPU 能跑）")
        print("  2 在线换成支持向量的服务：OpenAI / 智谱 / 通义 / 火山方舟")
        print("  3 只跑关键词 + 引用图扩散，不补向量")
        return

    print("向量端点 %s，模型 %s" % (base, model or "（服务默认）"))
    rows = conn.execute("SELECT id, title FROM papers ORDER BY id").fetchall()
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        print("库里还没有文献，先 add 入库。")
        return

    if args.rebuild:
        conn.execute("DELETE FROM vec WHERE kind IN ('card','text')")
        conn.commit()
        print("已清掉旧向量，开始重写。")

    old_dim = 0
    for r in conn.execute("SELECT DISTINCT dim FROM vec WHERE kind='card'"):
        old_dim = max(old_dim, int(r[0] or 0))

    done = 0
    dim = 0
    for i in range(0, len(rows), 8):
        batch = rows[i:i + 8]
        texts = []
        for r in batch:
            body = conn.execute("SELECT body FROM fts_papers WHERE paper_id=?", (r["id"],)).fetchone()
            texts.append((body["body"] if body else (r["title"] or ""))[:4000])
        try:
            vecs = llm.embed(texts)
        except Exception as exc:  # noqa: BLE001
            print("\n向量端点不可用：%s" % exc)
            print("换成支持向量的服务，或在本地载入一个嵌入模型后重跑。")
            break
        for r, v in zip(batch, vecs):
            dim = len(v)
            db.add_vec(conn, "paper", r["id"], "card", v)
            done += 1
        conn.commit()
        print("  卡片向量 %d/%d" % (done, len(rows)), end="\r" if done < len(rows) else "\n")

    if args.embed_chunks and done:
        chunk_rows = conn.execute("SELECT id, text FROM chunks").fetchall()
        cdone = 0
        for i in range(0, len(chunk_rows), 8):
            batch = chunk_rows[i:i + 8]
            try:
                vecs = llm.embed([r["text"][:4000] for r in batch])
            except Exception as exc:  # noqa: BLE001
                print("\n段落向量中断：%s" % exc)
                break
            for r, v in zip(batch, vecs):
                db.add_vec(conn, "chunk", r["id"], "text", v)
                cdone += 1
            conn.commit()
            print("  段落向量 %d/%d" % (cdone, len(chunk_rows)), end="\r" if cdone < len(chunk_rows) else "\n")

    if not done:
        return
    print("完成：%d 篇卡片向量，%d 维。" % (done, dim))
    if old_dim and old_dim != dim:
        print("旧向量是 %d 维，这次是 %d 维。检索只取当前维度，旧向量留着不碍事；"
              "想彻底清掉加 --rebuild 重跑。" % (old_dim, dim))


def cmd_decay(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    rows = conn.execute("SELECT id, cited_by, year, use_count FROM papers").fetchall()
    for r in rows:
        act = pipeline.compute_activation(r["cited_by"], r["year"], r["use_count"])
        conn.execute("UPDATE papers SET activation=? WHERE id=?", (act, r["id"]))
    conn.commit()
    print(f"已重算 {len(rows)} 篇的 activation（衰减只影响是否主动进上下文，不影响可检索性）")


def cmd_zotero(args) -> None:
    if not _require_model("从 Zotero 导入"):
        return
    conn = db.connect()
    db.init_db(conn)
    export = Path(args.export).expanduser()
    entries = zotero.load_entries(export)

    seen, uniq = set(), []
    for e in entries:
        key = (e.get("doi") or zotero._norm(e.get("title", ""))).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        uniq.append(e)
    with_pdf = sum(1 for e in uniq if e.get("file"))
    print(f"导出条目 {len(entries)}，去重后 {len(uniq)}，带 PDF 附件 {with_pdf}")

    if args.pdf_dir:
        pdfs = zotero.build_pdf_index(Path(args.pdf_dir).expanduser(),
                                      cache_path=config.ROOT / "pdf_index.json")
        matched, unmatched = zotero.match(uniq, pdfs)
        print(f"PDF 索引 {len(pdfs)}，配对 {len(uniq) - unmatched}，未配对 {unmatched}")
    else:
        matched = [(e, e.get("file"), 1.0 if e.get("file") else 0.0) for e in uniq]
        print(f"RDF 自带附件路径可用 {with_pdf}，无 PDF 的条目 {len(uniq) - with_pdf}（会跳过）")

    if args.dry_run:
        ready = [m for m in matched if m[1]]
        for e, p, s in ready[:20]:
            print(f"  [{s}] {e['title'][:62]} -> {Path(p).name[:50]}")
        if len(ready) > 20:
            print(f"  ... 另有 {len(ready) - 20} 篇可入库")
        print(f"\n可入库 {len(ready)} 篇，缺 PDF {len(matched) - len(ready)} 条（--dry-run 没有写入）")
        return

    ok = fail = 0
    for i, (entry, pdf, score) in enumerate(matched):
        if not pdf:
            continue
        if args.limit and ok + fail >= args.limit:
            break
        try:
            r = pipeline.ingest_file(conn, pdf, model=args.model, force=args.force,
                                     embed_chunks=args.embed_chunks, pre_meta=entry,
                                     enrich=not args.no_enrich)
            print(f"[{i+1}] {r['status']} {r.get('title','')[:60]} <- {Path(pdf).name} ({score})")
            if r["status"] in ("ok", "needs_review"):
                ok += 1
            else:
                fail += 1
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            fail += 1
            print(f"[{i+1}] error {Path(pdf).name}: {str(exc)[:120]}")
    print(f"\n完成：入库 {ok}，失败/跳过 {fail}")


def cmd_workbench(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    r = workbench.run(conn, args.topic, limit=args.limit, min_year=args.min_year,
                      use_llm=not args.no_llm)
    if not r.get("ok"):
        print(r.get("error"))
        return
    syn = r.get("synth") or {}
    print(f"已生成：{r['path']}")
    print(f"选文 {len(r['papers'])} 篇 · 共识 {len(syn.get('consensus') or [])} 条 · "
          f"分歧 {len(syn.get('conflicts') or [])} 条 · 空白 {len(syn.get('gaps') or [])} 条")


def cmd_daily(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    r = daily.run(conn, since=args.since, limit=args.limit, use_llm=not args.no_llm)
    if not r.get("ok"):
        print(r.get("error"))
        return
    print(f"已生成：{r['path']}")
    print(f"新文 {len(r['papers'])} 篇 · 新概念 {len(r.get('new_terms') or [])} 个")


def cmd_gaps(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    r = gaps.run(conn, top=args.top, use_llm=args.llm)
    if not r.get("ok"):
        print(r.get("error"))
        return
    print(f"已生成：{r['path']}\n")
    for g in r["gaps"][:args.top]:
        print(f"  {g['obj']} × {g['met']}　对象 {g['no']} 篇 / 方法 {g['nm']} 篇 / 共现 {g['co']}　强度 {g['score']}")


def cmd_cite(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    r = cite.run(conn, args.text, k=args.k, bib_path=args.bib, use_llm=not args.no_llm)
    if not r.get("ok"):
        print(r.get("error"))
        return
    syn = r.get("synth") or {}
    print(f"已生成：{r['path']}")
    for p in (syn.get("picks") or [])[:5]:
        print(f"  P{p.get('paper')} [{p.get('role')}] {p.get('why','')}")
    for s_ in (syn.get("picks") or [])[:3]:
        if s_.get("sentence"):
            print(f"  · {s_['sentence']}")
    if args.bib:
        print(f"BibTeX 已写入：{args.bib}")


def cmd_review(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    if args.done:
        n = review.mark(conn, args.done)
        print(f"已标记 {n} 篇，按间隔曲线排下次复习。")
        return
    if args.stats:
        print(json.dumps(review.stats(conn), ensure_ascii=False, indent=2))
        return
    seeded = review.seed(conn, n=max(args.n * 4, 20))
    if seeded:
        print(f"首次运行：已按重要度为 {seeded} 篇建立复习排期。\n")
    items = review.due(conn, n=args.n)
    text = review.render(items)
    path = insight.save_report(f"复习_{insight.today()}.md", text, subdir="每日复习")
    print(text)
    print(f"\n已写入：{path}")


def cmd_refs(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    res = refs.link_many(conn, ids=args.id, limit=args.limit or None, min_cov=args.min_cov, dry=args.dry_run)
    print(f"扫描 {res['papers']} 篇 · 参考文献 {res['refs']} 条 · 命中 {res['matched']} · 新建引用边 {res['new']} 条")


def cmd_export(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    vault = Path(args.vault) if args.vault else Path.cwd() / "obsidian_vault"
    out = export.export_vault(
        conn,
        vault,
        min_chunk=args.min_chunk,
        with_concepts=not args.no_concepts,
        limit=args.limit,
    )
    print(f"Obsidian vault 已导出：{out}")


def cmd_harvest(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    st = harvest.harvest(
        conn,
        since=args.since,
        issns=args.issn or None,
        queries=args.query or None,
        rows=args.rows,
        oa=args.oa,
        enrich=not args.no_enrich,
        dry=args.dry_run,
        workers=args.workers,
    )
    print("抓取结果：", json.dumps(st, ensure_ascii=False))


def cmd_viz(args) -> None:
    conn = db.connect()
    db.init_db(conn)
    out = viz.render(conn, out=args.out, open_after=args.open, theme=getattr(args, "theme", None))
    d = viz.build_real(conn)
    print(f"星图已生成：{out}")
    print(f"论文 {len(d['papers'])} · 概念 {len(d['concepts'])} · 引用 {len(d['cites'])} · 段落 {d['chunks']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="paperfish", description="科研大肥鱼 P0")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="初始化数据库")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("setup", help="配置模型端点：本地 / DeepSeek 在线 / 混合")
    p.add_argument("--mode", choices=["local", "deepseek", "hybrid"], default=None)
    p.add_argument("--key", default=None, help="API key；在线模式必填")
    p.add_argument("--base", default=None, help="对话端点，默认按模式内置")
    p.add_argument("--chat", default=None, help="对话模型名")
    p.add_argument("--embed-base", dest="embed_base", default=None, help="向量端点（可与对话端点不同）")
    p.add_argument("--test", action="store_true", help="只测当前配置，不写文件")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("doctor", help="检查模型连通性、向量能力与密钥")
    p.add_argument("--no-chat", dest="no_chat", action="store_true", help="只查模型列表，不发测试对话")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("add", help="投喂 PDF 或目录")
    p.add_argument("path")
    p.add_argument("--force", action="store_true", help="已入库也重跑")
    p.add_argument("--chunks", dest="embed_chunks", action="store_true", help="同时嵌入段落向量")
    p.add_argument("--model", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-enrich", action="store_true", help="入库后不自动补 Crossref 卷期页与类型")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("zotero", help="从 Zotero 导出文件批量导入，并自动配对 PDF")
    p.add_argument("--export", required=True, help="Zotero 导出的 .bib/.ris/.csv/.json")
    p.add_argument("--pdf-dir", default=None, help="PDF 所在目录（如 ~/Zotero/storage）")
    p.add_argument("--limit", type=int, default=0, help="只处理前 N 篇，0 表示不限")
    p.add_argument("--dry-run", action="store_true", help="只报告配对结果，不入库")
    p.add_argument("--force", action="store_true")
    p.add_argument("--chunks", dest="embed_chunks", action="store_true")
    p.add_argument("--no-enrich", action="store_true", help="不向 OpenAlex 补引用数和机构")
    p.add_argument("--model", default=None)
    p.set_defaults(func=cmd_zotero)

    p = sub.add_parser("ask", help="凭记忆里的关键词问")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=8)
    p.add_argument("--model", default=None)
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("search", help="只列命中，不生成回答")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("stats", help="库统计")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("workbench", help="主题工作台：选文→证据表→共识/分歧/空白")
    p.add_argument("--topic", required=True, help="主题，如“食品微生物预测模型”")
    p.add_argument("--limit", type=int, default=12, help="选文数量")
    p.add_argument("--min-year", type=int, default=0)
    p.add_argument("--no-llm", action="store_true", help="只出证据表，不调用模型归纳")
    p.set_defaults(func=cmd_workbench)

    p = sub.add_parser("daily", help="每日落位：新文献落在哪、补了什么、和谁冲突")
    p.add_argument("--since", default=None, help="起始日期 YYYY-MM-DD，默认今天")
    p.add_argument("--limit", type=int, default=12, help="最多处理几篇新文")
    p.add_argument("--no-llm", action="store_true")
    p.set_defaults(func=cmd_daily)

    p = sub.add_parser("gaps", help="空白探测：对象 × 方法 的空格子")
    p.add_argument("--top", type=int, default=12, help="列出多少个候选")
    p.add_argument("--llm", action="store_true", help="让模型逐条评估可行性")
    p.set_defaults(func=cmd_gaps)

    p = sub.add_parser("cite", help="写作支撑：给一句话，挑引用 + BibTeX")
    p.add_argument("text", help="要支撑的句子或论点")
    p.add_argument("-k", type=int, default=6)
    p.add_argument("--bib", default=None, help="额外导出一份 .bib")
    p.add_argument("--no-llm", action="store_true")
    p.set_defaults(func=cmd_cite)

    p = sub.add_parser("refs", help="从 PDF 参考文献段反推库内引用，写引用边")
    p.add_argument("--id", type=int, nargs="+", default=None, help="只处理指定论文 ID；缺省为全库")
    p.add_argument("--limit", type=int, default=0, help="全库模式下只跑前 N 篇")
    p.add_argument("--min-cov", type=float, default=0.72, help="标题词覆盖率阈值，默认 0.72")
    p.add_argument("--dry-run", action="store_true", help="只统计不写边")
    p.set_defaults(func=cmd_refs)

    p = sub.add_parser("harvest", help="按期刊 ISSN / 关键词自动抓最新题录")
    p.add_argument("--since", default="2026-01-01", help="起始日期，默认 2026-01-01")
    p.add_argument("--issn", nargs="+", default=None, help="只抓指定 ISSN；缺省读 harvest_targets.json 里的刊表")
    p.add_argument("--query", nargs="+", default=None, help="按关键词抓（走 Europe PMC）")
    p.add_argument("--rows", type=int, default=8, help="每本刊 / 每个关键词取最新几条，默认 8")
    p.add_argument("--oa", action="store_true", help="顺带找开放版 PDF 下载（默认关闭，慢且命中率低）")
    p.add_argument("--no-enrich", action="store_true", help="不用 Semantic Scholar 补摘要")
    p.add_argument("--workers", type=int, default=3, help="并发数，默认 3；调高容易被 Crossref 限流")
    p.add_argument("--dry-run", action="store_true", help="只抓不入库")
    p.set_defaults(func=cmd_harvest)

    p = sub.add_parser("export", help="导出 Obsidian vault")
    p.add_argument("--vault", default=None, help="输出目录，默认当前目录下 obsidian_vault")
    p.add_argument("--min-chunk", type=int, default=100, help="段落导出最短字数，默认 100")
    p.add_argument("--no-concepts", action="store_true", help="不导概念笔记")
    p.add_argument("--limit", type=int, default=0, help="只导前 N 篇")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("review", help="记忆曲线复习")
    p.add_argument("--n", type=int, default=5, help="今天复习几篇")
    p.add_argument("--done", type=int, nargs="+", metavar="ID", help="标记已复习的论文 ID")
    p.add_argument("--stats", action="store_true", help="看复习排期统计")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("viz", help="生成星丛页面（HTML）")
    p.add_argument("--out", default=None, help="输出路径")
    p.add_argument("--open", action="store_true", help="生成后直接打开")
    p.add_argument("--theme", default=None, help="背景主题：starry 或自建主题名")
    p.set_defaults(func=cmd_viz)

    p = sub.add_parser("embed", help="补写/重建向量：换了嵌入模型后跑一次")
    p.add_argument("--rebuild", action="store_true", help="先清掉旧向量再全量重写")
    p.add_argument("--limit", type=int, default=0, help="只处理前 N 篇，0 表示全库")
    p.add_argument("--chunks", dest="embed_chunks", action="store_true", help="顺便给段落写向量")
    p.set_defaults(func=cmd_embed)

    p = sub.add_parser("decay", help="重算记忆激活度")
    p.set_defaults(func=cmd_decay)

    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
