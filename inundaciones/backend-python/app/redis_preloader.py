"""
redis_preloader.py — SPATI
Precarga datos relevantes de la base de datos SQLite en Redis al iniciar.
Objetivo: delay mínimo en predicciones en tiempo real (especialmente bajo lluvia).

Estrategia de cacheo:
  • Estadísticas de referencia (mean/std/percentiles) → TTL 6h
  • Últimas 1000 lecturas de telemetría (buffer circular) → TTL 30min
  • Percentiles de riesgo histórico → TTL 12h
  • Modelo de curva CN por mes → TTL 24h
  • Umbrales dinámicos por zona → TTL 1h
"""

import os, json, time, math, logging, asyncio
from typing import Optional
import numpy as np
import aiosqlite
import redis.asyncio as redis

log = logging.getLogger("RedisPreloader")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
DB_PATH   = os.path.join(os.path.dirname(__file__), "data", "core_ia_massive.db")

_redis_client: Optional[redis.Redis] = None

async def _get_redis() -> redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(REDIS_URL, decode_responses=True)
    return _redis_client

# ─────────────────────────────────────────────────────────────────────────────
# COLUMNAS CRÍTICAS PARA PREDICCIÓN EN TIEMPO REAL
# ─────────────────────────────────────────────────────────────────────────────
CRITICAL_COLS = [
    "lluvia_mm", "humedad_suelo_1", "humedad_suelo_2", "humedad_suelo_3",
    "nivel_vaso", "presion_atm", "viento_vel", "smap_moisture", "ndwi_index",
    "runoff_mm", "infiltration_mm", "saturation_index", "hydro_risk"
]

# ─────────────────────────────────────────────────────────────────────────────
# UTILIDADES
# ─────────────────────────────────────────────────────────────────────────────
def _safe_stats(arr: list) -> dict:
    if not arr:
        return {"mean": 0, "std": 1, "p25": 0, "p50": 0, "p75": 0, "p95": 0, "p99": 0, "max": 0}
    a = np.array(arr, dtype=float)
    return {
        "mean": float(np.mean(a)),
        "std" : float(np.std(a) + 1e-9),
        "p25" : float(np.percentile(a, 25)),
        "p50" : float(np.percentile(a, 50)),
        "p75" : float(np.percentile(a, 75)),
        "p95" : float(np.percentile(a, 95)),
        "p99" : float(np.percentile(a, 99)),
        "max" : float(np.max(a)),
    }

