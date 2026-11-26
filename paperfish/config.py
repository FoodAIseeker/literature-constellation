"""科研大肥鱼：全局配置。

取值优先级：环境变量 > paperfish_data/model.json > 内置默认。
model.json 由 `python3 -m paperfish setup` 生成，普通用户不必手写环境变量。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

# 数据目录：默认放在项目下的 paperfish_data，可用 PAPERFISH_HOME 覆盖
ROOT = Path(os.environ.get("PAPERFISH_HOME", Path(__file__).resolve().parent.parent / "paperfish_data"))
DB_PATH = ROOT / "fish.db"
PDF_DIR = ROOT / "pdfs"
CFG_FILE = ROOT / "model.json"
KEY_FILE = ROOT / "deepseek_key.txt"


def load_model_config() -> dict:
    """读 model.json；文件坏了就当空配置，不能挡住启动。"""
    try:
        if CFG_FILE.exists():
            data = json.loads(CFG_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


_CFG = load_model_config()


def _pick(env: str, key: str, default: str) -> str:
    v = os.environ.get(env)
    if v:
        return v
    v = _CFG.get(key)
    return v if isinstance(v, str) and v else default


# 对话端点：本地 LM Studio / DeepSeek / 任何 OpenAI 兼容服务
LM_BASE = _pick("PF_LM_BASE", "base", "http://127.0.0.1:1234/v1").rstrip("/")
CHAT_MODEL = _pick("PF_CHAT_MODEL", "chat", "")   # 空表示由 autobind 就近挑
EXTRACT_MODEL = os.environ.get("PF_EXTRACT_MODEL") or _CFG.get("extract") or CHAT_MODEL

# 向量端点：可以与对话端点不同（混合模式：chat 在线 + embedding 本地）
#
# 对话模型不出向量。27B 也好 4B 也好，都只负责写字；向量得另找一个嵌入模型，
# 所以这里按"谁现在能给向量"推，而不是傻跟着对话端点走。
ONLINE_PROVIDER = _pick("PF_ONLINE_PROVIDER", "online_provider", "")

# 出向量的在线服务：base 与对话同源，只是走 /embeddings，模型名各家不同
EMBED_PRESETS = {
    "openai": dict(model="text-embedding-3-small", note="1536 维，按 token 计费"),
    "zhipu": dict(model="embedding-3", note="智谱开放平台，2048 维"),
    "dashscope": dict(model="text-embedding-v4", note="阿里百炼，1024 维"),
    "ark": dict(model="doubao-embedding-text-240715", note="需先在方舟控制台开通 embedding 模型"),
}

# 明确没有向量接口的服务：别再拿它当向量端点，省一次必失败的请求
EMBED_LESS = {
    "deepseek": "DeepSeek 只有对话接口",
    "anthropic": "Claude 没有向量接口",
    "moonshot": "Kimi 没有向量接口",
    "google": "Gemini 的向量接口不是 OpenAI 兼容格式",
}

_CHAT_LOCAL = bool(re.search(r"127\.0\.0\.1|localhost|0\.0\.0\.0", LM_BASE))
_EMBED_BASE_ENV = _pick("PF_EMBED_BASE", "embed_base", "")
_EMBED_MODEL_ENV = _pick("PF_EMBED_MODEL", "embed", "")

if _EMBED_BASE_ENV:
    EMBED_BASE = _EMBED_BASE_ENV.rstrip("/")
elif _CHAT_LOCAL:
    EMBED_BASE = LM_BASE          # 本地服务一般同时挂着对话与嵌入模型
elif ONLINE_PROVIDER in EMBED_PRESETS:
    EMBED_BASE = LM_BASE          # 同一家的 base，换到 /embeddings
else:
    EMBED_BASE = ""               # 没有可用的向量端点，检索自动退成关键词 + 图扩散

if _EMBED_MODEL_ENV:
    EMBED_MODEL = _EMBED_MODEL_ENV
elif (not _EMBED_BASE_ENV) and (not _CHAT_LOCAL) and ONLINE_PROVIDER in EMBED_PRESETS:
    EMBED_MODEL = EMBED_PRESETS[ONLINE_PROVIDER]["model"]
else:
    EMBED_MODEL = "text-embedding-nomic-embed-text-v1.5"

EMBED_DIM = int(_pick("PF_EMBED_DIM", "dim", "0"))   # 0 = 以实测维度为准

DEFAULT_BASE = "http://127.0.0.1:1234/v1"


def embed_target() -> "tuple[str, str]":
    """现算向量端点与模型：页面里换了供应商，这里跟着换，不用重启服务。

    返回 (base, model)。base 为空表示当前这套配置没有向量通道，
    调用方应退成关键词 + 引用图扩散。
    """
    cfg = load_model_config()
    base = (os.environ.get("PF_EMBED_BASE") or cfg.get("embed_base") or "").rstrip("/")
    model = os.environ.get("PF_EMBED_MODEL") or cfg.get("embed") or ""
    chat = (os.environ.get("PF_LM_BASE") or cfg.get("base") or DEFAULT_BASE).rstrip("/")
    prov = (os.environ.get("PF_ONLINE_PROVIDER") or cfg.get("online_provider") or "").lower()

    if base:
        return base, model or "text-embedding-nomic-embed-text-v1.5"
    if re.search(r"127\.0\.0\.1|localhost|0\.0\.0\.0", chat):
        return chat, model or "text-embedding-nomic-embed-text-v1.5"
    if prov in EMBED_PRESETS:
        return chat, model or EMBED_PRESETS[prov]["model"]
    return "", model

# 星图背景主题：starry（纯星空）/ 任意自建主题包名
THEME = _pick("PF_THEME", "theme", "")
EMBED_MODE = _pick("PF_EMBED", "embed_mode", "auto")

# 在线服务的密钥：环境变量 > model.json > deepseek_key.txt
API_KEY = os.environ.get("PF_API_KEY", "")
if not API_KEY:
    API_KEY = _CFG.get("key", "") if isinstance(_CFG.get("key"), str) else ""
if not API_KEY and KEY_FILE.exists():
    try:
        API_KEY = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        API_KEY = ""

# 切段与抽取预算
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150
EXTRACT_CHAR_BUDGET = 14000  # 约 6k token，只喂摘要+引言+结论

# 记忆衰减参数
DECAY_HALFLIFE = {"method": 6.0, "review": 3.0, "dataset": 8.0, "default": 6.0}
ACTIVATION_FLOOR = 0.25


def resolve_path(p) -> str:
    """PDF 路径统一解析。

    新库和迁移后的库存相对 ROOT 的 `pdfs/xxx.pdf`，老库存绝对路径。
    换机器后老绝对路径会失效，这里退回到 ROOT/pdfs/同名文件，避免全文功能整体崩掉。
    """
    if not p:
        return ""
    raw = str(p)
    pp = Path(raw).expanduser()
    if pp.is_absolute():
        if pp.exists():
            return str(pp)
        same = PDF_DIR / pp.name
        if same.exists():
            return str(same)
        return str(pp)
    # 相对路径先看当前目录：用户 `add 论文.pdf`、拖文件进来的场景都走这里
    if pp.exists():
        return str(pp.resolve())
    return str(ROOT / pp)


def ensure_dirs() -> None:
    PDF_DIR.mkdir(parents=True, exist_ok=True)


def save_model_config(cfg: dict) -> Path:
    """写 model.json，只保留认识的键。"""
    keep = {k: v for k, v in cfg.items()
            if k in {"mode", "base", "chat", "deep_chat", "extract", "embed_base", "embed", "dim",
                     "embed_mode", "key", "theme", "online_provider", "providers"}}
    ROOT.mkdir(parents=True, exist_ok=True)
    CFG_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=2), encoding="utf-8")
    return CFG_FILE
