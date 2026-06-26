---
name: SPATI Architecture
description: Key architecture decisions for the SPATI flood prediction system
---

## Architecture

- **Web server**: Node.js (Express + Socket.IO) at port 5000 (Replit webview requirement)
- **Core IA**: Python FastAPI at port 8000 — started separately (Docker or direct)
- **Microbit**: Serial port /dev/ttyACM0 (Linux) or COM3 (Windows), 115200 baud
- **DB**: PostgreSQL preferred (DB_URL env var), SQLite fallback
- **Redis**: Optional caching layer for API data

## Key files
- `inundaciones/web-node/src/server.js` — Node.js server, all routes
- `inundaciones/backend-python/app/core_ia.py` — Python FastAPI, all IA endpoints
- `inundaciones/backend-python/app/apis_handler.py` — satellite/weather APIs
- `inundaciones/docker-compose.yml` — PostgreSQL + Redis + all services

## Workflow

Replit workflow runs: `cd inundaciones/web-node/src && npm install --silent && PORT=5000 FASTAPI_URL=http://localhost:8000 node server.js`

**Why:** Replit webview requires port 5000. Core IA (port 8000) runs separately (not started in Replit dev environment by default).

## New pages
- `/explicacion` — data methodology guide
- `/simulacion` — 3D water flow simulation on real SRTM terrain
