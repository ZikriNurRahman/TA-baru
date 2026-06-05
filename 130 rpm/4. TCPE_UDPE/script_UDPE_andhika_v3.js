// script_UDPN_encrypted_v2.js — Server WebSocket + UDP + PID (CAST-128 CTR, dua arah)
//
// Arsitektur enkripsi (DUA ARAH PENUH):
//   Pi  --WS[CTR enkripsi]--> Server  : feedback posisi sudut
//   Server  --UDP[CTR enkripsi]--> Pi : perintah PWM & RESET
//
//   Browser  --WS--> Server  : setpoint, PID update (PLAINTEXT)
//   Server  --WS--> Browser  : posisi feedback (PLAINTEXT, throttle 100ms)
//
// Protokol sinkronisasi nonce (anti nonce-reuse):
//   1. Pi konek → kirim JSON auth (plain)
//   2. Server balas "SEND_NONCE"
//   3. Pi generate nonce os.urandom(8) → kirim sebagai hex string (plain)
//   4. Server balas "NONCE_ACK" → sesi CTR dimulai
//   5. cipherRecv (Server dekripsi posisi dari Pi) : counter = nonce
//   6. cipherUDP  (Server enkripsi UDP ke Pi)       : counter = nonce + CHANNEL_OFFSET
//   7. Saat RESET: kedua sisi reset counter ke nilai nonce awal

'use strict';

const WebSocket = require('ws');
const http      = require('http');
const dgram     = require('dgram');
const fs        = require('fs');
const path      = require('path');
const { makeSession, CHANNEL_OFFSET, MASK64 } = require('./encrypt_andhika_CTR');

// ─── State ───────────────────────────────────────────────────────────────────

const udpSocket  = dgram.createSocket('udp4');
const webClients = new Set();

// Satu device Raspberry Pi
let device = {
    ws:           null,
    address:      null,   // IP address Pi (untuk kirim UDP)
    udpPort:      8081,
    authenticated: false,
    nonceReady:   false,
    nonce:        null,   // BigInt nonce sesi ini
    cipherRecv:   null,   // dekripsi posisi dari Pi (WS)
    cipherUDP:    null,   // enkripsi perintah ke Pi (UDP)
};

// Throttle broadcast ke web client
let lastWebUpdate    = 0;
const WEB_UPDATE_MS  = 100;   // 10 FPS → grafik realtime tanpa overload browser

// ─── PID State ───────────────────────────────────────────────────────────────

const PID = {
    Kp: 0, Ki: 0, Kd: 0,
    min_pwm: 24, max_pwm: 100,
    stop_margin: 0.017,
    integral: 0, prev_error: 0, prev_time: null,
    target_angle: null,
    current_angle: 0,
    integral_window: [], max_integral: 5.0,
    last_dt: 0
};

let controlActive = false;

function resetPIDState() {
    PID.integral          = 0;
    PID.integral_window   = [];
    PID.prev_error        = 0;
    PID.prev_time         = null;
    PID.derivative_filter = 0;
    PID.current_angle     = 0;
    PID.target_angle      = null;
    controlActive         = false;
    console.log('✅ PID state reset');
}

// ─── HTTP Server ─────────────────────────────────────────────────────────────

const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index_3.html'), (err, data) => {
            if (err) { res.writeHead(500); res.end('Error loading index_3.html'); return; }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    } else {
        res.writeHead(404); res.end('Not Found');
    }
});

// ─── PID Calculator ──────────────────────────────────────────────────────────

