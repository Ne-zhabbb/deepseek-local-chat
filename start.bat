@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
        echo [setup] Sozdan .env iz .env.example - vstavte svoj DEEPSEEK_API_KEY
    )
)

if exist ".venv\Scripts\python.exe" goto run

echo [setup] Sozdaju virtualnoe okruzhenie .venv ...
py -3.12 -m venv .venv
if errorlevel 1 (
    echo [error] Python 3.12 ne najden. Ustanovi ego s python.org
    pause
    exit /b 1
)
echo [setup] Ustanavlivaju zavisimosti ...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [error] Ne udalos ustanovit zavisimosti
    pause
    exit /b 1
)

:run
".venv\Scripts\python.exe" run.py %*
if errorlevel 1 pause
