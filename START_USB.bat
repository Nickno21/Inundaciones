@echo off
setlocal enabledelayedexpansion
title SPATI - Sistema de Alerta Temprana de Inundaciones
color 0A

echo.
echo  =====================================================
echo   SPATI - Iniciando Sistema...
echo  =====================================================
echo.

set "SPATI_DIR=%~dp0"

REM Cargar .env
if exist "%SPATI_DIR%.env" (
    for /f "usebackq tokens=1,2 delims==" %%a in ("%SPATI_DIR%.env") do (
        if not "%%a"=="" if not "%%b"=="" (
            set "%%a=%%b"
        )
    )
    echo  OK  Configuracion cargada desde .env
)

if not defined PORT set PORT=3000
if not defined FASTAPI_URL set FASTAPI_URL=http://localhost:8000
if not defined MICROBIT_PORT set MICROBIT_PORT=COM3

REM Verificar si Docker esta disponible
docker info >nul 2>&1
if %errorlevel% == 0 (
    echo  Usando Docker Compose...
    cd "%SPATI_DIR%inundaciones"
    call docker-compose up -d
    echo.
    echo  OK  Servicios Docker iniciados.
    goto :show_info
)

REM Modo directo
echo  Modo directo ^(sin Docker^)...

REM Activar venv si existe
if exist "%SPATI_DIR%.venv\Scripts\activate.bat" (
    call "%SPATI_DIR%.venv\Scripts\activate.bat"
    echo  OK  Entorno virtual activado.
)

REM Iniciar Core IA en background
echo  Iniciando Core IA ^(puerto 8000^)...
if not exist "%SPATI_DIR%inundaciones\logs" mkdir "%SPATI_DIR%inundaciones\logs"
start /B "SPATI Core IA" cmd /c "cd /d "%SPATI_DIR%inundaciones\backend-python\app" && python -m uvicorn core_ia:app --host 0.0.0.0 --port 8000 > "%SPATI_DIR%inundaciones\logs\core_ia.log" 2>&1"
echo  OK  Core IA iniciado.

REM Esperar que el Core IA este listo
echo  Esperando que Core IA se inicialice ^(30s max^)...
set /a WAIT=0
:wait_loop
timeout /t 3 /nobreak >nul
curl -sf http://localhost:8000/status >nul 2>&1
if %errorlevel% == 0 goto :core_ready
set /a WAIT=WAIT+3
if %WAIT% geq 30 (
    echo  WARN Core IA tarda en responder, continuando de todas formas...
    goto :start_node
)
goto :wait_loop

:core_ready
echo  OK  Core IA disponible.

:start_node
REM Iniciar servidor Node.js
echo  Iniciando Dashboard Web ^(puerto %PORT%^)...
start /B "SPATI Dashboard" cmd /c "cd /d "%SPATI_DIR%inundaciones\web-node\src" && set PORT=%PORT% && set FASTAPI_URL=%FASTAPI_URL% && set MICROBIT_PORT=%MICROBIT_PORT% && node server.js > "%SPATI_DIR%inundaciones\logs\dashboard.log" 2>&1"
echo  OK  Dashboard iniciado.

timeout /t 3 /nobreak >nul

:show_info
echo.
echo  =====================================================
echo   SPATI CORRIENDO
echo  =====================================================
echo.
echo   Dashboard Web:     http://localhost:%PORT%
echo   Datos y Analisis:  http://localhost:%PORT%/datos
echo   Metodologia:       http://localhost:%PORT%/explicacion
echo   Simulacion Agua:   http://localhost:%PORT%/simulacion
echo   Core IA API:       http://localhost:8000
echo.
echo   Logs: %SPATI_DIR%inundaciones\logs\
echo.

REM Abrir el navegador
timeout /t 2 /nobreak >nul
start http://localhost:%PORT%

echo  Presiona cualquier tecla para detener SPATI...
pause >nul

REM Detener servicios
echo  Deteniendo servicios...
taskkill /F /FI "WINDOWTITLE eq SPATI*" >nul 2>&1
docker-compose -f "%SPATI_DIR%inundaciones\docker-compose.yml" down >nul 2>&1
echo  OK  SPATI detenido.
