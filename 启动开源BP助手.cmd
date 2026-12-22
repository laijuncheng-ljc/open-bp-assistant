@echo off
setlocal
cd /d "%~dp0"

set "PYTHONUTF8=1"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "MKL_NUM_THREADS=1"
set "PYTHONPATH=%~dp0src"

where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw -B -X utf8 "%~dp0open_bp_app.pyw"
  exit /b 0
)

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.11+ not found in PATH.
  pause
  exit /b 1
)

python -B -X utf8 "%~dp0open_bp_app.pyw"
if errorlevel 1 (
  echo.
  echo [ERROR] Desktop app exited unexpectedly.
  pause
)
endlocal
