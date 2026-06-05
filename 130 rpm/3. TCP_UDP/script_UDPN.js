const WebSocket = require('ws');
const http = require('http');
const dgram = require('dgram');
const fs = require('fs');
const path = require('path');

const udpSocket = dgram.createSocket('udp4');
const webClients = new Set();

let deviceInfo = {
    ws: null,
    address: null,
    udpPort: 8081,
    authenticated: false
};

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

function resetPIDState() {
    PID.integral = 0;
    PID.integral_window = [];
    PID.prev_error = 0;
    PID.prev_time = null;
    PID.current_angle = 0;
    PID.target_angle = null;
    console.log('✅ PID state reset');
}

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
    } else {
        res.writeHead(404);
        res.end('Not Found');
    }
});

const wss = new WebSocket.Server({ server });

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

// FUNGSI PENGIRIM UDP KE RASPBERRY PI
function sendUDP(message) {
    if (deviceInfo.address && deviceInfo.authenticated) {
        let cleanAddress = deviceInfo.address.replace(/^.*:/, '');
        
        udpSocket.send(message, deviceInfo.udpPort, cleanAddress, (err) => {
            if (err) console.error('UDP send error:', err);
        });
    }
}

const serverHandler = async (ws, req) => {
    const clientId = req.socket.remoteAddress;
    const clientType = (req.headers['user-agent'] && req.headers['user-agent'].includes('Mozilla')) ? 'web' : 'device';
    console.log(`📡 Koneksi Baru (${clientType}) dari ${clientId}`);

    if (clientType === 'web') {
        webClients.add(ws);
    }

    ws.on('message', async (message) => {
        const msgStr = message.toString();

        if (clientType === 'web') {
            try {
                let parsed = null;
                try { parsed = JSON.parse(msgStr); } catch(e) {}
                
                if (parsed && parsed.type === 'pid') {
                    if (!isNaN(parsed.Kp)) PID.Kp = parsed.Kp;
                    if (!isNaN(parsed.Ki)) PID.Ki = parsed.Ki;
                    if (!isNaN(parsed.Kd)) PID.Kd = parsed.Kd;
                    console.log(`🔧 PID Diperbarui: Kp=${PID.Kp}, Ki=${PID.Ki}, Kd=${PID.Kd}`);
                    resetPIDState();
                } else {
                    const setpoint = parseFloat(msgStr);
                    if (isNaN(setpoint)) return;
                    console.log(`🎯 Setpoint Baru Diterima: ${setpoint}°`);
                    
                    resetPIDState();
                    PID.target_angle = setpoint * Math.PI / 180;
                    sendUDP("RESET");
                }
            } catch (error) {}
        } else {
            if (!deviceInfo.authenticated) {
                try {
                    const authData = JSON.parse(msgStr);
                    if (authData.name === "Andhika" && authData.password === "2210951014") {
                        deviceInfo.authenticated = true;
                        deviceInfo.ws = ws;
                        deviceInfo.address = clientId;
                        ws.isDevice = true;
                        console.log(`✅ Raspberry Pi Terautentikasi (IP: ${deviceInfo.address})`);
                    } else {
                        ws.close();
                    }
                } catch (error) { ws.close(); }
            } else {
                const currentAngle = parseFloat(msgStr);
                if (!isNaN(currentAngle)) {
                    PID.current_angle = currentAngle;
                    
                    webClients.forEach(client => {
                        if (client.readyState === WebSocket.OPEN) {
                            client.send(String(currentAngle));
                        }
                    });
                    
                    if (PID.target_angle !== null) {
                        const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                        sendUDP(String(pidOutput.pwm));
                    }
                }
            }
        }
    });

    ws.on('close', () => {
        if (clientType === 'web') {
            webClients.delete(ws);
        } else if (ws.isDevice) {
            console.log(`📴 Raspberry Pi Terputus: ${clientId}`);
            deviceInfo.ws = null;
            deviceInfo.address = null;
            deviceInfo.authenticated = false;
            resetPIDState();
        }
    });
};

wss.on('connection', serverHandler);

const PORT = 8080;
server.listen(PORT, '0.0.0.0', () => {
    console.log(`\n======================================================`);
    console.log(`🚀 Server UDP/TCP Hybrid Berjalan di IP Server Kampus`);
    console.log(`   Port TCP (WebSocket): ${PORT}`);
    console.log(`   Port UDP (Perintah Motor): ${deviceInfo.udpPort}`);
    console.log(`======================================================\n`);
});