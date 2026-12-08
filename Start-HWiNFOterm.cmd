@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Keep the caller's working directory, including for relative capture paths.
if exist "%~dp0.venv\Scripts\python.exe" goto check_venv
goto check_py

:check_venv
"%~dp0.venv\Scripts\python.exe" -I -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 2)" >nul 2>nul
if not errorlevel 1 goto run_venv

:check_py
py -3 -I -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 2)" >nul 2>nul
if not errorlevel 1 goto run_py
python -I -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 2)" >nul 2>nul
if not errorlevel 1 goto run_python
echo HWiNFOterm needs Python 3.11 or newer. Install Python with its launcher, then try again. 1>&2
echo No package installation is required. HWiNFO Shared Memory Support is needed for live readings. 1>&2
exit /b 2

:run_venv
"%~dp0.venv\Scripts\python.exe" -I "%~dp0hwinfo-term.py" %*
exit /b %errorlevel%

:run_py
py -3 -I "%~dp0hwinfo-term.py" %*
exit /b %errorlevel%

:run_python
python -I "%~dp0hwinfo-term.py" %*
exit /b %errorlevel%
