# motorcontroller_udpn_encrypted_v2.py — Motor Controller (Raspberry Pi, CAST-128 CTR dua arah)
#
# Arsitektur enkripsi (DUA ARAH PENUH):
#   Pi  --WS[CTR enkripsi]--> Server  : feedback posisi sudut
#   Server  --UDP[CTR enkripsi]--> Pi : perintah PWM & RESET
#
# Protokol sinkronisasi nonce (anti nonce-reuse):
#   1. Pi konek → kirim JSON auth (plain)
#   2. Server balas "SEND_NONCE"
#   3. Pi generate nonce os.urandom(8) → kirim sebagai hex string (plain)
#   4. Server balas "NONCE_ACK" → sesi CTR dimulai
#   5. cipher_send (Pi enkripsi posisi ke Server) : counter = nonce
#   6. cipher_udp  (Pi dekripsi UDP dari Server)  : counter = nonce + CHANNEL_OFFSET
#   7. Saat RESET diterima: kedua sisi reset counter ke nilai nonce awal
#
# Nonce berbeda tiap sesi → tidak ada nonce reuse antar koneksi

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

# Channel offset — identik dengan nilai di encrypt_andhika_CTR.js
_CHANNEL_OFFSET = 1 << 63    # 0x8000000000000000
_MASK64         = 0xFFFFFFFFFFFFFFFF


class UDPProtocol(asyncio.DatagramProtocol):
    """
    UDP listener asyncio native — non-blocking penuh.
    Menerima perintah PWM & RESET terenkripsi CAST-128 CTR dari server.
    cipher_udp di-inject dari luar setelah nonce handshake selesai.
    """
    def __init__(self, controller):
        self.controller = controller

    def connection_made(self, transport):
        self.transport = transport
        print(f"UDP listener aktif di port {self.controller.udp_port}")

    def datagram_received(self, data, addr):
        try:
            encrypted_b64 = data.decode().strip()

            # Tunggu sampai cipher UDP tersedia (setelah nonce handshake)
            if self.controller.cipher_udp is None:
                print(f"[UDP] Cipher belum siap, paket dari {addr} diabaikan")
                return

            message = self.controller.cipher_udp.decrypt(encrypted_b64)
            print(f"[CTR-UDP] Didekripsi dari {addr}: \"{message}\"")

            if message == "RESET":
                self.controller.reset_position()
                self.controller._stop_motor_hw()
                # Reset counter UDP ke nilai awal (nonce + CHANNEL_OFFSET)
                if self.controller.nonce_int is not None:
                    self.controller.cipher_udp.reset(
                        (self.controller.nonce_int + _CHANNEL_OFFSET) & _MASK64
                    )
                    # Set flag agar WS loop tahu harus kirim "Position Reset"
                    self.controller.pending_reset_ack = True
                    print("↩️  RESET OK — cipher_udp counter di-reset")
            else:
                try:
                    pwm = int(float(message))
                    self.controller.run_motor(pwm)
                    self.controller.last_command_time = time.monotonic()
                except ValueError:
                    print(f"Format UDP tidak valid: '{message}'")

        except Exception as e:
            print(f"UDP datagram error: {e}")

    def error_received(self, exc):
        print(f"UDP error: {exc}")

    def connection_lost(self, exc):
        print("UDP connection lost")


