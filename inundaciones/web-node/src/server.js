require('dotenv').config();
const express = require('express');
const http = require('http');
const { Server } = require('socket.io');
const { SerialPort, ReadlineParser } = require('serialport');
const axios = require('axios');
const path = require('path');

const HTTP_PORT = process.env.PORT || 3000;
const FASTAPI_URL = process.env.FASTAPI_URL || 'http://localhost:8000';
const MICROBIT_PORT = process.env.MICROBIT_PORT || 'COM3'; 
const BAUD_RATE = 115200;

const app = express();
const server = http.createServer(app);
const io = new Server(server, { cors: { origin: '*' } });

app.use(express.static(path.join(__dirname, 'public')));
app.use(express.json());

let serialPort;
try {
    serialPort = new SerialPort({ path: MICROBIT_PORT, baudRate: BAUD_RATE });
    console.log(`[Hardware] Intentando conectar a la microbit en ${MICROBIT_PORT}...`);
} catch (err) {
    console.error('[Hardware] Error puerto serial:', err.message);
}

const parser = serialPort ? serialPort.pipe(new ReadlineParser({ delimiter: '\n' })) : null;

if (parser) {
    parser.on('data', async (data) => {
        const cleanData = data.trim();
        if (!cleanData.includes('lluvia:')) return; 

        try {
            const partes = cleanData.split(',');
            const telemetria = {
                lluvia_mm: parseFloat(partes[0].split(':')[1]),
                humedad_suelo_1: parseFloat(partes[1].split(':')[1]),
                humedad_suelo_2: parseFloat(partes[1].split(':')[1]), 
                humedad_suelo_3: parseFloat(partes[1].split(':')[1]),
                nivel_vaso: parseFloat(partes[2].split(':')[1]),
                presion_atm: 1013.25, 
                viento_vel: 15.0, 
                viento_dir: 180.0, 
                smap_moisture: 0.5, 
                ndwi_index: 0.0
            };

            io.emit('telemetria_raw', telemetria);

            const response = await axios.post(`${FASTAPI_URL}/ingest`, telemetria);

            if (response.data.status === 'success') {
                io.emit('ia_prediction', response.data.prediction);
            }

        } catch (error) {
            console.error('[API Error]:', error.message);
        }
    });

    serialPort.on('error', function(err) {
        console.error('[Hardware Error]: ', err.message);
    });
}

app.get('/api/status', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/status`, { timeout: 5000 });
        const raw = r.data;
        const riskScore = parseFloat(raw.current_risk_score) || 0;
        const MAX_SCORE = 250.0;
        const prob = Math.min(100, Math.max(0, (riskScore / MAX_SCORE) * 100));

        let riskLevel = 'BAJO';
        let floodTime = 'N/A';
        if (prob >= 75)      { riskLevel = 'CRITICO'; floodTime = '15 min'; }
        else if (prob >= 50) { riskLevel = 'ALTO';    floodTime = '45 min'; }
        else if (prob >= 25) { riskLevel = 'MEDIO';   floodTime = '> 2 hs'; }

        const alerts = [];
        if (raw.alert_level === 'CRITICAL') {
            alerts.push({
                level: 'CRITICO',
                title: 'Alerta Crítica IA',
                msg: 'Riesgo crítico detectado por el Core IA.',
                time: new Date().toLocaleTimeString('es-AR')
            });
        }

        res.json({
            sense: {
                water_level: Math.round(riskScore * 10) / 10,
                humidity: Math.min(100, Math.round(prob * 0.85 + 15)),
                rain: prob > 40
            },
            vision: {
                storm_density: Math.round(Math.min(100, prob * 0.9)),
                rain_probability: Math.round(prob)
            },
            ai: {
                risk: riskLevel,
                probability: Math.round(prob),
                estimated_flood_time: floodTime
            },
            alerts,
            _raw: raw
        });
    } catch (err) {
        res.status(502).json({ error: 'Core IA no disponible', detail: err.message });
    }
});

app.get('/api/training-logs', async (req, res) => {
    try {
        const since = parseInt(req.query.since) || 0;
        const r = await axios.get(`${FASTAPI_URL}/training-logs`, { params: { since }, timeout: 5000 });
        res.json(r.data);
    } catch (err) {
        res.status(502).json({ logs: [], total: 0, training_active: false });
    }
});

app.get('/api/openmeteo', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/openmeteo-latest`, { timeout: 5000 });
        res.json(r.data);
    } catch (err) {
        res.status(502).json({ available: false, error: err.message });
    }
});

app.post('/api/simular', async (req, res) => {
    try {
        const response = await axios.post(`${FASTAPI_URL}/simular`, req.body, { timeout: 30000 });
        res.json(response.data);
    } catch (err) {
        const status = err.response?.status || 502;
        const detail = err.response?.data?.detail || err.message;
        res.status(status).json({ error: 'No se pudo conectar con el Core IA', detail });
    }
});

setInterval(async () => {
    try {
        const statusRes = await axios.get(`${FASTAPI_URL}/status`);
        io.emit('system_status', statusRes.data);
    } catch (err) {
        io.emit('system_error', { message: 'Core Ia Error' });
    }
}, 5000);

io.on('connection', (socket) => {
    console.log(`[Web] user. conectado al Dashboard: ${socket.id}`);
    socket.on('disconnect', () => {
        console.log(`[Web] User. desconectado: ${socket.id}`);
    });
});

server.listen(HTTP_PORT, () => {
    console.log('=============================================');
    console.log(` Todos los archivos cargados`);
    console.log(` Dashboard en http://localhost:${HTTP_PORT}`);
    console.log(` Core Ia: ${FASTAPI_URL}`);
    console.log('=============================================');
});