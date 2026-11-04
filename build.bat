@echo off
REM Builds RemoteVault.exe, installs it for your user, and adds a Start Menu shortcut.
REM Run setup.bat first.
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
pip install pyinstaller || (pause & exit /b 1)
pyinstaller --noconfirm --onefile --windowed --name RemoteVault --icon icon.ico --hidden-import PySide6.QtAxContainer main.py || (pause & exit /b 1)

set "DEST=%LOCALAPPDATA%\Programs\RemoteVault"
if not exist "%DEST%" mkdir "%DEST%"
copy /y dist\RemoteVault.exe "%DEST%\RemoteVault.exe" >nul || (echo Could not copy - is RemoteVault running? Close it and try again. & pause & exit /b 1)

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Programs')+'\RemoteVault.lnk'); $s.TargetPath='%DEST%\RemoteVault.exe'; $s.WorkingDirectory='%DEST%'; $s.IconLocation='%DEST%\RemoteVault.exe,0'; $s.Save()"

echo.
echo Installed: %DEST%\RemoteVault.exe
echo A "RemoteVault" shortcut was added to your Start Menu.
echo To pin it: open Start, search RemoteVault, right-click it, choose "Pin to taskbar".
pause
