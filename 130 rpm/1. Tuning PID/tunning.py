import websocket
import json
import time
import threading
import math
import lgpio

# --- KONFIGURASI PIN ---
PWM_PIN = 18
IN1_PIN = 23
IN2_PIN = 24
ENCODER_A = 17
ENCODER_B = 27
PPR = 506

# --- INISIALISASI HARDWARE LGPIO ---
h = lgpio.gpiochip_open(0)

# Output untuk Motor
lgpio.gpio_claim_output(h, IN1_PIN)
lgpio.gpio_claim_output(h, IN2_PIN)
lgpio.gpio_claim_output(h, PWM_PIN)

# Input untuk Encoder (Tanpa resistor internal sesuai hasil tes)
lgpio.gpio_claim_input(h, ENCODER_A, lgpio.SET_PULL_NONE)
lgpio.gpio_claim_input(h, ENCODER_B, lgpio.SET_PULL_NONE)

encoder_count = 0
running = True

# --- 1. THREAD KHUSUS POLLING ENCODER (MODE 4X QUADRATURE) ---
def encoder_poller():
    global encoder_count
    last_a = lgpio.gpio_read(h, ENCODER_A)
    last_b = lgpio.gpio_read(h, ENCODER_B)
    
    while running:
        current_a = lgpio.gpio_read(h, ENCODER_A)
        current_b = lgpio.gpio_read(h, ENCODER_B)
        
        # 1. Jika ada perubahan tegangan pada pin A
        if current_a != last_a:
            if current_a != current_b:
                encoder_count += 1
            else:
                encoder_count -= 1
            last_a = current_a
            
        # 2. Jika ada perubahan tegangan pada pin B
        if current_b != last_b:
            if current_a == current_b:
                encoder_count += 1
            else:
                encoder_count -= 1
            last_b = current_b
        time.sleep(0) 
# Nyalakan mata pemantau encoder di latar belakang
threading.Thread(target=encoder_poller, daemon=True).start()

# --- 2. FUNGSI KENDALI MOTOR ---
def set_motor(pwm_val):
    duty = abs(pwm_val)
    duty = max(0.0, min(100.0, duty))

    if pwm_val > 0:
        lgpio.gpio_write(h, IN1_PIN, 0) # DIUBAH DARI 1 KE 0
        lgpio.gpio_write(h, IN2_PIN, 1) # DIUBAH DARI 0 KE 1
    elif pwm_val < 0:
        lgpio.gpio_write(h, IN1_PIN, 1) # DIUBAH DARI 0 KE 1
        lgpio.gpio_write(h, IN2_PIN, 0) # DIUBAH DARI 1 KE 0
    else:
        lgpio.gpio_write(h, IN1_PIN, 0)
        lgpio.gpio_write(h, IN2_PIN, 0)

    lgpio.tx_pwm(h, PWM_PIN, 1000, duty)
# --- 3. FUNGSI KOMUNIKASI WEBSOCKET ---
def on_message(ws, message):
    global encoder_count
    if message == "RESET":
        encoder_count = 0
        set_motor(0)
        print("[INFO] Posisi di-reset ke 0 oleh Server")
        return

    try:
        pwm_val = float(message)
        set_motor(pwm_val)
    except ValueError:
        pass

def on_error(ws, error):
    print(f"[ERROR] {error}")

def on_close(ws, close_status_code, close_msg):
    global running
    running = False # Hentikan thread polling
    print("[DISCONNECTED] Terputus dari Server Node.js")
    set_motor(0)
    lgpio.tx_pwm(h, PWM_PIN, 1000, 0)
    lgpio.gpiochip_close(h)

def on_open(ws):
    print("[CONNECTED] Berhasil terhubung ke Server Node.js")
    auth_msg = json.dumps({"name": "Elektro", "password": "bayar10rb"})
    ws.send(auth_msg)

    # Thread Pengiriman Feedback ke Server (100Hz Konsisten)
    def send_feedback():
        last_time = time.time()
        while ws.keep_running:
            radians = (encoder_count / (PPR*4)) * 2 * math.pi
            ws.send(str(radians))
            
            last_time += 0.01
            sleep_time = last_time - time.time()
            if sleep_time > 0:
                time.sleep(sleep_time)
            else:
                last_time = time.time()

    threading.Thread(target=send_feedback, daemon=True).start()

if __name__ == "__main__":
    # PASTIKAN IP SERVER INI SESUAI DENGAN IP LAPTOP KAMU
    SERVER_IP = "10.28.182.187" 
    PORT = "9000"
    WS_URL = f"ws://{SERVER_IP}:{PORT}"
    
    print(f"Mencari server di {WS_URL}...")
    ws = websocket.WebSocketApp(WS_URL,
                              on_open=on_open,
                              on_message=on_message,
                              on_error=on_error,
                              on_close=on_close)
    
    try:
        ws.run_forever(ping_interval=10, ping_timeout=5)
    except KeyboardInterrupt:
        running = False
        set_motor(0)
        lgpio.tx_pwm(h, PWM_PIN, 1000, 0)
        lgpio.gpiochip_close(h)
        print("\n[INFO] Sistem dihentikan secara aman.")
