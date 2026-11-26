#!/bin/bash
cd "$(dirname "$0")"

# 已经有一份服务在 8000 时就只开页面，免得又起一份把端口顶到 8001、聊天记录跟着 origin 分家
if curl -fsS --noproxy '*' 2>/dev/null --max-time 2 -o /dev/null "http://127.0.0.1:8000/"; then
  open "http://127.0.0.1:8000/"
  exit 0
fi

exec python3 "问海.py" --open
