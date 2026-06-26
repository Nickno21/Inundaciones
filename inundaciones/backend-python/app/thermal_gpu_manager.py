"""
thermal_gpu_manager.py
Monitoreo térmico y gestión de recursos CPU/GPU para SPATI.
Auto-throttle cuando la temperatura es alta, maximiza uso en condiciones normales.
"""
import os
import sys
import time
import math
import asyncio
import threading
import logging
import psutil

log = logging.getLogger("ThermalManager")

# ── Intentar importar herramientas de GPU ──────────────────────────────────
try:
    import pynvml
    pynvml.nvmlInit()
    NVML_OK = True
    N_GPUS = pynvml.nvmlDeviceGetCount()
except Exception:
    NVML_OK = False
    N_GPUS = 0

try:
    import torch
    TORCH_OK = True
    CUDA_OK  = torch.cuda.is_available()
    if CUDA_OK:
        torch.backends.cudnn.benchmark       = True
        torch.backends.cudnn.deterministic   = False
        torch.backends.cuda.matmul.allow_tf32= True
        torch.backends.cudnn.allow_tf32      = True
except Exception:
    TORCH_OK = CUDA_OK = False

# ── Umbrales térmicos ──────────────────────────────────────────────────────
CPU_WARN_C  = 72.0    # °C  → reducir carga
CPU_CRIT_C  = 85.0    # °C  → descanso forzado
GPU_WARN_C  = 75.0
GPU_CRIT_C  = 88.0
REST_SEC    = 12.0    # segundos de descanso forzado
POLL_SEC    = 4.0     # intervalo de muestreo

# ── Estado compartido ──────────────────────────────────────────────────────
_state = {
    "cpu_temp"     : 0.0,
    "gpu_temp"     : 0.0,
    "cpu_pct"      : 0.0,
    "ram_pct"      : 0.0,
    "throttled"    : False,
    "resting"      : False,
    "rest_until"   : 0.0,
    "n_cpus"       : psutil.cpu_count(logical=True),
    "n_physical"   : psutil.cpu_count(logical=False) or 1,
    "cuda_ok"      : CUDA_OK,
    "n_gpus"       : N_GPUS,
    "gpu_mem_used" : 0,
    "gpu_mem_total": 0,
}

_lock = threading.Lock()

# ── Lectura de temperatura CPU ─────────────────────────────────────────────
def _read_cpu_temp() -> float:
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            # Linux sin lm-sensors: leer /sys/class/thermal
            for tz in range(8):
                p = f"/sys/class/thermal/thermal_zone{tz}/temp"
                if os.path.exists(p):
                    with open(p) as f:
                        return float(f.read().strip()) / 1000.0
            return 50.0
        # Preferir coretemp / cpu_thermal / k10temp
        for key in ("coretemp", "cpu_thermal", "k10temp", "acpitz"):
            if key in temps:
                vals = [t.current for t in temps[key] if t.current > 0]
                if vals:
                    return max(vals)
        # Usar la primera disponible
        for entries in temps.values():
            vals = [t.current for t in entries if t.current > 0]
            if vals:
                return max(vals)
    except Exception:
        pass
    return 50.0

def _read_gpu_temp() -> float:
    if not NVML_OK:
        return 0.0
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        return float(pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU))
    except Exception:
        return 0.0

def _read_gpu_mem():
    if not NVML_OK:
        return 0, 0
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        return info.used // (1024**2), info.total // (1024**2)
    except Exception:
        return 0, 0

