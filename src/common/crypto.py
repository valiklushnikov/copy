"""AES-256-GCM encryption helpers for follower agent private keys.

Storage format (base64-encoded):

    nonce (16 bytes) || ciphertext || tag (16 bytes)

The implementation uses :mod:`pycryptodome` (``Crypto.Cipher.AES`` in
``MODE_GCM``) since that package is already part of the project
dependencies.
"""

from __future__ import annotations

import base64
import os

from Crypto.Cipher import AES

NONCE_SIZE = 16
TAG_SIZE = 16
MASTER_KEY_HEX_LEN = 64  # 32 bytes


class DecryptionError(Exception):
    """Raised when ciphertext cannot be decrypted or authenticated."""


def _master_key_to_bytes(master_key: str) -> bytes:
    """Validate and decode a hex-encoded 32-byte master key."""
    if len(master_key) != MASTER_KEY_HEX_LEN:
        raise ValueError(
            f"master_key must be exactly {MASTER_KEY_HEX_LEN} hex characters "
            f"(32 bytes), got length {len(master_key)}"
        )
    try:
        return bytes.fromhex(master_key)
    except ValueError as exc:
        raise ValueError("master_key must contain only hex characters") from exc


def encrypt_key(plaintext: str, master_key: str) -> str:
    """Encrypt ``plaintext`` with AES-256-GCM and return a base64 string.

    A fresh random 16-byte nonce is generated for each call, so encrypting
    the same plaintext twice produces different ciphertexts.
    """
    key = _master_key_to_bytes(master_key)
    nonce = os.urandom(NONCE_SIZE)

    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(plaintext.encode("utf-8"))

    blob = nonce + ciphertext + tag
    return base64.b64encode(blob).decode("ascii")


def decrypt_key(encrypted: str, master_key: str) -> str:
    """Reverse :func:`encrypt_key`.

    Raises
    ------
    DecryptionError
        If the input is malformed, truncated, or fails GCM authentication
        (e.g. wrong ``master_key`` or tampered ciphertext).
    """
    key = _master_key_to_bytes(master_key)

    try:
        blob = base64.b64decode(encrypted, validate=True)
    except (ValueError, TypeError, base64.binascii.Error) as exc:
        raise DecryptionError("Malformed base64 input") from exc

    if len(blob) < NONCE_SIZE + TAG_SIZE:
        raise DecryptionError("Ciphertext blob is too short")

    nonce = blob[:NONCE_SIZE]
    tag = blob[-TAG_SIZE:]
    ciphertext = blob[NONCE_SIZE:-TAG_SIZE]

    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    try:
        plaintext = cipher.decrypt_and_verify(ciphertext, tag)
    except ValueError as exc:
        raise DecryptionError("Decryption failed: bad key or corrupted data") from exc

    return plaintext.decode("utf-8")
