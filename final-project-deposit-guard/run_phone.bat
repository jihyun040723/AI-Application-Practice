@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
rem Open the app to phones on the same Wi-Fi.
rem Plain run.bat stays local-only (config.toml: address = localhost).

if not exist ".venv\Scripts\python.exe" (
    echo 먼저 run.bat 을 한 번 실행해 설치를 마쳐 주세요.
    pause
    exit /b 1
)

for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1).IPv4Address.IPAddress"`) do set LANIP=%%i

set SSL=
set SCHEME=http
if exist ".cert\cert.pem" (
    set SSL=--server.sslCertFile .cert\cert.pem --server.sslKeyFile .cert\key.pem
    set SCHEME=https
)

echo.
echo ==================================================
echo  폰 브라우저에 입력할 주소:  %SCHEME%://%LANIP%:8501
echo  (PC와 폰이 같은 와이파이여야 합니다)
if "%SCHEME%"=="http" echo  카메라 버튼을 쓰려면: .venv\Scripts\python tools\make_cert.py 실행 후 다시 시작
if "%SCHEME%"=="https" echo  첫 접속 때 '비공개 연결 아님' 경고 - 고급 - 계속 을 누르세요
echo  끄려면 이 창에서 Ctrl+C
echo ==================================================
echo.
".venv\Scripts\python.exe" -m streamlit run app.py --server.address 0.0.0.0 --server.port 8501 %SSL% %*
