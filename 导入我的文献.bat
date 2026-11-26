@echo off
setlocal
cd /d "%~dp0"
echo 文献海 - 导入我的文献
echo.
if not exist ".venv\Scripts\python.exe" (
  echo 还没建运行环境，先跑一遍安装脚本 ...
  call install.bat
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" "tools\导入.py"
if errorlevel 1 goto fail
pause
exit /b 0

:fail
echo.
echo 没跑完，上面写着原因。修好再双击一次，已入库的不会重做。
pause
exit /b 1
