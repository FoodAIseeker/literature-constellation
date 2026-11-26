"""第一次使用就把端点上的模型接上。

用户装的是 4B 还是 9B，谁也不该猜，所以不写死模型名：先问 OpenAI 兼容的
`/models`，不行再问 LM Studio 的 `/api/v0/models`，按「轻量优先」排一遍，
挑中的写进 `paperfish_data/model.json`，之后所有命令直接读配置，不再探测。
"""
from __future__ import annotations

import json
import re
import urllib.request

from . import config

# 优先 4B / 9B，其次 3.8B / 6B / 7B；嵌入、看图、rerank 一律不碰
_PREFER = re.compile(r"(?<![0-9A-Za-z])(4b|9b)(?![0-9])", re.I)
_SECOND = re.compile(r"(?<![0-9A-Za-z])(3\.8b|6b|7b)(?![0-9])", re.I)
_SKIP = re.compile(r"embed|rerank|vision|(?<![0-9A-Za-z])vl(?![0-9A-Za-z])", re.I)

_CACHE: dict = {}


def _get(url: str, timeout: float = 3.0):
    req = urllib.request.Request(url, headers={"User-Agent": "paperfish"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_models(base: str = None, timeout: float = 3.0) -> list:
    """端点上有哪些模型。OpenAI 风格与 LM Studio 的写法各试一次。"""
    base = (base or config.LM_BASE).rstrip("/")
    root = base[:-3] if base.endswith("/v1") else base
    for url in (base + "/models", root + "/api/v0/models"):
        try:
            data = _get(url, timeout)
        except Exception:  # noqa: BLE001
            continue
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            continue
        out = []
        for item in items:
            if isinstance(item, str):
                out.append({"id": item, "state": ""})
            elif isinstance(item, dict) and item.get("id"):
                typ = str(item.get("type") or "").lower()
                state = "embed" if typ in ("embeddings", "embedding") else str(item.get("state") or "").lower()
                out.append({"id": str(item["id"]), "state": state})
        if out:
            return out
    return []


def pick_chat(models: list) -> str:
    """按「轻量优先、已载入优先、名字短优先」挑一个对话模型。"""
    chat = [m for m in models if m.get("id") and not _SKIP.search(m["id"]) and m.get("state") != "embed"]
    if not chat:
        return ""

    def rank(m):
        mid = m["id"]
        tier = 0 if _PREFER.search(mid) else (1 if _SECOND.search(mid) else 2)
        return (tier, 0 if m.get("state") == "loaded" else 1, len(mid), mid)

    return sorted(chat, key=rank)[0]["id"]


def _save(chat: str, base: str) -> bool:
    """把挑到的模型写进 model.json，只补缺的字段，不动用户已经选过的。"""
    cfg = {}
    try:
        if config.CFG_FILE.exists():
            data = json.loads(config.CFG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = data
    except Exception:  # noqa: BLE001
        cfg = {}
    cfg.setdefault("chat", chat)
    cfg.setdefault("base", base)
    try:
        config.CFG_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.CFG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001
        return False


def ensure(base: str = None, write: bool = True) -> str:
    """没有指定对话模型时，就近挑一个。挑不到返回空串，由调用方决定怎么提示。"""
    base = (base or config.LM_BASE).rstrip("/")
    if base in _CACHE:
        return _CACHE[base]
    picked = pick_chat(list_models(base))
    _CACHE[base] = picked
    if picked and write:
        _save(picked, base)
    return picked
