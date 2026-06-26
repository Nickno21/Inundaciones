@echo off
setlocal enabledelayedexpansion
title SPATI - Instalador USB para Windows
color 0B

echo.
echo  =====================================================
echo   SPATI - Instalador USB para Windows
echo   Sistema de Alerta Temprana de Inundaciones
echo  =====================================================
echo.

set "SPATI_DIR=%~dp0"
set "LOG=%SPATI_DIR%install.log"
echo Directorio SPATI: %SPATI_DIR%
echo Log: %LOG%
echo.

REM ─── Verificar Docker Desktop ──────────────────────────────────────────────
echo [1/4] Verificando Docker Desktop...
where docker >nul 2>&1
if %errorlevel% == 0 (
    docker info >nul 2>&1
    if %errorlevel% == 0 (
        echo  OK  Docker Desktop disponible y corriendo.
        goto :docker_install
    ) else (
        echo  WARN Docker instalado pero no esta corriendo.
        echo  Por favor inicia Docker Desktop y vuelve a ejecutar este instalador.
        goto :check_direct
    )
) else (
    echo  WARN Docker no encontrado.
    goto :check_direct
)

:check_direct
echo.
echo  Instalando en MODO DIRECTO (Python + Node.js)...

REM ─── Verificar Python ──────────────────────────────────────────────────────
echo [2/4] Verificando Python 3.10+...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    python3 --version >nul 2>&1
    if %errorlevel% neq 0 (
        echo  ERROR Python no encontrado.
        echo  Descarga Python 3.10+ desde: https://www.python.org/downloads/
        echo  (Asegurate de marcar "Add Python to PATH")
        pause
        exit /b 1
    )
)
echo  OK  Python disponible.

REM ─── Crear entorno virtual ─────────────────────────────────────────────────
echo [3/4] Creando entorno virtual Python...
if not exist "%SPATI_DIR%.venv" (
    python -m venv "%SPATI_DIR%.venv" 2>>%LOG%
    echo  OK  Entorno virtual creado.
)

call "%SPATI_DIR%.venv\Scripts\activate.bat" 2>>%LOG%
pip install --upgrade pip -q 2>>%LOG%
pip install -r "%SPATI_DIR%inundaciones\requirements.txt" -q 2>>%LOG%
echo  OK  Dependencias Python instaladas.

REM ─── Node.js ───────────────────────────────────────────────────────────────
echo [4/4] Verificando Node.js...
node --version >nul 2>&1
if %errorlevel% neq 0 (
    echo  ERROR Node.js no encontrado.
    echo  Descarga Node.js 20+ desde: https://nodejs.org/
    pause
    exit /b 1
)
echo  OK  Node.js disponible.

cd "%SPATI_DIR%inundaciones\web-node\src"
call npm install --production 2>>%LOG%
echo  OK  Dependencias Node.js instaladas.
cd "%SPATI_DIR%"

goto :done

:docker_install
echo.
echo  Construyendo imagenes Docker (puede tardar varios minutos)...
cd "%SPATI_DIR%inundaciones"
call docker-compose build --parallel 2>>%LOG%
if %errorlevel% neq 0 (
    echo  ERROR al construir imagenes Docker. Ver install.log
    pause
    exit /b 1
)
echo  OK  Imagenes Docker construidas.
cd "%SPATI_DIR%"

:done
REM ─── Crear .env si no existe ───────────────────────────────────────────────
if not exist "%SPATI_DIR%.env" (
    echo # SPATI Configuracion > "%SPATI_DIR%.env"
    echo MICROBIT_PORT=COM3 >> "%SPATI_DIR%.env"
    echo PORT=3000 >> "%SPATI_DIR%.env"
    echo FASTAPI_URL=http://localhost:8000 >> "%SPATI_DIR%.env"
    echo LATITUDE=-34.6037 >> "%SPATI_DIR%.env"
    echo LONGITUDE=-58.3816 >> "%SPATI_DIR%.env"
    echo  OK  Archivo .env creado. Editar si es necesario.
)

echo.
echo  =====================================================
echo   INSTALACION COMPLETADA CON EXITO
echo  =====================================================
echo.
echo  Para iniciar SPATI: ejecuta START_USB.bat
echo  Dashboard en:       http://localhost:3000
echo.
pause
