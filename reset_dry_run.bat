@echo off
cd /d "%~dp0"
call "%~dp0_config.bat"
call "%~dp0_find_python.bat"
if not defined PY (pause & exit /b 1)
%PY% "%~dp0rdm_reset.py" reset --dry-run %RDM_OPTS% %*
pause
