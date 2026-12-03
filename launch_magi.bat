@echo off
setlocal
cd /d "%~dp0"
py -c "import importlib.util, sys; modules=('pkg_resources','pywinauto','pyperclip','dash','dash_extensions','dash_local_react_components','webview'); sys.exit(any(importlib.util.find_spec(name) is None for name in modules))"
if errorlevel 1 (
  echo MAGI dependencies are missing. Install them with: py -m pip install -r requirements.txt
  pause
  exit /b 1
)
start "" pyw magi_app.py
exit /b 0
