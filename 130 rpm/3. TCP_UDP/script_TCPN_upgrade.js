const WebSocket = require('ws');
const http = require('http');
const fs = require('fs');
const path = require('path');

const authenticatedClients = new Map();
const webClients = new Set();

// =============================================
// VARIABEL PENAHAN WAKTU (THROTTLE) WEB
// =============================================
let lastWebUpdate = 0;
const WEB_UPDATE_INTERVAL = 100; // 100 milidetik (10 FPS)

// PID Controller Parameters - default 0, diisi dari web
const PID = {
    Kp: 0,
    Ki: 0,
    Kd: 0,
    min_pwm: 24,
    max_pwm: 100,
    stop_margin: 0.017,  // ~1 degree in radians
    integral: 0,
    prev_error: 0,
    prev_time: null,
    target_angle: 0,
    current_angle: 0,
    integral_window: [],
    max_integral: 5.0,
    derivative_filter: 0,
    derivative_alpha: 0.1,
    last_dt: 0,
    min_dt: 0.001,
    max_dt: 0.1
};

let controlActive = false; // apakah sistem sedang aktif mengontrol motor

// =============================================
// RESET PID STATE SEPENUHNYA
// =============================================
function resetPIDState() {
    PID.integral = 0;
    PID.integral_window = [];
    PID.prev_error = 0;
    PID.prev_time = null;
    PID.derivative_filter = 0;
    PID.current_angle = 0;
    controlActive = false;
    console.log('✅ PID state reset');
}

// Create HTTP server untuk melayani index.html
const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index.html'), (err, data) => {
            if (err) { res.writeHead(500); res.end('Error loading index.html'); return; }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    }
});

const wss = new WebSocket.Server({ server });

function calculatePID(targetAngle, currentAngle) {
    const current_time = Date.now();

    if (PID.prev_time === null) {
        PID.prev_time = current_time;
        PID.prev_error = targetAngle - currentAngle;
        return { pwm: 0, error: PID.prev_error, atTarget: false };
    }

    let dt = (current_time - PID.prev_time) / 1000;
    dt = Math.max(Math.min(dt, PID.max_dt), PID.min_dt);
    PID.last_dt = dt;

    const error = targetAngle - currentAngle;

    // Anti-windup integral
    const maxIntegralError = 0.5;
    if (Math.abs(error) < maxIntegralError && Math.abs(error) > PID.stop_margin) {
        PID.integral_window.push({ error, dt });
        if (PID.integral_window.length > 20) PID.integral_window.shift();
        PID.integral = PID.integral_window.reduce((sum, s) => sum + s.error * s.dt, 0);
        PID.integral = Math.max(Math.min(PID.integral, PID.max_integral), -PID.max_integral);
    } else if (Math.abs(error) >= maxIntegralError) {
        PID.integral = 0;
        PID.integral_window = [];
    }

    // Derivative dengan low-pass filter
    const raw_derivative = dt > 0 ? (error - PID.prev_error) / dt : 0;
    PID.derivative_filter = PID.derivative_alpha * raw_derivative + (1 - PID.derivative_alpha) * PID.derivative_filter;
    const derivative = PID.derivative_filter;

    let output = (PID.Kp * error) + (PID.Ki * PID.integral) + (PID.Kd * derivative);

    // Dynamic PWM scaling
    const errorDegrees = Math.abs(error * 180 / Math.PI);
    let maxPwm;
    if (errorDegrees > 45) maxPwm = PID.max_pwm;
    else if (errorDegrees > 20) maxPwm = PID.max_pwm * 0.8;
    else if (errorDegrees > 5) maxPwm = PID.max_pwm * 0.6;
    else maxPwm = PID.max_pwm * 0.3;

    // Minimum PWM
    if (Math.abs(error) > PID.stop_margin) {
        const minPwmScaled = PID.min_pwm * Math.min(1, Math.abs(error) / PID.stop_margin);
        if (Math.abs(output) < minPwmScaled) output = Math.sign(output) * minPwmScaled;
        if (Math.sign(output) !== Math.sign(error)) output = Math.sign(error) * minPwmScaled;
    }

    output = Math.min(Math.max(output, -maxPwm), maxPwm);

    const atTarget = Math.abs(error) < PID.stop_margin;
    if (atTarget) output = 0;

    PID.prev_error = error;
    PID.prev_time = current_time;

    console.log(`Error: ${(error * 180 / Math.PI).toFixed(2)}°, PWM: ${output.toFixed(2)}, Kp:${PID.Kp} Ki:${PID.Ki} Kd:${PID.Kd}, dt:${PID.last_dt.toFixed(4)}s`);

    return { pwm: Math.round(output), error, atTarget };
}

// =============================================
// KIRIM RESET KE SEMUA DEVICE
// =============================================
function sendResetToDevices() {
    wss.clients.forEach(client => {
        if (client.readyState === WebSocket.OPEN && client.isDevice) {
            client.send('RESET');
        }
    });
    console.log('📤 RESET sent to all devices');
}

// =============================================
// KIRIM PWM KE SEMUA DEVICE
// =============================================
function sendPWMToDevices(pwm) {
    wss.clients.forEach(client => {
        if (client.readyState === WebSocket.OPEN && client.isDevice) {
            client.send(String(pwm));
        }
    });
}

