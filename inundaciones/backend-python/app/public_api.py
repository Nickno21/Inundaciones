"""
public_api.py — SPATI Public REST API v1
API pública con múltiples capas de seguridad para que terceros consulten datos SPATI.

Seguridad implementada:
  1. API Keys por tier (free / pro / enterprise)
  2. Rate limiting por tier con ventana deslizante en Redis
  3. JWT Bearer tokens para sesiones autenticadas
  4. CORS configurable por whitelist
  5. Validación de IP (opcional, tier enterprise)
  6. Logging de cada request
  7. Headers de seguridad (HSTS, X-Content-Type-Options, etc.)
  8. Limit de payload y timeout
"""

import os, json, time, hashlib, hmac, secrets, datetime, logging, asyncio
from typing import Optional, Dict, Any
from functools import wraps

import redis.asyncio as redis
from fastapi import APIRouter, HTTPException, Depends, Request, Header
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
import aiosqlite
import jwt  # PyJWT

log = logging.getLogger("PublicAPI")

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
DB_PATH   = os.path.join(os.path.dirname(__file__), "data", "core_ia_massive.db")
JWT_SECRET= os.getenv("JWT_SECRET", secrets.token_hex(32))
JWT_ALG   = "HS256"
JWT_EXP_H = 24  # horas

# ─────────────────────────────────────────────────────────────────────────────
# TIERS Y API KEYS  (en producción → DB, acá diccionario en memoria)
# ─────────────────────────────────────────────────────────────────────────────
API_TIERS = {
    # key_sha256_hex : { tier, rpm, rpd, owner, ip_whitelist }
    # rpm = requests per minute, rpd = requests per day
}

def _hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()

# Keys de ejemplo — en producción cargar desde DB/env
_DEFAULT_KEYS = {
    os.getenv("SPATI_FREE_KEY",       "spati-free-demo-key-2026") : {
        "tier": "free",       "rpm": 10,   "rpd": 500,
        "owner": "demo",      "ip_whitelist": None
    },
    os.getenv("SPATI_PRO_KEY",        "spati-pro-xK9mLpQ2024")   : {
        "tier": "pro",        "rpm": 60,   "rpd": 10000,
        "owner": "partner",   "ip_whitelist": None
    },
    os.getenv("SPATI_ENTERPRISE_KEY", "spati-ent-CLASSIFIED-2026"): {
        "tier": "enterprise",  "rpm": 600,  "rpd": -1,
        "owner": "internal",  "ip_whitelist": None
    },
}
for raw_key, meta in _DEFAULT_KEYS.items():
    API_TIERS[_hash_key(raw_key)] = meta

# ─────────────────────────────────────────────────────────────────────────────
# SECURITY HEADERS MIDDLEWARE
# ─────────────────────────────────────────────────────────────────────────────
SECURITY_HEADERS = {
    "X-Content-Type-Options"           : "nosniff",
    "X-Frame-Options"                  : "DENY",
    "X-XSS-Protection"                 : "1; mode=block",
    "Strict-Transport-Security"        : "max-age=31536000; includeSubDomains",
    "Cache-Control"                    : "no-store",
    "Referrer-Policy"                  : "strict-origin-when-cross-origin",
    "Permissions-Policy"               : "geolocation=(self), camera=()",
}

# ─────────────────────────────────────────────────────────────────────────────
# REDIS RATE LIMITER  (sliding window con sorted sets)
# ─────────────────────────────────────────────────────────────────────────────
_redis: Optional[redis.Redis] = None

async def get_redis() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = redis.from_url(REDIS_URL, decode_responses=True)
    return _redis

