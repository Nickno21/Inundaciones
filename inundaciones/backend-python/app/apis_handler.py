import asyncio
import httpx
import aiosqlite
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import os
import json
import time
import random
import redis.asyncio as redis
from scipy.integrate import odeint

DB_PATH = os.getenv("DB_PATH", "data/historico.db")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
WINDY_API_KEY = os.getenv("WINDY_API_KEY", "INSERT_YOUR_WINDY_KEY")

LATITUDE = -34.6037
LONGITUDE = -58.3816

KS_CONDUCTIVITY = 1.25
PSI_SUCTION = 16.7
POROSITY = 0.45
RESIDUAL_MOISTURE = 0.15

# ==========================================
# RATE LIMITER ANTI-BAN
# ==========================================
_last_call: dict = {}

RATE_LIMITS = {
    "openmeteo":    {"min_interval": 600,  "jitter": (5, 30)},
    "nasa_power":   {"min_interval": 3600, "jitter": (30, 120)},
    "windy":        {"min_interval": 3600, "jitter": (30, 120)},
    "open_elev":    {"min_interval": 86400,"jitter": (10, 60)},
}

USER_AGENTS = [
    "SPATI-HydroMonitor/2.0 (research; contact@spati.edu.ar)",
    "Mozilla/5.0 (compatible; SPATIBot/2.0; +https://spati.edu.ar/bot)",
    "SPATI-FloodPredictor/2.0 Python/3.10 httpx",
]

async def rate_limited_request(client: httpx.AsyncClient, method: str, url: str, api_name: str = "default", **kwargs):
    cfg = RATE_LIMITS.get(api_name, {"min_interval": 10, "jitter": (1, 5)})
    last = _last_call.get(api_name, 0)
    elapsed = time.time() - last
    if elapsed < cfg["min_interval"]:
        wait = cfg["min_interval"] - elapsed + random.uniform(*cfg["jitter"])
        print(f"[RateLimit] {api_name}: esperando {wait:.1f}s para no saturar la API...")
        await asyncio.sleep(wait)
    _last_call[api_name] = time.time()
    headers = kwargs.pop("headers", {})
    headers.setdefault("User-Agent", random.choice(USER_AGENTS))
    kwargs["headers"] = headers
    if method.upper() == "GET":
        return await client.get(url, **kwargs)
    return await client.post(url, **kwargs)

