@echo off
cd /d "%~dp0"
if exist ".runtime\python\python.exe" (
  ".runtime\python\python.exe" -X utf8 scripts\setup_local.py
) else (
  ".venv\Scripts\python.exe" -X utf8 scripts\setup_local.py
)
pause
