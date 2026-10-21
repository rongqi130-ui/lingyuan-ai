@echo off
cd /d "%~dp0"
".runtime\python\python.exe" -X utf8 scripts\share_temporary.py --stop
pause
