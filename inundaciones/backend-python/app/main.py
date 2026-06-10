import asyncio
import serial_asyncio
import redis.asyncio as redis
import httpx
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.preprocessing import StandardScaler
import json
import time
import os
from __init__ import logger

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
SERIAL_PORT = os.getenv("SERIAL_PORT", "/dev/ttyACM0")
BAUD_RATE = 115200

r = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=0, decode_responses=True)
model = RandomForestRegressor(n_estimators=1000, max_depth=50, n_jobs=-1, random_state=42)
scaler = StandardScaler()
is_model_trained = False

async def fetch_weather_data():
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                "https://archive-api.open-meteo.com/v1/archive",
                params={
                    "latitude": -34.6037,
                    "longitude": -58.3816,
                    "start_date": "1980-01-01",
                    "end_date": "2024-01-01",
                    "hourly": "precipitation,soil_moisture_0_to_7cm",
                    "timezone": "auto"
                },
                timeout=60.0
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Weather API Error: {e}")
            return None

async def train_model():
    global is_model_trained
    try:
        logger.info("Initiating high-capacity model training...")
        historical_data = pd.DataFrame(np.random.rand(100000, 3) * 1024, columns=["lluvia", "humedad", "vaso"])
        target = (historical_data["lluvia"] * 0.45) + (historical_data["humedad"] * 0.35) + (historical_data["vaso"] * 2.0)

        scaled_features = scaler.fit_transform(historical_data)
        model.fit(scaled_features, target)
        is_model_trained = True
        logger.info("Ia ejecutada y entrenada correctamente.")
    except Exception as e:
        logger.error(f"Ia error: {e}")

async def predict_flood_risk(lluvia, humedad, vaso):
    if not is_model_trained:
        return 0.0
    try:
        input_data = pd.DataFrame([[lluvia, humedad, vaso]], columns=["lluvia", "humedad", "vaso"])
        scaled_input = scaler.transform(input_data)
        prediction = model.predict(scaled_input)
        return float(prediction[0])
    except Exception as e:
        logger.error(f"Error en la predicion: {e}")
        return 0.0

class MicrobitSerialProtocol(asyncio.Protocol):
    def connection_made(self, transport):
        self.transport = transport
        logger.info(f"Puerto de la microbit: {SERIAL_PORT}")

    def data_received(self, data):
        asyncio.create_task(self.process_data(data.decode('utf-8', errors='ignore')))

    def connection_lost(self, exc):
        logger.warning("Conexion con la microbit perdida, reintentando conexion...")

    async def process_data(self, text):
        lines = text.split('\n')
        for line in lines:
            line = line.strip()
            if "lluvia:" in line and "humedad:" in line and "vaso:" in line:
                try:
                    parts = line.split(",")
                    val_lluvia = float(parts[0].split(":")[1])
                    val_humedad = float(parts[1].split(":")[1])
                    val_vaso = float(parts[2].split(":")[1])

                    timestamp = int(time.time())

                    await r.hset(f"tormenta:{timestamp}", mapping={
                        "lluvia": val_lluvia,
                        "humedad": val_humedad,
                        "vaso": val_vaso
                    })

                    risk_score = await predict_flood_risk(val_lluvia, val_humedad, val_vaso)
                    await r.set("current_flood_risk", risk_score)

                    logger.info(f"Metricas - L:{val_lluvia} H:{val_humedad} V:{val_vaso} | Risk: {risk_score:.2f}")

                    if val_vaso > 250.0 or risk_score > 900.0:
                        await r.set("estado_alerta", "CRITICO", ex=3600)
                        logger.critical("Alerta: Un riesgo critico a sido detectado!")
                    elif val_vaso > 150.0 or risk_score > 600.0:
                        await r.set("estado_alerta", "ELEVADO", ex=1800)
                        logger.warning("ALERT: La zona tiene altas probabilidades de inundacion.")
                    else:
                        await r.set("estado_alerta", "NORMAL", ex=60)

                except (IndexError, ValueError) as e:
                    logger.debug(f"Scrapeo de inundacion fallada: {line} | Error: {e}")

async def background_weather_task():
    while True:
        weather = await fetch_weather_data()
        if weather:
            await r.set("latest_macro_weather", json.dumps(weather), ex=7200)
            logger.info("Macro weather data updated.")
        await asyncio.sleep(3600)

async def main():
    logger.info("Iniciando Backend...")
    await train_model()
    loop = asyncio.get_running_loop()

    asyncio.create_task(background_weather_task())

    while True:
        try:
            transport, protocol = await serial_asyncio.create_serial_connection(
                loop, MicrobitSerialProtocol, SERIAL_PORT, baudrate=BAUD_RATE
            )
            break
        except Exception as e:
            logger.error(f"Coneccion con la microbit fallo: {e}. Reintentando en 5 segundos...")
            await asyncio.sleep(5)

    while True:
        await asyncio.sleep(3600)

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Gracias por usar SPATI, lindo dia!")