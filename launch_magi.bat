@echo off
setlocal
cd /d "%~dp0"
py -c "import pywinauto, pyperclip, dash, dash_extensions, dash_local_react_components, webview" >nul 2>&1
if errorlevel 1 (
  echo MAGI dependencies are missing. Install them with: py -m pip install -r requirements.txt
  pause
  exit /b 1
)
pyw magi_app.py
if errorlevel 1 (
  echo MAGI could not start or exited with an error. Install packages with: py -m pip install -r requirements.txt
  pause
)
