import asyncio
import websockets
import json
import time
import numpy as np
import pandas as pd
from labjack_unified.devices import LabJackT7
# Removed the decryption import

class MotorController:
    def __init__(self):
        # Controller configuration - IDENTICAL to original
        self.anglecurr_total = 0
        self.ppr = 8 * 240  # Pulses per rotation
        self.lj = LabJackT7()
        self.initial_encoder_count = 0
        
        # Network configuration
        self.server_ip = "10.96.1.153"
        self.ws_port = 8765
        
        # Control and safety parameters - IDENTICAL to original
        self.running = True
        self.last_command_time = time.time()
        self.command_timeout = 1.0
        
        # Initialize hardware
        self.setup_labjack()
        self.initial_encoder_count = self.lj.get_counter()  # Save initial position

    def setup_labjack(self):
        self.lj.set_pwm(dirport1='DAC')
        self.lj.set_quadrature()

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
        print(f"Setting motor PWM to: {pwm_value}")
        
        # Set the PWM directly - IDENTICAL to original
        self.lj.set_dutycycle(value1=pwm_value)
        
        # Update position after setting PWM - IDENTICAL to original
        current_angle = self.update_position()
        print(f"Current angle after setting PWM: {current_angle * 180 / np.pi}°")
        
        return current_angle

    def safety_check(self):
        # IDENTICAL to original
        if time.time() - self.last_command_time > self.command_timeout:
            self.lj.set_dutycycle(value1=0)
            print("Safety timeout: Motor stopped")

    async def handle_websocket_feedback(self):
        # IDENTICAL reconnection logic to original
        reconnect_delay = 1  # Initial reconnect delay in seconds
        max_reconnect_delay = 10  # Maximum reconnect delay
        
        feedback_active = False  # Track if feedback should be sent
        
        while True:  # Always run regardless of self.running state
            try:
                uri = f"ws://{self.server_ip}:{self.ws_port}"
                print(f"Connecting to WebSocket server at {uri}...")
                
                async with websockets.connect(uri) as websocket:
                    # Authentication - IDENTICAL to original
                    auth_data = {"name": "Egi", "password": "2110952042"}
                    await websocket.send(json.dumps(auth_data))
                    response = await websocket.recv()
                    print(f"WebSocket authentication: {response}")

                    # Reset reconnect delay after successful connection
                    reconnect_delay = 1
                    
                    # Message handling loop
                    while True:
                        try:
                            # Listen for commands from server
                            message = await asyncio.wait_for(websocket.recv(), timeout=0.1)
                            print(f"Received command: {message}")
                            
                            self.last_command_time = time.time()
                            
                            if message == "RESET":
                                response = self.reset_position()
                                print(f"Reset position: {response}")
                                await websocket.send(response)
                                feedback_active = False  # Stop feedback after reset
                                continue
                            
                            try:
                                # Try to convert to number (first float then int) - IDENTICAL to original
                                angle = int(float(message))
                                response = self.run_motor(angle)
                                print(f"Command executed: {response}")
                                
                                # Send immediate response
                                await websocket.send(str(response))
                                
                                # Activate continuous feedback after receiving setpoint
                                feedback_active = True
                                
                            except ValueError:
                                print(f"Invalid command format: {message}")
                                
                        except asyncio.TimeoutError:
                            # No message received, continue with feedback if active
                            if feedback_active:
                                # Continuous feedback loop with IDENTICAL rate to original
                                current_angle = self.update_position()
                                await websocket.send(str(current_angle))
                                print(f"Sent position feedback: {current_angle * 180 / np.pi}°")
                                await asyncio.sleep(0.001)  # IDENTICAL 1000Hz feedback rate
                            else:
                                await asyncio.sleep(0.1)  # Wait longer if no feedback needed
                                
                        except websockets.exceptions.ConnectionClosed:
                            print("WebSocket connection closed during operation")
                            break
                            
                        # Safety check - IDENTICAL to original
                        self.safety_check()

            except websockets.exceptions.ConnectionClosed:
                print(f"WebSocket connection closed, reconnecting in {reconnect_delay} seconds...")
                feedback_active = False
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)
            except Exception as e:
                print(f"WebSocket Error: {e}")
                feedback_active = False
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)

    async def run(self):
        # Single WebSocket connection - simplified from original dual approach
        await self.handle_websocket_feedback()

    def __del__(self):
        # IDENTICAL cleanup to original
        print("Shutting down controller, stopping motor...")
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