@rem Finds a working Python 3 and puts the command in PY.
@set "PY="
@py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
@if not defined PY python -c "import sys; sys.exit(sys.version_info[0] < 3)" >nul 2>nul && set "PY=python"
@rem Last resort: the Python that ships with FreeCAD.
@if not defined PY for /d %%D in ("%ProgramFiles%\FreeCAD*") do @if not defined PY if exist "%%~D\bin\python.exe" set "PY="%%~D\bin\python.exe""
@if not defined PY echo Python 3 was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