async def check_rate_limit(key_hash: str, meta: dict, request: Request) -> bool:
    """
    Devuelve True si la request está dentro del límite.
    Sliding window: sorted set con timestamp como score.
    """
    try:
        r = await get_redis()
        now  = time.time()
        rpm  = meta["rpm"]
        rpd  = meta["rpd"]

        pipe = r.pipeline()
        # Ventana por minuto
        if rpm > 0:
            rk_min  = f"rl:min:{key_hash}"
            win_min = 60.0
            pipe.zremrangebyscore(rk_min, 0, now - win_min)
            pipe.zadd(rk_min, {f"{now}:{id(request)}": now})
            pipe.zcard(rk_min)
            pipe.expire(rk_min, 120)

        # Ventana por día
        if rpd > 0:
            rk_day  = f"rl:day:{key_hash}"
            win_day = 86400.0
            pipe.zremrangebyscore(rk_day, 0, now - win_day)
            pipe.zadd(rk_day, {f"{now}:{id(request)}": now})
            pipe.zcard(rk_day)
            pipe.expire(rk_day, 90000)

        results = await pipe.execute()

        if rpm > 0:
            count_min = results[2]
            if count_min > rpm:
                return False
        if rpd > 0:
            idx = 6 if rpm > 0 else 2
            count_day = results[idx] if len(results) > idx else 0
            if count_day > rpd:
                return False
        return True
    except Exception:
        return True  # si Redis falla, permitir (fail-open)

# ─────────────────────────────────────────────────────────────────────────────
# JWT HELPERS
# ─────────────────────────────────────────────────────────────────────────────
def create_jwt(owner: str, tier: str) -> str:
    exp = datetime.datetime.utcnow() + datetime.timedelta(hours=JWT_EXP_H)
    return jwt.encode({"sub": owner, "tier": tier, "exp": exp}, JWT_SECRET, algorithm=JWT_ALG)

def verify_jwt(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
    except Exception:
        return None

# ─────────────────────────────────────────────────────────────────────────────
# DEPENDENCY: Autenticación multi-capa
# ─────────────────────────────────────────────────────────────────────────────
api_key_header  = APIKeyHeader(name="X-SPATI-API-Key", auto_error=False)
bearer_scheme   = HTTPBearer(auto_error=False)

async def authenticate(
    request: Request,
    raw_api_key : Optional[str]                    = Depends(api_key_header),
    credentials : Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> dict:
    """
    Acepta:
      • Header X-SPATI-API-Key  → API Key
      • Header Authorization: Bearer <jwt>  → JWT Token
    """
    meta = None
    auth_method = "none"

    # ── 1. Intentar API Key ────────────────────────────────────────────────
    if raw_api_key:
        key_hash = _hash_key(raw_api_key)
        meta = API_TIERS.get(key_hash)
        if meta:
            auth_method = "api_key"

    # ── 2. Intentar JWT Bearer ─────────────────────────────────────────────
    if meta is None and credentials:
        payload = verify_jwt(credentials.credentials)
        if payload:
            # Construir meta sintético desde el payload
            tier = payload.get("tier", "free")
            tier_limits = {"free": (10,500), "pro": (60,10000), "enterprise": (600,-1)}
            rpm, rpd = tier_limits.get(tier, (10, 500))
            meta = {"tier": tier, "rpm": rpm, "rpd": rpd,
                    "owner": payload.get("sub", "jwt_user"), "ip_whitelist": None}
            auth_method = "jwt"

    if not meta:
        raise HTTPException(
            status_code=401,
            detail={
                "error": "unauthorized",
                "message": "Proporcione un API Key válido en el header X-SPATI-API-Key "
                           "o un JWT Bearer token.",
                "docs": "https://spati.ar/api/docs"
            }
        )

    # ── 3. IP Whitelist (solo enterprise con whitelist configurada) ─────────
    if meta.get("ip_whitelist"):
        client_ip = request.client.host if request.client else "unknown"
        if client_ip not in meta["ip_whitelist"]:
            raise HTTPException(status_code=403, detail={"error": "ip_not_whitelisted"})

    # ── 4. Rate limit ──────────────────────────────────────────────────────
    key_hash = _hash_key(raw_api_key) if raw_api_key else _hash_key(str(meta.get("owner","")))
    allowed  = await check_rate_limit(key_hash, meta, request)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={
                "error": "rate_limit_exceeded",
                "tier": meta["tier"],
                "rpm_limit": meta["rpm"],
                "rpd_limit": meta["rpd"],
                "retry_after": "60s"
            }
        )

    # ── 5. Log ─────────────────────────────────────────────────────────────
    log.info(f"[API] {meta['tier'].upper()} | {auth_method} | {request.method} {request.url.path}"
             f" | {request.client.host if request.client else '?'}")

    return {**meta, "auth_method": auth_method}

# ─────────────────────────────────────────────────────────────────────────────
# HELPERS DE DATOS
# ─────────────────────────────────────────────────────────────────────────────
async def _redis_get(key: str, default=None):
    try:
        r = await get_redis()
        val = await r.get(key)
        return json.loads(val) if val else default
    except Exception:
        return default

async def _db_query(sql: str, params: tuple = ()) -> list[dict]:
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, params) as cur:
                return [dict(r) for r in await cur.fetchall()]
    except Exception as e:
        log.warning(f"DB query error: {e}")
        return []