function calculatePID(targetAngle, currentAngle) {
    // Gunakan DT statis 0.01 untuk menghindari jitter jaringan kampus
    const dt = 0.01;
    const error = targetAngle - currentAngle;

    // Perbaikan Integral: Hanya aktifkan jika error cukup kecil untuk menghindari windup
    if (Math.abs(error) < 0.5) { // 0.5 rad sekitar 28 derajat
        PID.integral += error * dt;
    } else {
        PID.integral = 0;
    }

    const P = PID.Kp * error;
    const I = PID.Ki * PID.integral;
    const D = PID.Kd * (error - PID.prev_error) / dt;

    let output = P + I + D;

    // Batasan max_pwm adaptif berdasarkan jarak ke target
    let current_max_pwm = PID.max_pwm;
    const error_degrees = Math.abs(error * 180 / Math.PI);
    
    if (error_degrees <= 10) {
        current_max_pwm = PID.max_pwm * 0.4;
    } else if (error_degrees <= 30) {
        current_max_pwm = PID.max_pwm * 0.7;
    }

    // -----------------------------------------------------------------
    // LOGIKA PENGHENTIAN & KOMPENSASI GESEKAN (Stiction Compensation)
    // -----------------------------------------------------------------
    const atTarget = Math.abs(error) <= PID.stop_margin;

    if (atTarget) {
        output = 0;
        PID.integral_window = []; 
    } else {
        // Deteksi apakah as motor sedang bergerak atau tersangkut (diam)
        // Jika perubahan posisi sangat kecil (< 0.0005 rad), anggap motor sedang diam
        const delta_position = Math.abs(error - PID.prev_error);
        const is_moving = delta_position > 0.0005; 

        let dynamic_min_pwm = 0;

        if (!is_moving) {
            // FASE STATIS: Motor mogok di dekat target. 
            // Butuh daya penuh (24) untuk mendobrak roda gigi.
            dynamic_min_pwm = PID.min_pwm; 
        } else {
            // FASE KINETIK: Motor sedang meluncur masuk ke zona target!
            // Gaya gesek melemah. Turunkan daya pendobrak agar tidak kebablasan.
            dynamic_min_pwm = 20; // Daya merayap ringan (Bisa diturunkan ke 10 jika masih overshoot)
        }

        // Terapkan daya dorong dinamis
        if (Math.abs(output) < dynamic_min_pwm) {
            output = Math.sign(error) * dynamic_min_pwm;
        }
    }

    output = Math.max(Math.min(output, current_max_pwm), -current_max_pwm);
    PID.prev_error = error;

    return { pwm: Math.round(output), error: error, atTarget: atTarget };
}

// ─── UDP Sender (terenkripsi) ─────────────────────────────────────────────────

function sendUDP(message) {
    if (!device.address || !device.cipherUDP) return;
    const encrypted = device.cipherUDP.encrypt(String(message));
    udpSocket.send(encrypted, device.udpPort, device.address, (err) => {
        if (err) console.error('UDP send error:', err);
    });
}

function sendResetUDP() {
    if (!device.address || !device.cipherUDP) return;
    const encrypted = device.cipherUDP.encrypt('RESET');
    udpSocket.send(encrypted, device.udpPort, device.address, (err) => {
        if (err) console.error('UDP RESET error:', err);
        else     console.log(`[CTR] UDP RESET → ${device.address}:${device.udpPort}`);
    });
}

// ─── WebSocket Server ─────────────────────────────────────────────────────────

const wss = new WebSocket.Server({ server });

