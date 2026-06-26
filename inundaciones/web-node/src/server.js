require('dotenv').config();
const express = require('express');
const http = require('http');
const { Server } = require('socket.io');
const { SerialPort, ReadlineParser } = require('serialport');
const axios = require('axios');
const path = require('path');

const HTTP_PORT = process.env.PORT || 3000;
const FASTAPI_URL = process.env.FASTAPI_URL || 'http://localhost:8000';
const MICROBIT_PORT = process.env.MICROBIT_PORT || '/dev/ttyACM0';
const BAUD_RATE = 115200;

const app = express();
const server = http.createServer(app);
const io = new Server(server, { cors: { origin: '*' } });

app.use(express.json());

// ─── Rutas de páginas ────────────────────────────────────────────────────
// Landing page = página principal
app.get('/', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'landing.html'));
});
app.get('/dashboard', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'index.html'));
});

// Archivos estáticos (después de las rutas explícitas)
app.use(express.static(path.join(__dirname, 'public')));

// ─── Estado de conexión Microbit ───────────────────────────────────────────
let microbitConnected = false;
let lastMicrobitData = null;
let lastMicrobitTimestamp = null;

// ─── Puerto Serial Microbit ────────────────────────────────────────────────
let serialPort = null;
let parser = null;

function initSerial() {
    try {
        serialPort = new SerialPort({ path: MICROBIT_PORT, baudRate: BAUD_RATE });
        console.log(`[Hardware] Intentando conectar a la microbit en ${MICROBIT_PORT}...`);

        serialPort.on('open', () => {
            microbitConnected = true;
            console.log(`[Hardware] Microbit conectada en ${MICROBIT_PORT}`);
            io.emit('microbit_status', { connected: true, port: MICROBIT_PORT });
        });

        serialPort.on('close', () => {
            microbitConnected = false;
            console.warn('[Hardware] Microbit desconectada.');
            io.emit('microbit_status', { connected: false });
            setTimeout(initSerial, 10000);
        });

        serialPort.on('error', (err) => {
            microbitConnected = false;
            console.error('[Hardware] Error puerto serial:', err.message);
            io.emit('microbit_status', { connected: false, error: err.message });
        });

        parser = serialPort.pipe(new ReadlineParser({ delimiter: '\n' }));
        setupParser(parser);
    } catch (err) {
        microbitConnected = false;
        console.error('[Hardware] No se pudo abrir puerto serial:', err.message);
        io.emit('microbit_status', { connected: false, error: err.message });
    }
}

