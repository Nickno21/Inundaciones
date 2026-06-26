#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
#  SPATI — Instalador Supremo USB
#  Sistema de Predicción con Alerta Temprana de Inundaciones
#  Ejecutar desde el directorio raíz del USB: bash INSTALL_USB.sh
# ═══════════════════════════════════════════════════════════════════════════

set -e

SPATI_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_LOG="$SPATI_DIR/install.log"
VENV_DIR="$SPATI_DIR/.venv"
NODE_MODULES="$SPATI_DIR/inundaciones/web-node/src/node_modules"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; RESET='\033[0m'

log() { echo -e "$1" | tee -a "$INSTALL_LOG"; }
ok()  { log "${GREEN}  ✔  $1${RESET}"; }
warn(){ log "${YELLOW}  ⚠  $1${RESET}"; }
err() { log "${RED}  ✘  $1${RESET}"; }
info(){ log "${CYAN}  ▶  $1${RESET}"; }

clear
log ""
log "${BLUE}${BOLD}╔═══════════════════════════════════════════════════╗${RESET}"
log "${BLUE}${BOLD}║       SPATI — Instalador Supremo USB              ║${RESET}"
log "${BLUE}${BOLD}║   Sistema de Alerta Temprana de Inundaciones      ║${RESET}"
log "${BLUE}${BOLD}╚═══════════════════════════════════════════════════╝${RESET}"
log ""
log "Directorio SPATI: ${CYAN}$SPATI_DIR${RESET}"
log "Log de instalación: ${CYAN}$INSTALL_LOG${RESET}"
log ""

# ─── Verificar sistema operativo ────────────────────────────────────────────
OS="unknown"
if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    OS="linux"
    if command -v apt-get &>/dev/null; then PKG_MGR="apt"; fi
    if command -v dnf &>/dev/null;     then PKG_MGR="dnf"; fi
    if command -v pacman &>/dev/null;  then PKG_MGR="pacman"; fi
elif [[ "$OSTYPE" == "darwin"* ]]; then
    OS="mac"
    PKG_MGR="brew"
fi
info "Sistema detectado: $OS"

# ─── Verificar Docker ────────────────────────────────────────────────────────
check_docker() {
    if command -v docker &>/dev/null && command -v docker-compose &>/dev/null; then
        ok "Docker y Docker Compose disponibles"
        return 0
    fi
    warn "Docker no encontrado — instalando modo directo (sin Docker)"
    return 1
}

# ─── Verificar Python ────────────────────────────────────────────────────────
check_python() {
    PYTHON_CMD=""
    for cmd in python3.10 python3 python; do
        if command -v "$cmd" &>/dev/null; then
            VER=$("$cmd" --version 2>&1 | grep -oP '\d+\.\d+')
            MAJOR=$(echo "$VER" | cut -d. -f1)
            MINOR=$(echo "$VER" | cut -d. -f2)
            if [[ "$MAJOR" -ge 3 && "$MINOR" -ge 10 ]]; then
                PYTHON_CMD="$cmd"
                ok "Python $VER encontrado: $(which $cmd)"
                return 0
            fi
        fi
    done
    err "Python 3.10+ requerido"
    info "Instalando Python 3.10..."
    case "$PKG_MGR" in
        apt)    sudo apt-get update -qq && sudo apt-get install -y python3.10 python3.10-venv python3-pip ;;
        dnf)    sudo dnf install -y python3.10 ;;
        pacman) sudo pacman -S --noconfirm python ;;
        brew)   brew install python@3.10 ;;
        *)      err "No se puede instalar Python automáticamente"; exit 1 ;;
    esac
    PYTHON_CMD="python3.10"
}

# ─── Verificar Node.js ───────────────────────────────────────────────────────
check_node() {
    if command -v node &>/dev/null; then
        VER=$(node --version | grep -oP '\d+' | head -1)
        if [[ "$VER" -ge 18 ]]; then
            ok "Node.js v$(node --version) disponible"
            return 0
        fi
    fi
    info "Instalando Node.js 20..."
    case "$PKG_MGR" in
        apt)
            curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
            sudo apt-get install -y nodejs
            ;;
        dnf)    sudo dnf install -y nodejs ;;
        pacman) sudo pacman -S --noconfirm nodejs npm ;;
        brew)   brew install node@20 ;;
        *)      err "No se puede instalar Node.js automáticamente"; exit 1 ;;
    esac
}

# ─── Verificar Redis ─────────────────────────────────────────────────────────
check_redis() {
    if command -v redis-server &>/dev/null; then
        ok "Redis disponible"
        return 0
    fi
    info "Instalando Redis..."
    case "$PKG_MGR" in
        apt)    sudo apt-get install -y redis-server ;;
        dnf)    sudo dnf install -y redis ;;
        pacman) sudo pacman -S --noconfirm redis ;;
        brew)   brew install redis ;;
    esac
}

