const { spawn } = require('child_process');
const path = require('path');

const PYTHON_APP_DIR = path.join(__dirname, 'inundaciones/backend-python/app');

function startProcess(name, cmd, args, cwd) {
    const proc = spawn(cmd, args, { cwd, stdio: 'inherit', shell: false });
    proc.on('error', (err) => console.error(`[${name}] Error al iniciar:`, err.message));
    proc.on('exit', (code) => console.log(`[${name}] Proceso terminó con código ${code}`));
    return proc;
}

console.log('[Launcher] Iniciando Core IA (uvicorn)...');
startProcess('Core IA', 'python3', ['-m', 'uvicorn', 'core_ia:app', '--host', '0.0.0.0', '--port', '8000'], PYTHON_APP_DIR);

setTimeout(() => {
    console.log('[Launcher] Iniciando servidor Node.js...');
    require('./inundaciones/web-node/src/server.js');
}, 3000);
