#!/bin/bash
# 文献海 · 导入我的文献（macOS）
# 用法：把 PDF 拖进 paperfish_data/pdfs，双击本脚本。装环境、入库、重绘星图、打开页面，一条龙。
set -u
cd "$(dirname "$0")" || exit 1
hold() { [ -t 0 ] && read -r -p "按回车关闭窗口" _; }

if [ ! -x .venv/bin/python ]; then
  echo "还没建运行环境，先跑一遍安装脚本 …"
  echo
  bash install.command || { echo; echo "安装没成，先解决上面的报错。"; hold; exit 1; }
  echo
fi

.venv/bin/python tools/导入.py
RC=$?
[ "$RC" -ne 0 ] && hold
exit "$RC"