const serverHandler = async (ws, req) => {
    const clientType = req.headers.origin ? 'web' : 'device';
    let clientAddress = req.socket.remoteAddress;
    if (clientAddress.startsWith('::ffff:')) clientAddress = clientAddress.substr(7);
    if (clientAddress === '::1') clientAddress = '127.0.0.1';
    const clientId = clientAddress + ':' + req.socket.remotePort;

    console.log(`📡 ${clientType} connected: ${clientId}`);

    if (clientType === 'web') {
        webClients.add(ws);
        ws.isDevice = false;
    } else {
        ws.isDevice        = true;
        ws.sessionReady    = false;
        ws.nonceReady      = false;
    }

    ws.on('message', async (message) => {
        const raw = message.toString().trim();

        // ══════════════════════════════════════════════════════════════
        // WEB CLIENT — PLAINTEXT (tidak berubah dari referensi)
        // ══════════════════════════════════════════════════════════════
        if (clientType === 'web') {
            if (raw.startsWith('{')) {
                try {
                    const j = JSON.parse(raw);
                    if (j.type === 'pid') {
                        const Kp = parseFloat(j.Kp), Ki = parseFloat(j.Ki), Kd = parseFloat(j.Kd);
                        if (!isNaN(Kp) && !isNaN(Ki) && !isNaN(Kd)) {
                            PID.Kp = Kp; PID.Ki = Ki; PID.Kd = Kd;
                            PID.integral          = 0;
                            PID.integral_window   = [];
                            PID.derivative_filter = 0;
                            PID.prev_time         = null;
                            console.log(`🔧 PID Kp:${Kp} Ki:${Ki} Kd:${Kd}`);
                            ws.send(JSON.stringify({ type: 'pid_ack', Kp, Ki, Kd }));
                        }
                    }
                } catch (e) { console.error('JSON error:', e.message); }
                return;
            }

            const setpoint = parseFloat(raw);
            if (!isNaN(setpoint)) {
                console.log(`\n🎯 Setpoint: ${setpoint}°`);
                resetPIDState();

                // Kirim RESET ke Pi via UDP (terenkripsi)
                sendResetUDP();

                await new Promise(r => setTimeout(r, 50));

                PID.target_angle = setpoint * Math.PI / 180;
                PID.prev_time    = Date.now();
                controlActive    = true;

                // Kirim PWM awal via UDP (terenkripsi)
                const pid = calculatePID(PID.target_angle, PID.current_angle);
                sendUDP(String(pid.pwm));
                console.log(`Initial UDP PWM (encrypted): ${pid.pwm}`);
            }
            return;
        }

        // ══════════════════════════════════════════════════════════════
        // DEVICE — TAHAP 1: AUTENTIKASI (plain JSON)
        // ══════════════════════════════════════════════════════════════
        if (!ws.sessionReady) {
            try {
                const auth = JSON.parse(raw);
                if (auth.name === 'Andhika' && auth.password === '2210951014') {
                    ws.sessionReady = true;
                    device.ws       = ws;
                    device.address  = clientAddress;
                    ws.send('SEND_NONCE');
                    console.log(`✅ Auth OK: ${clientId} — menunggu nonce...`);
                } else {
                    console.log(`❌ Auth FAIL: ${clientId}`);
                    ws.close();
                }
            } catch (e) { ws.close(); }
            return;
        }

        // ══════════════════════════════════════════════════════════════
        // DEVICE — TAHAP 2: TERIMA NONCE (plain hex, anti nonce-reuse)
        // Nonce berbeda tiap sesi → dibangkitkan os.urandom(8) di Pi
        // ══════════════════════════════════════════════════════════════
        if (!ws.nonceReady) {
            try {
                const nonceHex = raw.trim();
                if (!/^[0-9a-fA-F]{1,16}$/.test(nonceHex)) {
                    throw new Error('Format nonce tidak valid: ' + nonceHex);
                }
                const nonce = BigInt('0x' + nonceHex);

                // Buat session cipher dari nonce:
                //   cipherRecv → dekripsi posisi (WS) dari Pi
                //   cipherSend → TIDAK dipakai di WS (Pi tidak menerima via WS)
                // Untuk UDP:
                //   cipherUDP  → enkripsi perintah ke Pi
                //              → counter = nonce + CHANNEL_OFFSET (channel terpisah)
                const session      = makeSession(nonce);
                device.cipherRecv  = session.cipherRecv;   // counter = nonce
                device.cipherUDP   = session.cipherSend;   // counter = nonce + CHANNEL_OFFSET
                device.nonce       = nonce;
                device.nonceReady  = true;
                device.authenticated = true;
                ws.nonceReady      = true

                ws.send('NONCE_ACK');
                console.log(`🔑 Nonce: 0x${nonceHex} → sesi CTR dua arah aktif`);
                console.log(`   cipherRecv  counter = 0x${nonce.toString(16)}`);
                console.log(`   cipherUDP   counter = 0x${((nonce + CHANNEL_OFFSET) & MASK64).toString(16)}`);
            } catch (e) {
                console.error('Nonce error:', e.message);
                ws.close();
            }
            return;
        }

        // ══════════════════════════════════════════════════════════════
        // DEVICE — TAHAP 3: OPERASI NORMAL
        // Menerima feedback posisi terenkripsi dari Pi via WebSocket
        // ══════════════════════════════════════════════════════════════

        // Konfirmasi RESET dari Pi (plain text)
        if (raw === 'Position Reset') {
            console.log('↩️  Position Reset confirmed');
            // Reset counter kedua cipher ke nilai nonce awal
            device.cipherRecv.reset(device.nonce);
            device.cipherUDP.reset((device.nonce + CHANNEL_OFFSET) & MASK64);
            console.log('🔄 CTR counter di-reset ke nonce awal');
            return;
        }

        // Terima posisi terenkripsi → dekripsi → PID → kirim PWM via UDP
        try {
            const decrypted    = device.cipherRecv.decrypt(raw);
            const currentAngle = parseFloat(decrypted);

            if (isNaN(currentAngle)) {
                console.warn(`⚠️ Dekripsi non-angka: "${decrypted}"`);
                return;
            }

            PID.current_angle = currentAngle;

            // ── Broadcast ke web client (plain text, throttle 100ms) ──────
            // index_3.html menggunakan parseFloat() → harus string angka biasa
            const now = Date.now();
            if (now - lastWebUpdate >= WEB_UPDATE_MS) {
                const payload = String(currentAngle);
                webClients.forEach(wsWeb => {
                    if (wsWeb.readyState === WebSocket.OPEN && !wsWeb.isDevice) {
                        wsWeb.send(payload);
                    }
                });
                lastWebUpdate = now;
            }

            // ── Hitung PID → kirim PWM via UDP (terenkripsi) ─────────────
            if (controlActive) {
                const pid = calculatePID(PID.target_angle, currentAngle);
                sendUDP(String(pid.pwm));
                if (pid.atTarget) console.log('🏁 At target');
            } else {
                sendUDP('0');
            }

        } catch (e) {
            console.error('Decrypt/PID error:', e.message);
        }
    });

    ws.on('close', () => {
        if (clientType === 'web') {
            webClients.delete(ws);
        } else if (ws.isDevice) {
            device.ws            = null;
            device.address       = null;
            device.authenticated = false;
            device.nonceReady    = false;
            device.cipherRecv    = null;
            device.cipherUDP     = null;
            device.nonce         = null;
            resetPIDState();
            console.log(`📴 Device off: ${clientId}`);
        }
        console.log(`[-] ${clientType} ${clientId}`);
    });

    ws.on('error', err => console.error(`WS(${clientType}):`, err.message));
};

