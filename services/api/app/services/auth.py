from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHash

from app.config import Settings
from app.db import utcnow

JWT_ALGORITHM = "HS256"

_hasher = PasswordHasher()


class InvalidCredentialsError(ValueError):
    pass


class InvalidTokenError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AccessToken:
    token: str
    expires_at_seconds: int


def verify_password(settings: Settings, *, username: str, password: str) -> None:
    """Raise InvalidCredentialsError unless username and password match the one owner account."""
    expected_username = settings.admin_username
    encoded_hash = settings.admin_password_hash.get_secret_value()
    # Always run a hash comparison, even for a wrong username, so a mismatched
    # username can't be distinguished from a correct one by response timing.
    try:
        phc_hash = base64.b64decode(encoded_hash, validate=True).decode("ascii") if encoded_hash else ""
    except (binascii.Error, UnicodeDecodeError):
        phc_hash = ""
    password_ok = False
    if phc_hash:
        try:
            _hasher.verify(phc_hash, password)
            password_ok = True
        except (VerifyMismatchError, VerificationError, InvalidHash):
            password_ok = False
    if username != expected_username or not password_ok:
        raise InvalidCredentialsError("invalid username or password")


def create_access_token(settings: Settings, *, subject: str, groups: frozenset[str]) -> AccessToken:
    expires_at = utcnow() + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {
        "sub": subject,
        "groups": sorted(groups),
        "exp": expires_at,
        "iat": utcnow(),
    }
    token = jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)
    return AccessToken(token=token, expires_at_seconds=int(expires_at.timestamp()))


def decode_access_token(settings: Settings, token: str) -> tuple[str, frozenset[str]]:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("invalid or expired session token") from exc
    subject = payload.get("sub")
    groups = payload.get("groups")
    if not isinstance(subject, str) or not subject or not isinstance(groups, list):
        raise InvalidTokenError("malformed session token")
    return subject, frozenset(str(group) for group in groups)
