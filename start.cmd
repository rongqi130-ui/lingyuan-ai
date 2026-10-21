@echo off
cd /d "%~dp0"
if exist ".runtime\python\python.exe" (
  ".runtime\python\python.exe" -X utf8 scripts\run_local.py
) else (
  ".venv\Scripts\python.exe" -X utf8 scripts\run_local.py
)
pause