wss.on('connection', serverHandler);

// ─── Start Server ─────────────────────────────────────────────────────────────

const PORT = 8080;
server.listen(PORT, '0.0.0.0', () => {
    console.log(`\n${'='.repeat(60)}`);
    console.log(`🚀 Server CAST-128 CTR (dua arah) berjalan`);
    console.log(`   HTTP/WS : http://0.0.0.0:${PORT}`);
    console.log(`   UDP →Pi : port ${device.udpPort}`);
    console.log('='.repeat(60));
    console.log('Enkripsi: CAST-128 CTR — dua arah penuh');
    console.log('  Pi→Server (posisi, WS) : ENCRYPTED 🔐');
    console.log('  Server→Pi (PWM, UDP)   : ENCRYPTED 🔐');
    console.log('  Server→Pi (RESET, UDP) : ENCRYPTED 🔐');
    console.log('  Browser↔Server         : PLAINTEXT  ✓');
    console.log('Anti nonce-reuse: os.urandom(8) per sesi ✓');
    console.log('Web update throttle     : 100ms (10 FPS) ✓');
    console.log('='.repeat(60));
    console.log('\nLangkah: 1) Isi Kp,Ki,Kd → 2) Update PID → 3) Isi Setpoint → 4) Send\n');

    const ciphers = require('crypto').getCiphers();
    if (ciphers.includes('cast5-ecb')) {
        console.log('✅ cast5-ecb (primitif CTR): tersedia');
    } else {
        console.error('❌ cast5-ecb tidak tersedia — jalankan dengan: node --openssl-legacy-provider script_UDPN_encrypted_v2.js');
    }
});
