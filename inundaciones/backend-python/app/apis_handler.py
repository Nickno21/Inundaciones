import asyncio
import httpx
import aiosqlite
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import os
import json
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

async def init_databases():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS nasa_power_data (
                timestamp TEXT PRIMARY KEY,
                T2M REAL,
                PRECTOTCORR REAL,
                RH2M REAL,
                GWETPROF REAL,
                GWETROOT REAL,
                GWETTOP REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS windy_forecast_data (
                timestamp TEXT PRIMARY KEY,
                wind_u REAL,
                wind_v REAL,
                ptype REAL,
                rain REAL,
                convective REAL,
                soil_moisture REAL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS soil_penetration_metrics (
                timestamp TEXT PRIMARY KEY,
                infiltration_rate REAL,
                cumulative_infiltration REAL,
                saturation_index REAL,
                runoff_probability REAL
            )
        ''')
        await db.commit()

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

    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(url, params=params, timeout=120.0)
            response.raise_for_status()
            return response.json()
        except Exception:
            return None

async def fetch_windy_data():
    url = "https://api.windy.com/api/point-forecast/v2"
    headers = {"Content-Type": "application/json"}
    payload = {
        "lat": LATITUDE,
        "lon": LONGITUDE,
        "model": "ecmwf",
        "parameters": ["wind", "wind_u", "wind_v", "ptype", "rain", "convective", "smc_0_7cm"],
        "key": WINDY_API_KEY
    }

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(url, headers=headers, json=payload, timeout=60.0)
            response.raise_for_status()
            return response.json()
        except Exception:
            return None

def green_ampt_infiltration(F, t, K_s, psi, delta_theta):
    if F <= 0:
        return K_s * (1 + (psi * delta_theta) / 1e-6)
    return K_s * (1 + (psi * delta_theta) / F)

def calculate_soil_penetration(precipitation_array, initial_moisture):
    delta_theta = POROSITY - initial_moisture
    time_steps = np.linspace(0, len(precipitation_array), len(precipitation_array))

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
    return df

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
    return df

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

    r = redis.Redis.from_url(REDIS_URL)
    latest_sat = float(sat_idx[-1])
    latest_runoff = float(runoff[-1])
    latest_timestamp = str(nasa_df['timestamp'].iloc[-1])

    await r.hset("latest_soil_metrics", mapping={
        "saturation_index": latest_sat,
        "runoff": latest_runoff,
        "timestamp": latest_timestamp
    })

async def main():
    await init_databases()
    while True:
        print("Sincronizando datos de NASA Power y Windy...")
        nasa_data = await fetch_nasa_power_data()
        windy_data = await fetch_windy_data()

        nasa_df = await process_and_store_nasa(nasa_data)
        windy_df = await process_and_store_windy(windy_data)

        if nasa_df is not None:
            await execute_penetration_model(nasa_df, windy_df)

        print("Ciclo completado. Esperando 1 hora para la siguiente actualización...")
        await asyncio.sleep(3600)

if __name__ == "__main__":
    asyncio.run(main())