# ==========================================
# INICIALIZACION DE BD
# ==========================================
async def init_databases():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS nasa_power_data (
                timestamp TEXT PRIMARY KEY,
                T2M REAL, PRECTOTCORR REAL, RH2M REAL,
                GWETPROF REAL, GWETROOT REAL, GWETTOP REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS windy_forecast_data (
                timestamp TEXT PRIMARY KEY,
                wind_u REAL, wind_v REAL, ptype REAL,
                rain REAL, convective REAL, soil_moisture REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS soil_penetration_metrics (
                timestamp TEXT PRIMARY KEY,
                infiltration_rate REAL, cumulative_infiltration REAL,
                saturation_index REAL, runoff_probability REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS openmeteo_data (
                timestamp TEXT PRIMARY KEY,
                precipitation REAL,
                soil_moisture_0_1cm REAL,
                soil_moisture_1_3cm REAL,
                soil_moisture_3_9cm REAL,
                soil_moisture_9_27cm REAL,
                soil_moisture_27_81cm REAL,
                temperature_2m REAL,
                windspeed_10m REAL,
                winddirection_10m REAL,
                precipitation_probability REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS elevation_data (
                id INTEGER PRIMARY KEY,
                latitude REAL, longitude REAL,
                elevation_m REAL,
                fetched_at TEXT
            )
        ''')
        await db.commit()

# ==========================================
# NASA POWER
# ==========================================
async def fetch_nasa_power_data():
    end_date = datetime.utcnow()
    start_date = end_date - timedelta(days=7)
    url = "https://power.larc.nasa.gov/api/temporal/hourly/point"
    params = {
        "parameters": "T2M,PRECTOTCORR,RH2M,GWETPROF,GWETROOT,GWETTOP",
        "community": "RE",
        "longitude": LONGITUDE,
        "latitude": LATITUDE,
        "start": start_date.strftime("%Y%m%d"),
        "end": end_date.strftime("%Y%m%d"),
        "format": "JSON"
    }
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            resp = await rate_limited_request(client, "GET", url, api_name="nasa_power", params=params)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            print(f"[NASA POWER] Error: {e}")
            return None

# ==========================================
# WINDY
# ==========================================
async def fetch_windy_data():
    url = "https://api.windy.com/api/point-forecast/v2"
    payload = {
        "lat": LATITUDE, "lon": LONGITUDE,
        "model": "ecmwf",
        "parameters": ["wind", "wind_u", "wind_v", "ptype", "rain", "convective", "smc_0_7cm"],
        "key": WINDY_API_KEY
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        try:
            resp = await rate_limited_request(client, "POST", url, api_name="windy",
                                              headers={"Content-Type": "application/json"},
                                              json=payload)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            print(f"[Windy] Error: {e}")
            return None

# ==========================================
# OPENMETEO — suelo + clima (GRATIS, sin clave)
# ==========================================
async def fetch_openmeteo_data():
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "hourly": ",".join([
            "precipitation",
            "precipitation_probability",
            "soil_moisture_0_to_1cm",
            "soil_moisture_1_to_3cm",
            "soil_moisture_3_to_9cm",
            "soil_moisture_9_to_27cm",
            "soil_moisture_27_to_81cm",
            "temperature_2m",
            "windspeed_10m",
            "winddirection_10m"
        ]),
        "forecast_days": 3,
        "timezone": "America/Argentina/Buenos_Aires"
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            resp = await rate_limited_request(client, "GET", url, api_name="openmeteo", params=params)
            resp.raise_for_status()
            data = resp.json()
            print(f"[OpenMeteo] Datos recibidos: {len(data.get('hourly', {}).get('time', []))} registros horarios")
            return data
        except Exception as e:
            print(f"[OpenMeteo] Error: {e}")
            return None

# ==========================================
# OPEN-ELEVATION — modelo digital de elevación
# ==========================================
async def fetch_elevation_data():
    url = "https://api.open-elevation.com/api/v1/lookup"
    params = {"locations": f"{LATITUDE},{LONGITUDE}"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await rate_limited_request(client, "GET", url, api_name="open_elev", params=params)
            resp.raise_for_status()
            data = resp.json()
            elevation = data["results"][0]["elevation"]
            print(f"[Open-Elevation] Elevación del terreno: {elevation}m snm")
            return elevation
        except Exception as e:
            print(f"[Open-Elevation] Error: {e}")
            return None

# ==========================================
# ALMACENAMIENTO — NASA POWER
# ==========================================
async def process_and_store_nasa(data):
    if not data or "properties" not in data or "parameter" not in data["properties"]:
        return None
    params = data["properties"]["parameter"]
    df = pd.DataFrame(params)
    df.index = pd.to_datetime(df.index, format='%Y%m%d%H')
    df.reset_index(inplace=True)
    df.rename(columns={'index': 'timestamp'}, inplace=True)
    df['timestamp'] = df['timestamp'].dt.strftime('%Y-%m-%dT%H:%M:%S')
    records = df.to_dict('records')
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany('''
            INSERT OR REPLACE INTO nasa_power_data
            (timestamp, T2M, PRECTOTCORR, RH2M, GWETPROF, GWETROOT, GWETTOP)
            VALUES (:timestamp, :T2M, :PRECTOTCORR, :RH2M, :GWETPROF, :GWETROOT, :GWETTOP)
        ''', records)
        await db.commit()
    print(f"[NASA POWER] Almacenados {len(records)} registros")
    return df

# ==========================================
# ALMACENAMIENTO — WINDY
# ==========================================
async def process_and_store_windy(data):
    if not data or "ts" not in data:
        return None
    ts_array = [datetime.utcfromtimestamp(t/1000).strftime('%Y-%m-%dT%H:%M:%S') for t in data["ts"]]
    df = pd.DataFrame({
        "timestamp": ts_array,
        "wind_u": data.get("wind_u-surface", np.zeros(len(ts_array))),
        "wind_v": data.get("wind_v-surface", np.zeros(len(ts_array))),
        "ptype": data.get("ptype-surface", np.zeros(len(ts_array))),
        "rain": data.get("rain-surface", np.zeros(len(ts_array))),
        "convective": data.get("convective-surface", np.zeros(len(ts_array))),
        "soil_moisture": data.get("smc_0_7cm-surface", np.zeros(len(ts_array)))
    })
    records = df.to_dict('records')
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany('''
            INSERT OR REPLACE INTO windy_forecast_data
            (timestamp, wind_u, wind_v, ptype, rain, convective, soil_moisture)
            VALUES (:timestamp, :wind_u, :wind_v, :ptype, :rain, :convective, :soil_moisture)
        ''', records)
        await db.commit()
    print(f"[Windy] Almacenados {len(records)} registros")
    return df

# ==========================================
# ALMACENAMIENTO — OPENMETEO
# ==========================================
async def process_and_store_openmeteo(data):
    if not data or "hourly" not in data:
        return None
    h = data["hourly"]
    times = h.get("time", [])
    if not times:
        return None

    def safe(key):
        vals = h.get(key, [None]*len(times))
        return [v if v is not None else 0.0 for v in vals]

    df = pd.DataFrame({
        "timestamp": times,
        "precipitation": safe("precipitation"),
        "precipitation_probability": safe("precipitation_probability"),
        "soil_moisture_0_1cm": safe("soil_moisture_0_to_1cm"),
        "soil_moisture_1_3cm": safe("soil_moisture_1_to_3cm"),
        "soil_moisture_3_9cm": safe("soil_moisture_3_to_9cm"),
        "soil_moisture_9_27cm": safe("soil_moisture_9_to_27cm"),
        "soil_moisture_27_81cm": safe("soil_moisture_27_to_81cm"),
        "temperature_2m": safe("temperature_2m"),
        "windspeed_10m": safe("windspeed_10m"),
        "winddirection_10m": safe("winddirection_10m"),
    })

    records = df.to_dict('records')
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany('''
            INSERT OR REPLACE INTO openmeteo_data
            (timestamp, precipitation, soil_moisture_0_1cm, soil_moisture_1_3cm,
             soil_moisture_3_9cm, soil_moisture_9_27cm, soil_moisture_27_81cm,
             temperature_2m, windspeed_10m, winddirection_10m, precipitation_probability)
            VALUES (:timestamp, :precipitation, :soil_moisture_0_1cm, :soil_moisture_1_3cm,
                    :soil_moisture_3_9cm, :soil_moisture_9_27cm, :soil_moisture_27_81cm,
                    :temperature_2m, :windspeed_10m, :winddirection_10m, :precipitation_probability)
        ''', records)
        await db.commit()
    print(f"[OpenMeteo] Almacenados {len(records)} registros")

    # Guardar últimos valores en Redis
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    latest = records[-1] if records else {}
    if latest:
        await r.hset("openmeteo_latest", mapping={k: str(v) for k, v in latest.items()})
    await r.aclose()
    return df

# ==========================================
# ALMACENAMIENTO — ELEVACION
# ==========================================
async def process_and_store_elevation(elevation_m):
    if elevation_m is None:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT OR REPLACE INTO elevation_data (id, latitude, longitude, elevation_m, fetched_at)
            VALUES (1, ?, ?, ?, ?)
        ''', (LATITUDE, LONGITUDE, elevation_m, datetime.utcnow().isoformat()))
        await db.commit()

    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    await r.set("terrain_elevation_m", str(elevation_m))
    await r.aclose()
    print(f"[Elevación] Almacenada: {elevation_m}m snm")

# ==========================================
# MODELO DE PENETRACION DE SUELO
# ==========================================
def green_ampt_infiltration(F, t, K_s, psi, delta_theta):
    if F <= 0:
        return K_s * (1 + (psi * delta_theta) / 1e-6)
    return K_s * (1 + (psi * delta_theta) / F)

def calculate_soil_penetration(precipitation_array, initial_moisture):
    delta_theta = POROSITY - initial_moisture
    cumulative_infiltration = np.zeros_like(precipitation_array)
    infiltration_rate = np.zeros_like(precipitation_array)
    runoff = np.zeros_like(precipitation_array)
    F_current = 1e-6
    for i, P in enumerate(precipitation_array):
        f_capacity = green_ampt_infiltration(F_current, i, KS_CONDUCTIVITY, PSI_SUCTION, delta_theta)
        if P > f_capacity:
            infiltration_rate[i] = f_capacity
            runoff[i] = P - f_capacity
        else:
            infiltration_rate[i] = P
            runoff[i] = 0.0
        F_current += infiltration_rate[i]
        cumulative_infiltration[i] = F_current
    saturation_index = cumulative_infiltration / (delta_theta * 1000)
    return infiltration_rate, cumulative_infiltration, np.clip(saturation_index, 0, 1), runoff

async def execute_penetration_model(nasa_df, windy_df):
    if nasa_df is None or nasa_df.empty:
        return
    precip_data = nasa_df['PRECTOTCORR'].fillna(0).values
    init_moisture = np.clip(nasa_df['GWETTOP'].iloc[0], RESIDUAL_MOISTURE, POROSITY - 0.05)
    f_rate, f_cum, sat_idx, runoff = calculate_soil_penetration(precip_data, init_moisture)

    results_df = pd.DataFrame({
        "timestamp": nasa_df['timestamp'],
        "infiltration_rate": f_rate,
        "cumulative_infiltration": f_cum,
        "saturation_index": sat_idx,
        "runoff_probability": np.where(runoff > 0, 1.0, 0.0) * (runoff / (runoff + 1e-5))
    })
    records = results_df.to_dict('records')
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executemany('''
            INSERT OR REPLACE INTO soil_penetration_metrics
            (timestamp, infiltration_rate, cumulative_infiltration, saturation_index, runoff_probability)
            VALUES (:timestamp, :infiltration_rate, :cumulative_infiltration, :saturation_index, :runoff_probability)
        ''', records)
        await db.commit()

    r = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    await r.hset("latest_soil_metrics", mapping={
        "saturation_index": float(sat_idx[-1]),
        "runoff": float(runoff[-1]),
        "timestamp": str(nasa_df['timestamp'].iloc[-1])
    })
    await r.aclose()
    print(f"[Penetración] Índice saturación: {sat_idx[-1]:.3f} | Escorrentía: {runoff[-1]:.3f} mm/h")

# ==========================================
# LOOP PRINCIPAL
# ==========================================
async def main():
    await init_databases()

    # Elevación se obtiene una vez al inicio
    print("[Inicio] Obteniendo elevación del terreno...")
    elevation = await fetch_elevation_data()
    await process_and_store_elevation(elevation)

    cycle = 0
    while True:
        cycle += 1
        print(f"\n[Ciclo {cycle}] {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC")

        # OpenMeteo: cada 10 minutos (rate limiter se encarga)
        print("[OpenMeteo] Solicitando datos de suelo y clima...")
        om_data = await fetch_openmeteo_data()
        await process_and_store_openmeteo(om_data)

        # Pequeña pausa aleatoria entre peticiones a distintos servicios
        await asyncio.sleep(random.uniform(5, 15))

        # NASA POWER: cada hora (rate limiter se encarga)
        print("[NASA POWER] Solicitando datos satelitales...")
        nasa_data = await fetch_nasa_power_data()
        nasa_df = await process_and_store_nasa(nasa_data)

        await asyncio.sleep(random.uniform(5, 15))

        # Windy: cada hora si hay clave válida
        if WINDY_API_KEY != "INSERT_YOUR_WINDY_KEY":
            print("[Windy] Solicitando pronóstico...")
            windy_data = await fetch_windy_data()
            windy_df = await process_and_store_windy(windy_data)
        else:
            print("[Windy] Sin clave API configurada — omitiendo")
            windy_df = None

        # Modelo de penetración de suelo
        if nasa_df is not None:
            await execute_penetration_model(nasa_df, windy_df)

        print(f"[Ciclo {cycle}] Completado. Próximo ciclo en 10 minutos.")
        await asyncio.sleep(600)

if __name__ == "__main__":
    asyncio.run(main())
