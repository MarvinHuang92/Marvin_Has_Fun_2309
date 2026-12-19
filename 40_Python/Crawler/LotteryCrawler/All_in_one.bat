@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "PYEXE=python"
where python >nul 2>nul
if errorlevel 1 if exist "D:\Program Files\Python3133\python.exe" set "PYEXE=D:\Program Files\Python3133\python.exe"
if errorlevel 1 if exist "D:\Program Files\Python36\python.exe" set "PYEXE=D:\Program Files\Python36\python.exe"

rem 不再打开浏览器，也不依赖 fix_cache.bat 的缓存预热；由适配器直接抓取并复用两份
rem history.ini 的 [新增] 状态。旧流程保留在 All_in_one_legacy.bat（仍可手动运行）。
"%PYEXE%" hermione_lottery.py --no-pause %*
echo.
if /i not "%~1"=="--no-pause" pause
endlocal
