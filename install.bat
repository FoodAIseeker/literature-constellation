@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo 文献海 安装器（Windows）
echo.

if exist ".venv\Scripts\python.exe" goto have_env

echo 找 Python 3.10 以上 …
py -3 -c "import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if not errorlevel 1 goto use_py
python -c "import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if not errorlevel 1 goto use_python
echo.
echo 本机没有能用的 Python 3.10 以上。
echo 我可以自动装一个 3.12，只装给当前用户，下载约 26 MB，十几秒下完、一两分钟装完。
choice /c YN /n /t 15 /d Y >nul
if errorlevel 2 goto manual_python
echo.
echo 下载 Python 3.12.8 …
set "PYINST=%TEMP%\python-3.12.8-amd64.exe"
set "PYURL=https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe"
where curl >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "try{Invoke-WebRequest -UseBasicParsing -Uri '%PYURL%' -OutFile '%PYINST%'}catch{exit 1}"
) else (
  curl -L --max-time 300 -o "%PYINST%" %PYURL%
)
if not exist "%PYINST%" goto manual_python
echo 静默安装，没有进度条，等一两分钟 …
"%PYINST%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PYEXE%" set "PYEXE=%ProgramFiles%\Python312\python.exe"
if not exist "%PYEXE%" goto manual_python
"%PYEXE%" -c "import sys;raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if errorlevel 1 goto manual_python
echo 装好了 %PYEXE%
del "%PYINST%" >nul 2>&1
goto make_venv

:manual_python
echo.
echo 自动装没成。三个常见原因，对一下：
echo   1. 网络不通，或公司代理挡住了下载
echo   2. 杀毒软件把安装包拦了
echo   3. 装的时候没勾 Add python.exe to PATH
echo.
echo 手动装：到 https://www.python.org/downloads/windows/ 下 3.12 或 3.13，
echo 装完再双击一次本文件。想彻底自动，就双击「文献知识海」那个 vbs。
echo.
pause
exit /b 1

:use_py
echo 建虚拟环境 .venv …
py -3 -m venv .venv
goto check_env

:use_python
echo 建虚拟环境 .venv …
python -m venv .venv
goto check_env

:make_venv
echo 建虚拟环境 .venv …
"%PYEXE%" -m venv .venv
goto check_env

:check_env
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo 虚拟环境没建成。多半是 Python 装得不完整，用官网安装包重装一次，装的时候勾上 pip。
  echo.
  pause
  exit /b 1
)

:have_env
set "PYB=.venv\Scripts\python.exe"
echo 用 %PYB%
echo.

echo 装依赖 …
"%PYB%" -m pip install -q --upgrade pip >nul 2>&1
"%PYB%" -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo 第一次没成，绕开本机代理再试 …
  set "http_proxy="
  set "https_proxy="
  set "all_proxy="
  set "HTTP_PROXY="
  set "HTTPS_PROXY="
  set "ALL_PROXY="
  "%PYB%" -m pip install -q -r requirements.txt
)
if errorlevel 1 (
  echo 还是没成，换清华镜像再试 …
  "%PYB%" -m pip install -q -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
)
if errorlevel 1 (
  echo.
  echo 依赖没装上。三个常见原因，对一下：
  echo   1. 网络被公司代理挡住。关掉代理软件重试，或换手机热点
  echo   2. 杀毒软件拦了 pip。临时放行本文件夹
  echo   3. Python 是 3.9 及以下。本工具要 3.10 以上
  echo.
  echo 手动装一次看报错：
  echo   .venv\Scripts\python -m pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)

echo.
echo 初始化数据库 …
"%PYB%" -m paperfish init
echo.
echo 检查 PDF 引擎能不能加载 …
"%PYB%" -c "import fitz" >nul 2>&1
if not errorlevel 1 goto engine_ready
echo 缺微软 VC 运行库，先装上 …
set "VCR=%TEMP%\vc_redist.x64.exe"
set "VCURL=https://aka.ms/vs/17/release/vc_redist.x64.exe"
where curl >nul 2>&1
if errorlevel 1 goto vc_ps
curl -L --max-time 300 -o "%VCR%" %VCURL%
goto vc_install
:vc_ps
powershell -NoProfile -Command "try{Invoke-WebRequest -UseBasicParsing -Uri '%VCURL%' -OutFile '%VCR%'}catch{exit 1}"
:vc_install
if exist "%VCR%" (
  "%VCR%" /install /quiet /norestart
  del "%VCR%" >nul 2>&1
)
"%PYB%" -c "import fitz" >nul 2>&1
if not errorlevel 1 goto engine_ready
echo PDF 引擎还是起不来。手动装一次微软运行库，再双击本文件
echo   https://aka.ms/vs/17/release/vc_redist.x64.exe
echo.
pause
exit /b 1

:engine_ready
echo.
"%PYB%" tools\体检.py

echo.
echo 装完了。下一步：
echo   1) 双击「文献知识海」那个 vbs 文件打开页面，不会弹黑窗口。关掉页面服务会自己退。
echo   2) 本机模型最省事的组合。LM Studio 里载入 qwen 的 4B 或 9B 对话模型，
echo      再加 text-embedding-nomic-embed-text-v1.5 这个嵌入模型，开本地服务。
echo      页面打开时会自己接上，不用再选。
echo   3) 没有本地模型就打开页面，在左下角模型入口里选一家在线服务、填密钥。
echo   4) 自己的文献：把 PDF 放进 paperfish_data\pdfs，再运行
echo        .venv\Scripts\python -m paperfish add paperfish_data\pdfs
echo.
pause
