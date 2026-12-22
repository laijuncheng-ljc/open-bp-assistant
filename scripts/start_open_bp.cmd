@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\src"
set "PYTHONUTF8=1"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "MKL_NUM_THREADS=1"
echo Starting Open BP Assistant on http://127.0.0.1:8790 ...
python -B -m open_bp.cli serve --host 127.0.0.1 --port 8790
pause
