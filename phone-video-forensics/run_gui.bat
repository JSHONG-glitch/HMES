@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m pvf gui
) else (
  python -m pvf gui
)
if errorlevel 1 (
  echo.
  echo [오류] 실행에 실패했습니다. Python 3.9 이상이 설치되어 있는지 확인하세요. https://www.python.org/downloads/
  pause
)
