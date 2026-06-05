import base64
import os
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

# ChaCha20 key (32 bytes) - must be the same as in encrypt.js
KEY = b"0123456789abcdef0123456789abcdef"  # 32-byte key

def enkripsi(plaintext):
    """
    Encrypt a message using ChaCha20 cipher - Updated to match wire.py implementation
    Args:
        plaintext (str): Message to encrypt
    Returns:
        str: Base64 encoded encrypted message
    """
    # Ensure plaintext is a string
    plaintext = str(plaintext)
    
    # Generate random nonce
    nonce = os.urandom(16)
    
    # Create cipher
    algorithm = algorithms.ChaCha20(KEY, nonce)
    cipher = Cipher(algorithm, mode=None)
    encryptor = cipher.encryptor()
    
    # Encrypt the message
    ciphertext = encryptor.update(plaintext.encode('utf-8'))
    
    # Combine nonce and ciphertext, then encode to base64
    return base64.b64encode(nonce + ciphertext).decode('utf-8')

def dekripsi(encrypted_base64):
    """
    Decrypt a message using ChaCha20 cipher - Updated to match wire.py implementation
    Args:
        encrypted_base64 (str): Base64 encoded encrypted message
    Returns:
        str: Decrypted message as string
    """
    # Ensure input is a string
    if not isinstance(encrypted_base64, str):
        raise TypeError("Input must be a base64 encoded string")
    
    # Decode from base64
    data = base64.b64decode(encrypted_base64)
    
    # Extract nonce and ciphertext
    nonce = data[:16]
    ciphertext = data[16:]
    
    # Create cipher
    algorithm = algorithms.ChaCha20(KEY, nonce)
    cipher = Cipher(algorithm, mode=None)
    decryptor = cipher.decryptor()
    
    # Decrypt the message
    plaintext = decryptor.update(ciphertext)
    
    # Return as string
    return plaintext.decode('utf-8')