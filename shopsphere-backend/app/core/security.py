"""Password hashing (Argon2id) and email normalization helpers."""

import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# argon2-cffi uses Argon2id with safe OWASP-aligned defaults (time_cost,
# memory_cost, parallelism). Centralized here so parameters can be tuned later.
_password_hasher = PasswordHasher()

# Pre-hashed random dummy value executed when a login email does not exist so
# response timing remains comparable to real password verification.
_DUMMY_PASSWORD_HASH = _password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def needs_password_rehash(hashed_password: str) -> bool:
    """Return True if a stored hash uses outdated Argon2 parameters."""
    return _password_hasher.check_needs_rehash(hashed_password)


def verify_dummy_password(plain_password: str) -> None:
    """Run a dummy Argon2 verification to reduce user-enumeration timing leaks."""
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def normalize_email(email: str) -> str:
    """Normalize an email address for consistent uniqueness and lookup."""
    return email.strip().lower()
