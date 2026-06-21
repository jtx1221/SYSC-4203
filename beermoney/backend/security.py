"""Symmetric encryption for credentials stored at rest.

Credentials (passwords, tokens) are encrypted with Fernet using SECRET_KEY so
the SQLite file isn't a plaintext dump of every account you own.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from .settings import get_settings


def _fernet() -> Fernet:
    key = get_settings().secret_key
    try:
        # Accept a real Fernet key verbatim...
        return Fernet(key.encode())
    except (ValueError, TypeError):
        # ...otherwise derive one deterministically so the app still runs in dev.
        digest = hashlib.sha256(key.encode()).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return ""
