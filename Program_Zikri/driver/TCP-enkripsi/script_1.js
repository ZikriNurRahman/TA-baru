const WebSocket = require('ws');
const http = require('http');
const fs = require('fs');
const path = require('path');
const { enkripsi, dekripsi } = require('./encrypt'); // Import fungsi ChaCha20

// Debugging flag
const DEBUG = true;

// Debug logger
function debugLog(message) {
    if (DEBUG) {
        console.log(`[DEBUG] ${message}`);
    }
}

// PID Controller Parameters - IDENTICAL to original system
const PID = {
    Kp: 15,      // Proportional gain - IDENTICAL
    Ki: 8,       // Integral gain - IDENTICAL  
    Kd: 0.1,       // Derivative gain - IDENTICAL
    min_pwm: 12,      // Minimum PWM to overcome static friction - IDENTICAL
    max_pwm: 100,      // Maximum PWM output - IDENTICAL
    stop_margin: 0.017,  // ~1 degree - IDENTICAL
    integral: 0,
    prev_error: 0,
    prev_time: Date.now(),
    target_angle: null,
    current_angle: 0,
    integral_window: [],  // For windowed integral control - IDENTICAL
    max_integral: 5.0    // Anti-windup limit - IDENTICAL
};

// Store device information - IDENTICAL to original
const deviceState = {
    authenticated: false,
    hasSetpoint: false
};

// Create HTTP server for web interface - IDENTICAL to original
const server = http.createServer((req, res) => {
    if (req.url === '/') {
        fs.readFile(path.join(__dirname, 'index.html'), (err, data) => {
            if (err) {
                res.writeHead(500);
                res.end('Error loading index.html');
                return;
            }
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(data);
        });
    }
});

// IDENTICAL PID calculation function to original
function calculatePID(targetAngle, currentAngle) {
    if (targetAngle === null) {
        return { pwm: 0, error: 0 };
    }

    const current_time = Date.now();
    const dt = (current_time - PID.prev_time) / 1000;  // Convert to seconds
    const error = targetAngle - currentAngle;

    // Anti-windup: Only accumulate integral when within reasonable range - IDENTICAL
    const maxIntegralError = 1.0; // About 57 degrees
    if (Math.abs(error) < maxIntegralError) {
        // Windowed integral control - IDENTICAL
        PID.integral_window.push({ error: error, dt: dt });
        if (PID.integral_window.length > 30) { // Keep last 30 samples
            PID.integral_window.shift();
        }
        
        // Calculate integral over window - IDENTICAL
        PID.integral = PID.integral_window.reduce((sum, sample) => 
            sum + sample.error * sample.dt, 0);
        
        // Apply anti-windup limit - IDENTICAL
        PID.integral = Math.max(Math.min(PID.integral, PID.max_integral), -PID.max_integral);
    } else {
        // Reset integral when error is too large - IDENTICAL
        PID.integral = 0;
        PID.integral_window = [];
    }

    // Calculate derivative with filtering - IDENTICAL
    const derivative = dt > 0 ? (error - PID.prev_error) / dt : 0;
    
    // PID output calculation - IDENTICAL
    let output = (PID.Kp * error) + (PID.Ki * PID.integral) + (PID.Kd * derivative);

    // Dynamic PWM scaling based on error magnitude - IDENTICAL
    const errorDegrees = Math.abs(error * 180 / Math.PI);
    let maxPwm;
    
    if (errorDegrees > 30) {
        // Full power for large errors - IDENTICAL
        maxPwm = PID.max_pwm;
    } else if (errorDegrees > 10) {
        // Reduced power for medium errors - IDENTICAL
        maxPwm = PID.max_pwm * 0.7;
    } else {
        // Fine control for small errors - IDENTICAL
        maxPwm = PID.max_pwm * 0.4;
    }

    // Minimum PWM handling - IDENTICAL
    if (Math.abs(error) > PID.stop_margin) {
        // Ensure minimum PWM for movement - IDENTICAL
        if (Math.abs(output) < PID.min_pwm) {
            output = Math.sign(output) * PID.min_pwm;
        }
        // Ensure PWM direction matches error direction - IDENTICAL
        if (Math.sign(output) !== Math.sign(error)) {
            output = Math.sign(error) * PID.min_pwm;
        }
    }

    // Final output limiting - IDENTICAL
    output = Math.min(Math.max(output, -maxPwm), maxPwm);

    // Stop condition - IDENTICAL
    if (Math.abs(error) < PID.stop_margin) {
        output = 0;
    }

    PID.prev_error = error;
    PID.prev_time = current_time;

    // Enhanced logging with debug information
    debugLog(`Error: ${(error * 180 / Math.PI).toFixed(2)}°, PWM: ${output.toFixed(2)}, P: ${(PID.Kp * error).toFixed(2)}, I: ${(PID.Ki * PID.integral).toFixed(2)}, D: ${(PID.Kd * derivative).toFixed(2)}`);

    return {
        pwm: Math.round(output),
        error: error
    };
}

// Store connected web clients - IDENTICAL to original
const webClients = new Set();

// Create WebSocket server - IDENTICAL to original
const wss = new WebSocket.Server({ server });

