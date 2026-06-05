import asyncio
import websockets
import json
import time
import numpy as np
import threading
import lgpio

class MotorController:
    def __init__(self):
        # --- 1. KONFIGURASI PIN HARDWARE RASPBERRY PI ---
        self.PWM_PIN = 18
        self.IN1_PIN = 23
        self.IN2_PIN = 24
        self.ENCODER_A = 17
        self.ENCODER_B = 27
        
        # --- 2. KONFIGURASI MOTOR & ENCODER ---
        self.anglecurr_total = 0
        self.ppr = 2024 # Sesuaikan PPR (506 jika pakai motor lama)
        self.encoder_count = 0
        self.initial_encoder_count = 0
        
        # --- 3. KONFIGURASI JARINGAN ---
        self.server_ip = "10.119.17.80"
        self.ws_port = 8080
        
        # --- 4. PARAMETER KONTROL & KEAMANAN ---
        self.running = True
        self.last_command_time = time.time()
        self.command_timeout = 1.0
        
        # --- 5. INISIALISASI HARDWARE ---
        self.h = lgpio.gpiochip_open(0)
        self.setup_gpio()
        
        # Mulai pembacaan encoder di background
        self.start_encoder()
        self.initial_encoder_count = self.encoder_count

    def setup_gpio(self):
        # Setup Output Motor
        lgpio.gpio_claim_output(self.h, self.IN1_PIN)
        lgpio.gpio_claim_output(self.h, self.IN2_PIN)
        lgpio.gpio_claim_output(self.h, self.PWM_PIN)
        
        # Setup Input Encoder
        lgpio.gpio_claim_input(self.h, self.ENCODER_A, lgpio.SET_PULL_NONE)
        lgpio.gpio_claim_input(self.h, self.ENCODER_B, lgpio.SET_PULL_NONE)

    def encoder_poller(self):
        last_a = lgpio.gpio_read(self.h, self.ENCODER_A)
        last_b = lgpio.gpio_read(self.h, self.ENCODER_B)
        
        while self.running:
            current_a = lgpio.gpio_read(self.h, self.ENCODER_A)
            current_b = lgpio.gpio_read(self.h, self.ENCODER_B)
            
            if current_a != last_a:
                if current_a != current_b:
                    self.encoder_count -= 1
                else:
                    self.encoder_count += 1
                last_a = current_a
                
            if current_b != last_b:
                if current_a == current_b:
                    self.encoder_count -= 1
                else:
                    self.encoder_count += 1
                last_b = current_b
            time.sleep(0)

    def start_encoder(self):
        self.encoder_thread = threading.Thread(target=self.encoder_poller, daemon=True)
        self.encoder_thread.start()

    def reset_position(self):
        self.anglecurr_total = 0
        self.initial_encoder_count = self.encoder_count
        return "Position Reset"

    def get_current_angle(self):
        encoder_diff = self.encoder_count - self.initial_encoder_count
        return (2 * np.pi / self.ppr) * encoder_diff

    def update_position(self):
        self.anglecurr_total = self.get_current_angle()
        return self.anglecurr_total

    def run_motor(self, pwm_val):
        # Menerima perintah PWM dari server, membatasi -100 s/d 100
        pwm_val = np.clip(pwm_val, -100, 100)
        
        # PERBAIKAN FLOAT DI SINI
        duty = int(abs(pwm_val))
        
        # Logika arah putaran motor
        if pwm_val > 0:
            lgpio.gpio_write(self.h, self.IN1_PIN, 1)
            lgpio.gpio_write(self.h, self.IN2_PIN, 0)
        elif pwm_val < 0:
            lgpio.gpio_write(self.h, self.IN1_PIN, 0)
            lgpio.gpio_write(self.h, self.IN2_PIN, 1)
        else:
            lgpio.gpio_write(self.h, self.IN1_PIN, 0)
            lgpio.gpio_write(self.h, self.IN2_PIN, 0)

        # Tembakkan PWM
        lgpio.tx_pwm(self.h, self.PWM_PIN, 1000, duty)
        
        current_angle = self.update_position()
        return current_angle

    def safety_check(self):
        if time.time() - self.last_command_time > self.command_timeout:
            self.run_motor(0)

    async def handle_websocket_feedback(self):
        reconnect_delay = 1
        max_reconnect_delay = 10
        feedback_active = False
        
        while self.running:
            try:
                uri = f"ws://{self.server_ip}:{self.ws_port}"
                print(f"Connecting to WebSocket server at {uri}...")
                
                async with websockets.connect(uri) as websocket:
                    auth_data = {"name": "Andhika", "password": "2210951014"}
                    await websocket.send(json.dumps(auth_data))
                    response = await websocket.recv()
                    print(f"WebSocket authentication: {response}")

                    reconnect_delay = 1
                    
                    while self.running:
                        try:
                            message = await asyncio.wait_for(websocket.recv(), timeout=0.1)
                            self.last_command_time = time.time()
                            
                            if message == "RESET":
                                response = self.reset_position()
                                print(f"Reset position: {response}")
                                self.run_motor(0)
                                await websocket.send(response)
                                feedback_active = False
                                continue
                            
                            try:
                                pwm_command = int(float(message))
                                response_angle = self.run_motor(pwm_command)
                                await websocket.send(str(response_angle))
                                feedback_active = True
                            except ValueError:
                                pass
                                
                        except asyncio.TimeoutError:
                            if feedback_active:
                                current_angle = self.update_position()
                                await websocket.send(str(current_angle))
                                await asyncio.sleep(0.01) 
                            else:
                                await asyncio.sleep(0.1)
                                
                        except websockets.exceptions.ConnectionClosed:
                            print("WebSocket connection closed during operation")
                            break
                            
                        self.safety_check()

            except websockets.exceptions.ConnectionClosed:
                print(f"Connection closed, reconnecting in {reconnect_delay}s...")
                feedback_active = False
                self.run_motor(0)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)
            except Exception as e:
                print(f"WebSocket Error: {e}")
                feedback_active = False
                self.run_motor(0)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)

    async def run(self):
        await self.handle_websocket_feedback()

    def __del__(self):
        print("Shutting down controller, stopping motor...")
        self.running = False
        try:
            self.run_motor(0)
            lgpio.gpiochip_close(self.h)
        except:
            pass

async def main():
    controller = MotorController()
    try:
        await controller.run()
    except KeyboardInterrupt:
        print("\nKeyboard interrupt received. Stopping...")
    except Exception as e:
        print(f"Unexpected error: {e}")
    finally:
        print("Cleaning up resources...")
        controller.running = False
        try:
            controller.run_motor(0)
            lgpio.gpiochip_close(controller.h)
        except:
            pass

if __name__ == "__main__":
    asyncio.run(main())
