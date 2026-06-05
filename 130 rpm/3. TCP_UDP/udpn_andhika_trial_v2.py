import asyncio
import websockets
import json
import time
import socket
import numpy as np
import threading
import lgpio

# ====================================================================
# PROTOKOL PENERIMA UDP (Dengan Filter Anti-Paket Hantu)
# ====================================================================
class UDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, controller):
        self.controller = controller
        self.highest_seq = -1 # Pelacak nomor urut tertinggi

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            message = data.decode().strip()
            if message == "RESET":
                self.highest_seq = -1 # Reset saat uji coba baru
                self.controller.reset_position()
            else:
                try:
                    # Pisahkan Format "NomorUrut:PWM"
                    parts = message.split(":")
                    if len(parts) == 2:
                        seq = int(parts[0])
                        pwm = int(float(parts[1]))
                        
                        # Filter Masa Depan: Abaikan jika paket kadaluarsa
                        if seq > self.highest_seq:
                            self.highest_seq = seq
                            self.controller.run_motor(pwm)
                        # Jika seq lebih kecil, paket dibuang diam-diam (mencegah dengung)
                    else:
                        # Fallback jika Node.js belum diperbarui
                        pwm = int(float(message))
                        self.controller.run_motor(pwm)
                except ValueError:
                    pass
        except Exception as e:
            pass

    def error_received(self, exc):
        print(f"UDP error: {exc}")

    def connection_lost(self, exc):
        print("UDP connection lost")
# ====================================================================
# KONTROLER MOTOR & ENCODER (RASPBERRY PI - LGPIO)
# ====================================================================
class MotorController:
    def __init__(self):
        # --- KONFIGURASI PIN RASPBERRY PI ---
        self.PWM_PIN = 18
        self.IN1_PIN = 23
        self.IN2_PIN = 24
        self.ENCODER_A = 17
        self.ENCODER_B = 27
        
        # --- KONFIGURASI MOTOR ---
        self.anglecurr_total = 0
        self.ppr = 2024  
        self.encoder_count = 0
        self.initial_encoder_count = 0
        
        # --- KONFIGURASI JARINGAN ---
        self.server_ip = "10.119.17.80"  # IP SERVER KAMPUS
        self.ws_port = 8080
        self.udp_port = 8081
        
        self.running = True
        self.last_command_time = time.time()
        self.command_timeout = 1.0
        
        # --- INISIALISASI HARDWARE ---
        self.h = lgpio.gpiochip_open(0)
        self.setup_gpio()
        self.start_encoder()

    def setup_gpio(self):
        # Output Motor (H-Bridge)
        lgpio.gpio_claim_output(self.h, self.IN1_PIN)
        lgpio.gpio_claim_output(self.h, self.IN2_PIN)
        lgpio.gpio_claim_output(self.h, self.PWM_PIN)
        
        # Input Encoder
        lgpio.gpio_claim_alert(self.h, self.ENCODER_A, lgpio.SET_PULL_NONE)
        lgpio.gpio_claim_alert(self.h, self.ENCODER_B, lgpio.SET_PULL_NONE)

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
            time.sleep(0) # Cegah CPU 100%

    def start_encoder(self):
        self.encoder_thread = threading.Thread(target=self.encoder_poller, daemon=True)
        self.encoder_thread.start()

    def reset_position(self):
        self.anglecurr_total = 0
        self.initial_encoder_count = self.encoder_count
        print("Posisi Motor Di-reset ke 0")

    def get_current_angle(self):
        encoder_diff = self.encoder_count - self.initial_encoder_count
        return (2 * np.pi / self.ppr) * encoder_diff

    def update_position(self):
        self.anglecurr_total = self.get_current_angle()
        return self.anglecurr_total

    def run_motor(self, pwm_val):
        self.last_command_time = time.time()
        
        # Batasi PWM dan konversi ke integer mutlak untuk lgpio
        pwm_val = np.clip(pwm_val, -100, 100)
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

        # Tembakkan sinyal PWM
        lgpio.tx_pwm(self.h, self.PWM_PIN, 1000, duty)

    # --- SETUP UDP LISTENER ---
    async def setup_udp(self):
        loop = asyncio.get_running_loop()
        print(f"Membuka port UDP {self.udp_port} untuk menerima PWM...")
        transport, protocol = await loop.create_datagram_endpoint(
            lambda: UDPProtocol(self),
            local_addr=('0.0.0.0', self.udp_port)
        )
        self.udp_transport = transport

    # --- SETUP WEBSOCKET FEEDBACK SENDER ---
    async def handle_websocket(self):
        reconnect_delay = 1
        max_reconnect_delay = 10
        
        while self.running:
            try:
                uri = f"ws://{self.server_ip}:{self.ws_port}"
                print(f"Menghubungkan ke Server {uri}...")
                
                async with websockets.connect(uri) as websocket:
                    # Autentikasi (Sesuai dengan Node.js)
                    auth_data = {"name": "Andhika", "password": "2210951014"}
                    await websocket.send(json.dumps(auth_data))
                    print("Terkoneksi dan Terautentikasi ke Server.")
                    
                    reconnect_delay = 1
                    
                    # Kirim posisi secara konstan (100Hz agar aman di VPN Kampus)
                    while self.running:
                        current_angle = self.update_position()
                        await websocket.send(str(current_angle))
                        await asyncio.sleep(0.01)

            except websockets.exceptions.ConnectionClosed:
                print(f"Koneksi terputus, mencoba ulang dalam {reconnect_delay}s...")
                self.run_motor(0)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)
            except Exception as e:
                print(f"WebSocket Error: {e}")
                self.run_motor(0)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, max_reconnect_delay)

    async def run(self):
        # Jalankan UDP dan TCP bersamaan
        await asyncio.gather(
            self.setup_udp(),
            self.handle_websocket()
        )

    def __del__(self):
        print("Sistem dihentikan, mematikan motor...")
        self.running = False
        try:
            self.run_motor(0)
            if hasattr(self, 'udp_transport'):
                self.udp_transport.close()
            lgpio.gpiochip_close(self.h)
        except:
            pass

async def main():
    controller = MotorController()
    try:
        await controller.run()
    except KeyboardInterrupt:
        print("\nProgram dihentikan (Ctrl+C)")
    finally:
        controller.__del__()

if __name__ == "__main__":
    asyncio.run(main())
