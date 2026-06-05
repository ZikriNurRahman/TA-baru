// script_TCPN.js — Server WebSocket + PID Controller
// Enkripsi: CAST-128 CTR dengan nonce sinkronisasi per sesi
//
// Protokol sinkronisasi nonce:
//   1. Python konek → kirim nonce 8-byte (plain hex string, tidak dienkripsi)
//   2. Server jawab "NONCE_ACK" → sesi CTR dimulai
//   3. Setiap pesan selanjutnya dienkripsi dengan counter yang naik +1
//   4. Saat RESET: Python & Server sama-sama reset counter ke nilai awal

'use strict';

const WebSocket = require('ws');
const http = require('http');
const fs = require('fs');
const path = require('path');
const { makeSession, CHANNEL_OFFSET, MASK64 } = require('./encrypt_andhika_CTR');

const webClients = new Set();

// --- TAMBAHAN VARIABEL PENAHAN WAKTU (THROTTLE) ---
let lastWebUpdate = 0;
const WEB_UPDATE_INTERVAL = 100; // 100 milidetik (10 FPS)
// --------------------------------------------------

// ─── PID STATE ───────────────────────────────────────────────────────────────

const PID = {
    Kp: 0, Ki: 0, Kd: 0,
    min_pwm: 24,
    max_pwm: 100,
    stop_margin: 0.017,   // ~1 derajat dalam radian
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

let controlActive = false;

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

// ─── HTTP SERVER ─────────────────────────────────────────────────────────────

const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index_3.html'), (err, data) => {
            if (err) { res.writeHead(500); res.end('Error loading index_3.html'); return; }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    }
});

const wss = new WebSocket.Server({ server });

// ─── PID CALCULATION ─────────────────────────────────────────────────────────

function calculatePID(targetAngle, currentAngle) {
    const now = Date.now();

    if (PID.prev_time === null) {
        PID.prev_time = now;
        PID.prev_error = targetAngle - currentAngle;
        return { pwm: 0, error: PID.prev_error, atTarget: false };
    }

    let dt = (now - PID.prev_time) / 1000;
    dt = Math.max(Math.min(dt, PID.max_dt), PID.min_dt);
    PID.last_dt = dt;

    const error = targetAngle - currentAngle;

    // Anti-windup integral dengan sliding window
    const maxIntegralError = 0.5;
    if (Math.abs(error) < maxIntegralError && Math.abs(error) > PID.stop_margin) {
        PID.integral_window.push({ error, dt });
        if (PID.integral_window.length > 20) PID.integral_window.shift();
        PID.integral = PID.integral_window.reduce((s, x) => s + x.error * x.dt, 0);
        PID.integral = Math.max(Math.min(PID.integral, PID.max_integral), -PID.max_integral);
    } else if (Math.abs(error) >= maxIntegralError) {
        PID.integral = 0;
        PID.integral_window = [];
    }

    // Derivative dengan low-pass filter
    const raw_d = dt > 0 ? (error - PID.prev_error) / dt : 0;
    PID.derivative_filter = PID.derivative_alpha * raw_d + (1 - PID.derivative_alpha) * PID.derivative_filter;

    let output = PID.Kp * error + PID.Ki * PID.integral + PID.Kd * PID.derivative_filter;

    // Dynamic PWM scaling
    const errDeg = Math.abs(error * 180 / Math.PI);
    const maxPwm = errDeg > 45 ? PID.max_pwm
                 : errDeg > 20 ? PID.max_pwm * 0.8
                 : errDeg > 5  ? PID.max_pwm * 0.6
                 :               PID.max_pwm * 0.3;

    // Minimum PWM agar motor tidak stall
    if (Math.abs(error) > PID.stop_margin) {
        const minScaled = PID.min_pwm * Math.min(1, Math.abs(error) / PID.stop_margin);
        if (Math.abs(output) < minScaled) output = Math.sign(output) * minScaled;
        if (Math.sign(output) !== Math.sign(error)) output = Math.sign(error) * minScaled;
    }

    output = Math.min(Math.max(output, -maxPwm), maxPwm);

    const atTarget = Math.abs(error) < PID.stop_margin;
    if (atTarget) output = 0;

    PID.prev_error = error;
    PID.prev_time = now;

    console.log(`Err:${(error*180/Math.PI).toFixed(2)}° PWM:${Math.round(output)} dt:${dt.toFixed(3)}s`);

    return { pwm: Math.round(output), error, atTarget };
}

