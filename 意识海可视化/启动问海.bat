@echo off
setlocal EnableExtensions
cd /d "%~dp0.."
set "WXH_AUTO_STOP=1"
set "PORT=8000"
set "RUNLOG=运行日志.txt"

if not exist ".venv\Scripts\python.exe" (
  echo 还没有运行环境，先双击 install.bat 装一次。
  ping -n 4 127.0.0.1 >nul
  exit /b 1
)

rem 已经有一份在跑，只把页面开出来，不重复起
curl -s -o nul --max-time 2 http://127.0.0.1:%PORT%/ >nul 2>&1
if not errorlevel 1 (
  start "" "http://127.0.0.1:%PORT%/"
  exit /b 0
)

rem 依赖丢了就提示先补装，别让服务在后台一启动就崩
".venv\Scripts\python.exe" -c "import paperfish,fitz,numpy" >nul 2>&1
if errorlevel 1 (
  echo 运行环境不完整，先双击 install.bat 补一次。
  ping -n 4 127.0.0.1 >nul
  exit /b 1
)

rem 端口被别人占着就直说，别硬顶
netstat -ano | findstr "LISTENING" | findstr ":8000 " >nul 2>&1
if not errorlevel 1 (
  echo 8000 端口被别的程序占着，关掉它再双击。
  ping -n 4 127.0.0.1 >nul
  exit /b 1
)

start "" /b cmd /c ".venv\Scripts\python.exe 意识海可视化\问海.py --port %PORT% >> 运行日志.txt 2>&1"

where curl >nul 2>&1
if errorlevel 1 goto wait_simple

set /a i=0
:waitloop
curl -s -o nul --max-time 1 http://127.0.0.1:%PORT%/ >nul 2>&1
if not errorlevel 1 goto opened
set /a i+=1
if %i% geq 60 goto timeout
ping -n 2 127.0.0.1 >nul
goto waitloop

:wait_simple
ping -n 4 127.0.0.1 >nul
goto opened

:opened
start "" "http://127.0.0.1:%PORT%/"
exit /b 0

:timeout
mshta "javascript:alert('服务没起来。文献海 文件夹里的 运行日志.txt 有报错。');close()" >nul 2>&1
exit /b 1
