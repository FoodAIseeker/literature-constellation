#!/bin/bash
# 停掉后台运行的星丛服务
set -u
cd "$(dirname "$0")" || exit 1

PIDF="$HOME/Library/Application Support/星丛/server.pid"
STOPPED=0

if [ -f "$PIDF" ]; then
  P=$(cat "$PIDF" 2>/dev/null)
  if [ -n "$P" ] && kill "$P" 2>/dev/null; then
    echo "已停止服务（PID ${P}）"
    STOPPED=1
  fi
  rm -f "$PIDF"
fi

# 兜底：pid 文件丢了也能按端口找回来
for port in 8000 8001 8002 8003 8004 8005; do
  for pid in $(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null); do
    if ps -p "$pid" -o command= 2>/dev/null | grep -q "问海.py"; then
      kill "$pid" 2>/dev/null && echo "已停止 $port 端口上的服务（PID ${pid}）" && STOPPED=1
    fi
  done
done

if [ "$STOPPED" = 0 ]; then
  echo "没有在跑的服务。"
fi
sleep 1
