@echo off
rem Publishes a new version. Usage: release.bat 1.1.0 "what changed"
cd /d "%~dp0"
call "%~dp0_find_python.bat"
if not defined PY (pause & exit /b 1)
%PY% "%~dp0release.py" %*
pause
