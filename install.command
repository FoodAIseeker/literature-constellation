#!/bin/bash
# 文献海 · 安装器（macOS / Linux）
# 找一个 3.10 以上的 Python，建虚拟环境、装依赖、初始化库、跑一遍体检。
# 出错会停下并说清楚卡在哪一步，不会闷着不动。
set -u
cd "$(dirname "$0")" || exit 1
echo "文献海 安装器"
echo

. tools/python_resolve.sh 2>/dev/null
PY=$(wxh_find_python "$PWD")

if [ -z "$PY" ]; then
  echo "这台机器上没有 Python 3.10 以上。"
  echo "官网安装包 https://www.python.org/downloads/macos/"
  echo "或用 Homebrew，brew install python"
  [ -t 0 ] && read -r -p "按回车关闭窗口"
  exit 1
fi
echo "用 $PY"
echo

if [ ! -d .venv ]; then
  echo "建虚拟环境 .venv …"
  "$PY" -m venv .venv || echo "（建 venv 没成，直接拿 $PY 装依赖）"
fi
if [ -x .venv/bin/python ]; then
  PYB=.venv/bin/python
else
  PYB="$PY"
fi

echo "装依赖 …"
"$PYB" -m pip install -q --upgrade pip >/dev/null 2>&1

# 第一次按原样装；不通就绕开本机代理再试一次（最常见的拦路虎是代理软件没开）
if ! "$PYB" -m pip install -q -r requirements.txt 2>/tmp/wxh_pip.err; then
  echo "第一次没成，绕开本机代理再试 …"
  env -u http_proxy -u https_proxy -u all_proxy \
      -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
      "$PYB" -m pip install -q -r requirements.txt 2>>/tmp/wxh_pip.err || {
    echo
    echo "依赖还是没装上。国内网络可以加镜像重试："
    echo "  $PYB -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
    echo
    echo "最近几行报错："
    tail -3 /tmp/wxh_pip.err 2>/dev/null
    [ -t 0 ] && read -r -p "按回车关闭窗口"
    exit 1
  }
fi

echo
echo "初始化数据库 …"
"$PYB" -m paperfish init

echo
"$PYB" tools/体检.py

cat <<'EOF'

装完了。下一步：
  1) 双击「星丛.app」打开页面。关掉页面服务会自己退，下次再双击就重新起。
  2) 本机模型最省事的组合：LM Studio 里载入 qwen 的 4B 或 9B 对话模型，
     再加 text-embedding-nomic-embed-text-v1.5 这个嵌入模型，开本地服务。
     页面打开时会自己把它们接上，不用再选。
  3) 没有本地模型就打开页面，在左下角模型入口里选一家在线服务、填密钥。
  4) 自己的文献：把 PDF 放进 paperfish_data/pdfs/，再运行
       .venv/bin/python -m paperfish add paperfish_data/pdfs
EOF
