@echo off
cd /d "%~dp0"
call "%~dp0_find_python.bat"
if not defined PY (pause & exit /b 1)
%PY% -m unittest discover -s tests -v
pause
