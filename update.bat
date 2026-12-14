@echo off
REM Started by Nexus (Help > Check for updates) as it quits: gets the latest version from GitHub
REM (the main branch), rebuilds Nexus with build.bat and opens it again.
REM Nexus runs a copy of this file from %TEMP% with the source folder as the first argument,
REM because git pull may replace this file and cmd reads a batch file while running it.
REM You can also run it yourself from the source folder.
title Updating Nexus
if not "%~1"=="" cd /d "%~1"
echo Updating Nexus (%CD%)
set "SAID="
:wait
tasklist /fi "IMAGENAME eq Nexus.exe" /nh 2>nul | find /i "Nexus.exe" >nul
if errorlevel 1 goto pull
if not defined SAID echo Waiting for Nexus to close...
set "SAID=1"
timeout /t 1 /nobreak >nul
goto wait

:pull
set "BRANCH="
for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD') do set "BRANCH=%%b"
if /i "%BRANCH%"=="main" goto get
echo Switching the source folder to the main branch...
git checkout main || goto failed
:get
echo Getting the latest version...
git pull --ff-only origin main || goto failed
set "NEXUS_UPDATING=1"
REM build.bat explains its own errors and waits for a key press
call build.bat || exit /b 1
echo.
echo Update finished. Opening Nexus...
start "" "%LOCALAPPDATA%\Programs\Nexus\Nexus.exe"
exit /b 0

:failed
echo.
echo Nexus wasn't updated; the version you had still works. To update by hand, run
echo   git pull
echo   build.bat
echo in %CD%
pause
exit /b 1