wss.on('connection', (ws, req) => {
    const clientType = req.headers.origin ? 'web' : 'device';
    let clientAddress = req.socket.remoteAddress;
    
    if (clientAddress.startsWith('::ffff:')) {
        clientAddress = clientAddress.substr(7);
    }
    
    console.log(`New ${clientType} client connected from ${clientAddress}`);

    if (clientType === 'web') {
        webClients.add(ws);
    }

    ws.on('message', async (message) => {
        if (clientType === 'web') {
            try {
                const setpoint = parseFloat(message);
                if (!isNaN(setpoint)) {
                    console.log(`Received setpoint: ${setpoint}°`);
                    PID.target_angle = setpoint * Math.PI / 180;
                    deviceState.hasSetpoint = true;
                    
                    // Reset PID state for new setpoint - IDENTICAL to original
                    PID.integral = 0;
                    PID.integral_window = [];
                    PID.prev_error = 0;
                    PID.prev_time = Date.now();

                    if (deviceState.authenticated) {
                        // Send RESET command first (not encrypted) - IDENTICAL to original
                        wss.clients.forEach(client => {
                            if (client !== ws && client.readyState === WebSocket.OPEN) {
                                client.send("RESET");
                            }
                        });

                        // Wait 500ms before running PID - IDENTICAL to original
                        setTimeout(() => {
                            const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                            
                            // Encrypt PWM command using ChaCha20
                            const pwmMessage = String(pidOutput.pwm);
                            const encryptedPwm = enkripsi(pwmMessage);
                            
                            debugLog(`PWM to send: ${pwmMessage}`);
                            debugLog(`Encrypted PWM: ${encryptedPwm}`);
                            
                            // Send encrypted PWM command to device
                            wss.clients.forEach(client => {
                                if (client !== ws && client.readyState === WebSocket.OPEN) {
                                    client.send(encryptedPwm);
                                }
                            });
                        }, );
                    }
                }
            } catch (error) {
                console.error('Error processing web message:', error);
            }
        } else {
            if (!deviceState.authenticated) {
                try {
                    const authData = JSON.parse(message);
                    if (authData.name === "EGI" && authData.password === "2110952042") {
                        deviceState.authenticated = true;
                        ws.send("Authentication successful");
                        console.log(`Controller authenticated: ${clientAddress}`);
                    } else {
                        ws.close();
                    }
                } catch (error) {
                    console.error('Authentication error:', error);
                    ws.close();
                }
            } else {
                try {
                    // Handle special messages (not encrypted)
                    if (message.toString() === "Position Reset") {
                        debugLog("Position reset confirmed");
                        return;
                    }
                    
                    // Try to parse as encrypted message (ChaCha20 returns base64 string)
                    try {
                        const encryptedMessage = message.toString();
                        debugLog(`Received encrypted message: ${encryptedMessage}`);
                        
                        // Decrypt the received angle data
                        const decryptedAngle = dekripsi(encryptedMessage);
                        debugLog(`Decrypted angle: ${decryptedAngle}`);
                        
                        const currentAngle = parseFloat(decryptedAngle);
                        
                        if (!isNaN(currentAngle)) {
                            PID.current_angle = currentAngle;
                            console.log(`Position feedback: ${(currentAngle * 180 / Math.PI).toFixed(2)}°`);
                            
                            // Broadcast position to all web clients - IDENTICAL to original
                            webClients.forEach(client => {
                                if (client.readyState === WebSocket.OPEN) {
                                    client.send(String(currentAngle));
                                }
                            });
                            
                            // Calculate and send PID output if setpoint exists - IDENTICAL to original
                            if (deviceState.hasSetpoint) {
                                const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                                
                                // Encrypt and send PWM using ChaCha20
                                const pwmMessage = String(pidOutput.pwm);
                                const encryptedPwm = enkripsi(pwmMessage);
                                
                                debugLog(`Sending PWM: ${pwmMessage}`);
                                debugLog(`Encrypted PWM: ${encryptedPwm}`);
                                
                                ws.send(encryptedPwm);
                            }
                        }
                    } catch (decryptError) {
                        // Fallback: try to parse as plain text (for backward compatibility)
                        const currentAngle = parseFloat(message);
                        
                        if (!isNaN(currentAngle)) {
                            debugLog(`Received plain text angle: ${currentAngle}`);
                            
                            PID.current_angle = currentAngle;
                            console.log(`Position feedback: ${(currentAngle * 180 / Math.PI).toFixed(2)}°`);
                            
                            // Broadcast position to all web clients - IDENTICAL to original
                            webClients.forEach(client => {
                                if (client.readyState === WebSocket.OPEN) {
                                    client.send(String(currentAngle));
                                }
                            });
                            
                            // Calculate and send PID output if setpoint exists - IDENTICAL to original
                            if (deviceState.hasSetpoint) {
                                const pidOutput = calculatePID(PID.target_angle, PID.current_angle);
                                
                                // For backward compatibility, send plain text PWM
                                ws.send(String(pidOutput.pwm));
                            }
                        } else {
                            debugLog(`Error decrypting message: ${decryptError.message}`);
                            debugLog(`Raw message: ${message.toString()}`);
                        }
                    }
                } catch (error) {
                    console.error('Error processing device feedback:', error);
                }
            }
        }
    });

    ws.on('close', () => {
        if (clientType === 'device') {
            deviceState.authenticated = false;
            deviceState.hasSetpoint = false;
            PID.target_angle = null;
            console.log(`Controller disconnected: ${clientAddress}`);
        } else {
            webClients.delete(ws);
            console.log(`Web client disconnected: ${clientAddress}`);
        }
    });
});

// Start server - IDENTICAL to original
const WS_PORT = 8765;
server.listen(WS_PORT, () => {
    console.log(`Server running on port ${WS_PORT}`);
    console.log(`WebSocket server: ws://localhost:${WS_PORT}`);
});