class MotorController:
    def __init__(self):
        # ── PIN ──────────────────────────────────────────────────────
        self.PWM_PIN   = 18
        self.IN1_PIN   = 23
        self.IN2_PIN   = 24
        self.ENCODER_A = 17
        self.ENCODER_B = 27

        # ── ENCODER ──────────────────────────────────────────────────
        self.ppr                   = 2024
        self.encoder_count         = 0
        self.initial_encoder_count = 0
        self._enc_lock             = threading.Lock()

        # ── JARINGAN ─────────────────────────────────────────────────
        self.server_ip = "10.119.17.80"    # IP server — sesuaikan
        self.ws_port   = 8080
        self.udp_port  = 8081

        # ── KONTROL ──────────────────────────────────────────────────
        self.running             = True
        self.last_command_time   = time.monotonic()
        self.command_timeout     = 1.0
        self.pending_reset_ack   = False   # flag dari UDP → WS loop

        # ── CIPHER (diisi setelah nonce handshake) ────────────────────
        self.cipher_send = None    # enkripsi posisi → Server (WS)
        self.cipher_udp  = None    # dekripsi perintah ← Server (UDP)
        self.nonce_int   = None    # disimpan untuk keperluan reset

        # ── INIT HARDWARE ─────────────────────────────────────────────
        self.h = lgpio.gpiochip_open(0)
        self._setup_gpio()
        self._start_encoder()
        self.initial_encoder_count = self.encoder_count

        print("Motor Controller siap — CAST-128 CTR dua arah")
        print(f"UDP listener akan aktif di port {self.udp_port}")
        print(f"Menunggu koneksi ke server {self.server_ip}:{self.ws_port}...")

    # ─── HARDWARE ────────────────────────────────────────────────────

    def _setup_gpio(self):
        lgpio.gpio_claim_output(self.h, self.IN1_PIN)
        lgpio.gpio_claim_output(self.h, self.IN2_PIN)
        lgpio.gpio_claim_output(self.h, self.PWM_PIN)
        lgpio.gpio_claim_input(self.h, self.ENCODER_A, lgpio.SET_PULL_NONE)
        lgpio.gpio_claim_input(self.h, self.ENCODER_B, lgpio.SET_PULL_NONE)

    def _encoder_poller(self):
        """Polling encoder 4X quadrature di thread terpisah."""
        h = self.h
        A, B = self.ENCODER_A, self.ENCODER_B
        last_a = lgpio.gpio_read(h, A)
        last_b = lgpio.gpio_read(h, B)

        while self.running:
            # Timeout otomatis: hentikan motor jika tidak ada perintah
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

            time.sleep(0)   # yield CPU tanpa delay

    def _start_encoder(self):
        threading.Thread(target=self._encoder_poller, daemon=True).start()

    def _stop_motor_hw(self):
        lgpio.gpio_write(self.h, self.IN1_PIN, 0)
        lgpio.gpio_write(self.h, self.IN2_PIN, 0)
        lgpio.tx_pwm(self.h, self.PWM_PIN, 1000, 0)

    def reset_position(self):
        with self._enc_lock:
            self.initial_encoder_count = self.encoder_count
        print("Posisi di-reset ke 0")
        return "Position Reset"

    def get_current_angle(self) -> float:
        with self._enc_lock:
            diff = self.encoder_count - self.initial_encoder_count
        return (2.0 * math.pi / self.ppr) * diff

    def run_motor(self, pwm_val: int):
        pwm_val = max(-100, min(100, pwm_val))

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
        Hasilkan nonce 8-byte kriptografi-aman dari OS entropy.
        Linux membaca dari /dev/urandom (CSPRNG) → aman untuk kriptografi.
        Nonce berbeda TIAP SESI → tidak ada nonce reuse.
        Returns:
            (nonce_int, nonce_hex_str)
        """
        raw       = os.urandom(8)
        nonce_int = int.from_bytes(raw, 'big')
        nonce_hex = raw.hex()   # contoh: "7f2a3b4c5d6e7f80"
        return nonce_int, nonce_hex

    # ─── TASK 1: UDP Listener ────────────────────────────────────────

    async def setup_udp(self):
        loop = asyncio.get_event_loop()
        self.udp_transport, _ = await loop.create_datagram_endpoint(
            lambda: UDPProtocol(self),
            local_addr=("0.0.0.0", self.udp_port)
        )

    # ─── TASK 2: WebSocket — handshake nonce + feedback posisi ───────

    async def handle_websocket(self):
        uri              = f"ws://{self.server_ip}:{self.ws_port}"
        reconnect_delay  = 1.0

        while self.running:
            try:
                print(f"\nConnecting → {uri} (CAST-128 CTR dua arah)...")
                async with websockets.connect(
                    uri,
                    open_timeout=5,
                    ping_interval=None,
                    ping_timeout=None,
                ) as ws:

                    # TCP_NODELAY → latensi minimum
                    try:
                        sock = ws.transport.get_extra_info('socket')
                        if sock:
                            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            print("TCP_NODELAY: ON")
                    except Exception:
                        pass

                    # ── TAHAP 1: AUTENTIKASI (plain JSON) ─────────────────
                    await ws.send(json.dumps({"name": "Andhika", "password": "2210951014"}))
                    resp = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    if resp != 'SEND_NONCE':
                        print(f"Auth gagal: {resp}")
                        continue
                    print("✅ Auth OK — server minta nonce")

                    # ── TAHAP 2: KIRIM NONCE (plain hex, anti nonce-reuse) ─
                    # Nonce baru dari OS entropy setiap sesi koneksi
                    nonce_int, nonce_hex = self._generate_nonce()
                    print(f"🎲 Nonce sesi ini: 0x{nonce_hex}")
                    await ws.send(nonce_hex)

                    resp = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    if resp != 'NONCE_ACK':
                        print(f"Nonce tidak diterima: {resp}")
                        continue
                    print("🔑 NONCE_ACK → sesi CTR aktif")

                    # ── BANGUN CIPHER SESI ─────────────────────────────────
                    # make_session(nonce) menghasilkan:
                    #   cipher_send (enkripsi Pi→Server) : counter = nonce
                    #   cipher_recv (dekripsi Server→Pi) : counter = nonce + CHANNEL_OFFSET
                    # Dari sudut pandang Python:
                    #   cipher_send → enkripsi posisi yang Pi KIRIM (WS)
                    #   cipher_udp  → dekripsi perintah yang Pi TERIMA (UDP)
                    #               → counter harus = nonce + CHANNEL_OFFSET
                    cipher_send, cipher_udp = make_session(nonce_int)

                    # Inject ke instance agar UDPProtocol bisa mengakses
                    self.cipher_send = cipher_send
                    self.cipher_udp  = cipher_udp
                    self.nonce_int   = nonce_int

                    reconnect_delay        = 1.0
                    self.pending_reset_ack = False

                    # ── TAHAP 3: LOOP OPERASI 50Hz ────────────────────────
                    while self.running:
                        try:
                            # Tunggu perintah dari server max 5ms
                            # (server tidak kirim via WS lagi setelah nonce — hanya UDP)
                            # Tapi tetap perlu recv() untuk deteksi disconnect
                            _ = await asyncio.wait_for(ws.recv(), timeout=0.005)

                        except asyncio.TimeoutError:
                            pass   # Normal — tidak ada perintah WS

                        except websockets.exceptions.ConnectionClosed:
                            print("📴 WebSocket closed")
                            break

                        # Cek apakah UDP listener minta kirim "Position Reset"
                        if self.pending_reset_ack:
                            # Reset cipher_send juga agar counter sinkron
                            self.cipher_send.reset(nonce_int)
                            await ws.send("Position Reset")   # plain, tidak dienkripsi
                            self.pending_reset_ack = False
                            print("↩️  Position Reset dikirim ke server")
                            continue

                        # Kirim posisi terenkripsi ke server (WS)
                        angle_str = str(self.get_current_angle())
                        await ws.send(self.cipher_send.encrypt(angle_str))

                        # 20ms jeda → 50Hz feedback (cukup untuk PID 100Hz di server)
                        await asyncio.sleep(0.02)

            except Exception as e:
                print(f"❌ Error: {e}")
                # Bersihkan cipher saat disconnect agar tidak dipakai lagi
                self.cipher_send = None
                self.cipher_udp  = None
                self.nonce_int   = None
                self._stop_motor_hw()
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 1.5, 10.0)

    async def run(self):
        """Jalankan UDP listener dan WebSocket handler secara bersamaan."""
        await asyncio.gather(
            self.setup_udp(),
            self.handle_websocket()
        )

    def __del__(self):
        self.running = False
        try:
            self._stop_motor_hw()
            if hasattr(self, 'udp_transport') and self.udp_transport:
                self.udp_transport.close()
            lgpio.gpiochip_close(self.h)
        except Exception as e:
            print(f"Cleanup error: {e}")


async def main():
    ctrl = MotorController()
    try:
        await ctrl.run()
    except KeyboardInterrupt:
        print("\nProgram dihentikan (Ctrl+C)")
    finally:
        ctrl.running = False
        try:
            ctrl._stop_motor_hw()
            lgpio.gpiochip_close(ctrl.h)
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())