# ─── Instalar dependencias Python ────────────────────────────────────────────
install_python_deps() {
    info "Creando entorno virtual Python en $VENV_DIR..."
    "$PYTHON_CMD" -m venv "$VENV_DIR"
    source "$VENV_DIR/bin/activate"
    pip install --upgrade pip -q
    info "Instalando dependencias Python (esto puede tardar varios minutos)..."
    pip install -r "$SPATI_DIR/inundaciones/requirements.txt" -q 2>&1 | tee -a "$INSTALL_LOG"
    ok "Dependencias Python instaladas"
    deactivate
}

# ─── Instalar dependencias Node.js ───────────────────────────────────────────
install_node_deps() {
    info "Instalando dependencias Node.js..."
    cd "$SPATI_DIR/inundaciones/web-node/src"
    npm install --production 2>&1 | tee -a "$INSTALL_LOG"
    cd "$SPATI_DIR"
    ok "Dependencias Node.js instaladas"
}

# ─── Crear archivo .env si no existe ─────────────────────────────────────────
setup_env() {
    ENV_FILE="$SPATI_DIR/.env"
    if [[ ! -f "$ENV_FILE" ]]; then
        info "Creando archivo de configuración .env..."
        cat > "$ENV_FILE" <<-EOF
# SPATI — Configuración del Sistema
MICROBIT_PORT=/dev/ttyACM0
PORT=3000
FASTAPI_URL=http://localhost:8000
LATITUDE=-34.6037
LONGITUDE=-58.3816
WINDY_API_KEY=
LOG_LEVEL=INFO
MAX_STORAGE_GB=10
EOF
        ok "Archivo .env creado"
    else
        ok "Archivo .env ya existe"
    fi
}

# ─── Crear directorios necesarios ────────────────────────────────────────────
setup_dirs() {
    mkdir -p "$SPATI_DIR/inundaciones/data"
    mkdir -p "$SPATI_DIR/inundaciones/logs"
    mkdir -p "$SPATI_DIR/inundaciones/backend-python/app/data"
    ok "Directorios creados"
}

# ─── Modo Docker ─────────────────────────────────────────────────────────────
install_docker_mode() {
    info "Instalando con Docker Compose..."
    cd "$SPATI_DIR/inundaciones"
    docker-compose build --parallel 2>&1 | tee -a "$INSTALL_LOG"
    ok "Imágenes Docker construidas"
    cd "$SPATI_DIR"
}

# ─── Modo Directo ─────────────────────────────────────────────────────────────
install_direct_mode() {
    check_python
    check_node
    check_redis
    install_python_deps
    install_node_deps
}

# ═══════════════════════════════════════════════════════════════════════════
#  EJECUCIÓN PRINCIPAL
# ═══════════════════════════════════════════════════════════════════════════

log ""
log "${BOLD}Verificando dependencias del sistema...${RESET}"
log "──────────────────────────────────────────────────"

setup_dirs
setup_env

if check_docker; then
    log ""
    log "${BOLD}¿Usar Docker (recomendado) o modo directo?${RESET}"
    echo -e "  ${GREEN}[D]${RESET} Docker — Incluye PostgreSQL + Redis automático"
    echo -e "  ${YELLOW}[S]${RESET} Directo — Solo Python + Node.js locales"
    echo ""
    read -r -p "Selección [D/s]: " CHOICE
    CHOICE="${CHOICE:-D}"
    if [[ "${CHOICE,,}" == "d" ]]; then
        install_docker_mode
    else
        install_direct_mode
    fi
else
    install_direct_mode
fi

# ─── Crear acceso directo de inicio ──────────────────────────────────────────
cat > "$SPATI_DIR/START_SPATI.sh" <<'EOF'
#!/usr/bin/env bash
# Inicio rápido de SPATI
SPATI_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "$SPATI_DIR/START_USB.sh"
EOF
chmod +x "$SPATI_DIR/START_SPATI.sh"

log ""
log "${GREEN}${BOLD}╔═══════════════════════════════════════════════════╗${RESET}"
log "${GREEN}${BOLD}║         ¡Instalación completada con éxito!        ║${RESET}"
log "${GREEN}${BOLD}╚═══════════════════════════════════════════════════╝${RESET}"
log ""
log "Para iniciar SPATI:"
log "  ${CYAN}bash START_USB.sh${RESET}  o  ${CYAN}bash START_SPATI.sh${RESET}"
log ""
log "Dashboard en: ${BLUE}http://localhost:3000${RESET}"
log ""