function setupParser(parser) {
    parser.on('data', async (data) => {
        const cleanData = data.trim();
        if (!cleanData.includes('lluvia:')) return;

        try {
            // Parsear SOLO los campos que envía la Microbit
            // Formato esperado: "lluvia:XX.X,humedad:XX.X,vaso:XX.X"
            // También puede incluir humedad2 y humedad3 si la Microbit los envía:
            // "lluvia:XX,humedad:XX,humedad2:XX,humedad3:XX,vaso:XX"
            const campos = {};
            cleanData.split(',').forEach(part => {
                const [key, val] = part.split(':');
                if (key && val !== undefined) {
                    const parsed = parseFloat(val);
                    if (!isNaN(parsed)) campos[key.trim()] = parsed;
                }
            });

            if (campos['lluvia'] === undefined && campos['lluvia_mm'] === undefined) return;

            const lluvia = campos['lluvia'] ?? campos['lluvia_mm'];
            const humedad1 = campos['humedad'] ?? campos['humedad1'];
            const humedad2 = campos['humedad2'] ?? null;
            const humedad3 = campos['humedad3'] ?? null;
            const nivelVaso = campos['vaso'] ?? campos['nivel_vaso'];

            if (lluvia === undefined || humedad1 === undefined || nivelVaso === undefined) {
                console.debug('[Microbit] Datos incompletos:', cleanData);
                return;
            }

            // Obtener últimos datos de APIs para enriquecer la telemetría
            let presionAtm = null, vientoVel = null, vientoDir = null, smapMoisture = null;
            try {
                const omRes = await axios.get(`${FASTAPI_URL}/openmeteo-latest`, { timeout: 2000 });
                if (omRes.data?.available && omRes.data?.data) {
                    const om = omRes.data.data;
                    if (om.windspeed_10m !== undefined) vientoVel = parseFloat(om.windspeed_10m);
                    if (om.winddirection_10m !== undefined) vientoDir = parseFloat(om.winddirection_10m);
                    if (om.soil_moisture_0_1cm !== undefined) smapMoisture = parseFloat(om.soil_moisture_0_1cm);
                }
            } catch (_) {}

            // Construir telemetría — solo con datos reales
            const telemetria = {
                lluvia_mm: lluvia,
                humedad_suelo_1: humedad1,
                humedad_suelo_2: humedad2 ?? humedad1,
                humedad_suelo_3: humedad3 ?? humedad1,
                nivel_vaso: nivelVaso,
            };

            // Agregar datos de APIs si están disponibles
            if (presionAtm !== null) telemetria.presion_atm = presionAtm;
            if (vientoVel !== null) telemetria.viento_vel = vientoVel;
            if (vientoDir !== null) telemetria.viento_dir = vientoDir;
            if (smapMoisture !== null) telemetria.smap_moisture = smapMoisture;

            lastMicrobitData = telemetria;
            lastMicrobitTimestamp = Date.now();

            io.emit('telemetria_raw', {
                ...telemetria,
                _source: 'microbit',
                _timestamp: lastMicrobitTimestamp
            });

            try {
                const response = await axios.post(`${FASTAPI_URL}/ingest`, telemetria, { timeout: 10000 });
                if (response.data.status === 'success') {
                    io.emit('ia_prediction', response.data.prediction);
                }
            } catch (apiErr) {
                console.error('[API Ingest Error]:', apiErr.message);
            }

        } catch (error) {
            console.error('[Parse Error]:', error.message, '| Raw:', cleanData);
        }
    });
}

initSerial();

// ─── Ruta: Estado Microbit ─────────────────────────────────────────────────
app.get('/api/microbit-status', (req, res) => {
    const stale = lastMicrobitTimestamp
        ? (Date.now() - lastMicrobitTimestamp) > 30000
        : true;
    res.json({
        connected: microbitConnected,
        port: MICROBIT_PORT,
        last_data: lastMicrobitData,
        last_timestamp: lastMicrobitTimestamp,
        data_stale: stale
    });
});

// ─── Ruta: Status principal ────────────────────────────────────────────────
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

        const exactPct = raw.exact_probability_pct != null
            ? parseFloat(raw.exact_probability_pct)
            : null;
        const finalProb    = exactPct ?? prob;
        const finalRiskLvl = raw.risk_level || riskLevel;

        let finalFloodTime = floodTime;
        if (raw.risk_level) {
            if (raw.risk_level === 'CRITICO') finalFloodTime = '15 min';
            else if (raw.risk_level === 'ALTO')    finalFloodTime = '45 min';
            else if (raw.risk_level === 'MEDIO')   finalFloodTime = '> 2 hs';
            else                                   finalFloodTime = 'N/A';
        }

        // Solo incluir datos de sensores si la microbit está conectada y los datos son recientes
        const microbitRecent = lastMicrobitTimestamp
            ? (Date.now() - lastMicrobitTimestamp) < 60000
            : false;

        const senseData = microbitRecent && lastMicrobitData ? {
            water_level: Math.round(lastMicrobitData.nivel_vaso * 10) / 10,
            humidity:    Math.round(lastMicrobitData.humedad_suelo_1 * 10) / 10,
            rain_mm:     Math.round(lastMicrobitData.lluvia_mm * 10) / 10,
            has_sensor:  true
        } : {
            water_level: null,
            humidity:    null,
            rain_mm:     null,
            has_sensor:  false
        };

        res.json({
            sense: senseData,
            vision: {
                storm_density:    raw.exact_probability_pct != null ? Math.round(Math.min(100, finalProb * 0.9)) : null,
                rain_probability: exactPct != null ? Math.round(exactPct) : null
            },
            ai: {
                risk:                  finalRiskLvl,
                probability:           Math.round(finalProb * 100) / 100,
                exact_probability_pct: exactPct,
                estimated_flood_time:  finalFloodTime,
                brain_trained:         raw.brain_trained || false,
            },
            alerts,
            microbit: {
                connected: microbitConnected,
                data_fresh: microbitRecent
            },
            _raw: raw
        });
    } catch (err) {
        res.status(502).json({ error: 'Core IA no disponible', detail: err.message });
    }
});

