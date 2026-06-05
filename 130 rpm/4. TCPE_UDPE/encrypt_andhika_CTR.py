# encrypt.py — CAST-128 CTR Mode (Manual Counter, Interoperable dengan encrypt_2.js)
#
# Cara kerja:
#   - CTR mengubah CAST-128 block cipher menjadi stream cipher
#   - Setiap pesan dienkripsi dengan CAST-128(key, counter) XOR plaintext
#   - Counter di-increment +1 setiap pesan → nonce tidak pernah berulang
#   - Dua saluran counter TERPISAH agar tidak tabrakan:
#       * counter_py2srv : untuk pesan yang Python KIRIM ke server
#       * counter_srv2py : untuk pesan yang Python TERIMA dari server
#
# TIDAK pakai Crypto.Cipher.CAST MODE_CTR karena format counter-nya
# harus identik byte-per-byte dengan implementasi manual di Node.js.
#
# Install: pip install pycryptodome

import base64
import struct
from Crypto.Cipher import CAST

KEY = b'AndhikaSecretKey'   # 16 byte — identik dengan encrypt_2.js
BLOCK = 8                    # CAST-128 block size (byte)

# Offset counter untuk memisahkan dua saluran komunikasi.
# Saluran Python→Server mulai dari nonce+0.
# Saluran Server→Python mulai dari nonce + 2^63 (bit MSB set).
# Dengan begitu keduanya TIDAK PERNAH berpotongan sepanjang sesi.
_CHANNEL_OFFSET = (1 << 63)  # 0x8000000000000000

_MASK64 = 0xFFFFFFFFFFFFFFFF  # Wrap-around 64-bit


class CastCTR:
    """
    CAST-128 CTR stream cipher dengan counter eksplisit.

    Setiap instance mengelola satu arah komunikasi (send atau recv).
    Panggil encrypt() / decrypt() secara berurutan — counter akan
    otomatis naik +1 tiap panggilan.
    """

    def __init__(self, key: bytes, initial_counter: int):
        self._key = key
        self._counter = initial_counter & _MASK64
        # ECB dipakai sebagai primitif untuk mengenkripsi blok counter
        self._ecb = CAST.new(key, CAST.MODE_ECB)

    def _keystream_block(self, counter_val: int) -> bytes:
        """Enkripsi satu blok counter → 8 byte keystream."""
        # Counter dikemas sebagai big-endian 64-bit (8 byte)
        ctr_bytes = struct.pack('>Q', counter_val & _MASK64)
        return self._ecb.encrypt(ctr_bytes)

    def _xor_stream(self, data: bytes) -> bytes:
        """XOR data dengan keystream, blok per blok, counter naik per blok."""
        result = bytearray()
        offset = 0
        n = len(data)
        while offset < n:
            ks = self._keystream_block(self._counter)
            self._counter = (self._counter + 1) & _MASK64
            chunk = data[offset:offset + BLOCK]
            result.extend(b ^ k for b, k in zip(chunk, ks))
            offset += BLOCK
        return bytes(result)

    def encrypt(self, plaintext: str) -> str:
        """Enkripsi string → Base64. Counter naik otomatis."""
        data = str(plaintext).encode('utf-8')
        # Simpan panjang asli di 2 byte prefix (little-endian) agar
        # dekripsi tahu berapa byte yang valid setelah padding blok
        length_prefix = struct.pack('<H', len(data))
        # Pad ke kelipatan BLOCK
        pad_len = (BLOCK - (len(data) % BLOCK)) % BLOCK
        padded = data + bytes(pad_len)
        ciphertext = self._xor_stream(padded)
        return base64.b64encode(length_prefix + ciphertext).decode('utf-8')

    def decrypt(self, enc_b64: str) -> str:
        """Dekripsi Base64 → string. Counter naik otomatis."""
        try:
            raw = base64.b64decode(enc_b64)
            # 2 byte pertama = panjang plaintext asli
            original_len = struct.unpack('<H', raw[:2])[0]
            ciphertext = raw[2:]
            plaintext_padded = self._xor_stream(ciphertext)
            return plaintext_padded[:original_len].decode('utf-8')
        except Exception:
            return "0"

    def reset(self, new_counter: int):
        """Reset counter ke nilai baru (dipanggil saat RESET dari server)."""
        self._counter = new_counter & _MASK64


def make_session(nonce: int):
    """
    Buat sepasang cipher untuk satu sesi koneksi.

    Returns:
        (cipher_send, cipher_derypt):
            cipher_send  → untuk mengenkripsi data yang Python KIRIM
            cipher_recv  → untuk mendekripsi data yang Python TERIMA
    """
    cipher_send = CastCTR(KEY, nonce)
    cipher_recv = CastCTR(KEY, (nonce + _CHANNEL_OFFSET) & _MASK64)
    return cipher_send, cipher_recv
