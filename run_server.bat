@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================================
echo   SmartClass eKYC - Diem danh Face ID va Khoa Wi-Fi Truong
echo   Mo trinh duyet tai: http://localhost:8000
echo ==========================================================
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
pause
