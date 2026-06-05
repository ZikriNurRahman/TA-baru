"""
tcpe_andhika_trial_v2.py — Motor Controller Client (CAST-128 CTR)
Enkripsi: CAST-128 CTR dengan nonce unik per sesi

Protokol sinkronisasi nonce:
  1. Python konek → kirim JSON autentikasi (plain)
  2. Server balas "SEND_NONCE"
  3. Python generate nonce 8-byte dari os.urandom → kirim sebagai hex string (plain)
  4. Server balas "NONCE_ACK" → sesi CTR dimulai
  5. Loop 50Hz: setiap pesan dienkripsi dengan counter yang naik +1
  6. Saat RESET: Python & Server reset counter ke nilai nonce awal

Keamanan:
  - Nonce dihasilkan dari os.urandom(8) → kriptografi aman
  - Nonce berbeda tiap sesi koneksi → tidak ada nonce reuse antar sesi
  - Dua saluran counter terpisah (send/recv) → tidak ada tabrakan counter
  - Nonce dikirim plain (aman, nonce bukan rahasia — kunci yang rahasia)
"""

import asyncio
import websockets
import json
import time
import math
import threading
import socket
import os
import lgpio

from encrypt_andhika_CTR import make_session   # CAST-128 CTR, counter per arah


class MotorController:
    def __init__(self):
        # ── PIN ──────────────────────────────────────────────────────
        self.PWM_PIN   = 18
        self.IN1_PIN   = 23
        self.IN2_PIN   = 24
        self.ENCODER_A = 17
        self.ENCODER_B = 27

        # ── ENCODER ──────────────────────────────────────────────────
        self.ppr = 2024
        self.encoder_count = 0
        self.initial_encoder_count = 0
        self._enc_lock = threading.Lock()

        # ── JARINGAN ─────────────────────────────────────────────────
        self.server_ip = "10.119.17.80"
        self.ws_port   = 8080

        # ── KONTROL ──────────────────────────────────────────────────
        self.running           = True
        self.last_command_time = time.monotonic()
        self.command_timeout   = 1.0

        # ── INIT HARDWARE ─────────────────────────────────────────────
        self.h = lgpio.gpiochip_open(0)
        self._setup_gpio()
        self._start_encoder()
        self.initial_encoder_count = self.encoder_count

    # ─── HARDWARE ────────────────────────────────────────────────────

    def _setup_gpio(self):
        lgpio.gpio_claim_output(self.h, self.IN1_PIN)
        lgpio.gpio_claim_output(self.h, self.IN2_PIN)
        lgpio.gpio_claim_output(self.h, self.PWM_PIN)
        lgpio.gpio_claim_input(self.h, self.ENCODER_A, lgpio.SET_PULL_NONE)
        lgpio.gpio_claim_input(self.h, self.ENCODER_B, lgpio.SET_PULL_NONE)

    def _encoder_poller(self):
        """Polling encoder 4X quadrature secepat mungkin."""
        h = self.h
        A, B = self.ENCODER_A, self.ENCODER_B
        last_a = lgpio.gpio_read(h, A)
        last_b = lgpio.gpio_read(h, B)

        while self.running:
            if time.monotonic() - self.last_command_time > self.command_timeout:
                self._stop_motor_hw()

            cur_a = lgpio.gpio_read(h, A)
            cur_b = lgpio.gpio_read(h, B)

            if cur_a != last_a:
                with self._enc_lock:
                    self.encoder_count += 1 if cur_a == cur_b else -1
                last_a = cur_a

            if cur_b != last_b:
                with self._enc_lock:
                    self.encoder_count += -1 if cur_a == cur_b else 1
                last_b = cur_b

            time.sleep(0)

    def _start_encoder(self):
        threading.Thread(target=self._encoder_poller, daemon=True).start()

    def _stop_motor_hw(self):
        lgpio.gpio_write(self.h, self.IN1_PIN, 0)
        lgpio.gpio_write(self.h, self.IN2_PIN, 0)
        lgpio.tx_pwm(self.h, self.PWM_PIN, 1000, 0)

    def reset_position(self):
        with self._enc_lock:
            self.initial_encoder_count = self.encoder_count
        return "Position Reset"

    def get_current_angle(self) -> float:
        with self._enc_lock:
            diff = self.encoder_count - self.initial_encoder_count
        return (2.0 * math.pi / self.ppr) * diff

    def run_motor(self, pwm_val: int):
        if pwm_val > 100:    pwm_val = 100
        elif pwm_val < -100: pwm_val = -100

        if pwm_val > 0:
            lgpio.gpio_write(self.h, self.IN1_PIN, 1)
            lgpio.gpio_write(self.h, self.IN2_PIN, 0)
        elif pwm_val < 0:
            lgpio.gpio_write(self.h, self.IN1_PIN, 0)
            lgpio.gpio_write(self.h, self.IN2_PIN, 1)
        else:
            lgpio.gpio_write(self.h, self.IN1_PIN, 0)
            lgpio.gpio_write(self.h, self.IN2_PIN, 0)

        lgpio.tx_pwm(self.h, self.PWM_PIN, 1000, abs(pwm_val))

    # ─── NONCE GENERATOR ─────────────────────────────────────────────

    @staticmethod
    def _generate_nonce() -> tuple:
        """
        Hasilkan nonce 8-byte kriptografi-aman dari OS.
        Returns:
            (nonce_int, nonce_hex_str)
              nonce_int     : integer 64-bit (untuk counter)
              nonce_hex_str : string hex 16 karakter (untuk dikirim ke server)
        """
        raw = os.urandom(8)   # Linux: membaca dari /dev/urandom (CSPRNG)
        nonce_int = int.from_bytes(raw, 'big')
        nonce_hex = raw.hex()  # misal "7f2a3b4c5d6e7f80"
        return nonce_int, nonce_hex

    # ─── WEBSOCKET ────────────────────────────────────────────────────

    async def handle_websocket_feedback(self):
        uri = f"ws://{self.server_ip}:{self.ws_port}"
        reconnect_delay = 1.0
        feedback_active = False

        while self.running:
            try:
                print(f"\nConnecting → {uri} (CAST-128 CTR)...")
                async with websockets.connect(
                    uri,
                    open_timeout=5,
                    ping_interval=None,
                    ping_timeout=None,
                ) as ws:

                    # ── TCP_NODELAY ───────────────────────────────────
                    try:
                        sock = ws.transport.get_extra_info('socket')
                        if sock:
                            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            print("TCP_NODELAY: ON")
                    except Exception:
                        pass

                    # ── TAHAP 1: AUTENTIKASI (plain JSON) ─────────────
                    await ws.send(json.dumps({"name": "Andhika", "password": "2210951014"}))
                    resp = await asyncio.wait_for(ws.recv(), timeout=5.0)

                    if resp != 'SEND_NONCE':
                        print(f"Auth gagal: {resp}")
                        continue
                    print("✅ Auth OK — server minta nonce")

                    # ── TAHAP 2: KIRIM NONCE (plain hex string) ────────
                    # Nonce baru dibuat TIAP SESI KONEKSI → tidak ada nonce reuse
                    nonce_int, nonce_hex = self._generate_nonce()
                    print(f"🎲 Nonce sesi ini: 0x{nonce_hex}")
                    await ws.send(nonce_hex)

                    nonce_ack = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    if nonce_ack != 'NONCE_ACK':
                        print(f"Nonce tidak diterima: {nonce_ack}")
                        continue
                    print("🔑 NONCE_ACK → sesi CTR aktif, loop dimulai")

                    # ── BANGUN CIPHER SESI ────────────────────────────
                    # cipher_send → enkripsi posisi yang Python KIRIM
                    # cipher_recv → dekripsi PWM yang Python TERIMA
                    cipher_send, cipher_recv = make_session(nonce_int)
                    # Simpan nonce_int untuk keperluan reset counter
                    _CHANNEL_OFFSET = 1 << 63

                    reconnect_delay = 1.0
                    feedback_active = False

                    # ── TAHAP 3: LOOP OPERASI ─────────────────────────
                    while self.running:
                        try:
                            # Timeout 5ms → latensi rendah
                            message = await asyncio.wait_for(ws.recv(), timeout=0.005)
                            self.last_command_time = time.monotonic()
                            raw_msg = message.strip()

                            # ─ RESET (plain text dari server) ─────────
                            if raw_msg == "RESET":
                                self.reset_position()
                                self._stop_motor_hw()
                                # Reset counter ke nilai awal nonce sesi ini
                                cipher_send.reset(nonce_int)
                                cipher_recv.reset((nonce_int + _CHANNEL_OFFSET) & 0xFFFFFFFFFFFFFFFF)
                                await ws.send("Position Reset")  # plain, tidak dienkripsi
                                feedback_active = False
                                print("↩️  RESET OK — counter CTR di-reset")
                                continue

                            # ─ PWM TERENKRIPSI ────────────────────────
                            try:
                                pwm_str = cipher_recv.decrypt(raw_msg)
                                pwm = int(float(pwm_str))
                            except Exception:
                                pwm = 0

                            self.run_motor(pwm)
                            feedback_active = True

                            # Kirim posisi terenkripsi
                            angle_str = str(self.get_current_angle())
                            await ws.send(cipher_send.encrypt(angle_str))

                        except asyncio.TimeoutError:
                            # Tidak ada perintah baru → tetap kirim posisi
                            if feedback_active:
                                angle_str = str(self.get_current_angle())
                                await ws.send(cipher_send.encrypt(angle_str))

                            # 20ms jeda agar browser web tidak kelebihan data (50Hz)
                            await asyncio.sleep(0.02)

                        except websockets.exceptions.ConnectionClosed:
                            print("📴 Connection closed")
                            break

            except Exception as e:
                print(f"❌ Error: {e}")
                feedback_active = False
                self._stop_motor_hw()
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, 10.0)

    async def run(self):
        await self.handle_websocket_feedback()

    def __del__(self):
        self.running = False
        try:
            self._stop_motor_hw()
            lgpio.gpiochip_close(self.h)
        except Exception:
            pass


async def main():
    ctrl = MotorController()
    try:
        await ctrl.run()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        ctrl.running = False
        try:
            ctrl._stop_motor_hw()
            lgpio.gpiochip_close(ctrl.h)
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())
