@echo off
cd /d "%~dp0"
if not defined SCALE_API_HOST set SCALE_API_HOST=127.0.0.1
echo Starting FastAPI server on %SCALE_API_HOST%:8000 ...
python -m uvicorn api:app --host %SCALE_API_HOST% --port 8000
pause
