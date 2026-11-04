@echo off
REM One-time setup: creates a virtual environment and installs dependencies.
cd /d "%~dp0"
where py >nul 2>nul || (echo Python is not installed. Get it from https://www.python.org/downloads/ ^(tick "Add to PATH"^). & pause & exit /b 1)
py -3 -m venv .venv || (pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt || (pause & exit /b 1)
echo.
echo Setup complete. Run run.bat to start RemoteVault.
pause
