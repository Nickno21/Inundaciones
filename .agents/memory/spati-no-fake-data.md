---
name: SPATI No-Fake-Data Policy
description: How SPATI handles missing sensor data without showing fake values
---

## Policy

When Microbit is not connected:
- `sense.has_sensor = false` in /api/status response
- Dashboard shows "—" for all sensor values (water level, humidity)
- Chart history pushes `null` not 0
- `microbit.connected = false` triggers red indicator + "Sin sensor" text

When Core IA is unavailable:
- `fetchSystemData` catches error and creates a nullData object with all fields null
- Shows "CORE IA NO DISPONIBLE" status
- Never calls `generateSimulatedData()` except in explicit Simulation mode (user toggle)

**Why:** User requirement — zero fake/invented data in production mode. The simulation mode (purple toggle) is explicitly labeled and only active when user enables it.

## Microbit serial format
`lluvia:XX,humedad:XX,vaso:XX` (optional: humedad2, humedad3)

Fixed bug: humedad2/humedad3 both used partes[1] — now correctly use partes[2] and partes[3].
