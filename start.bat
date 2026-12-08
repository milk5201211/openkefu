@echo off
REM OpenKefu one-click launcher for Windows.
REM Double-click this file, keep the window open, then visit http://127.0.0.1:8011
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [openkefu] Python not found in PATH. Install Python 3.10+ first.
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>nul
if errorlevel 1 (
  echo [openkefu] Installing dependencies...
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo [openkefu] Dependency install failed.
    pause
    exit /b 1
  )
)

echo [openkefu] Starting on http://127.0.0.1:8011
echo [openkefu] Press Ctrl+C to stop.
python run.py
pause
