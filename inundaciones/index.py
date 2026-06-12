#!/usr/bin/env python3
"""
SPATI — Lanzador Principal
Abre cada módulo en su propia ventana de consola con colores y título.
Compatible Windows (cmd) y Linux (bash/xterm).
"""
import subprocess
import os
import sys
import time
import platform
import shutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PY_APP   = os.path.join(BASE_DIR, "backend-python", "app")
NODE_APP = os.path.join(BASE_DIR, "web-node", "src")
IS_WIN   = platform.system() == "Windows"

# ─── Colores ANSI (terminales Linux/macOS) ────────────────────────────────────
R  = "\033[91m"; G  = "\033[92m"; Y  = "\033[93m"
B  = "\033[94m"; M  = "\033[95m"; C  = "\033[96m"
W  = "\033[97m"; DIM= "\033[2m";  RST= "\033[0m"; BOLD="\033[1m"

def clr(text, color=W):
    return f"{color}{text}{RST}" if not IS_WIN else text

def clear():
    os.system("cls" if IS_WIN else "clear")

def banner():
    clear()
    print(clr("╔══════════════════════════════════════════════════════════╗", B))
    print(clr("║", B) + clr("   SPATI  —  Sistema de Predicción de Inundaciones     ", BOLD+C) + clr("  ║", B))
    print(clr("║", B) + clr("       Consola Principal · República Argentina          ", DIM)   + clr("║", B))
    print(clr("╠══════════════════════════════════════════════════════════╣", B))
    # Estado de procesos
    running = check_processes()
    row = lambda icon, name, up: (
        clr("║", B) + f"  {icon}  {name:<34}" +
        (clr("● ACTIVO  ", G) if up else clr("○ INACTIVO", R)) +
        clr("║", B)
    )
    print(row("🤖", "Core IA (FastAPI :8000)",      is_port_open(8000)))
    print(row("🌐", "Dashboard Node.js (:3000)",     is_port_open(3000)))
    print(row("🛰️ ", "API Handler (NASA/Windy/OM)",  "apis_handler" in running))
    print(row("📊", "Monitor IA (simplificado)",     "ia_monitor"   in running))
    print(clr("╠══════════════════════════════════════════════════════════╣", B))
    print(clr("║", B) + clr("  Opciones de lanzamiento:", BOLD) + " "*34 + clr("║", B))
    options = [
        ("1", Y,  "Core IA — servidor principal (uvicorn)"),
        ("2", C,  "Core IA — Debug detallado (ventana aparte)"),
        ("3", M,  "Monitor IA — Vista simplificada en tiempo real"),
        ("4", G,  "API Handler — NASA / Windy / OpenMeteo"),
        ("5", B,  "Dashboard Web — Node.js (Puerto 3000)"),
        ("6", W,  "━━ INICIAR TODO EL SISTEMA ━━"),
        ("7", R,  "Detener todos los procesos"),
        ("8", DIM,"Salir"),
    ]
    for key, col, desc in options:
        print(clr("║", B) + f"  [{clr(key, col+BOLD)}] {desc:<49}" + clr("║", B))
    print(clr("╚══════════════════════════════════════════════════════════╝", B))

def is_port_open(port):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("localhost", port)) == 0

def check_processes():
    try:
        if IS_WIN:
            out = subprocess.check_output("tasklist", shell=True, text=True, stderr=subprocess.DEVNULL)
        else:
            out = subprocess.check_output("ps aux", shell=True, text=True, stderr=subprocess.DEVNULL)
        return out.lower()
    except:
        return ""

_procs = []

