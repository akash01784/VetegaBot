@echo off
cd /d "%~dp0"
echo Starting VetegaBot...
if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe run.py %*
) else (
    python run.py %*
)
pause
