@echo off
setlocal EnableExtensions EnableDelayedExpansion
title DeerFlow
cd /d "%~dp0"

set "DEER_FLOW_ROOT=%CD%"
set "DEER_FLOW_DATA_DIR=E:/DeerFlow-data"
set "DEER_FLOW_CONFIG_HOST=E:/DeerFlow-data/config.yaml"
set "DEER_FLOW_EXTENSIONS_HOST=E:/DeerFlow-data/extensions_config.json"
set "DEER_FLOW_RUNTIME_HOST=E:/DeerFlow-data/.deer-flow"
set "DEER_FLOW_ENV_FILE=E:/DeerFlow-data/.env"
set "DEER_FLOW_SKILLS_PUBLIC_HOST=E:/DeerFlow/skills/public"
set "DEER_FLOW_SKILLS_CUSTOM_HOST=E:/DeerFlow-data/skills/custom"
set "DEER_FLOW_HOST_SKILLS_PATH=E:/DeerFlow-data/skills"

if not defined HOME set "HOME=%USERPROFILE%"
if not defined PORT set "PORT=8080"

if not defined GEMINI_API_KEY (
    for /f "usebackq delims=" %%K in (`powershell -NoProfile -Command "[System.Environment]::GetEnvironmentVariable('GEMINI_API_KEY','User')"`) do set "GEMINI_API_KEY=%%K"
)

if exist "%DEER_FLOW_ENV_FILE%" (
    for /f "usebackq eol=# tokens=1,* delims==" %%a in ("%DEER_FLOW_ENV_FILE%") do (
        if /i "%%a"=="PORT" set "PORT=%%b"
    )
) else if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do (
        if /i "%%a"=="PORT" set "PORT=%%b"
    )
)

if not exist "E:\DeerFlow-data\config.yaml" (
    echo [WARN] E:\DeerFlow-data\config.yaml not found. Running migration...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\migrate-data-dir.ps1"
)

if not exist "E:\DeerFlow-data\skills\public" (
    mkdir "E:\DeerFlow-data\skills\public" >nul 2>&1
)
robocopy "E:\DeerFlow\skills\public" "E:\DeerFlow-data\skills\public" /E /XO /R:1 /W:1 /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
    echo [WARN] Failed to sync public skills to E:\DeerFlow-data\skills\public
)

echo.
echo Starting DeerFlow (Docker)...
echo Data:   %DEER_FLOW_DATA_DIR%
echo Port:   %PORT%
echo.

docker info >nul 2>&1
if errorlevel 1 (
    echo Starting Docker Desktop...
    if exist "%ProgramFiles%\Docker\Docker\Docker Desktop.exe" (
        start "" "%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
    )
    timeout /t 15 /nobreak >nul
)

docker info >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Docker is not running. Please start Docker Desktop first.
    goto end
)

cd docker
docker compose -p deer-flow-dev -f docker-compose-dev.yaml up -d --build frontend gateway nginx
if errorlevel 1 (
    echo [ERROR] docker compose failed.
    cd ..
    goto end
)
cd ..

set "URL=http://localhost:%PORT%"
echo.
echo DeerFlow: %URL%
echo Setup:    %URL%/setup
echo Config:   E:\DeerFlow-data\config.yaml

set "CHROME=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if exist "%CHROME%" (
    start "" "%CHROME%" "%URL%"
) else (
    start "" "%URL%"
)

:end
echo.
pause
endlocal
