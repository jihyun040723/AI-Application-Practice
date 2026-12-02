@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1

if not exist ".venv\Scripts\python.exe" (
    echo [setup] .venv 가상환경을 만듭니다...
    py -3.11 -m venv .venv || python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

if not exist "samples\S01.pdf" (
    echo [setup] 합성 샘플을 만듭니다...
    ".venv\Scripts\python.exe" tools\make_samples.py
)

rem Korean OCR data is not in git (~15MB). Fetch it once if tesseract is installed.
if exist "C:\Program Files\Tesseract-OCR\tesseract.exe" if not exist "tessdata\kor.traineddata" (
    echo [setup] 한글 OCR 데이터를 내려받습니다...
    if not exist tessdata mkdir tessdata
    curl -sSL -o tessdata\kor.traineddata https://github.com/tesseract-ocr/tessdata/raw/main/kor.traineddata
)

".venv\Scripts\python.exe" -c "from core.ocr import ocr_status as s; r=s(); print('[OCR]', '사용 가능 ' + r['version'] if r['available'] else '사용 불가 - PDF만 지원')"

rem Photo-style demo images are not in git (~45MB); rebuild them from the PDFs.
if not exist "samples_photo\S01_p1.png" (
    echo [setup] 예시 사진을 만듭니다...
    ".venv\Scripts\python.exe" tools\make_photos.py --level mild
)

".venv\Scripts\python.exe" -m streamlit run app.py --server.address localhost %*
