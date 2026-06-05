// encrypt.js (ChaCha20 Version)
const crypto = require('crypto');

// ChaCha20 key (32 bytes) - must be the same on both server and client
const key = Buffer.from("0123456789abcdef0123456789abcdef", "utf8"); // 32-byte key

/**
 * ChaCha20 encryption
 * @param {string} plaintext - Message to encrypt
 * @returns {string} - Base64 encoded encrypted message
 */
function enkripsi(plaintext) {
    const nonce = crypto.randomBytes(16);
    const cipher = crypto.createCipheriv('chacha20', key, nonce);
    const encrypted = Buffer.concat([cipher.update(plaintext, 'utf8'), cipher.final()]);
    return Buffer.concat([nonce, encrypted]).toString('base64');
}

/**
 * ChaCha20 decryption
 * @param {string} encryptedBase64 - Base64 encoded encrypted message
 * @returns {string} - Decrypted message
 */
function dekripsi(encryptedBase64) {
    const data = Buffer.from(encryptedBase64, 'base64');
    const nonce = data.slice(0, 16);
    const ciphertext = data.slice(16);
    const decipher = crypto.createDecipheriv('chacha20', key, nonce);
    const decrypted = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
    return decrypted.toString('utf8');
}

module.exports = {
    enkripsi,
    dekripsi
};