const WebSocket = require('ws');
const crypto = require('crypto');
const readline = require('readline');

// Konfigurasi WebSocket
const PORT = 8080;
const HOST = '0.0.0.0';
const key = Buffer.from("0123456789abcdef0123456789abcdef", "utf8"); // 32-byte key

let activeClients = new Set();
let sequenceCounter = 0;

class ChaCha20WebSocketServer {
    constructor() {
        this.wss = null;
        this.setupReadline();
    }

    encryptChaCha20(plaintext) {
        const nonce = crypto.randomBytes(16);
        const cipher = crypto.createCipheriv('chacha20', key, nonce);
        const encrypted = Buffer.concat([cipher.update(plaintext, 'utf8'), cipher.final()]);
        return Buffer.concat([nonce, encrypted]).toString('base64');
    }

    decryptChaCha20(encryptedBase64) {
        const data = Buffer.from(encryptedBase64, 'base64');
        const nonce = data.slice(0, 16);
        const ciphertext = data.slice(16);
        const decipher = crypto.createDecipheriv('chacha20', key, nonce);
        const decrypted = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
        return decrypted.toString('utf8');
    }

    setupReadline() {
        this.rl = readline.createInterface({
            input: process.stdin,
            output: process.stdout
        });

        this.rl.on('line', (input) => {
            const message = input.trim();
            if (message) {
                this.broadcastMessage(message);
            }
        });
    }

    broadcastMessage(message) {
        if (activeClients.size === 0) {
            console.log('❌ No WebSocket clients connected');
            return;
        }

        try {
            sequenceCounter++;
            const encrypted = this.encryptChaCha20(message);

            console.log(`\n📤 BROADCASTING ENCRYPTED MESSAGE:`);
            console.log(`   Sequence: ${sequenceCounter}`);
            console.log(`   Original Message: ${message}`);
            console.log(`   Encrypted Payload: ${encrypted}`);
            console.log(`   Payload Size: ${encrypted.length} bytes`);
            console.log(`   Hex Dump: ${Buffer.from(encrypted).toString('hex').substring(0, 100)}...`);
            console.log(`   Active Clients: ${activeClients.size}`);

            // Kirim hanya pesan terenkripsi (tanpa JSON wrapper)
            activeClients.forEach(ws => {
                if (ws.readyState === WebSocket.OPEN) {
                    ws.send(encrypted);
                }
            });

            console.log("📤 Encrypted message broadcasted!\n");
        } catch (error) {
            console.log(`❌ Error broadcasting message: ${error.message}`);
        }
    }

    handleClientConnection(ws, req) {
        const clientAddress = `${req.socket.remoteAddress}:${req.socket.remotePort}`;
        console.log(`🔐 WebSocket client connected from: ${clientAddress}`);
        
        activeClients.add(ws);
        console.log(`✅ Active WebSocket connections: ${activeClients.size}`);

        // Kirim server handshake (hanya pesan terenkripsi)
        setTimeout(() => {
            const handshakeData = this.encryptChaCha20("SERVER_HANDSHAKE");
            
            console.log(`📤 Sending SERVER HANDSHAKE (${handshakeData.length} bytes)`);
            console.log(`   To Client: ${clientAddress}`);
            console.log(`   Encrypted: ${handshakeData}`);
            ws.send(handshakeData);
        }, 1000);

        // Handle incoming messages
        ws.on('message', (data) => {
            try {
                const encryptedMessage = data.toString();
                
                // Log WebSocket frame untuk Wireshark
                console.log(`\n📡 ENCRYPTED MESSAGE RECEIVED:`);
                console.log(`   From Client: ${clientAddress}`);
                console.log(`   Message Size: ${encryptedMessage.length} bytes`);
                console.log(`   Encrypted Data: ${encryptedMessage}`);
                console.log(`   Hex: ${Buffer.from(encryptedMessage).toString('hex').substring(0, 100)}...`);

                // Dekripsi pesan
                const decrypted = this.decryptChaCha20(encryptedMessage);
                console.log(`🔓 Decrypted Message: ${decrypted}`);
                console.log(`✓ From Client (${clientAddress}): ${decrypted}\n`);

            } catch (error) {
                console.log(`❌ Error processing encrypted message: ${error.message}`);
            }
        });

        // Handle client disconnect
        ws.on('close', (code, reason) => {
            console.log(`📴 WebSocket client ${clientAddress} disconnected`);
            console.log(`   Close Code: ${code}`);
            console.log(`   Reason: ${reason || 'No reason provided'}`);
            activeClients.delete(ws);
            console.log(`   Active connections: ${activeClients.size}\n`);
        });

        // Handle WebSocket errors
        ws.on('error', (error) => {
            console.log(`❌ WebSocket error with ${clientAddress}: ${error.message}`);
            activeClients.delete(ws);
        });

        // Handle pong (ping response)
        ws.on('pong', () => {
            console.log(`🏓 Pong received from ${clientAddress}`);
        });
    }

    startServer() {
        console.log('🔐 ChaCha20 WebSocket Encrypted Chat Server');
        console.log('📊 Starting WebSocket server with encrypted-only payload...');

        // Membuat WebSocket server
        this.wss = new WebSocket.Server({ 
            port: PORT,
            host: HOST,
            perMessageDeflate: false, // Disable compression untuk visibility di Wireshark
            clientTracking: true
        });

        // Handle new connections
        this.wss.on('connection', (ws, req) => {
            this.handleClientConnection(ws, req);
        });

        // Server events
        this.wss.on('listening', () => {
            console.log(`🚀 WebSocket server listening on ${HOST}:${PORT}`);
            console.log('🌐 Waiting for WebSocket client connections...');
            console.log('📊 WebSocket traffic contains only encrypted messages');
            console.log('🔍 Wireshark filters:');
            console.log('   - "tcp.port == 8080" (all traffic)');
            console.log('   - "websocket" (WebSocket frames only)');
            console.log('   - "websocket.payload" (encrypted payload data)');
            console.log('📝 Type message and press ENTER to broadcast to all clients\n');
        });

        this.wss.on('error', (error) => {
            console.log(`❌ WebSocket server error: ${error.message}`);
        });

        // Ping clients periodically
        setInterval(() => {
            activeClients.forEach(ws => {
                if (ws.readyState === WebSocket.OPEN) {
                    ws.ping();
                }
            });
        }, 30000); // Ping every 30 seconds
    }

    shutdown() {
        console.log('\n🛑 WebSocket server shutting down...');
        
        // Kirim shutdown notification ke semua client
        if (activeClients.size > 0) {
            const shutdownData = this.encryptChaCha20("SERVER_SHUTDOWN");
            
            console.log('📤 Sending shutdown notification to all clients...');
            activeClients.forEach(ws => {
                if (ws.readyState === WebSocket.OPEN) {
                    ws.send(shutdownData);
                    ws.close(1000, 'Server shutdown');
                }
            });
        }

        // Close server
        this.wss.close(() => {
            console.log('📴 WebSocket server closed');
            process.exit(0);
        });
    }
}

// Buat dan jalankan server
const server = new ChaCha20WebSocketServer();
server.startServer();

// Handle graceful shutdown
process.on('SIGINT', () => {
    server.shutdown();
});

process.on('SIGTERM', () => {
    server.shutdown();
});

// Handle uncaught exceptions
process.on('uncaughtException', (error) => {
    console.log(`❌ Uncaught Exception: ${error.message}`);
    server.shutdown();
});

console.log('🔐 Initializing ChaCha20 WebSocket Server...');