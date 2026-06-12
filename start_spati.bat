@echo off
chcp 65001 >nul 2>&1
title SPATI — Lanzador del Sistema
color 0B

SET BASE=%~dp0
SET PY_APP=%BASE%inundaciones\backend-python\app
SET NODE_APP=%BASE%inundaciones\web-node\src

echo.
echo  ╔══════════════════════════════════════════════════════════╗
echo  ║    SPATI — Iniciando todos los modulos del sistema      ║
echo  ╚══════════════════════════════════════════════════════════╝
echo.

:: ─── Iniciar Redis (si está disponible) ───────────────────────────────────────
echo [1/5] Iniciando Redis...
redis-cli ping >nul 2>&1
if %errorlevel% neq 0 (
    start "SPATI Redis Server" /min cmd /k "redis-server"
    timeout /t 2 >nul
    echo      Redis iniciado en background.
) else (
    echo      Redis ya activo. OK
)

:: ─── Core IA — Servidor principal (uvicorn) ───────────────────────────────────
echo [2/5] Iniciando Core IA (servidor FastAPI en :8000)...
start "SPATI [1] Core IA — SERVIDOR" cmd /k "color 0A && echo. && echo  SPATI CORE IA - SERVIDOR PRINCIPAL && echo  Puerto: 8000 && echo  Modo: Produccion && echo  ================================================ && echo. && cd /d "%PY_APP%" && python -m uvicorn core_ia:app --host 0.0.0.0 --port 8000 --log-level info"
timeout /t 3 >nul

:: ─── Core IA — Monitor simplificado ──────────────────────────────────────────
echo [3/5] Iniciando Monitor IA (vista simplificada)...
start "SPATI [2] Core IA — MONITOR SIMPLIFICADO" cmd /k "color 03 && cd /d "%PY_APP%" && python ia_monitor.py"
timeout /t 1 >nul

:: ─── API Handler ──────────────────────────────────────────────────────────────
echo [4/5] Iniciando API Handler (NASA / Windy / OpenMeteo)...
start "SPATI [3] API Handler — NASA/Windy/OpenMeteo" cmd /k "color 0D && echo. && echo  SPATI API HANDLER && echo  APIs: NASA POWER / Windy ECMWF / OpenMeteo / Open-Elevation && echo  ================================================ && echo. && cd /d "%PY_APP%" && python apis_handler.py"
timeout /t 1 >nul

:: ─── Dashboard Node.js ────────────────────────────────────────────────────────
echo [5/5] Iniciando Dashboard Web (Node.js en :3000)...
start "SPATI [4] Dashboard Web — Puerto 3000" cmd /k "color 0E && echo. && echo  SPATI DASHBOARD WEB && echo  URL: http://localhost:3000 && echo  ================================================ && echo. && cd /d "%NODE_APP%" && node server.js"
timeout /t 2 >nul

:: ─── Abrir navegador ──────────────────────────────────────────────────────────
echo.
echo  Abriendo dashboard en el navegador...
timeout /t 3 >nul
start "" "http://localhost:3000"

echo.
echo  ╔══════════════════════════════════════════════════════════╗
echo  ║   Sistema SPATI iniciado completamente!                 ║
echo  ║                                                          ║
echo  ║   Dashboard :  http://localhost:3000                    ║
echo  ║   Core IA   :  http://localhost:8000/docs               ║
echo  ║   Datos API :  http://localhost:3000/datos              ║
echo  ║                                                          ║
echo  ║   Cierre esta ventana o presione Ctrl+C para salir.     ║
echo  ╚══════════════════════════════════════════════════════════╝
echo.
pause