def open_window(title, cmd, cwd, color_code="0A"):
    """Abre una nueva ventana de consola con título y color."""
    global _procs
    if IS_WIN:
        full = f'start "{title}" cmd /k "color {color_code} && cd /d "{cwd}" && {cmd}"'
        p = subprocess.Popen(full, shell=True, cwd=cwd)
    else:
        # Linux: intentar gnome-terminal, luego xterm
        term = shutil.which("gnome-terminal") or shutil.which("xterm") or shutil.which("konsole")
        if term and "gnome" in term:
            full = f'gnome-terminal --title="{title}" -- bash -c "{cmd}; exec bash"'
        elif term and "xterm" in term:
            full = f'xterm -title "{title}" -e bash -c "{cmd}; exec bash" &'
        elif term and "konsole" in term:
            full = f'konsole --title "{title}" -e bash -c "{cmd}; exec bash" &'
        else:
            # Fallback: ejecutar en background con output a archivo de log
            log_file = os.path.join(BASE_DIR, f"logs_{title.replace(' ','_')}.txt")
            full = f'bash -c "{cmd}" > "{log_file}" 2>&1 &'
        p = subprocess.Popen(full, shell=True, cwd=cwd)
    _procs.append(p)
    return p

def launch_core_ia():
    open_window(
        "SPATI 🤖 Core IA — SERVIDOR PRINCIPAL",
        "python -m uvicorn core_ia:app --host 0.0.0.0 --port 8000 --log-level info",
        PY_APP, "0A"
    )
    print(clr("[✓] Core IA lanzado en ventana separada → Puerto 8000", G))

def launch_core_ia_debug():
    env_prefix = "set LOG_MODE=debug && " if IS_WIN else "LOG_MODE=debug "
    open_window(
        "SPATI 🐛 Core IA — DEBUG DETALLADO",
        f"{env_prefix}python -m uvicorn core_ia:app --host 0.0.0.0 --port 8000 --log-level debug",
        PY_APP, "04"
    )
    print(clr("[✓] Core IA Debug lanzado (modo verbose)", Y))

def launch_monitor():
    open_window(
        "SPATI 📊 Monitor IA — VISTA SIMPLIFICADA",
        "python ia_monitor.py",
        PY_APP, "03"
    )
    print(clr("[✓] Monitor IA simplificado lanzado", C))

def launch_apis():
    open_window(
        "SPATI 🛰️  API Handler — NASA / Windy / OpenMeteo",
        "python apis_handler.py",
        PY_APP, "0D"
    )
    print(clr("[✓] API Handler lanzado en ventana separada", M))

def launch_node():
    open_window(
        "SPATI 🖥️  Dashboard Web — Node.js Puerto 3000",
        "node server.js",
        NODE_APP, "0E"
    )
    print(clr("[✓] Dashboard Node.js lanzado → http://localhost:3000", G))

def launch_all():
    print(clr("\n  Iniciando todos los módulos SPATI...\n", BOLD+W))
    time.sleep(0.3)
    launch_core_ia()
    time.sleep(1)
    launch_monitor()
    time.sleep(0.5)
    launch_apis()
    time.sleep(0.5)
    launch_node()
    print(clr("\n  ✓ Sistema completo iniciado.", BOLD+G))
    print(clr("  Dashboard: http://localhost:3000", C))
    print(clr("  Core IA:   http://localhost:8000/docs\n", C))

def stop_all():
    global _procs
    print(clr("\n  Deteniendo procesos...", Y))
    for p in _procs:
        try:
            p.terminate()
        except:
            pass
    _procs = []
    # También matar por puerto
    if not IS_WIN:
        os.system("fuser -k 8000/tcp 3000/tcp 2>/dev/null")
    else:
        os.system("netstat -ano | findstr :8000")
    print(clr("  Todos los procesos detenidos.", G))

def main():
    while True:
        banner()
        try:
            op = input(clr("\n  Opción » ", BOLD+W)).strip()
        except (KeyboardInterrupt, EOFError):
            stop_all()
            sys.exit(0)

        if   op == "1": launch_core_ia();    time.sleep(1)
        elif op == "2": launch_core_ia_debug(); time.sleep(1)
        elif op == "3": launch_monitor();    time.sleep(1)
        elif op == "4": launch_apis();       time.sleep(1)
        elif op == "5": launch_node();       time.sleep(1)
        elif op == "6": launch_all();        time.sleep(2)
        elif op == "7": stop_all();          time.sleep(1.5)
        elif op == "8":
            print(clr("\n  Saliendo del menú principal (los procesos activos continúan).\n", DIM))
            sys.exit(0)
        else:
            print(clr("  Opción no válida.", R))
            time.sleep(0.8)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(clr("\n  Interrumpido por el usuario.", Y))
        sys.exit(0)
