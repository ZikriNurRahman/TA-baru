import asyncio
import websockets
import json
import time
import numpy as np
import pandas as pd
from labjack_unified.devices import LabJackT7
from encrypt import dekripsi, enkripsi  # Import fungsi ChaCha20

class MotorController:
    def __init__(self):
        # Controller configuration - IDENTICAL to original
        self.anglecurr_total = 0
        self.ppr = 8 * 240  # Pulses per rotation
        self.lj = LabJackT7()
        self.initial_encoder_count = 0
        
        # Network configurationc:\Users\acer\Downloads\a\Program_Egi\EGI
        self.server_ip = "localhost"
        self.ws_port = 8765
        
        # Control and safety parameters - IDENTICAL to original
        self.running = True
        self.last_command_time = time.time()
        self.command_timeout = 1.0
        
        # Debug mode
        self.debug_mode = True
        
        # Initialize hardware
        self.setup_labjack()
        self.initial_encoder_count = self.lj.get_counter()  # Save initial position

    def setup_labjack(self):
        self.lj.set_pwm(dirport1='DAC')
        self.lj.set_quadrature()

    def debug_print(self, message):
        if self.debug_mode:
            print(f"[DEBUG] {message}")

    def reset_position(self):
        self.anglecurr_total = 0
        self.initial_encoder_count = self.lj.get_counter()
        return "Position Reset"

    def get_current_angle(self):
        # Calculate absolute angle based on initial position - IDENTICAL to original
        current_count = self.lj.get_counter()
        encoder_diff = current_count - self.initial_encoder_count
        return (2 * np.pi / self.ppr) * encoder_diff

    def update_position(self):
        # Update the current absolute position - IDENTICAL to original
        self.anglecurr_total = self.get_current_angle()
        return self.anglecurr_total

    def run_motor(self, angle):
        # Convert angle to PWM command - IDENTICAL to original
        pwm_value = np.clip(angle, -100, 100)
        
        # Print diagnostic info - IDENTICAL to original
        self.debug_print(f"Setting motor PWM to: {pwm_value}")
        
        # Set the PWM directly - IDENTICAL to original
        self.lj.set_dutycycle(value1=pwm_value)
        
        # Update position after setting PWM - IDENTICAL to original
        current_angle = self.update_position()
        self.debug_print(f"Current angle after setting PWM: {current_angle * 180 / np.pi}°")
        
        return current_angle

    def safety_check(self):
        # IDENTICAL to original
        if time.time() - self.last_command_time > self.command_timeout:
            self.lj.set_dutycycle(value1=0)
            self.debug_print("Safety timeout: Motor stopped")

    async def handle_websocket_feedback(self):
        # IDENTICAL reconnection logic to original
        reconnect_delay = 1  # Initial reconnect delay in seconds
        max_reconnect_delay = 10  # Maximum reconnect delay
        
        feedback_active = False  # Track if feedback should be sent
        
        while True:  # Always run regardless of self.running state
            try:
                uri = f"ws://{self.server_ip}:{self.ws_port}"
                self.debug_print(f"Connecting to WebSocket server at {uri}...")
                
                async with websockets.connect(uri) as websocket:
                    # Authentication - IDENTICAL to original
                    auth_data = {"name": "Egi", "password": "2110952042"}
                    await websocket.send(json.dumps(auth_data))
                    response = await websocket.recv()
                    self.debug_print(f"WebSocket authentication: {response}")

                    # Reset reconnect delay after successful connection
                    reconnect_delay = 1
                    
                    # Message handling loop
                    while True:
                        try:
                            # Listen for commands from server
                            message = await asyncio.wait_for(websocket.recv(), timeout=0.1)
                            self.debug_print(f"Raw message received: {message}")
                            
                            self.last_command_time = time.time()
                            
                            # Handle special case: RESET command (not encrypted)
                            if message == "RESET":
                                self.debug_print("Got reset command")
                                response = self.reset_position()
                                self.debug_print(f"Reset position: {response}")
                                await websocket.send(response)
                                feedback_active = False  # Stop feedback after reset
                                continue
                            
                            # Try to decrypt message (ChaCha20 returns base64 string)
                            try:
                                # Message is encrypted ChaCha20
                                self.debug_print(f"Received encrypted data: {message}")
                                decrypted_message = dekripsi(message)
                                self.debug_print(f"Decrypted message: {decrypted_message}")
                                
                                try:
                                    # Try to convert to number (first float then int)
                                    angle = int(float(decrypted_message))
                                    self.debug_print(f"Running motor with PWM: {angle}")
                                    response = self.run_motor(angle)
                                    self.debug_print(f"Command executed: {response}")
                                    
                                    # Encrypt position feedback using ChaCha20
                                    position_str = str(response)
                                    encrypted_position = enkripsi(position_str)
                                    
                                    # Send encrypted response as base64 string
                                    await websocket.send(encrypted_position)
                                    self.debug_print(f"Sent encrypted position feedback: {response}")
                                    self.debug_print(f"Encrypted: {encrypted_position}")
                                    
                                    # Activate continuous feedback after receiving setpoint
                                    feedback_active = True
                                    
                                except ValueError:
                                    self.debug_print(f"Could not convert to number: {decrypted_message}")
                                    
                            except Exception as decrypt_error:
                                # Fallback: try to parse as plain text (backward compatibility)
                                self.debug_print(f"Not encrypted format, trying plain text: {message}")
                                try:
                                    angle = int(float(message))
                                    self.debug_print(f"Running motor with PWM: {angle}")
                                    response = self.run_motor(angle)
                                    self.debug_print(f"Command executed: {response}")
                                    
                                    # For backward compatibility, send plain text response
                                    await websocket.send(str(response))
                                    
                                    # Activate continuous feedback after receiving setpoint
                                    feedback_active = True
                                    
                                except ValueError:
                                    self.debug_print(f"Invalid command format: {message}")
                                
                        except asyncio.TimeoutError:
                            # No message received, continue with feedback if active
                            if feedback_active:
                                # Continuous feedback loop with IDENTICAL rate to original
                                current_angle = self.update_position()
                                
                                # Encrypt position feedback using ChaCha20
                                position_str = str(current_angle)
                                encrypted_position = enkripsi(position_str)
                                
                                # Send encrypted feedback as base64 string
                                await websocket.send(encrypted_position)
                                self.debug_print(f"Sent encrypted position feedback: {current_angle * 180 / np.pi}°")
                                await asyncio.sleep(0.001)  # IDENTICAL 1000Hz feedback rate
                            else:
                                await asyncio.sleep(0.1)  # Wait longer if no feedback needed
                                
                        except websockets.exceptions.ConnectionClosed:
                            self.debug_print("WebSocket connection closed during operation")
                            break
                            
                        # Safety check - IDENTICAL to original
                        self.safety_check()

            except websockets.exceptions.ConnectionClosed:
                self.debug_print(f"WebSocket connection closed, reconnecting in {reconnect_delay} seconds...")
                feedback_active = False
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)
            except Exception as e:
                self.debug_print(f"WebSocket Error: {e}")
                feedback_active = False
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)

    async def run(self):
        # Single WebSocket connection - simplified from original dual approach
        await self.handle_websocket_feedback()

    def __del__(self):
        # IDENTICAL cleanup to original
        self.debug_print("Shutting down controller, stopping motor...")
        self.lj.set_dutycycle(value1=0)
        self.lj.close()

async def main():
    controller = MotorController()
    try:
        await controller.run()
    except KeyboardInterrupt:
        print("Keyboard interrupt received")
    except Exception as e:
        print(f"Unexpected error: {e}")
    finally:
        print("Cleaning up resources...")
        controller.__del__()  # Explicitly call destructor

if __name__ == "__main__":
    asyncio.run(main())