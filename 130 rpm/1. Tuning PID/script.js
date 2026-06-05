const WebSocket = require('ws');
const http = require('http');
const fs = require('fs');
const path = require('path');

const authenticatedClients = new Map();
const webClients = new Set();

// --- KONFIGURASI PID BARU (Dengan 3 Jurus Rahasia LabJack) ---
const PID = {
    Kp: 0,
    Ki: 0,
    Kd: 0,
    min_pwm: 24,          // Tenaga minimal pendobrak gaya gesek statis
    max_pwm: 100,         // Tenaga maksimal (agar bisa mengejar target dengan cepat)
    stop_margin: 0.017,   // Toleransi berhenti ~1 derajat (dalam radian)
    integral: 0,
    prev_error: 0,
    prev_time: Date.now(),
    target_angle: 0,
    current_angle: 0,
    last_dt: 0,
    
    // Fitur Baru dari LabJack
    integral_window: [],  // Untuk menyimpan memori error jangka pendek
    max_integral: 5.0     // Batas ledakan windup
};

// --- PEMBUATAN HTTP SERVER (Yang sempat terhapus) ---
const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index_3.html'), (err, data) => {
            if (err) {
                res.writeHead(500);
                res.end('Error loading index_3.html');
                return;
            }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    } else if (req.url === '/openloop.html') {
        fs.readFile(path.join(__dirname, 'openloop.html'), (err, data) => {
            if (err) {
                res.writeHead(500);
                res.end('Error loading openloop.html');
                return;
            }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    } else {
        res.writeHead(404);
        res.end('Halaman tidak ditemukan');
    }
});

// Pembuatan WebSocket terikat ke HTTP Server
const wss = new WebSocket.Server({ server });

// --- FUNGSI OTAK KENDALI PID ---
function calculatePID(targetAngle, currentAngle) {
    const now = Date.now();
    const dt = (now - PID.prev_time) / 1000; // Konversi ke detik
    
    PID.last_dt = dt;
    
    // Cegah error pembagian nol jika data terlalu cepat
    if (dt < 0.001) return { pwm: 0, error: 0, atTarget: false };
    
    const error = targetAngle - currentAngle;
    
    // -----------------------------------------------------------------
    // 1. JURUS WINDOWED INTEGRAL (Mencegah Grafik Terjun Bebas)
    // -----------------------------------------------------------------
    const max_integral_error = 1.0; // Hanya menabung error saat jarak < 57 derajat
    if (Math.abs(error) < max_integral_error) {
        PID.integral_window.push({ error: error, dt: dt });
        if (PID.integral_window.length > 30) {
            PID.integral_window.shift(); 
        }
        PID.integral = PID.integral_window.reduce((sum, sample) => sum + (sample.error * sample.dt), 0);
        PID.integral = Math.max(Math.min(PID.integral, PID.max_integral), -PID.max_integral);
    } else {
        PID.integral = 0;
        PID.integral_window = [];
    }

    const P = PID.Kp * error;
    const I = PID.Ki * PID.integral;
    const derivative = (error - PID.prev_error) / dt;
    const D = PID.Kd * derivative;

    let output = P + I + D;

    // -----------------------------------------------------------------
    // 2. JURUS DYNAMIC PWM SCALING (Pengereman Bertahap Otomatis)
    // -----------------------------------------------------------------
    const error_degrees = Math.abs(error * 180 / Math.PI);
    let current_max_pwm = PID.max_pwm;
    
    if (error_degrees > 30) {
        current_max_pwm = PID.max_pwm;       
    } else if (error_degrees > 10) {
        current_max_pwm = PID.max_pwm * 0.7; 
    } else {
        current_max_pwm = PID.max_pwm * 0.4; 
    }

    if (Math.abs(error) > PID.stop_margin) {
        if (Math.abs(output) < PID.min_pwm) {
            output = Math.sign(output) * PID.min_pwm;
        }
        if (Math.sign(output) !== Math.sign(error)) {
            output = Math.sign(error) * PID.min_pwm;
        }
    }

    output = Math.max(Math.min(output, current_max_pwm), -current_max_pwm);

    // -----------------------------------------------------------------
    // 3. JURUS SAFETY STOP MUTLAK (Mencegah Osilasi Gigi Gergaji)
    // -----------------------------------------------------------------
    const atTarget = Math.abs(error) <= PID.stop_margin;
    if (atTarget) {
        output = 0;               
        PID.integral_window = []; 
    }

    PID.prev_error = error;
    PID.prev_time = now;

    if (Math.abs(output) < PID.min_pwm && output !== 0) {
        output = Math.sign(output) * PID.min_pwm;
    }
    
    return {
        pwm: Math.round(output),
        error: error,
        atTarget: atTarget
    };
}

