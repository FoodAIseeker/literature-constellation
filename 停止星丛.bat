@echo off
setlocal EnableExtensions EnableDelayedExpansion
echo 停掉 8000 到 8005 上跑着的问海 …
set /a n=0
for /l %%P in (8000,1,8005) do (
  for /f "tokens=5" %%A in ('netstat -ano ^| findstr "LISTENING" ^| findstr ":%%P "') do (
    if not "%%A"=="0" (
      taskkill /f /pid %%A >nul 2>&1
      set /a n+=1
    )
  )
)
if !n! equ 0 (
  echo 没有在跑的服务。
) else (
  echo 停了 !n! 个。
)
ping -n 3 127.0.0.1 >nul