# ── Bucle de monitoreo (hilo separado) ────────────────────────────────────
def _monitor_loop():
    while True:
        cpu_t = _read_cpu_temp()
        gpu_t = _read_gpu_temp()
        cpu_p = psutil.cpu_percent(interval=None)
        ram_p = psutil.virtual_memory().percent
        gm_u, gm_t = _read_gpu_mem()
        now = time.time()

        throttle = cpu_t >= CPU_WARN_C or gpu_t >= GPU_WARN_C
        resting  = cpu_t >= CPU_CRIT_C or gpu_t >= GPU_CRIT_C

        with _lock:
            _state["cpu_temp"]     = round(cpu_t, 1)
            _state["gpu_temp"]     = round(gpu_t, 1)
            _state["cpu_pct"]      = round(cpu_p, 1)
            _state["ram_pct"]      = round(ram_p, 1)
            _state["gpu_mem_used"] = gm_u
            _state["gpu_mem_total"]= gm_t
            _state["throttled"]    = throttle

            if resting and not _state["resting"]:
                _state["resting"]    = True
                _state["rest_until"] = now + REST_SEC
                log.warning(f"[Thermal] DESCANSO FORZADO: CPU={cpu_t}°C GPU={gpu_t}°C")

            if _state["resting"] and now >= _state["rest_until"]:
                _state["resting"] = False
                log.info("[Thermal] Descanso completado, reanudando entrenamiento.")

        time.sleep(POLL_SEC)

_monitor_thread = threading.Thread(target=_monitor_loop, daemon=True, name="ThermalMonitor")
_monitor_thread.start()

# ── API pública ────────────────────────────────────────────────────────────
def get_state() -> dict:
    with _lock:
        return dict(_state)

def is_resting() -> bool:
    with _lock:
        return _state["resting"]

def is_throttled() -> bool:
    with _lock:
        return _state["throttled"]

def wait_if_resting():
    """Bloquear el hilo actual hasta que termine el período de descanso."""
    while True:
        with _lock:
            if not _state["resting"]:
                return
            remaining = max(0, _state["rest_until"] - time.time())
        time.sleep(min(remaining + 0.1, 1.0))

async def async_wait_if_resting():
    """Versión async de wait_if_resting."""
    while True:
        with _lock:
            if not _state["resting"]:
                return
            remaining = max(0, _state["rest_until"] - time.time())
        await asyncio.sleep(min(remaining + 0.1, 0.5))

def maximize_cpu():
    """Configurar PyTorch y el proceso para usar todos los núcleos disponibles."""
    if not TORCH_OK:
        return
    n = psutil.cpu_count(logical=True)
    torch.set_num_threads(n)
    torch.set_num_interop_threads(max(1, n // 2))
    log.info(f"[Thermal] CPU threads: {n} (interop: {n//2})")

def maximize_gpu():
    """Habilitar optimizaciones máximas de CUDA si está disponible."""
    if not (TORCH_OK and CUDA_OK):
        return
    torch.cuda.empty_cache()
    if hasattr(torch.cuda, "set_per_process_memory_fraction"):
        torch.cuda.set_per_process_memory_fraction(0.92)
    log.info(f"[Thermal] CUDA OK: {torch.cuda.get_device_name(0)}")

def get_optimal_batch_size(base: int = 64) -> int:
    """Ajustar batch size según temperatura y recursos disponibles."""
    with _lock:
        t = _state["throttled"]
        r = _state["resting"]
    if r:
        return max(8, base // 8)
    if t:
        return max(16, base // 2)
    return base

def get_training_intensity() -> float:
    """Retorna factor 0.0–1.0 de intensidad permitida de entrenamiento."""
    with _lock:
        cpu_t = _state["cpu_temp"]
        gpu_t = _state["gpu_temp"]
        resting = _state["resting"]
    if resting:
        return 0.0
    cpu_f = max(0.0, 1.0 - (cpu_t - CPU_WARN_C) / (CPU_CRIT_C - CPU_WARN_C)) if cpu_t > CPU_WARN_C else 1.0
    gpu_f = max(0.0, 1.0 - (gpu_t - GPU_WARN_C) / (GPU_CRIT_C - GPU_WARN_C)) if gpu_t > GPU_WARN_C else 1.0
    return round(min(cpu_f, gpu_f), 2)

# Inicializar al importar
maximize_cpu()
maximize_gpu()
