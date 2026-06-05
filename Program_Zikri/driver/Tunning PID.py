import asyncio
import websockets
import json
import time
import numpy as np
from labjack_unified.devices import LabJackT7
from collections import deque

class TCPStylePIDController:
    def __init__(self):
        self.Kp = 8
        self.Ki = 0.7
        self.Kd = 1.22
        self.min_pwm = 12     # Minimum PWM to overcome static friction
        self.max_pwm = 100     # Maximum PWM output
        self.stop_margin = 0.017  # ~1 degree in radians
        
        # PID State variables
        self.integral = 0
        self.prev_error = 0
        self.prev_time = time.time()
        self.target_angle = 0
        self.current_angle = 0
        
        # Advanced features (seperti di scriptTCP.js)
        self.integral_window = []  # For windowed integral control
        self.max_integral = 5.0    # Anti-windup limit
        self.last_dt = 0          # Delta time untuk logging

    def calculate_pid(self, target_angle, current_angle):
        """
        Implementasi PID yang identik dengan scriptTCP.js calculatePID function
        """
        current_time = time.time()
        dt = current_time - self.prev_time
        
        # Simpan delta time untuk logging
        self.last_dt = dt
        
        # Prevent very small dt to avoid numerical instability
        if dt < 0.001:
            return {'pwm': 0, 'error': 0, 'at_target': False}
        
        error = target_angle - current_angle

        # Anti-windup: Only accumulate integral when within reasonable range
        max_integral_error = 1.0  # About 57 degrees
        if abs(error) < max_integral_error:
            # Windowed integral control
            self.integral_window.append({'error': error, 'dt': dt})
            if len(self.integral_window) > 30:  # Keep last 30 samples
                self.integral_window.pop(0)
            
            # Calculate integral over window
            self.integral = sum(sample['error'] * sample['dt'] for sample in self.integral_window)
            
            # Apply anti-windup limit
            self.integral = max(min(self.integral, self.max_integral), -self.max_integral)
        else:
            # Reset integral when error is too large
            self.integral = 0
            self.integral_window = []

        # Calculate derivative with filtering
        derivative = (error - self.prev_error) / dt if dt > 0 else 0
        
        # PID output calculation
        output = (self.Kp * error) + (self.Ki * self.integral) + (self.Kd * derivative)

        # Dynamic PWM scaling based on error magnitude
        error_degrees = abs(error * 180 / np.pi)
        
        if error_degrees > 30:
            # Full power for large errors
            max_pwm = self.max_pwm
        elif error_degrees > 10:
            # Reduced power for medium errors
            max_pwm = self.max_pwm * 0.7
        else:
            # Fine control for small errors
            max_pwm = self.max_pwm * 0.4

        # Minimum PWM handling
        if abs(error) > self.stop_margin:
            # Ensure minimum PWM for movement
            if abs(output) < self.min_pwm:
                output = np.sign(output) * self.min_pwm
            # Ensure PWM direction matches error direction
            if np.sign(output) != np.sign(error):
                output = np.sign(error) * self.min_pwm

        # Final output limiting
        output = max(min(output, max_pwm), -max_pwm)

        # Stop condition
        at_target = abs(error) < self.stop_margin
        if at_target:
            output = 0

        self.prev_error = error
        self.prev_time = current_time

        # Logging seperti di scriptTCP.js
        print(f"Error: {(error * 180 / np.pi):.2f}°, PWM: {output:.2f}, I: {self.integral:.2f}, D: {derivative:.2f}, dt: {self.last_dt:.4f}s")

        # Final safety clamp before rounding
        if abs(output) < self.min_pwm and output != 0:
            output = np.sign(output) * self.min_pwm

        # Round AFTER ensuring min_pwm threshold
        output = round(output)

        return {
            'pwm': output,
            'error': error,
            'at_target': at_target
        }

    def reset(self):
        """Reset PID controller state"""
        self.integral = 0
        self.integral_window = []
        self.prev_error = 0
        self.prev_time = time.time()

