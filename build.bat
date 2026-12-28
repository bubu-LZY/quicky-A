@echo off
cd /d "%~dp0"
echo [1/3] Installing dependencies...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto fail
echo [2/3] Building QuickXiaoA.exe...
python -m PyInstaller --noconfirm --clean QuickXiaoA.spec
if errorlevel 1 goto fail
echo [3/3] Building installer...
if not exist release mkdir release
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist %ISCC% set ISCC="C:\Program Files\Inno Setup 7\ISCC.exe"
if not exist %ISCC% set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
%ISCC% installer\QuickXiaoA.iss
if errorlevel 1 goto fail
echo.
echo Build complete. See release\Quick小A-Setup-1.0.1.exe
pause
exit /b 0
:fail
echo.
echo Build failed.
pause
exit /b 1
