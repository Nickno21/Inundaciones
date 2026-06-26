#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
#  SPATI — Inicio desde USB (Linux/Mac)
#  Ejecutar: bash START_USB.sh
# ═══════════════════════════════════════════════════════════════════════════

SPATI_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SPATI_DIR/.venv"
ENV_FILE="$SPATI_DIR/.env"
PID_DIR="$SPATI_DIR/.pids"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; RESET='\033[0m'

log()  { echo -e "$1"; }
ok()   { echo -e "${GREEN}  ✔  $1${RESET}"; }
warn() { echo -e "${YELLOW}  ⚠  $1${RESET}"; }
err()  { echo -e "${RED}  ✘  $1${RESET}"; }
info() { echo -e "${CYAN}  ▶  $1${RESET}"; }

clear
log ""
log "${BLUE}${BOLD}╔═══════════════════════════════════════════════════╗${RESET}"
log "${BLUE}${BOLD}║         SPATI — Iniciando Sistema...              ║${RESET}"
log "${BLUE}${BOLD}╚═══════════════════════════════════════════════════╝${RESET}"
log ""

mkdir -p "$PID_DIR"

# Cargar variables de entorno
if [[ -f "$ENV_FILE" ]]; then
    export $(grep -v '^#' "$ENV_FILE" | xargs) 2>/dev/null
    ok "Configuración cargada desde .env"
fi

MICROBIT_PORT="${MICROBIT_PORT:-/dev/ttyACM0}"
PORT="${PORT:-3000}"
FASTAPI_URL="${FASTAPI_URL:-http://localhost:8000}"

# Función para limpiar procesos al salir
cleanup() {
    log ""
    warn "Deteniendo SPATI..."
    if [[ -f "$PID_DIR/redis.pid" ]]; then kill "$(cat "$PID_DIR/redis.pid")" 2>/dev/null; fi
    if [[ -f "$PID_DIR/python.pid" ]]; then kill "$(cat "$PID_DIR/python.pid")" 2>/dev/null; fi
    if [[ -f "$PID_DIR/physics.pid" ]]; then kill "$(cat "$PID_DIR/physics.pid")" 2>/dev/null; fi
    if [[ -f "$PID_DIR/node.pid" ]];   then kill "$(cat "$PID_DIR/node.pid")" 2>/dev/null; fi
    rm -f "$PID_DIR"/*.pid
    ok "SPATI detenido."
}
trap cleanup EXIT INT TERM

# ─── Modo Docker ─────────────────────────────────────────────────────────────
if command -v docker &>/dev/null && command -v docker-compose &>/dev/null; then
    info "Usando Docker Compose..."
    cd "$SPATI_DIR/inundaciones"
    docker-compose up -d --build 2>&1
    log ""
    ok "Todos los servicios iniciados con Docker"
    log ""
    log "${BOLD}SPATI está corriendo:${RESET}"
    log "  Dashboard Web:  ${BLUE}http://localhost:${PORT}${RESET}"
    log "  Core IA (API):  ${BLUE}http://localhost:8000${RESET}"
    log "  PostgreSQL:     ${BLUE}localhost:5432${RESET}"
    log ""
    log "Presiona ${YELLOW}Ctrl+C${RESET} para detener."
    docker-compose logs -f
    exit 0
fi

# ─── Modo Directo ─────────────────────────────────────────────────────────────
info "Modo directo (sin Docker)..."

# 1. Iniciar Redis
if command -v redis-server &>/dev/null; then
    info "Iniciando Redis..."
    redis-server --daemonize yes --logfile "$SPATI_DIR/inundaciones/logs/redis.log" \
                 --maxmemory 2gb --maxmemory-policy allkeys-lru
    echo $! > "$PID_DIR/redis.pid"
    ok "Redis iniciado"
    sleep 1
else
    warn "Redis no encontrado — los datos en tiempo real pueden no funcionar correctamente"
fi

# Activar entorno virtual Python
if [[ -f "$VENV_DIR/bin/activate" ]]; then
    source "$VENV_DIR/bin/activate"
    ok "Entorno virtual Python activado"
else
    warn "Entorno virtual no encontrado — usando Python del sistema"
fi

# 2. Iniciar Core IA
info "Iniciando Core IA (Puerto 8000)..."
cd "$SPATI_DIR/inundaciones/backend-python/app"
nohup python3 -m uvicorn core_ia:app --host 0.0.0.0 --port 8000 \
    > "$SPATI_DIR/inundaciones/logs/core_ia.log" 2>&1 &
echo $! > "$PID_DIR/python.pid"
ok "Core IA iniciado (PID: $(cat $PID_DIR/python.pid))"

# 3. Iniciar Physics API (en background)
info "Iniciando APIs Físicas / Satélites..."
nohup python3 "$SPATI_DIR/inundaciones/backend-python/app/apis_handler.py" \
    > "$SPATI_DIR/inundaciones/logs/physics.log" 2>&1 &
echo $! > "$PID_DIR/physics.pid"
ok "APIs Físicas iniciadas (PID: $(cat $PID_DIR/physics.pid))"

# Esperar que Core IA esté listo
info "Esperando que el Core IA esté listo..."
WAIT=0
MAX_WAIT=120
until curl -sf http://localhost:8000/status > /dev/null 2>&1; do
    sleep 2
    WAIT=$((WAIT + 2))
    if [[ $WAIT -ge $MAX_WAIT ]]; then
        warn "Core IA tardando en iniciar — continuando de todas formas..."
        break
    fi
    echo -n "."
done
echo ""
ok "Core IA disponible"

# 4. Iniciar Servidor Web Node.js
info "Iniciando Dashboard Web (Puerto $PORT)..."
cd "$SPATI_DIR/inundaciones/web-node/src"
MICROBIT_PORT="$MICROBIT_PORT" PORT="$PORT" FASTAPI_URL="$FASTAPI_URL" \
    nohup node server.js > "$SPATI_DIR/inundaciones/logs/dashboard.log" 2>&1 &
echo $! > "$PID_DIR/node.pid"
ok "Dashboard iniciado (PID: $(cat $PID_DIR/node.pid))"

sleep 2

log ""
log "${GREEN}${BOLD}╔═══════════════════════════════════════════════════╗${RESET}"
log "${GREEN}${BOLD}║         ¡SPATI está corriendo!                    ║${RESET}"
log "${GREEN}${BOLD}╚═══════════════════════════════════════════════════╝${RESET}"
log ""
log "  Dashboard Web:      ${BLUE}http://localhost:${PORT}${RESET}"
log "  Datos y Análisis:   ${BLUE}http://localhost:${PORT}/datos${RESET}"
log "  Explicación Datos:  ${BLUE}http://localhost:${PORT}/explicacion${RESET}"
log "  Simulación Agua:    ${BLUE}http://localhost:${PORT}/simulacion${RESET}"
log "  Core IA (API):      ${BLUE}http://localhost:8000${RESET}"
log ""
log "  Logs:  ${CYAN}$SPATI_DIR/inundaciones/logs/${RESET}"
log ""
log "Presiona ${YELLOW}Ctrl+C${RESET} para detener todos los servicios."
log ""

# Abrir browser si disponible
if command -v xdg-open &>/dev/null; then
    sleep 2 && xdg-open "http://localhost:${PORT}" &
elif command -v open &>/dev/null; then
    sleep 2 && open "http://localhost:${PORT}" &
fi

# Mantener el script corriendo y mostrar logs
tail -f "$SPATI_DIR/inundaciones/logs/core_ia.log" \
        "$SPATI_DIR/inundaciones/logs/dashboard.log" \
        2>/dev/null
