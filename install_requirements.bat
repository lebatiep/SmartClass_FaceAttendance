@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ======================================================================
echo   USTH SmartClass eKYC - Cai dat Thu vien va Mo hinh AI Tu dong
echo ======================================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [LOI] Khong tim thay Python trong PATH! Vui long cai dat Python truoc.
    pause
    exit /b 1
)

for /f "tokens=*" %%v in ('python --version 2^>^&1') do echo [1/4] Phat hien moi truong: %%v
echo.

echo [2/4] Dang cai dat cac thu vien cot loi (FastAPI, Uvicorn, OpenCV, NumPy, Excel)...
python -m pip install --upgrade "fastapi>=0.115.0" "uvicorn[standard]>=0.30.0" "python-multipart>=0.0.9" "numpy>=2.0.0" "opencv-python-headless>=4.10.0" "openpyxl>=3.1.0" "pillow>=10.0.0" websockets
if errorlevel 1 (
    echo.
    echo [LOI] Cai dat thu vien cot loi that bai. Vui long kiem tra ket noi Internet.
    pause
    exit /b 1
)
echo.

echo [3/4] Dang kiem tra thu vien mo rong tuy chon (ONNX Runtime / RapidOCR)...
python -m pip install "onnxruntime>=1.20.0" "rapidocr_onnxruntime>=1.2.0" >nul 2>&1
if errorlevel 1 (
    echo       -^> Phien ban Python hien tai chua co ban build san onnxruntime.
    echo       -^> He thong se tu dong chay nhan AI OpenCV DNN tich hop san ^(100%% day du tinh nang Face ID^).
) else (
    echo       -^> Da cai dat thanh cong ONNX Runtime va RapidOCR!
)
echo.

echo [4/4] Dang tai san mo hinh AI nhan dien khuon mat (YuNet + SFace)...
python download_models.py
if errorlevel 1 (
    echo [CANH BAO] Chua tai duoc model ngay luc nay. He thong se tu tai lai khi bat Server.
)

echo.
python -c "import cv2, fastapi, uvicorn, numpy, openpyxl, PIL; print('[OK] Xac nhan thu vien: OpenCV ' + cv2.__version__ + ' | NumPy ' + numpy.__version__ + ' | FastAPI ' + fastapi.__version__)"
echo.
echo ======================================================================
echo   CAI DAT HOAN TAT!
echo   Ban co the bam chay run_iphone_demo.bat hoac run_server.bat ngay bay gio.
echo ======================================================================
pause
