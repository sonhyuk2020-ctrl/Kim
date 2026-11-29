@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (where python >nul 2>nul && set "PY=python")

if not defined PY (
  echo.
  echo   Python 3 가 필요합니다.
  echo   https://www.python.org/downloads/ 에서 설치한 뒤 다시 실행하세요.
  echo   설치할 때 "Add python.exe to PATH" 를 꼭 체크하세요.
  echo.
  pause
  exit /b 1
)

echo.
echo   Finviz Tool - 미국 전 상장사 실시간 조회
echo   서버를 시작하고 브라우저를 자동으로 엽니다. 이 창을 닫으면 종료됩니다.
echo.

%PY% server.py
if errorlevel 1 (
  echo.
  echo   서버가 정상적으로 종료되지 않았습니다. 위 메시지를 확인하세요.
  pause
)
