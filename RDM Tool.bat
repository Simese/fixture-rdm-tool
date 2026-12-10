@echo off
rem Opens the desktop app (no console window).
cd /d "%~dp0"
call "%~dp0_config.bat"
call "%~dp0_find_python.bat"
if not defined PY (pause & exit /b 1)
set "PYW=%PY%"
if "%PY%"=="py -3" set "PYW=pyw -3"
if "%PY%"=="python" set "PYW=pythonw"
set "PYW=%PYW:python.exe=pythonw.exe%"
start "" %PYW% "%~dp0rdm_gui.py" %RDM_OPTS%
