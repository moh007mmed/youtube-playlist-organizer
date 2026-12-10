@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo   Building Standalone Windows Executable
echo ============================================

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment and installing dependencies...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

".venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --windowed --name "YouTubePlaylistOrganizer" main.py
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo [SUCCESS] Standalone executable created at:
echo   dist\YouTubePlaylistOrganizer.exe
pause
endlocal
