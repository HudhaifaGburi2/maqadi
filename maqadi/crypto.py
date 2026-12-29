"""Encrypts item text and queued messages, so a leaked database or backup is unreadable."""

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class Box:
    def __init__(self, key_b64: str):
        master = base64.b64decode(key_b64)
        self._aes = AESGCM(self._derive(master, b"maqadi/encrypt/v1"))
        self._mac = self._derive(master, b"maqadi/duplicate/v1")

    @staticmethod
    def _derive(master: bytes, info: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)

    def seal(self, text: str, context: str) -> bytes:
        """`context` ties the text to its place, so rows cannot be swapped around."""
        nonce = os.urandom(12)
        return nonce + self._aes.encrypt(nonce, text.encode(), context.encode())

    def open(self, blob: bytes, context: str) -> str:
        return self._aes.decrypt(blob[:12], blob[12:], context.encode()).decode()

    def fingerprint(self, text: str, context: str) -> bytes:
        return hmac.new(self._mac, f"{context}\0{text}".encode(), hashlib.sha256).digest()


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
