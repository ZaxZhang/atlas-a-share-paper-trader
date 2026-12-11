@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv 2>nul || python -m venv .venv
)
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -c "import fastapi,httpx,uvicorn" 2>nul || ".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo ATLAS A股模拟交易：http://127.0.0.1:131
".venv\Scripts\python.exe" -m uvicorn atlas:app --host 127.0.0.1 --port 131
:fail
pause