// --- FUNGSI KOMUNIKASI WEBSOCKET ---
const serverHandler = async (ws, req) => {
    const clientId = req.socket.remoteAddress;
    const clientType = (req.headers['user-agent'] && req.headers['user-agent'].includes('Mozilla')) ? 'web' : 'device';
    console.log(`New ${clientType} client connected from ${clientId}`);

    if (clientType === 'web') {
        webClients.add(ws);
    }

    try {
        ws.on('message', async (message) => {
            if (clientType === 'web') {
                try {
                    const msgStr = message.toString();
                    
                    let parsed = null;
                    try { parsed = JSON.parse(msgStr); } catch(e) {}
                    
                    if (parsed && parsed.type === 'pid') {
                        if (!isNaN(parsed.Kp)) PID.Kp = parsed.Kp;
                        if (!isNaN(parsed.Ki)) PID.Ki = parsed.Ki;
                        if (!isNaN(parsed.Kd)) PID.Kd = parsed.Kd;
                        console.log(`PID Updated: Kp=${PID.Kp}, Ki=${PID.Ki}, Kd=${PID.Kd}`);
                        
                        PID.integral = 0;
                        PID.prev_error = 0;
                    } else {
                        const setpoint = parseFloat(msgStr);
                        if (isNaN(setpoint)) return;
                        console.log(`Received new setpoint: ${setpoint}°`);
                        
                        PID.integral = 0;
                        PID.prev_error = 0;
                        PID.prev_time = Date.now();
                        
                        const resetMessage = "RESET";
                        wss.clients.forEach(client => {
                            if (client.readyState === WebSocket.OPEN && authenticatedClients.has(client.clientId)) {
                                client.send(resetMessage);
                            }
                        });

                        await new Promise(resolve => setTimeout(resolve, 500));

                        PID.target_angle = setpoint * Math.PI / 180;
                        const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                        const pwmMessage = String(pidOutput.pwm);
                        
                        wss.clients.forEach(client => {
                            if (client.readyState === WebSocket.OPEN && authenticatedClients.has(client.clientId)) {
                                client.send(pwmMessage);
                            }
                        });
                    }
                } catch (error) {
                    console.error('Error processing setpoint:', error);
                }
            } else {
                if (!authenticatedClients.has(clientId)) {
                    try {
                        const authData = JSON.parse(message);
                        if (authData.name === "Elektro" && authData.password === "bayar10rb") {
                            authenticatedClients.set(clientId, true);
                            ws.clientId = clientId;
                            ws.send("Selamat datang! Anda terautentikasi.");
                        } else {
                            ws.close();
                        }
                    } catch (error) {
                        console.error('Authentication error:', error);
                        ws.close();
                    }
                } else {
                    try {
                        const currentAngle = parseFloat(message);
                        
                        if (!isNaN(currentAngle)) {
                            PID.current_angle = currentAngle;
                            console.log(`Position Feedback: ${(currentAngle * 180 / Math.PI).toFixed(2)}° | dt: ${PID.last_dt.toFixed(4)}s`);
                            
                            webClients.forEach(client => {
                                if (client.readyState === WebSocket.OPEN) {
                                    client.send(String(currentAngle));
                                }
                            });
                            
                            const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                            ws.send(String(pidOutput.pwm));
                        }
                    } catch (error) {
                        console.error('Error processing position feedback:', error);
                    }
                }
            }
        });

        ws.on('close', () => {
            if (clientType === 'device') {
                authenticatedClients.delete(clientId);
            } else {
                webClients.delete(ws);
            }
            console.log(`${clientType} client disconnected: ${clientId}`);
        });

    } catch (error) {
        console.error(`Connection Error:`, error);
        if (clientType === 'device') {
            authenticatedClients.delete(clientId);
        } else {
            webClients.delete(ws);
        }
    }
};

wss.on('connection', serverHandler);

// --- MENYALAKAN SERVER ---
const PORT = 8080;
server.listen(PORT, () => {
    console.log(`Server is running on http://localhost:${PORT}`);
});

