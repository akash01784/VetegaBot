@echo off
cd /d "%~dp0"
echo Running 2025-2026 Historical Backtest and Model Trainer...
if exist .venv\Scripts\python.exe (
    .\.venv\Scripts\python.exe backtest_2025_2026.py
) else (
    python backtest_2025_2026.py
)
pause
