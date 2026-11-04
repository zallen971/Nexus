@echo off
REM Builds RemoteVault.exe, installs it for your user, and adds a Start Menu shortcut.
REM Run setup.bat first.
REM Optional code signing: set SIGN_CERT_THUMBPRINT to your code-signing certificate's
REM thumbprint (and have signtool.exe from the Windows SDK on PATH) before running.
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
pip install pyinstaller==6.22.3 || (pause & exit /b 1)
REM Build from the spec file (UPX off, hidden imports, icon) so settings stay in one place.
pyinstaller --noconfirm RemoteVault.spec || (pause & exit /b 1)

if defined SIGN_CERT_THUMBPRINT (
    signtool sign /sha1 %SIGN_CERT_THUMBPRINT% /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 dist\RemoteVault.exe || (echo Signing failed. & pause & exit /b 1)
) else (
    echo Note: the exe is not code-signed. Set SIGN_CERT_THUMBPRINT to sign it.
)

set "DEST=%LOCALAPPDATA%\Programs\RemoteVault"
if not exist "%DEST%" mkdir "%DEST%"
copy /y dist\RemoteVault.exe "%DEST%\RemoteVault.exe" >nul || (echo Could not copy - is RemoteVault running? Close it and try again. & pause & exit /b 1)

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Programs')+'\RemoteVault.lnk'); $s.TargetPath='%DEST%\RemoteVault.exe'; $s.WorkingDirectory='%DEST%'; $s.IconLocation='%DEST%\RemoteVault.exe,0'; $s.Save()"

echo.
echo Installed: %DEST%\RemoteVault.exe
echo A "RemoteVault" shortcut was added to your Start Menu.
echo To pin it: open Start, search RemoteVault, right-click it, choose "Pin to taskbar".
pause
