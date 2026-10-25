@echo off
REM 本文件是双击入口；具体流程与中文讲解见 scripts 目录下对应 Python 脚本。
REM 切换到脚本所在目录，避免从其他文件夹启动时找不到相对路径。
cd /d "%~dp0"
if exist ".runtime\python\python.exe" (
  ".runtime\python\python.exe" -X utf8 scripts\setup_local.py
) else (
  ".venv\Scripts\python.exe" -X utf8 scripts\setup_local.py
)
pause