class MotorController:
    def __init__(self):
        self.anglecurr_total = 0
        self.ppr = 8 * 240
        self.lj = LabJackT7()
        self.setup_labjack()
        self.pid = TCPStylePIDController()
        self.target_angle = 0  # in radians
        self.current_angle = 0
        self.control_active = False
        self.new_setpoint_received = False

    def setup_labjack(self):
        self.lj.set_pwm(dirport1='DAC')
        self.lj.set_quadrature()

    def reset_position(self):
        self.anglecurr_total = 0
        initial_encoder_count = self.lj.get_counter()
        self.lj.reset_counter(initial_encoder_count)
        self.current_angle = 0
        # Also reset PID controller
        self.pid.reset()

    def get_current_angle(self):
        encoder_count = self.lj.get_counter()
        self.current_angle = (2 * np.pi / self.ppr) * encoder_count
        return self.current_angle

    def apply_pwm(self, pwm):
        self.lj.set_dutycycle(value1=pwm)

    async def control_loop(self, websocket):
        """
        Control loop yang mengikuti pola scriptTCP.js
        """
        print(f"🎯 Starting TCP-style PID control for target: {(self.target_angle * 180 / np.pi):.2f}°")
        print("-" * 60)
        
        while self.control_active:
            try:
                # Get current position
                current_angle = self.get_current_angle()
                
                # Update PID controller's current angle
                self.pid.current_angle = current_angle
                
                # Log position feedback (seperti di scriptTCP.js)
                print(f"Position Feedback: {(current_angle * 180 / np.pi):.2f}°")
                
                # Send current position to websocket (broadcast ke web clients)
                try:
                    await websocket.send(str(current_angle))
                except websockets.exceptions.ConnectionClosed:
                    print("WebSocket connection closed during control")
                    break
                
                # Always calculate and send PID output (seperti di scriptTCP.js)
                pid_result = self.pid.calculate_pid(self.target_angle, current_angle)
                pwm = pid_result['pwm']
                
                # Apply PWM
                self.apply_pwm(pwm)
                
                # Check for new setpoint
                if self.new_setpoint_received:
                    print("🔄 New setpoint received, continuing with updated target...")
                    self.new_setpoint_received = False
                    continue
                
                
                await asyncio.sleep(0.001)  # 20Hz
                
            except asyncio.CancelledError:
                print("Control loop cancelled")
                break
            except Exception as e:
                print(f"Error in control loop: {e}")
                break
        
        # Stop motor when control ends
        self.apply_pwm(0)
        print("-" * 60)
        print("🛑 Control loop stopped. Motor halted.")

    async def handle_connection(self, websocket):
        control_task = None
        
        try:
            print("Client connected.")
            
            # Handle incoming messages
            async for message in websocket:
                if message == "RESET":
                    print("\n🔄 Reset command received")
                    
                    # Stop current control
                    if self.control_active:
                        self.control_active = False
                        if control_task and not control_task.done():
                            control_task.cancel()
                            try:
                                await control_task
                            except asyncio.CancelledError:
                                pass
                    
                    # Reset PID state 
                    self.pid.reset()
                    self.reset_position()
                    
                    # Short delay to ensure reset 
                    await asyncio.sleep(0.5)
                    
                    await websocket.send("Position Reset")
                    print("✅ Position and PID reset completed")
                    continue

                # New setpoint 
                try:
                    setpoint_deg = float(message)
                    print(f"\n🎯 Received new setpoint: {setpoint_deg}°")
                    
                    # Reset PID state 
                    self.pid.reset()
                    
                    # Short delay to ensure reset 
                    # await asyncio.sleep(0.01)
                    
                    # Convert setpoint to radians
                    self.target_angle = np.deg2rad(setpoint_deg)
                    self.pid.target_angle = self.target_angle
                    
                    # Calculate initial PWM 
                    current_angle = self.get_current_angle()
                    pid_result = self.pid.calculate_pid(self.target_angle, current_angle)
                    
                    # Send PWM
                    self.apply_pwm(pid_result['pwm'])
                    
                    # If control is not active, start it
                    if not self.control_active:
                        self.control_active = True
                        control_task = asyncio.create_task(
                            self.control_loop(websocket)
                        )
                    else:
                        # Signal for updated setpoint
                        self.new_setpoint_received = True
                    
                except ValueError:
                    print(f"❌ Invalid setpoint received: {message}")
                    continue

        except websockets.exceptions.ConnectionClosed:
            print("Client disconnected.")
        except Exception as e:
            print(f"Connection error: {e}")
        finally:
            # Cleanup
            self.control_active = False
            if control_task and not control_task.done():
                control_task.cancel()
                try:
                    await control_task
                except asyncio.CancelledError:
                    pass
            self.apply_pwm(0)
            print("🧹 Motor stopped and connection cleaned up")

    async def start_server(self):
        print("🚀 Starting TCP-style PID WebSocket server on ws://0.0.0.0:8765")
        print("📡 Mode: TCP JavaScript Implementation Style")
        print("\nPID Parameters:")
        print(f"- Kp: {self.pid.Kp}")
        print(f"- Ki: {self.pid.Ki}")
        print(f"- Kd: {self.pid.Kd}")
        print(f"- Min PWM: {self.pid.min_pwm}")
        print(f"- Max PWM: {self.pid.max_pwm}")
        print(f"- Stop Margin: {self.pid.stop_margin:.3f} rad ({self.pid.stop_margin * 180 / np.pi:.1f}°)")
        print("\nFeatures:")
        print("- Windowed integral control (30 samples)")
        print("- Dynamic PWM scaling")
        print("- Anti-windup protection")
        print("- Minimum PWM enforcement")
        print("- Real-time position feedback")
        print("\nCommands:")
        print("- Send angle (degrees): Set target position")
        print("- Send 'RESET': Reset position and PID state")
        print("-" * 60)
        
        async with websockets.serve(self.handle_connection, "0.0.0.0", 8765):
            await asyncio.Future()  # run forever

    def __del__(self):
        self.control_active = False
        self.apply_pwm(0)  # Ensure motor stops
        if hasattr(self, 'lj'):
            self.lj.close()

if __name__ == "__main__":
    try:
        asyncio.run(MotorController().start_server())
    except KeyboardInterrupt:
        print("\nServer stopped by user")
    except Exception as e:
        print(f"Server error: {e}")