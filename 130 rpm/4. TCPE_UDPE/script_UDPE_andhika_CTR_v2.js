'use strict';

const WebSocket = require('ws');
const http = require('http');
const dgram = require('dgram');
const fs = require('fs');
const path = require('path');
const { makeSession, CHANNEL_OFFSET, MASK64 } = require('./encrypt_andhika_CTR');

const udpSocket = dgram.createSocket('udp4');
const webClients = new Set();
let lastWebUpdate = 0;
const WEB_UPDATE_INTERVAL = 100; 

let deviceAddr = null;
const DEVICE_UDP_PORT = 8081;

const PID = {
    Kp: 0, Ki: 0, Kd: 0,
    min_pwm: 24, max_pwm: 100, stop_margin: 0.017,
    integral: 0, prev_error: 0, prev_time: null,
    target_angle: 0, current_angle: 0,
    integral_window: [], max_integral: 5.0
};
let controlActive = false;

function resetPIDState() {
    PID.integral = 0; PID.integral_window = [];
    PID.prev_error = 0; PID.prev_time = null;
    controlActive = false;
}

const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index_3.html'), (err, data) => {
            if (err) { res.writeHead(500); return; }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    }
});
const wss = new WebSocket.Server({ server });

function calculatePID(target, current) {
    const now = Date.now();
    if (!PID.prev_time) { 
        PID.prev_time = now; 
        return { pwm: 0, atTarget: false }; 
    }
    const dt = Math.max((now - PID.prev_time) / 1000, 0.001);
    const error = target - current;
    
    if (Math.abs(error) < 0.5 && Math.abs(error) > PID.stop_margin) {
        PID.integral_window.push({ error, dt });
        if (PID.integral_window.length > 20) PID.integral_window.shift();
        PID.integral = PID.integral_window.reduce((s, x) => s + x.error * x.dt, 0);
    } else { PID.integral = 0; PID.integral_window = []; }

    const derivative = (error - PID.prev_error) / dt;
    let output = (PID.Kp * error) + (PID.Ki * PID.integral) + (PID.Kd * derivative);
    
    output = Math.min(Math.max(output, -PID.max_pwm), PID.max_pwm);
    const atTarget = Math.abs(error) < PID.stop_margin;
    if (atTarget) output = 0;

    PID.prev_error = error;
    PID.prev_time = now;
    return { pwm: Math.round(output), atTarget };
}

function sendEncryptedUDP(ws, message) {
    if (ws.cipherSend && deviceAddr) {
        const encrypted = ws.cipherSend.encrypt(message);
        udpSocket.send(encrypted, DEVICE_UDP_PORT, deviceAddr);
    }
}

const serverHandler = async (ws, req) => {
    const clientId = req.socket.remoteAddress;
    const clientType = req.headers.origin ? 'web' : 'device';
    
    if (clientType === 'web') webClients.add(ws);
    else { ws.isDevice = true; deviceAddr = clientId; }

    ws.on('message', async (message) => {
        const raw = message.toString().trim();

        // ─── WEB CLIENT ──────────────────────────────────────────────
        if (clientType === 'web') {
            if (raw.startsWith('{')) {
                try {
                    const j = JSON.parse(raw);
                    if (j.type === 'pid') {
                        PID.Kp = j.Kp; PID.Ki = j.Ki; PID.Kd = j.Kd;
                        ws.send(JSON.stringify({type:'pid_ack', ...j}));
                    }
                } catch(e){}
                return;
            }

            const sp = parseFloat(raw);
            if (!isNaN(sp)) {
                resetPIDState();
                
                // 1. KIRIM RESET VIA WEBSOCKET (DIJAMIN SAMPAI)
                wss.clients.forEach(c => {
                    if (c.isDevice && c.readyState === WebSocket.OPEN) {
                        c.send('RESET'); // Plaintext via TCP
                    }
                });

                await new Promise(r => setTimeout(r, 100)); // Delay 100ms
                PID.target_angle = sp * Math.PI / 180;
                controlActive = true;
            }
            return;
        }

        // ─── DEVICE (RASPBERRY PI) ───────────────────────────────────
        if (ws.isDevice) {
            // Autentikasi & Sync Nonce
            if (!ws.cipherRecv && raw.includes("nonce")) {
                try {
                    const auth = JSON.parse(raw);
                    const nonce = BigInt('0x' + auth.nonce);
                    const session = makeSession(nonce);
                    ws.cipherRecv = session.cipherRecv;
                    ws.cipherSend = session.cipherSend;
                    ws.nonce = nonce;
                    ws.send("NONCE_ACK");
                    console.log(`✅ Sesi Enkripsi Aktif untuk Device`);
                } catch(e) { ws.close(); }
                return;
            }

            // SINKRONISASI COUNTER DARI DEVICE
            if (raw === 'Position Reset') {
                console.log('↩️ Position Reset confirmed. Sinkronisasi Counter...');
                ws.cipherRecv.reset(ws.nonce);
                ws.cipherSend.reset((ws.nonce + CHANNEL_OFFSET) & MASK64);
                return;
            }

            // Dekripsi Feedback Posisi
            try {
                const decrypted = ws.cipherRecv.decrypt(raw);
                const currentAngle = parseFloat(decrypted);
                
                if (!isNaN(currentAngle)) {
                    PID.current_angle = currentAngle;

                    const now = Date.now();
                    if (now - lastWebUpdate >= WEB_UPDATE_INTERVAL) {
                        webClients.forEach(c => {
                            if(c.readyState === WebSocket.OPEN) c.send(String(currentAngle));
                        });
                        lastWebUpdate = now;
                    }

                    if (controlActive) {
                        const res = calculatePID(PID.target_angle, currentAngle);
                        sendEncryptedUDP(ws, String(res.pwm)); // PWM dikirim via UDP
                    }
                }
            } catch(e) {}
        }
    });

    ws.on('close', () => {
        webClients.delete(ws);
        if (ws.isDevice) { deviceAddr = null; controlActive = false; }
    });
};

wss.on('connection', serverHandler);
server.listen(8080, () => console.log("🚀 Server Encrypted UDP/WS on port 8080"));