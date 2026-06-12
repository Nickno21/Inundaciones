#!/usr/bin/env python3
"""
SPATI — Monitor Simplificado del Core IA
Muestra en tiempo real el estado del entrenamiento y predicciones
sin el ruido técnico del debug completo.
"""
import os
import sys
import time
import platform
import requests

API_URL   = os.getenv("FASTAPI_URL", "http://localhost:8000")
INTERVAL  = float(os.getenv("MONITOR_INTERVAL", "2"))
IS_WIN    = platform.system() == "Windows"

# Colores ANSI
def c(txt, code): return f"\033[{code}m{txt}\033[0m"
G = lambda t: c(t, "92"); R = lambda t: c(t, "91"); Y = lambda t: c(t, "93")
B = lambda t: c(t, "94"); C = lambda t: c(t, "96"); W = lambda t: c(t, "97")
D = lambda t: c(t, "2");  BOLD = lambda t: c(t, "1")

RISK_COLOR = {"BAJO": G, "MEDIO": Y, "ALTO": lambda t: c(t,"93"), "CRITICO": R}
LEVEL_BAR  = {"BAJO": "█░░░", "MEDIO": "██░░", "ALTO": "███░", "CRITICO": "████"}

seen_logs  = 0
log_buffer = []

def clear():
    os.system("cls" if IS_WIN else "clear")

def bar(pct, width=30, color=92):
    filled = int(width * pct / 100)
    b = "█" * filled + "░" * (width - filled)
    return c(b, str(color))

def fetch(endpoint, **params):
    try:
        r = requests.get(f"{API_URL}{endpoint}", params=params, timeout=3)
        return r.json() if r.ok else None
    except:
        return None

def draw():
    global seen_logs, log_buffer
    clear()

    status  = fetch("/status")
    brain   = fetch("/brain-status")
    logs_r  = fetch("/training-logs", since=seen_logs)
    storage = fetch("/storage")

    # ── Header ────────────────────────────────────────────────────────────────
    print(B(BOLD("╔══════════════════════════════════════════════════════════════╗")))
    print(B("║") + C(BOLD("  SPATI · Monitor Core IA — Vista Simplificada                ")) + B("║"))
    print(B("╠══════════════════════════════════════════════════════════════╣"))

    # ── Estado general ────────────────────────────────────────────────────────
    if status:
        risk_score  = float(status.get("current_risk_score") or 0)
        risk_level  = status.get("risk_level", "—")
        exact_prob  = float(status.get("exact_probability_pct") or risk_score / 250 * 100)
        alert_level = status.get("alert_level", "—")
        ai_status   = status.get("ai_engine", "—")

        risk_col = RISK_COLOR.get(risk_level, W)
        lv_bar   = LEVEL_BAR.get(risk_level, "    ")

        trained  = brain.get("trained", False) if brain else False

        print(B("║") + f"  Estado IA : {G('ENTRENADO') if trained else Y('ENTRENANDO...')} " +
              D(f"({ai_status[:30]})") + B("║"))
        print(B("║") + f"  Nivel de riesgo  : {risk_col(BOLD(risk_level))} {lv_bar}" + " " * 22 + B("║"))
        print(B("║") + f"  Probabilidad     : {BOLD(f'{exact_prob:.2f}%')}" + " " * 38 + B("║"))
        print(B("║") + f"  Score bruto      : {Y(f'{risk_score:.3f}')}" + " " * 40 + B("║"))
        print(B("║") + f"  Alerta global    : {(R if alert_level == 'CRITICAL' else G)(alert_level)}" + " " * 38 + B("║"))
        print(B("║") + "  " + bar(exact_prob, 58) + "  " + B("║"))
    else:
        print(B("║") + R("  Core IA no disponible — esperando conexión...") + " " * 15 + B("║"))

    # ── Almacenamiento ────────────────────────────────────────────────────────
    print(B("╠══════════════════════════════════════════════════════════════╣"))
    if storage:
        used    = storage.get("used_mb", 0)
        limit   = storage.get("limit_mb", 0)
        pct_s   = storage.get("pct", 0)
        files   = storage.get("files", 0)
        col_s   = 91 if pct_s > 85 else (93 if pct_s > 60 else 92)
        print(B("║") + f"  Almacenamiento : {c(f'{used:.1f} MB', str(col_s))} / {limit:.0f} MB  " +
              f"({c(f'{pct_s:.1f}%', str(col_s))}) · {files} archivos" + " " * 5 + B("║"))
        print(B("║") + "  " + bar(pct_s, 58, col_s) + "  " + B("║"))
    else:
        print(B("║") + D("  Sin datos de almacenamiento disponibles") + " " * 22 + B("║"))

    # ── Logs recientes ────────────────────────────────────────────────────────
    print(B("╠══════════════════════════════════════════════════════════════╣"))
    print(B("║") + BOLD("  Registro de entrenamiento (últimas 10 entradas):") + " " * 12 + B("║"))

    if logs_r and logs_r.get("logs"):
        new_entries = logs_r["logs"]
        seen_logs += len(new_entries)
        log_buffer.extend(new_entries)
        if len(log_buffer) > 50:
            log_buffer = log_buffer[-50:]

    recent = log_buffer[-10:]
    for entry in recent:
        level = entry.get("level", "INFO")
        msg   = entry.get("msg", "")[:54]
        t     = entry.get("time", "")
        col   = {"OK": "92", "SUCCESS": "92", "WARN": "93", "ERROR": "91", "INFO": "2"}.get(level, "97")
        icon  = {"OK": "✓", "SUCCESS": "★", "WARN": "!", "ERROR": "✗", "INFO": "·"}.get(level, " ")
        print(B("║") + f"  {D(t)} {c(icon, col)} {c(msg.ljust(55), col)}" + B("║"))

    remaining = 10 - len(recent)
    for _ in range(remaining):
        print(B("║") + " " * 64 + B("║"))

    # ── Footer ────────────────────────────────────────────────────────────────
    print(B("╠══════════════════════════════════════════════════════════════╣"))
    ts = time.strftime("%H:%M:%S")
    print(B("║") + D(f"  Actualizado: {ts}  ·  Ctrl+C para salir  ·  Intervalo: {INTERVAL}s") + " " * 6 + B("║"))
    print(B("╚══════════════════════════════════════════════════════════════╝"))

def main():
    print(C(BOLD("\nSPATI — Monitor IA iniciado. Conectando a Core IA...")))
    time.sleep(1)
    while True:
        try:
            draw()
        except Exception as e:
            clear()
            print(R(f"  Error en monitor: {e}"))
            print(D("  Reintentando..."))
        time.sleep(INTERVAL)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n  Monitor detenido.")
        sys.exit(0)
