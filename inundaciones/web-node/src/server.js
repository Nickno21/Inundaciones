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

        // Usar probabilidad exacta del Core IA si está disponible
        const exactPct = raw.exact_probability_pct != null
            ? parseFloat(raw.exact_probability_pct)
            : null;
        const finalProb    = exactPct ?? prob;
        const finalRiskLvl = raw.risk_level || riskLevel;

        // Recalcular floodTime si tenemos nivel exacto del Core IA
        let finalFloodTime = floodTime;
        if (raw.risk_level) {
            if (raw.risk_level === 'CRITICO') finalFloodTime = '15 min';
            else if (raw.risk_level === 'ALTO')    finalFloodTime = '45 min';
            else if (raw.risk_level === 'MEDIO')   finalFloodTime = '> 2 hs';
            else                                   finalFloodTime = 'N/A';
        }

        res.json({
            sense: {
                water_level: Math.round(riskScore * 10) / 10,
                humidity:    Math.min(100, Math.round(finalProb * 0.85 + 15)),
                rain:        finalProb > 40
            },
            vision: {
                storm_density:    Math.round(Math.min(100, finalProb * 0.9)),
                rain_probability: Math.round(finalProb)
            },
            ai: {
                risk:                  finalRiskLvl,
                probability:           Math.round(finalProb * 100) / 100,
                exact_probability_pct: exactPct,
                estimated_flood_time:  finalFloodTime,
                brain_trained:         raw.brain_trained || false,
            },
            alerts,
            _raw: raw
        });
    } catch (err) {
        res.status(502).json({ error: 'Core IA no disponible', detail: err.message });
    }
});

app.get('/datos', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'datos.html'));
});

app.get('/api/brain-status', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/brain-status`, { timeout: 5000 });
        res.json(r.data);
    } catch (err) {
        res.json({ trained: false, log_count: 0 });
    }
});

app.get('/api/storage', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/storage`, { timeout: 5000 });
        res.json(r.data);
    } catch (err) {
        res.status(502).json({ error: err.message });
    }
});

app.get('/api/datos/openmeteo', async (req, res) => {
    try {
        const limit = req.query.limit || 48;
        const r = await axios.get(`${FASTAPI_URL}/datos/openmeteo`, { params: { limit }, timeout: 10000 });
        res.json(r.data);
    } catch (err) { res.status(502).json({ data: [], count: 0, error: err.message }); }
});

app.get('/api/datos/nasa', async (req, res) => {
    try {
        const limit = req.query.limit || 48;
        const r = await axios.get(`${FASTAPI_URL}/datos/nasa`, { params: { limit }, timeout: 10000 });
        res.json(r.data);
    } catch (err) { res.status(502).json({ data: [], count: 0, error: err.message }); }
});

app.get('/api/datos/penetracion', async (req, res) => {
    try {
        const limit = req.query.limit || 24;
        const r = await axios.get(`${FASTAPI_URL}/datos/penetracion`, { params: { limit }, timeout: 10000 });
        res.json(r.data);
    } catch (err) { res.status(502).json({ data: [], count: 0, error: err.message }); }
});

app.get('/api/datos/elevacion', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/datos/elevacion`, { timeout: 5000 });
        res.json(r.data);
    } catch (err) { res.status(502).json({ elevation_m: null, error: err.message }); }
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