// ─── BROADCAST HELPERS ───────────────────────────────────────────────────────

function sendResetToDevices() {
    wss.clients.forEach(c => {
        if (c.readyState === WebSocket.OPEN && c.isDevice) {
            c.send('RESET'); // RESET selalu plain text, tidak dienkripsi
        }
    });
    console.log('📤 RESET → devices');
}

// ─── CONNECTION HANDLER ──────────────────────────────────────────────────────

const serverHandler = async (ws, req) => {
    const clientId = req.socket.remoteAddress + ':' + req.socket.remotePort;
    const clientType = req.headers.origin ? 'web' : 'device';
    console.log(`🔌 ${clientType} connected: ${clientId}`);

    if (clientType === 'web') {
        webClients.add(ws);
        ws.isDevice = false;
    } else {
        ws.isDevice = true;
        ws.sessionReady = false;   // menunggu autentikasi
        ws.nonceReady  = false;    // menunggu nonce
        ws.nonce       = null;     // nonce BigInt dari Python
        ws.cipherRecv  = null;     // cipher untuk dekripsi data masuk
        ws.cipherSend  = null;     // cipher untuk enkripsi data keluar
    }

    ws.on('message', async (message) => {
        const raw = message.toString().trim();

        // ─── WEB CLIENT ──────────────────────────────────────────────
        if (clientType === 'web') {
            if (raw.startsWith('{')) {
                try {
                    const j = JSON.parse(raw);
                    if (j.type === 'pid') {
                        const Kp = parseFloat(j.Kp), Ki = parseFloat(j.Ki), Kd = parseFloat(j.Kd);
                        if (!isNaN(Kp) && !isNaN(Ki) && !isNaN(Kd)) {
                            PID.Kp = Kp; PID.Ki = Ki; PID.Kd = Kd;
                            PID.integral = 0; PID.integral_window = [];
                            PID.derivative_filter = 0; PID.prev_time = null;
                            console.log(`✅ PID Kp:${Kp} Ki:${Ki} Kd:${Kd}`);
                            ws.send(JSON.stringify({ type: 'pid_ack', Kp, Ki, Kd }));
                        }
                    }
                } catch (e) { console.error('JSON:', e.message); }
                return;
            }

            const setpoint = parseFloat(raw);
            if (!isNaN(setpoint)) {
                console.log(`\n🎯 Setpoint: ${setpoint}°`);
                resetPIDState();
                sendResetToDevices();
                // Tunggu 300ms agar motor berhenti dan counter di-reset
                await new Promise(r => setTimeout(r, 500));
                PID.target_angle = setpoint * Math.PI / 180;
                controlActive = true;
                const pid = calculatePID(PID.target_angle, PID.current_angle);

                // Kirim PWM awal terenkripsi ke semua device
                wss.clients.forEach(c => {
                    if (c.readyState === WebSocket.OPEN && c.isDevice && c.cipherSend) {
                        c.send(c.cipherSend.encrypt(String(pid.pwm)));
                    }
                });
            }
            return;
        }

        // ─── DEVICE: TAHAP 1 — AUTENTIKASI ───────────────────────────
        if (!ws.sessionReady) {
            try {
                const auth = JSON.parse(raw);
                if (auth.name === 'Andhika' && auth.password === '2210951014') {
                    ws.sessionReady = true;
                    // Minta Python kirim nonce selanjutnya
                    ws.send('SEND_NONCE');
                    console.log(`✅ Auth OK: ${clientId} — menunggu nonce...`);
                } else {
                    console.log(`❌ Auth FAIL: ${clientId}`);
                    ws.close();
                }
            } catch (e) { ws.close(); }
            return;
        }

        // ─── DEVICE: TAHAP 2 — TERIMA NONCE ─────────────────────────
        if (!ws.nonceReady) {
            try {
                const nonceHex = raw.trim();
                if (!/^[0-9a-fA-F]{1,16}$/.test(nonceHex)) {
                    throw new Error('Format nonce tidak valid: ' + nonceHex);
                }
                const nonce = BigInt('0x' + nonceHex);
                ws.nonce = nonce;

                // Bangun session cipher:
                const session = makeSession(nonce);
                ws.cipherRecv = session.cipherRecv;
                ws.cipherSend = session.cipherSend;
                ws.nonceReady = true;

                ws.send('NONCE_ACK'); // Konfirmasi → Python mulai kirim data
                console.log(`🔑 Nonce diterima: 0x${nonceHex} → sesi CTR aktif`);
            } catch (e) {
                console.error('Nonce error:', e.message);
                ws.close();
            }
            return;
        }

        // ─── DEVICE: TAHAP 3 — OPERASI NORMAL ────────────────────────

        // RESET dikonfirmasi Python dengan plain text
        if (raw === 'Position Reset') {
            console.log('↩️  Position Reset confirmed');
            ws.cipherRecv.reset(ws.nonce);
            ws.cipherSend.reset((ws.nonce + CHANNEL_OFFSET) & MASK64);
            console.log('🔄 CTR counter di-reset ke nilai awal nonce');
            return;
        }

        // Terima posisi terenkripsi → dekripsi → PID → kirim PWM terenkripsi
        try {
            const decrypted = ws.cipherRecv.decrypt(raw);
            const currentAngle = parseFloat(decrypted);

            if (!isNaN(currentAngle)) {
                PID.current_angle = currentAngle;
                console.log(`📍 ${(currentAngle * 180 / Math.PI).toFixed(2)}°`);

                // -------------------------------------------------------------
                // BLOK LOGIKA BARU: Broadcast posisi (plain) dengan Throttle
                // -------------------------------------------------------------
                const now = Date.now();
                if (now - lastWebUpdate >= WEB_UPDATE_INTERVAL) {
                    
                    // Karena index_3.html hanya memproses parseFloat() untuk data posisi,
                    // payload HARUS dikirim dalam bentuk String (angka biasa), BUKAN JSON.
                    const payload = String(currentAngle);
                    
                    webClients.forEach(wsWeb => {
                        if (wsWeb.readyState === WebSocket.OPEN && !wsWeb.isDevice) {
                            wsWeb.send(payload);
                        }
                    });
                    
                    lastWebUpdate = now;
                }
                // -------------------------------------------------------------

                // Hitung PID → kirim PWM terenkripsi
                if (controlActive) {
                    const pid = calculatePID(PID.target_angle, currentAngle);
                    ws.send(ws.cipherSend.encrypt(String(pid.pwm)));
                    if (pid.atTarget) console.log('🏁 At target');
                } else {
                    ws.send(ws.cipherSend.encrypt('0'));
                }
            } else {
                console.warn(`⚠️  Dekripsi non-angka: "${decrypted}"`);
            }
        } catch (e) {
            console.error('Decrypt/PID error:', e.message);
        }
    });

    ws.on('close', () => {
        if (clientType === 'web') webClients.delete(ws);
        else if (ws.isDevice) {
            resetPIDState();
            console.log(`📴 Device off: ${clientId}`);
        }
        console.log(`[-] ${clientType} ${clientId}`);
    });

    ws.on('error', err => console.error(`WS(${clientType}):`, err.message));
};

// ─── START SERVER ────────────────────────────────────────────────────────────

const PORT = 8080;
server.listen(PORT, () => {
    console.log(`\n🚀 Server CAST-128 CTR → http://localhost:${PORT}`);
    console.log(`📡 WebSocket → ws://localhost:${PORT}`);
    console.log(`🔐 Enkripsi: CAST-128 CTR (counter per arah, nonce sync per sesi)`);
    console.log(`\nPID → Kp:${PID.Kp} Ki:${PID.Ki} Kd:${PID.Kd}`);
    console.log(`Langkah: 1) Isi Kp,Ki,Kd → 2) Update PID → 3) Isi Setpoint → 4) Send Setpoint\n`);

    // Verifikasi cast5-ecb tersedia (dipakai sebagai primitif CTR)
    const ciphers = require('crypto').getCiphers();
    if (ciphers.includes('cast5-ecb')) {
        console.log('✅ cast5-ecb (primitif CTR): tersedia');
    } else {
        console.error('❌ cast5-ecb tidak tersedia — coba: node --openssl-legacy-provider script_TCPN.js');
    }
});

wss.on('connection', serverHandler);