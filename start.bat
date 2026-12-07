@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 TaskPilot AI 任务规划智能体...
start "" http://127.0.0.1:8000
python -m uvicorn app:app --host 127.0.0.1 --port 8000
pause

