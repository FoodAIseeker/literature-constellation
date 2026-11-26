"""OpenAI 兼容客户端：本地 LM Studio、DeepSeek、Ollama 都能用，只依赖标准库。"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from . import config


class EmbedUnavailable(RuntimeError):
    """端点没有 /embeddings，或向量服务不可用。"""


# 4B / 9B 这类量化小模型：上下文短、指令跟随弱、JSON 容易多写解释。
# 识别靠模型名里的参数量后缀，LM Studio 的 id 基本都带（如 Qwen3-4B-Instruct）。
_LIGHT = re.compile(r"(?<![0-9A-Za-z])(1\.5b|2b|3b|3\.8b|4b|6b|7b|8b|9b|12b|14b)(?!\d)", re.I)


def current_model() -> str:
    """当前该用哪个对话模型。没配就就近挑一个，挑到就写进配置，下次省掉探测。"""
    m = os.environ.get("PF_CHAT_MODEL") or getattr(config, "CHAT_MODEL", "") or ""
    if m:
        return m
    from . import autobind
    m = autobind.ensure()
    if m:
        config.CHAT_MODEL = m
    return m


def is_light_model(model: str = None) -> bool:
    """当前模型是不是轻量小模型。"""
    return bool(_LIGHT.search(model or getattr(config, "CHAT_MODEL", "") or ""))


def budget(default_tokens: int, cap: int = 800, model: str = None) -> int:
    """小模型把预算压到 cap，否则 reasoning 会把 token 吃光、正文截断。"""
    if is_light_model(model):
        return min(default_tokens, cap)
    return default_tokens


def _headers() -> Dict[str, str]:
    h = {"Content-Type": "application/json"}
    if getattr(config, "API_KEY", ""):
        h["Authorization"] = "Bearer " + config.API_KEY
    return h


def _post(path: str, payload: Dict[str, Any], timeout: int = 300,
          base: Optional[str] = None) -> Dict[str, Any]:
    base = base or config.LM_BASE
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + path,
        data=data,
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get(path: str, timeout: int = 30, base: Optional[str] = None) -> Dict[str, Any]:
    base = base or config.LM_BASE
    req = urllib.request.Request(base.rstrip("/") + path, headers=_headers(), method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def health(base: Optional[str] = None) -> List[str]:
    base = base or config.LM_BASE
    try:
        return [m["id"] for m in _get("/models", base=base).get("data", [])]
    except Exception as exc:  # noqa: BLE001
        return [f"{base} 不可达: {exc}"]


def probe_chat(timeout: int = 60) -> Tuple[bool, str]:
    """用一次极短的对话确认端点真能出字，比只看 /models 更可靠（有些代理不实现 /models）。"""
    model = current_model()
    if not model:
        return False, "端点开着，但里面没有可用的对话模型：先在 LM Studio 的 My Models 里点一次 Load"
    try:
        resp = _post("/chat/completions", {
            "model": model, 
            "messages": [{"role": "user", "content": "只回复 ok"}],
            "max_tokens": 32,
            "stream": False,
        }, timeout=timeout)
        text = (resp["choices"][0]["message"].get("content") or "").strip()
        return True, text[:40] or "端点可达（回复为空，思考模式可能吃掉了预算）"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:160]


def chat(messages: List[Dict[str, str]], model: str = None, max_tokens: int = 1200,
         temperature: float = 0.1, timeout: int = 300) -> str:
    """普通对话。

    本地 qwen 默认开思考模式，token 会被 reasoning 吃光（实测 1200 预算里 475 个是推理）。
    `reasoning_effort: none` 才能真正关掉，速度提升约 3 倍；服务端不认时逐级退回。
    在线服务（DeepSeek 等）通常不认这两个参数并返回 400/422，会自动落到空参数那一档。
    """
    model = model or current_model()
    if is_light_model(model):
        max_tokens = min(max_tokens, 800)
    base = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    attempts = [
        {"reasoning_effort": "none"},
        {"chat_template_kwargs": {"enable_thinking": False}},
        {},
    ]
    last_err = None
    for extra in attempts:
        payload = dict(base, **extra)
        try:
            resp = _post("/chat/completions", payload, timeout=timeout)
            return (resp["choices"][0]["message"].get("content") or "").strip()
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (400, 422):
                continue
            raise
    raise last_err  # type: ignore[misc]


def _parse_json(text: str) -> Dict[str, Any]:
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"输出里没有 JSON 对象：{text[:200]}")
    raw = text[start:end + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raw = re.sub(r",\s*([}\]])", r"\1", raw)  # 去掉尾逗号再试一次
        return json.loads(raw)


def chat_json(system: str, user: str, model: str = None, max_tokens: int = 1400) -> Dict[str, Any]:
    """要一段 JSON。在线模型偶尔会加解释或漏括号，失败就带上更硬的约束重来一次。"""
    last: Exception = ValueError("空响应")
    max_tokens = budget(max_tokens, 900, model)
    for attempt in range(2):
        prompt = user
        if attempt:
            prompt = user + "\n\n只输出一个 JSON 对象，不要解释、不要 markdown 代码块、不要多余文字。"
        try:
            content = chat(
                [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                model=model,
                max_tokens=max_tokens,
            )
            return _parse_json(content)
        except (ValueError, json.JSONDecodeError) as exc:
            last = exc
    raise last


def embed_available(base: Optional[str] = None) -> bool:
    if getattr(config, "EMBED_MODE", "auto") == "off":
        return False
    try:
        embed(["ping"], base=base)
        return True
    except Exception:  # noqa: BLE001
        return False


def embed(texts: List[str], model: str = None, base: Optional[str] = None) -> List[List[float]]:
    """取向量。端点没有这个能力时抛 EmbedUnavailable，调用方应降级为关键词检索。"""
    if getattr(config, "EMBED_MODE", "auto") == "off":
        raise EmbedUnavailable("PF_EMBED=off，已关闭向量")
    target_base, target_model = config.embed_target()
    base = base or target_base
    if not base:
        raise EmbedUnavailable("当前供应商没有向量接口，检索走关键词 + 引用图扩散")
    model = model or target_model or config.EMBED_MODEL
    out: List[List[float]] = []
    for i in range(0, len(texts), 16):
        batch = [t[:4000] for t in texts[i:i + 16]]
        try:
            resp = _post("/embeddings", {"model": model, "input": batch}, timeout=120, base=base)
        except (urllib.error.URLError, urllib.error.HTTPError) as exc:
            raise EmbedUnavailable(str(exc)) from exc
        out.extend([d["embedding"] for d in sorted(resp["data"], key=lambda d: d.get("index", 0))])
    return out
