@echo off
REM Builds Nexus.exe, installs it for your user, and adds a Start Menu shortcut.
REM An install from before the app was renamed (RemoteVault) is removed. Your vault is not touched.
REM Run setup.bat first.
REM Optional code signing: set SIGN_CERT_THUMBPRINT to your code-signing certificate's
REM thumbprint (and have signtool.exe from the Windows SDK on PATH) before running.
cd /d "%~dp0"
if not exist .venv\Scripts\activate.bat (echo Run setup.bat first. & pause & exit /b 1)
call .venv\Scripts\activate.bat
REM Reinstall the pinned requirements too, so a build after 'git pull' uses the versions it was tested with.
pip install -r requirements.txt pyinstaller==6.22.3 || (pause & exit /b 1)
REM Build from the spec file (UPX off, hidden imports, icon) so settings stay in one place.
pyinstaller --noconfirm Nexus.spec || (pause & exit /b 1)

if defined SIGN_CERT_THUMBPRINT (
    signtool sign /sha1 "%SIGN_CERT_THUMBPRINT%" /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 "dist\Nexus.exe" || (echo Signing failed. & pause & exit /b 1)
) else (
    echo Note: the exe is not code-signed. Set SIGN_CERT_THUMBPRINT to sign it.
)

set "DEST=%LOCALAPPDATA%\Programs\Nexus"
if not exist "%DEST%" mkdir "%DEST%"
copy /y "dist\Nexus.exe" "%DEST%\Nexus.exe" >nul || (echo Could not copy - is Nexus running? Close it and try again. & pause & exit /b 1)

REM The folder is read from the environment (not pasted into the command), so a user name with an apostrophe works.
powershell -NoProfile -Command "$d=$env:DEST; $s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Programs')+'\Nexus.lnk'); $s.TargetPath=$d+'\Nexus.exe'; $s.WorkingDirectory=$d; $s.IconLocation=$d+'\Nexus.exe,0'; $s.Save()"

REM Remove the old RemoteVault program and Start Menu shortcut (the vault in %APPDATA% stays)
set "OLD=%LOCALAPPDATA%\Programs\RemoteVault"
if exist "%OLD%\RemoteVault.exe" del /q "%OLD%\RemoteVault.exe" >nul 2>nul && rmdir "%OLD%" >nul 2>nul
powershell -NoProfile -Command "Remove-Item -LiteralPath ([Environment]::GetFolderPath('Programs')+'\RemoteVault.lnk') -ErrorAction SilentlyContinue"

echo.
echo Installed: %DEST%\Nexus.exe
echo A "Nexus" shortcut was added to your Start Menu.
echo To pin it: open Start, search Nexus, right-click it, choose "Pin to taskbar".
echo If you had RemoteVault pinned to the taskbar, unpin that old icon - it no longer works.
REM update.bat (Help > Check for updates in Nexus) opens Nexus itself, so no pause then
if not defined NEXUS_UPDATING pause
exit /b 0
