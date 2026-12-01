@echo off
setlocal
cd /d %~dp0
if not defined PORT set PORT=8787
if not defined HOST set HOST=127.0.0.1
if not exist .venv (
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
echo Tegun 价差监控启动中: http://%HOST%:%PORT%
python -m uvicorn app.main:app --host %HOST% --port %PORT%