# ─────────────────────────────────────────────────────────────────────────────
# CARGA DE ESTADÍSTICAS DE REFERENCIA
# ─────────────────────────────────────────────────────────────────────────────
async def preload_reference_stats(r: redis.Redis):
    """Estadísticas globales de cada feature para normalización rápida."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            stats_all = {}
            for col in CRITICAL_COLS:
                async with db.execute(f"SELECT {col} FROM flood_telemetry WHERE {col} IS NOT NULL") as cur:
                    vals = [row[0] async for row in cur]
                stats_all[col] = _safe_stats(vals)

        await r.set("ref_stats", json.dumps(stats_all), ex=21600)  # 6h TTL
        log.info(f"[Preloader] ref_stats cargado ({len(CRITICAL_COLS)} columnas)")
    except Exception as e:
        log.error(f"[Preloader] ref_stats error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# PERCENTILES DE RIESGO HISTÓRICO (para comparar con predicción actual)
# ─────────────────────────────────────────────────────────────────────────────
async def preload_risk_percentiles(r: redis.Redis):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT hydro_risk FROM flood_telemetry WHERE hydro_risk IS NOT NULL") as cur:
                risks = [row[0] async for row in cur]

        if risks:
            pct = {
                "p50": float(np.percentile(risks, 50)),
                "p75": float(np.percentile(risks, 75)),
                "p90": float(np.percentile(risks, 90)),
                "p95": float(np.percentile(risks, 95)),
                "p99": float(np.percentile(risks, 99)),
                "above_0_25_pct": round(sum(1 for r_ in risks if r_ > 0.25) / len(risks), 4),
                "above_0_50_pct": round(sum(1 for r_ in risks if r_ > 0.50) / len(risks), 4),
                "above_0_75_pct": round(sum(1 for r_ in risks if r_ > 0.75) / len(risks), 4),
                "n_samples": len(risks),
            }
            await r.set("risk_percentiles_hist", json.dumps(pct), ex=43200)  # 12h
            log.info(f"[Preloader] risk_percentiles cargado ({len(risks):,} muestras)")
    except Exception as e:
        log.error(f"[Preloader] risk_percentiles error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# BUFFER CIRCULAR DE ÚLTIMAS LECTURAS (para predicción en tiempo real)
# ─────────────────────────────────────────────────────────────────────────────
async def preload_recent_buffer(r: redis.Redis, n: int = 1000):
    """
    Carga las últimas N lecturas en Redis como lista JSON.
    Permite acceso O(1) al historial reciente sin tocar SQLite.
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT timestamp, lluvia_mm, humedad_suelo_1, nivel_vaso, "
                "runoff_mm, saturation_index, hydro_risk "
                "FROM flood_telemetry ORDER BY timestamp DESC LIMIT ?", (n,)
            ) as cur:
                rows = [dict(r_) async for r_ in cur]

        # Guardar como lista comprimida (más nuevo primero)
        await r.set("recent_telemetry_buffer", json.dumps(rows), ex=1800)  # 30min
        log.info(f"[Preloader] recent_buffer cargado ({len(rows)} registros)")
    except Exception as e:
        log.error(f"[Preloader] recent_buffer error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# UMBRALES DINÁMICOS POR NIVEL DE ALERTA (calculados desde el histórico)
# ─────────────────────────────────────────────────────────────────────────────
async def preload_dynamic_thresholds(r: redis.Redis):
    """
    Calcula umbrales dinámicos de lluvia y nivel de agua que históricamente
    preceden a eventos de inundación (hydro_risk > 0.50).
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            # Eventos de riesgo alto
            async with db.execute(
                "SELECT lluvia_mm, nivel_vaso, humedad_suelo_1 "
                "FROM flood_telemetry WHERE hydro_risk > 0.50"
            ) as cur:
                flood_rows = [row async for row in cur]

            # Eventos normales
            async with db.execute(
                "SELECT lluvia_mm, nivel_vaso, humedad_suelo_1 "
                "FROM flood_telemetry WHERE hydro_risk < 0.25"
            ) as cur:
                normal_rows = [row async for row in cur]

        def pct_col(rows, idx, p):
            vals = [r[idx] for r in rows if r[idx] is not None]
            return float(np.percentile(vals, p)) if vals else 0.0

        thresholds = {
            # Lluvia que precede eventos de riesgo alto (P25 de esos eventos)
            "rain_alert_yellow_mm" : pct_col(flood_rows,  0, 20),
            "rain_alert_orange_mm" : pct_col(flood_rows,  0, 50),
            "rain_alert_red_mm"    : pct_col(flood_rows,  0, 80),
            # Nivel de agua crítico
            "water_level_alert_cm" : pct_col(flood_rows,  1, 25),
            "water_level_crit_cm"  : pct_col(flood_rows,  1, 75),
            # Humedad del suelo crítica
            "soil_moist_sat_pct"   : pct_col(flood_rows,  2, 25),
            # Normal baseline
            "rain_normal_p95_mm"   : pct_col(normal_rows, 0, 95),
            "computed_at"          : time.time(),
        }
        await r.set("dynamic_thresholds", json.dumps(thresholds), ex=3600)  # 1h
        log.info(f"[Preloader] dynamic_thresholds: lluvia_roja={thresholds['rain_alert_red_mm']:.1f}mm "
                 f"nivel_crit={thresholds['water_level_crit_cm']:.1f}cm")
    except Exception as e:
        log.error(f"[Preloader] dynamic_thresholds error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# CURVA CN POR MES (estacionalidad de la cuenca Maldonado)
# ─────────────────────────────────────────────────────────────────────────────
async def preload_seasonal_cn(r: redis.Redis):
    """
    Curva Number promedio por mes, calculada desde humedad histórica mensual.
    Permite ajuste inmediato del modelo hidrológico según la época del año.
    """
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT strftime('%m', timestamp) as mes, AVG(humedad_suelo_1) as avg_h "
                "FROM flood_telemetry GROUP BY mes"
            ) as cur:
                monthly = {row[0]: row[1] async for row in cur}

        cn_by_month = {}
        BASE_CN = 78.0
        for m in range(1, 13):
            key = f"{m:02d}"
            avg_h = monthly.get(key, 50.0) or 50.0
            # Ajuste AMC
            if avg_h < 30:
                cn = BASE_CN / (2.281 - 0.01281 * BASE_CN)
            elif avg_h > 70:
                cn = BASE_CN / (0.427 + 0.00573 * BASE_CN)
            else:
                cn = BASE_CN
            cn_by_month[m] = round(cn, 2)

        await r.set("cn_by_month", json.dumps(cn_by_month), ex=86400)  # 24h
        log.info(f"[Preloader] cn_by_month cargado: {cn_by_month}")
    except Exception as e:
        log.error(f"[Preloader] cn_by_month error: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# FUNCIÓN PRINCIPAL
# ─────────────────────────────────────────────────────────────────────────────
async def preload_all(force: bool = False):
    """
    Ejecuta todas las precargas en Redis en paralelo.
    Si force=False y ya existen las claves principales, omite.
    """
    try:
        r = await _get_redis()

        # Verificar si ya está cargado
        if not force:
            exists = await r.exists("ref_stats")
            if exists:
                log.info("[Preloader] Redis ya precargado. Omitiendo (usar force=True para forzar).")
                return

        t0 = time.time()
        log.info("[Preloader] Iniciando precarga de Redis desde SQLite...")

        await asyncio.gather(
            preload_reference_stats(r),
            preload_risk_percentiles(r),
            preload_recent_buffer(r),
            preload_dynamic_thresholds(r),
            preload_seasonal_cn(r),
            return_exceptions=True
        )

        elapsed = time.time() - t0
        log.info(f"[Preloader] ✓ Precarga completa en {elapsed:.2f}s")

    except Exception as e:
        log.error(f"[Preloader] Error general: {e}")

async def refresh_recent_buffer():
    """Actualiza solo el buffer reciente (llamar cada vez que llega telemetría nueva)."""
    try:
        r = await _get_redis()
        await preload_recent_buffer(r, n=1000)
    except Exception as e:
        log.error(f"[Preloader] refresh_recent_buffer error: {e}")

async def get_ref_stats() -> dict:
    """Retorna estadísticas de referencia desde Redis (sin tocar DB)."""
    r = await _get_redis()
    raw = await r.get("ref_stats")
    return json.loads(raw) if raw else {}

async def get_dynamic_thresholds() -> dict:
    """Retorna umbrales dinámicos desde Redis."""
    r = await _get_redis()
    raw = await r.get("dynamic_thresholds")
    return json.loads(raw) if raw else {}

async def get_recent_buffer() -> list:
    """Retorna el buffer circular de lecturas recientes."""
    r = await _get_redis()
    raw = await r.get("recent_telemetry_buffer")
    return json.loads(raw) if raw else []
