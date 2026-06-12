@echo off
chcp 65001 >nul 2>&1
title SPATI — Instalador de Software
color 0A

echo.
echo  ╔══════════════════════════════════════════════════════════╗
echo  ║    SPATI — Sistema de Prediccion de Inundaciones        ║
echo  ║    Instalador Automatico para Windows                   ║
echo  ╚══════════════════════════════════════════════════════════╝
echo.

SET BASE=%~dp0
SET PYTHON_MIN=3.10
SET NODE_MIN=18

:: ─── Verificar / Instalar Python ──────────────────────────────────────────────
echo [1/5] Verificando Python...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo      Python no encontrado. Intentando instalar con winget...
    winget install --id Python.Python.3.11 -e --accept-source-agreements --accept-package-agreements
    if %errorlevel% neq 0 (
        echo.
        echo  [ERROR] No se pudo instalar Python automaticamente.
        echo  Por favor descargue Python 3.11 desde: https://www.python.org/downloads/
        echo  Asegurese de marcar "Add Python to PATH" durante la instalacion.
        pause
        exit /b 1
    )
    echo      Python instalado correctamente.
) else (
    for /f "tokens=2" %%v in ('python --version 2^>^&1') do echo      Python %%v encontrado. OK
)

:: ─── Verificar / Instalar Node.js ─────────────────────────────────────────────
echo.
echo [2/5] Verificando Node.js...
node --version >nul 2>&1
if %errorlevel% neq 0 (
    echo      Node.js no encontrado. Intentando instalar con winget...
    winget install --id OpenJS.NodeJS.LTS -e --accept-source-agreements --accept-package-agreements
    if %errorlevel% neq 0 (
        echo.
        echo  [ERROR] No se pudo instalar Node.js automaticamente.
        echo  Por favor descargue Node.js desde: https://nodejs.org/
        pause
        exit /b 1
    )
    echo      Node.js instalado correctamente.
) else (
    for /f %%v in ('node --version 2^>^&1') do echo      Node.js %%v encontrado. OK
)

:: ─── Verificar / Instalar Redis ───────────────────────────────────────────────
echo.
echo [3/5] Verificando Redis...
redis-cli --version >nul 2>&1
if %errorlevel% neq 0 (
    echo      Redis no encontrado. Descargando Redis para Windows...
    echo      Descargue manualmente desde: https://github.com/microsoftarchive/redis/releases
    echo      O instale con: winget install --id Redis.Redis
    winget install --id Redis.Redis -e --accept-source-agreements --accept-package-agreements >nul 2>&1
    if %errorlevel% neq 0 (
        echo      [ADVERTENCIA] Redis no pudo instalarse automaticamente.
        echo      SPATI puede funcionar sin Redis pero con funcionalidad limitada.
    )
) else (
    for /f %%v in ('redis-cli --version 2^>^&1') do echo      %%v encontrado. OK
)

:: ─── Instalar paquetes Python ──────────────────────────────────────────────────
echo.
echo [4/5] Instalando paquetes Python (puede tardar varios minutos)...
echo      Usando: pip install -r inundaciones\requirements.txt
echo.
pip install -r "%BASE%inundaciones\requirements.txt" --quiet --progress-bar on
if %errorlevel% neq 0 (
    echo.
    echo  [ERROR] Hubo errores instalando paquetes Python.
    echo  Intente manualmente: pip install -r inundaciones\requirements.txt
    pause
    exit /b 1
)
echo      Paquetes Python instalados. OK

:: ─── Instalar paquetes Node.js ────────────────────────────────────────────────
echo.
echo [5/5] Instalando paquetes Node.js...
cd /d "%BASE%"
npm install --quiet
if %errorlevel% neq 0 (
    echo  [ERROR] Hubo errores con npm install.
    pause
    exit /b 1
)
echo      Paquetes Node.js instalados. OK

:: ─── Crear directorios necesarios ─────────────────────────────────────────────
echo.
echo [Extra] Creando estructura de directorios...
if not exist "%BASE%inundaciones\backend-python\app\data" mkdir "%BASE%inundaciones\backend-python\app\data"
echo      Directorios creados. OK

:: ─── Crear archivo .env si no existe ─────────────────────────────────────────
if not exist "%BASE%.env" (
    echo.
    echo [Extra] Creando archivo .env de configuracion...
    (
        echo REDIS_URL=redis://localhost:6379/0
        echo FASTAPI_URL=http://localhost:8000
        echo DB_PATH=data/historico.db
        echo PORT=3000
        echo WINDY_API_KEY=INSERT_YOUR_WINDY_KEY
        echo LOG_MODE=simple
        echo MAX_STORAGE_GB=2
    ) > "%BASE%.env"
    echo      .env creado. Edite WINDY_API_KEY si tiene una clave Windy.
)

:: ─── Fin ──────────────────────────────────────────────────────────────────────
echo.
echo  ╔══════════════════════════════════════════════════════════╗
echo  ║   Instalacion completada exitosamente!                  ║
echo  ║   Ejecute start_spati.bat para iniciar el sistema       ║
echo  ╚══════════════════════════════════════════════════════════╝
echo.
echo  Presione cualquier tecla para abrir SPATI ahora...
pause >nul
call "%BASE%start_spati.bat"
