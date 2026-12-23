import base64
import hashlib
from cryptography.fernet import Fernet
from backend.app.config import get_settings, require_strong_secret


def _fernet() -> Fernet:
    value = get_settings().app_secret_key
    require_strong_secret(value, "APP_SECRET_KEY")
    secret = value.encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    return Fernet(key)


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def fingerprint_secret(value: str) -> str:
    if not value:
        return ""
    return hashlib.sha256(value.encode()).hexdigest()[:12]