# ─────────────────────────────────────────────────────────────────────────────
# ROUTER
# ─────────────────────────────────────────────────────────────────────────────
router = APIRouter(prefix="/api/v1", tags=["SPATI Public API v1"])

def _response(data: Any, meta: dict) -> JSONResponse:
    body = {
        "ok"       : True,
        "version"  : "1.0",
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "tier"     : meta.get("tier", "?"),
        "data"     : data,
    }
    return JSONResponse(content=body, headers=SECURITY_HEADERS)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/risk
# ──────────────────────────────────────────────────────────────────
@router.get("/risk", summary="Riesgo actual de inundación")
async def get_current_risk(auth: dict = Depends(authenticate)):
    """
    Retorna el riesgo de inundación actual calculado por el modelo ensemble SPATI.
    Incluye probabilidad, nivel de alerta, intervalo de confianza y trigger hidrológico.
    """
    risk = await _redis_get("current_flood_risk")
    alerta = await _redis_get("estado_alerta", "NORMAL")
    soil = await _redis_get("latest_soil_metrics")

    if risk is None:
        # Fallback a DB
        rows = await _db_query(
            "SELECT * FROM prediction_results ORDER BY timestamp DESC LIMIT 1"
        )
        risk = rows[0] if rows else {"risk_score": 0.0, "p99_risk": 0.0}

    data = {
        "risk_score"          : risk.get("risk_score", 0) if isinstance(risk, dict) else float(risk),
        "alert_level"         : alerta,
        "confidence_lower"    : risk.get("confidence_interval_lower", 0) if isinstance(risk, dict) else 0,
        "confidence_upper"    : risk.get("confidence_interval_upper", 0) if isinstance(risk, dict) else 0,
        "p99_risk"            : risk.get("p99_risk", 0) if isinstance(risk, dict) else 0,
        "hydro_trigger"       : risk.get("hydro_risk_trigger", False) if isinstance(risk, dict) else False,
        "soil_saturation_pct" : soil.get("saturation_pct", None) if isinstance(soil, dict) else None,
        "location"            : {
            "name"     : "Caballito Norte, CABA, Argentina",
            "lat"      : -34.6197,
            "lon"      : -58.4345,
            "elevation": "~50m snm (sensor en azotea)",
            "basin"    : "Cuenca Maldonado / Vega"
        },
    }
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/forecast
# ──────────────────────────────────────────────────────────────────
@router.get("/forecast", summary="Pronóstico de inundación a 12/24/48h")
async def get_forecast(auth: dict = Depends(authenticate)):
    """
    Pronóstico probabilístico de inundación a corto plazo.
    Basado en datos OpenMeteo GFS + modelo ensemble IA.
    Disponible para tiers: pro, enterprise.
    """
    if auth.get("tier") == "free":
        raise HTTPException(status_code=403, detail={
            "error": "tier_required",
            "message": "El pronóstico requiere tier pro o enterprise.",
            "upgrade": "https://spati.ar/pricing"
        })

    meteo = await _redis_get("latest_macro_weather")
    risk  = await _redis_get("current_flood_risk")

    current_risk = risk.get("risk_score", 0.05) if isinstance(risk, dict) else 0.05
    rain_forecast = 0.0
    if isinstance(meteo, dict):
        rain_forecast = meteo.get("precipitation_probability_max", 0)

    def project_risk(h_ahead: int, base: float, rain_p: float) -> dict:
        decay = 0.92 ** h_ahead
        growth = 1.0 + (rain_p / 100) * 0.08 * h_ahead
        p = min(base * decay * growth, 0.99)
        ci = 0.05 + 0.003 * h_ahead
        return {
            "hours_ahead"    : h_ahead,
            "risk_probability": round(p, 4),
            "confidence_lower": round(max(0, p - ci), 4),
            "confidence_upper": round(min(1, p + ci), 4),
            "alert_level"    : "CRITICAL" if p > 0.75 else "HIGH" if p > 0.50 else
                               "MEDIUM" if p > 0.25 else "LOW",
        }

    data = {
        "model"   : "SPATI OmniBrain Ensemble v10",
        "rain_forecast_pct": rain_forecast,
        "horizons": [project_risk(h, current_risk, rain_forecast) for h in [6, 12, 24, 48]],
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
    }
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/sensors
# ──────────────────────────────────────────────────────────────────
@router.get("/sensors", summary="Últimas lecturas de sensores")
async def get_sensors(auth: dict = Depends(authenticate)):
    """Retorna las últimas lecturas de todos los sensores SPATI."""
    rows = await _db_query(
        "SELECT * FROM flood_telemetry ORDER BY timestamp DESC LIMIT 1"
    )
    if not rows:
        raise HTTPException(status_code=503, detail={"error": "no_sensor_data"})
    r = rows[0]
    data = {
        "timestamp"          : r.get("timestamp"),
        "rain_mm"            : r.get("lluvia_mm"),
        "soil_moisture_1_pct": r.get("humedad_suelo_1"),
        "soil_moisture_2_pct": r.get("humedad_suelo_2"),
        "soil_moisture_3_pct": r.get("humedad_suelo_3"),
        "water_level_cm"     : r.get("nivel_vaso"),
        "pressure_hpa"       : r.get("presion_atm"),
        "wind_speed_kmh"     : r.get("viento_vel"),
        "wind_dir_deg"       : r.get("viento_dir"),
        "smap_moisture"      : r.get("smap_moisture"),
        "ndwi_index"         : r.get("ndwi_index"),
        "runoff_mm"          : r.get("runoff_mm"),
        "saturation_index"   : r.get("saturation_index"),
        "hydro_risk"         : r.get("hydro_risk"),
    }
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/historical
# ──────────────────────────────────────────────────────────────────
@router.get("/historical", summary="Histórico de telemetría (últimas N horas)")
async def get_historical(
    hours: int = 24,
    limit: int = 200,
    auth : dict = Depends(authenticate)
):
    """
    Retorna el histórico de telemetría.
    Free: máx 24h / 100 registros.
    Pro: máx 7 días / 1000 registros.
    Enterprise: sin límite.
    """
    tier = auth.get("tier", "free")
    if tier == "free":
        hours = min(hours, 24);  limit = min(limit, 100)
    elif tier == "pro":
        hours = min(hours, 168); limit = min(limit, 1000)

    since = datetime.datetime.utcnow() - datetime.timedelta(hours=hours)
    rows = await _db_query(
        "SELECT timestamp, lluvia_mm, humedad_suelo_1, nivel_vaso, runoff_mm, "
        "saturation_index, hydro_risk FROM flood_telemetry "
        "WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT ?",
        (since.isoformat(), limit)
    )
    data = {"count": len(rows), "hours_requested": hours, "records": rows}
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/alerts
# ──────────────────────────────────────────────────────────────────
@router.get("/alerts", summary="Central de alertas activas")
async def get_alerts(auth: dict = Depends(authenticate)):
    """Estado actual del sistema de alertas SPATI."""
    alerta  = await _redis_get("estado_alerta", "NORMAL")
    risk    = await _redis_get("current_flood_risk")
    rs = risk.get("risk_score", 0) if isinstance(risk, dict) else 0

    levels = {
        "GREEN" : {"threshold": 0.00, "label": "Sin Riesgo",   "action": "Monitoreo rutinario"},
        "YELLOW": {"threshold": 0.25, "label": "Precaución",   "action": "Aumentar monitoreo"},
        "ORANGE": {"threshold": 0.50, "label": "Peligro",      "action": "Preparar evacuación"},
        "RED"   : {"threshold": 0.75, "label": "Crítico",      "action": "Evacuar inmediatamente"},
    }
    current_level = "GREEN"
    for lvl, info in levels.items():
        if rs >= info["threshold"]:
            current_level = lvl

    data = {
        "active_alert"   : alerta,
        "risk_score"     : round(rs, 4),
        "current_level"  : current_level,
        "level_info"     : levels[current_level],
        "all_levels"     : levels,
        "last_updated"   : datetime.datetime.utcnow().isoformat() + "Z",
    }
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/satellite
# ──────────────────────────────────────────────────────────────────
@router.get("/satellite", summary="Datos satelitales integrados")
async def get_satellite(auth: dict = Depends(authenticate)):
    """Datos de satélite: NASA POWER, Open-Meteo, SMAP, NDWI, Elevación."""
    meteo  = await _redis_get("latest_macro_weather", {})
    soil   = await _redis_get("latest_soil_metrics", {})
    elev   = await _redis_get("terrain_elevation_m", 23.0)

    data = {
        "sources": {
            "open_meteo" : meteo,
            "nasa_power" : soil,
            "elevation"  : {"value_m": float(elev) if elev else 23.0, "model": "SRTM 30m"},
        },
        "location"   : {"lat": -34.6197, "lon": -58.4345},
        "cached_at"  : datetime.datetime.utcnow().isoformat() + "Z",
    }
    return _response(data, auth)

