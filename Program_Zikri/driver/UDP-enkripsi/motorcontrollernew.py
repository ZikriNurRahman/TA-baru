import asyncio
import websockets
import json
import time
import numpy as np
from labjack_unified.devices import LabJackT7
from encrypt import enkripsi, dekripsi  # Import fungsi ChaCha20 encryption/decryption

class MotorController:
    def __init__(self):
        # Controller configuration
        self.anglecurr_total = 0
        self.ppr = 8 * 240  # Pulses per rotation
        self.lj = LabJackT7()
        self.initial_encoder_count = 0
        
        # Network configuration
        self.server_ip = "10.96.1.153"
        self.udp_port = 8766
        self.ws_port = 8765
        
        # Control and safety parameters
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
        # Calculate absolute angle based on initial position
        current_count = self.lj.get_counter()
        encoder_diff = current_count - self.initial_encoder_count
        return (2 * np.pi / self.ppr) * encoder_diff

    def update_position(self):
        # Update the current absolute position
        self.anglecurr_total = self.get_current_angle()
        return self.anglecurr_total

    def run_motor(self, angle):
        # Convert angle to PWM command (simplest approach)
        pwm_value = np.clip(angle, -100, 100)
        
        # Print diagnostic info
        print(f"Setting motor PWM to: {pwm_value}")
        
        # Set the PWM directly - let's make this as simple as possible
        self.lj.set_dutycycle(value1=pwm_value)
        
        # Update position after setting PWM
        current_angle = self.update_position()
        print(f"Current angle after setting PWM: {current_angle * 180 / np.pi}°")
        
        return current_angle

    async def setup_udp(self):
        self.udp_transport, _ = await asyncio.get_event_loop().create_datagram_endpoint(
            lambda: UDPClientProtocol(self),
            local_addr=('0.0.0.0', self.udp_port)
        )
        print(f"UDP listener started on port {self.udp_port}")

    async def handle_websocket_feedback(self):
        reconnect_delay = 1  # Initial reconnect delay in seconds
        max_reconnect_delay = 10  # Maximum reconnect delay
        
        while True:  # Always run regardless of self.running state
            try:
                uri = f"ws://{self.server_ip}:{self.ws_port}"
                print(f"Connecting to WebSocket server at {uri}...")
                
                async with websockets.connect(uri) as websocket:
                    # Authentication
                    auth_data = {"name": "Egi", "password": "2110952042"}
                    await websocket.send(json.dumps(auth_data))
                    response = await websocket.recv()
                    print(f"WebSocket authentication: {response}")

                    # Reset reconnect delay after successful connection
                    reconnect_delay = 1
                    
                    # Feedback loop with continuous position updates
                    while True:  # Continue sending feedback
                        # Update position before sending feedback
                        current_angle = self.update_position()
                        
                        # Encrypt the position before sending - Updated to match wire.py
                        position_str = str(current_angle)
                        encrypted_position = enkripsi(position_str)
                        
                        # Send encrypted message directly (not as JSON)
                        await websocket.send(encrypted_position)
                        print(f"Sent encrypted position feedback: {current_angle * 180 / np.pi}°")
                        
                        await asyncio.sleep(0.001)  # 10Hz feedback rate

            except websockets.exceptions.ConnectionClosed:
                print(f"WebSocket connection closed, reconnecting in {reconnect_delay} seconds...")
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)
            except Exception as e:
                print(f"WebSocket Error: {e}")
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)

    def safety_check(self):
        if time.time() - self.last_command_time > self.command_timeout:
            self.lj.set_dutycycle(value1=0)
            print("Safety timeout: Motor stopped")

    async def run(self):
        await asyncio.gather(
            self.setup_udp(),
            self.handle_websocket_feedback()
        )

    def __del__(self):
        print("Shutting down controller, stopping motor...")
        self.lj.set_dutycycle(value1=0)
        if hasattr(self, 'udp_transport'):
            self.udp_transport.close()
        self.lj.close()

class UDPClientProtocol:
    def __init__(self, controller):
        self.controller = controller

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            message = data.decode()
            print(f"Received UDP data: {message}")
            
            # Special case for RESET command (unencrypted)
            if message == "RESET":
                response = self.controller.reset_position()
                print(f"Reset position: {response}")
                return
            
            # For other commands, try to decrypt - Updated to match wire.py
            try:
                # Try to decrypt the message directly
                decrypted_message = dekripsi(message)
                print(f"Decrypted message: {decrypted_message}")
                
                try:
                    # Try to convert to number
                    angle = int(float(decrypted_message))
                    self.controller.last_command_time = time.time()
                    response = self.controller.run_motor(angle)
                    print(f"Command executed: {response}")
                except ValueError:
                    print(f"Could not convert to number: {decrypted_message}")
                    
            except Exception as decrypt_error:
                # If decryption fails, try direct parsing (for backward compatibility)
                try:
                    angle = int(float(message))
                    self.controller.last_command_time = time.time()
                    response = self.controller.run_motor(angle)
                    print(f"Unencrypted command executed: {response}")
                except ValueError:
                    print(f"Invalid command format: {message}")
                    
        except Exception as e:
            print(f"Error processing UDP command: {e}")
        finally:
            self.controller.safety_check()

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