const serverHandler = async (ws, req) => {
    const clientId = req.socket.remoteAddress + ':' + req.socket.remotePort;
    const clientType = req.headers.origin ? 'web' : 'device';
    console.log(`🔌 New ${clientType} client connected: ${clientId}`);

    if (clientType === 'web') {
        webClients.add(ws);
        ws.isDevice = false;
    } else {
        ws.isDevice = false; // Belum terautentikasi
    }

    ws.on('message', async (message) => {
        const raw = message.toString().trim();

        // ==============================
        // HANDLER PESAN DARI WEB CLIENT
        // ==============================
        if (clientType === 'web') {

            // Pesan JSON (update PID)
            if (raw.startsWith('{')) {
                try {
                    const jsonData = JSON.parse(raw);
                    if (jsonData.type === 'pid') {
                        const newKp = parseFloat(jsonData.Kp);
                        const newKi = parseFloat(jsonData.Ki);
                        const newKd = parseFloat(jsonData.Kd);

                        if (!isNaN(newKp) && !isNaN(newKi) && !isNaN(newKd)) {
                            PID.Kp = newKp;
                            PID.Ki = newKi;
                            PID.Kd = newKd;

                            // Reset integral & derivative saat PID diperbarui
                            PID.integral = 0;
                            PID.integral_window = [];
                            PID.derivative_filter = 0;
                            PID.prev_time = null;

                            console.log(`✅ PID Updated → Kp:${PID.Kp}, Ki:${PID.Ki}, Kd:${PID.Kd}`);

                            // Konfirmasi ke web
                            ws.send(JSON.stringify({ type: 'pid_ack', Kp: PID.Kp, Ki: PID.Ki, Kd: PID.Kd }));
                        }
                    }
                } catch (e) {
                    console.error('JSON parse error:', e);
                }
                return;
            }

            // Pesan setpoint (angka)
            const setpoint = parseFloat(raw);
            if (!isNaN(setpoint)) {
                console.log(`\n🎯 New setpoint: ${setpoint}°`);

                // 1. Reset PID state sepenuhnya
                resetPIDState();

                // 2. Kirim RESET ke device agar encoder di-reset
                sendResetToDevices();

                // 3. Tunggu motor benar-benar berhenti
                await new Promise(resolve => setTimeout(resolve, 500));

                // 4. Set target angle
                PID.target_angle = setpoint * Math.PI / 180;
                controlActive = true;

                // 5. Hitung PWM awal
                const pidOutput = calculatePID(PID.target_angle, PID.current_angle);

                // 6. Kirim PWM ke device
                sendPWMToDevices(pidOutput.pwm);

                console.log(`📤 Initial PWM sent: ${pidOutput.pwm}`);
            }
            return;
        }

        // ==============================
        // HANDLER PESAN DARI DEVICE
        // ==============================

        // Autentikasi
        if (!ws.isDevice) {
            try {
                const authData = JSON.parse(raw);
                if (authData.name === 'Andhika' && authData.password === '2210951014') {
                    ws.isDevice = true;
                    ws.clientId = clientId;
                    ws.send('Selamat datang! Anda terautentikasi.');
                    console.log(`✅ Device authenticated: ${clientId}`);
                } else {
                    console.log(`❌ Auth failed: ${clientId}`);
                    ws.close();
                }
            } catch (e) {
                console.error('Auth error:', e);
                ws.close();
            }
            return;
        }

        // Data posisi dari device
        const currentAngle = parseFloat(raw);
        if (!isNaN(currentAngle)) {
            PID.current_angle = currentAngle;
            console.log(`📍 Position: ${(currentAngle * 180 / Math.PI).toFixed(2)}°`);

            // ========================================================
            // BLOK LOGIKA BARU: Broadcast posisi DENGAN THROTTLE
            // ========================================================
            const now = Date.now();
            if (now - lastWebUpdate >= WEB_UPDATE_INTERVAL) {
                webClients.forEach(client => {
                    if (client.readyState === WebSocket.OPEN) {
                        client.send(String(currentAngle));
                    }
                });
                lastWebUpdate = now;
            }
            // ========================================================

            // Hitung dan kirim PWM hanya jika kontrol aktif
            if (controlActive) {
                const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                // Kirim PWM hasil PID (PID sudah menghasilkan 0 saat atTarget)
                // controlActive TIDAK dimatikan agar PID terus mengoreksi posisi
                ws.send(String(pidOutput.pwm));

                if (pidOutput.atTarget) {
                    console.log('🏁 At target - PID holding position.');
                }
            } else {
                // Kontrol tidak aktif, kirim PWM = 0
                ws.send('0');
            }
        }
    });

    ws.on('close', () => {
        if (clientType === 'web') {
            webClients.delete(ws);
        } else if (ws.isDevice) {
            console.log(`📴 Device disconnected: ${clientId}`);
            // Reset control saat device disconnect
            resetPIDState();
        }
        console.log(`${clientType} disconnected: ${clientId}`);
    });

    ws.on('error', (err) => {
        console.error(`WebSocket error (${clientType}):`, err.message);
    });
};

const PORT = 8080;
server.listen(PORT, () => {
    console.log(`\n🚀 Server running on http://localhost:${PORT}`);
    console.log(`📡 WebSocket ready on ws://localhost:${PORT}`);
    console.log(`\nPID awal → Kp:${PID.Kp}, Ki:${PID.Ki}, Kd:${PID.Kd}`);
    console.log(`Langkah: 1) Isi Kp,Ki,Kd di web → 2) Klik Update PID → 3) Isi Setpoint → 4) Klik Send Setpoint\n`);
});

wss.on('connection', serverHandler);