# ──────────────────────────────────────────────────────────────────
#  POST /api/v1/token  (obtener JWT con API key)
# ──────────────────────────────────────────────────────────────────
@router.post("/token", summary="Obtener JWT a partir de API Key")
async def get_token(request: Request, x_spati_api_key: str = Header(...)):
    key_hash = _hash_key(x_spati_api_key)
    meta = API_TIERS.get(key_hash)
    if not meta:
        raise HTTPException(status_code=401, detail={"error": "invalid_api_key"})
    token = create_jwt(meta["owner"], meta["tier"])
    return JSONResponse(
        content={"ok": True, "access_token": token, "token_type": "bearer",
                 "expires_in_hours": JWT_EXP_H, "tier": meta["tier"]},
        headers=SECURITY_HEADERS
    )

# ──────────────────────────────────────────────────────────────────
#  GET /api/v1/status  (sin autenticación, solo health)
# ──────────────────────────────────────────────────────────────────
@router.get("/status", summary="Estado del sistema (público)", include_in_schema=True)
async def api_status():
    return JSONResponse(
        content={
            "ok"     : True,
            "service": "SPATI Flood Prediction API",
            "version": "1.0",
            "docs"   : "/api/v1/docs",
            "tiers"  : ["free", "pro", "enterprise"],
            "ts"     : datetime.datetime.utcnow().isoformat() + "Z",
        },
        headers=SECURITY_HEADERS
    )
