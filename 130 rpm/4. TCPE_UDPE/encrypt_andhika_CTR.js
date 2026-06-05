// encrypt_2.js — CAST-128 CTR Mode (Manual Counter, Interoperable dengan encrypt.py)
//
// Cara kerja:
//   - CTR mengubah CAST-128 block cipher menjadi stream cipher
//   - Setiap pesan dienkripsi dengan CAST-128(key, counter) XOR plaintext
//   - Counter di-increment +1 setiap pesan → nonce tidak pernah berulang
//   - Dua saluran counter TERPISAH agar tidak tabrakan:
//       * counter_py2srv : counter yang server gunakan untuk DEKRIPSI data dari Python
//       * counter_srv2py : counter yang server gunakan untuk ENKRIPSI data ke Python
//
// Format pesan: Base64( LEN[2 byte LE] + CIPHERTEXT )
// TIDAK menggunakan crypto.createCipheriv('cast5-ctr') karena format
// counter-nya harus identik byte-per-byte dengan encrypt.py.
//
// Tidak butuh library eksternal — hanya Node.js built-in 'crypto'.

'use strict';

const crypto = require('crypto');

const KEY = Buffer.from('AndhikaSecretKey', 'utf8'); // 16 byte
const BLOCK = 8;                                       // CAST-128 block size
const MASK64 = (1n << 64n) - 1n;                       // Wrap-around 64-bit (BigInt)
const CHANNEL_OFFSET = 1n << 63n;                      // 0x8000000000000000

/**
 * Enkripsi satu blok counter menggunakan CAST-128 ECB.
 * Menghasilkan 8-byte keystream.
 * @param {bigint} counterVal
 * @returns {Buffer}
 */
function _keystreamBlock(counterVal) {
    // Counter dikemas sebagai big-endian 64-bit — identik dengan struct.pack('>Q') di Python
    const ctrBuf = Buffer.alloc(8);
    const val = counterVal & MASK64;
    // Tulis manual karena Node.js Buffer.writeBigUInt64BE butuh BigInt
    ctrBuf.writeBigUInt64BE(val);

    // Enkripsi blok counter dengan CAST-128 ECB
    const cipher = crypto.createCipheriv('cast5-ecb', KEY, null);
    cipher.setAutoPadding(false); // blok sudah tepat 8 byte, tidak perlu padding
    return Buffer.concat([cipher.update(ctrBuf), cipher.final()]);
}

/**
 * XOR data dengan keystream CTR, blok per blok.
 * Counter naik +1 per blok (8 byte).
 * @param {Buffer} data
 * @param {bigint} startCounter
 * @returns {{ result: Buffer, nextCounter: bigint }}
 */
function _xorStream(data, startCounter) {
    const result = Buffer.alloc(data.length);
    let counter = startCounter;
    let offset = 0;

    while (offset < data.length) {
        const ks = _keystreamBlock(counter);
        counter = (counter + 1n) & MASK64;
        const end = Math.min(offset + BLOCK, data.length);
        for (let i = offset; i < end; i++) {
            result[i] = data[i] ^ ks[i - offset];
        }
        offset += BLOCK;
    }
    return { result, nextCounter: counter };
}

/**
 * Kelas CastCTR: kelola satu arah komunikasi (send atau recv).
 * Panggil encrypt() / decrypt() secara berurutan.
 */
class CastCTR {
    /**
     * @param {bigint} initialCounter - counter awal (BigInt)
     */
    constructor(initialCounter) {
        this._counter = initialCounter & MASK64;
    }

    /**
     * Enkripsi plaintext → Base64 string.
     * Format: Base64( LEN[2 byte LE] + CIPHERTEXT )
     * @param {string} plaintext
     * @returns {string}
     */
    encrypt(plaintext) {
        const data = Buffer.from(String(plaintext), 'utf8');
        const originalLen = data.length;

        // Pad ke kelipatan BLOCK
        const padLen = (BLOCK - (originalLen % BLOCK)) % BLOCK;
        const padded = Buffer.concat([data, Buffer.alloc(padLen)]);

        const { result, nextCounter } = _xorStream(padded, this._counter);
        this._counter = nextCounter;

        // Prefix 2 byte panjang asli (little-endian) — identik dengan struct.pack('<H') Python
        const lenBuf = Buffer.alloc(2);
        lenBuf.writeUInt16LE(originalLen);
        return Buffer.concat([lenBuf, result]).toString('base64');
    }

    /**
     * Dekripsi Base64 string → plaintext.
     * @param {string} encBase64
     * @returns {string}
     */
    decrypt(encBase64) {
        try {
            const raw = Buffer.from(encBase64, 'base64');
            const originalLen = raw.readUInt16LE(0);
            const ciphertext = raw.slice(2);
            const { result, nextCounter } = _xorStream(ciphertext, this._counter);
            this._counter = nextCounter;
            return result.slice(0, originalLen).toString('utf8');
        } catch (e) {
            return "0";
        }
    }

    /**
     * Reset counter ke nilai baru (dipanggil saat RESET dari device).
     * @param {bigint} newCounter
     */
    reset(newCounter) {
        this._counter = newCounter & MASK64;
    }
}

/**
 * Buat sepasang cipher untuk satu sesi koneksi.
 *
 * Dari sudut pandang SERVER:
 *   - cipher_recv  : dekripsi data DARI Python (counter mulai dari nonce)
 *   - cipher_send  : enkripsi data KE Python (counter mulai dari nonce + CHANNEL_OFFSET)
 *
 * Ini adalah KEBALIKAN dari sudut pandang Python, sehingga keduanya simetris.
 *
 * @param {bigint} nonce - nonce yang dikirim Python saat connect
 * @returns {{ cipherRecv: CastCTR, cipherSend: CastCTR }}
 */
function makeSession(nonce) {
    const cipherRecv = new CastCTR(nonce);                            // dekripsi posisi dari Python
    const cipherSend = new CastCTR((nonce + CHANNEL_OFFSET) & MASK64); // enkripsi PWM ke Python
    return { cipherRecv, cipherSend };
}

module.exports = { CastCTR, makeSession, CHANNEL_OFFSET, MASK64 };
