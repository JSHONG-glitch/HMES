@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name PVF pvf_launcher.py
echo.
echo dist\PVF.exe 가 생성되었습니다. platform-tools 폴더(adb.exe)와 ffmpeg.exe 를 같은 폴더에 두면 자동 인식됩니다.
pause
