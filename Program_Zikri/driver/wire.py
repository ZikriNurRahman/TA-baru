import asyncio
import websockets
import base64
import os
import time
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

# Konfigurasi WebSocket
SERVER_HOST = '10.96.1.82'
SERVER_PORT = 8080
WEBSOCKET_URL = f"ws://{SERVER_HOST}:{SERVER_PORT}"
KEY = b"0123456789abcdef0123456789abcdef"  # 32-byte key (harus sama di server)

class ChaCha20WebSocketClient:
    def __init__(self):
        self.websocket = None
        self.sequence_counter = 0
        self.running = False
        
    def encrypt_chacha20(self, plaintext):
        """Enkripsi pesan menggunakan ChaCha20"""
        nonce = os.urandom(16)
        algorithm = algorithms.ChaCha20(KEY, nonce)
        cipher = Cipher(algorithm, mode=None)
        encryptor = cipher.encryptor()
        ciphertext = encryptor.update(plaintext.encode())
        return base64.b64encode(nonce + ciphertext).decode()

    def decrypt_chacha20(self, encoded):
        """Dekripsi pesan menggunakan ChaCha20"""
        data = base64.b64decode(encoded)
        nonce = data[:16]
        ciphertext = data[16:]
        algorithm = algorithms.ChaCha20(KEY, nonce)
        cipher = Cipher(algorithm, mode=None)
        decryptor = cipher.decryptor()
        plaintext = decryptor.update(ciphertext)
        return plaintext.decode()

    async def handle_incoming_messages(self):
        """Handler untuk pesan masuk dari WebSocket"""
        try:
            async for message in self.websocket:
                try:
                    # Message sekarang adalah string terenkripsi langsung
                    encrypted_message = message
                    
                    # Log WebSocket frame untuk Wireshark
                    print(f"\n📡 ENCRYPTED MESSAGE RECEIVED:")
                    print(f"   Message Size: {len(encrypted_message)} bytes")
                    print(f"   Encrypted Data: {encrypted_message}")
                    print(f"   Hex: {encrypted_message.encode().hex()[:100]}...")
                    
                    # Dekripsi pesan
                    decrypted = self.decrypt_chacha20(encrypted_message)
                    print(f"🔓 Decrypted Message: {decrypted}")
                    print(f"✓ From Server: {decrypted}")
                    
                    print("💬 You: ", end="", flush=True)
                    
                except Exception as e:
                    print(f"❌ Error processing encrypted message: {e}")
                    
        except websockets.exceptions.ConnectionClosed:
            print("🔌 WebSocket connection closed")
        except Exception as e:
            print(f"❌ WebSocket error: {e}")

    async def send_message(self, message):
        """Mengirim pesan terenkripsi melalui WebSocket"""
        try:
            self.sequence_counter += 1
            encrypted = self.encrypt_chacha20(message)
            
            # Log pesan yang dikirim
            print(f"\n📤 SENDING ENCRYPTED MESSAGE:")
            print(f"   Sequence: {self.sequence_counter}")
            print(f"   Original Message: {message}")
            print(f"   Encrypted Payload: {encrypted}")
            print(f"   Payload Size: {len(encrypted)} bytes")
            print(f"   Hex Dump: {encrypted.encode().hex()[:100]}...")
            
            await self.websocket.send(encrypted)
            print("📤 Encrypted message sent!\n")
            
        except Exception as e:
            print(f"❌ Error sending encrypted message: {e}")

    async def connect_and_chat(self):
        """Koneksi WebSocket dan chat loop"""
        try:
            print("🔐 ChaCha20 WebSocket Encrypted Chat Client")
            print(f"🌐 Connecting to WebSocket server: {WEBSOCKET_URL}")
            print("📊 WebSocket traffic contains only encrypted messages")
            print("🔍 Monitor with: wireshark -i <interface> -f 'port 8080'")
            
            # Koneksi ke WebSocket server
            self.websocket = await websockets.connect(
                WEBSOCKET_URL,
                ping_interval=20,
                ping_timeout=10,
                close_timeout=10
            )
            
            print("✅ WebSocket connected successfully!")
            print("📝 Type message and press ENTER. Type 'quit' to exit.\n")
            
            # Kirim handshake
            await self.send_message("CLIENT_HANDSHAKE")
            
            # Start message handler
            self.running = True
            message_task = asyncio.create_task(self.handle_incoming_messages())
            
            # Input loop
            while self.running:
                try:
                    # Gunakan thread untuk input agar tidak blocking
                    loop = asyncio.get_event_loop()
                    message = await loop.run_in_executor(None, input, "💬 You: ")
                    
                    if message.lower() == 'quit':
                        await self.send_message("CLIENT_QUIT")
                        self.running = False
                        break
                    
                    if message.strip():
                        await self.send_message(message)
                        
                except KeyboardInterrupt:
                    print("\n🛑 Interrupted by user")
                    await self.send_message("CLIENT_INTERRUPT")
                    self.running = False
                    break
                    
            # Cleanup
            message_task.cancel()
            await self.websocket.close()
            
        except websockets.exceptions.InvalidURI:
            print("❌ Invalid WebSocket URI")
        except websockets.exceptions.ConnectionClosed:
            print("❌ WebSocket connection closed unexpectedly")
        except Exception as e:
            print(f"❌ WebSocket connection error: {e}")

def main():
    """Main function"""
    client = ChaCha20WebSocketClient()
    
    try:
        # Jalankan WebSocket client
        asyncio.run(client.connect_and_chat())
    except KeyboardInterrupt:
        print("\n🛑 Client interrupted")
    except Exception as e:
        print(f"❌ Client error: {e}")
    finally:
        print("📴 WebSocket client closed")

if __name__ == '__main__':
    main()