// ─── Páginas HTML ──────────────────────────────────────────────────────────
app.get('/datos', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'datos.html'));
});

app.get('/explicacion', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'explicacion.html'));
});

app.get('/simulacion', (req, res) => {
    res.sendFile(path.join(__dirname, 'public', 'simulacion.html'));
});

// ─── APIs proxy al Core IA ─────────────────────────────────────────────────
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

app.get('/api/datos/elevacion-grid', async (req, res) => {
    try {
        const lat = parseFloat(req.query.lat || -34.6037);
        const lon = parseFloat(req.query.lon || -58.3816);
        const size = parseInt(req.query.size || 20);
        const delta = parseFloat(req.query.delta || 0.005);
        const r = await axios.get(`${FASTAPI_URL}/datos/elevacion-grid`, {
            params: { lat, lon, size, delta },
            timeout: 30000
        });
        res.json(r.data);
    } catch (err) {
        res.status(502).json({ grid: null, error: err.message });
    }
});

app.get('/api/datos/historico', async (req, res) => {
    try {
        const limit = parseInt(req.query.limit || 100);
        const r = await axios.get(`${FASTAPI_URL}/datos/historico`, { params: { limit }, timeout: 10000 });
        res.json(r.data);
    } catch (err) { res.status(502).json({ data: [], count: 0, error: err.message }); }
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

app.get('/api/satellite-info', async (req, res) => {
    try {
        const r = await axios.get(`${FASTAPI_URL}/satellite-info`, { timeout: 8000 });
        res.json(r.data);
    } catch (err) {
        res.status(502).json({ available: false, error: err.message });
    }
});

app.post('/api/simular', async (req, res) => {
    try {
        const response = await axios.post(`${FASTAPI_URL}/simular`, req.body, { timeout: 60000 });
        res.json(response.data);
    } catch (err) {
        const status = err.response?.status || 502;
        const detail = err.response?.data?.detail || err.message;
        res.status(status).json({ error: 'No se pudo conectar con el Core IA', detail });
    }
});

// ─── Broadcast periódico ───────────────────────────────────────────────────
setInterval(async () => {
    try {
        const statusRes = await axios.get(`${FASTAPI_URL}/status`, { timeout: 5000 });
        io.emit('system_status', {
            ...statusRes.data,
            microbit_connected: microbitConnected
        });
    } catch (err) {
        io.emit('system_error', { message: 'Core IA no responde', detail: err.message });
    }
}, 5000);

// ─── WebSocket ─────────────────────────────────────────────────────────────
io.on('connection', (socket) => {
    console.log(`[Web] Usuario conectado al Dashboard: ${socket.id}`);

    // Enviar estado actual de microbit al conectar
    socket.emit('microbit_status', {
        connected: microbitConnected,
        port: MICROBIT_PORT,
        last_data: lastMicrobitData,
        data_fresh: lastMicrobitTimestamp
            ? (Date.now() - lastMicrobitTimestamp) < 60000
            : false
    });

    socket.on('disconnect', () => {
        console.log(`[Web] Usuario desconectado: ${socket.id}`);
    });
});

server.listen(HTTP_PORT, '0.0.0.0', () => {
    console.log('=============================================');
    console.log(` SPATI — Sistema de Alerta Temprana`);
    console.log(` Dashboard en http://localhost:${HTTP_PORT}`);
    console.log(` Core IA en: ${FASTAPI_URL}`);
    console.log(` Microbit: ${MICROBIT_PORT}`);
    console.log('=============================================');
});
