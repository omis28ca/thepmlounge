from __future__ import annotations

import base64
import time

import jwt
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security import SESSION_COOKIE_NAME
from app.services.auth import (
    JWT_ALGORITHM,
    InvalidCredentialsError,
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    verify_password,
)

TEST_PASSWORD = "correct horse battery staple"  # noqa: S105 - test fixture, not a real secret


def hashed_password(password: str = TEST_PASSWORD) -> str:
    phc = PasswordHasher().hash(password)
    return base64.b64encode(phc.encode("ascii")).decode("ascii")


def settings_with_owner(**overrides) -> Settings:
    values = {
        "app_env": "test",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "admin_username": "owner",
        "admin_password_hash": hashed_password(),
        "jwt_secret": "x" * 32,
        "readiness_check_storage": False,
    }
    values.update(overrides)
    return Settings(**values)


def test_verify_password_accepts_correct_credentials() -> None:
    settings = settings_with_owner()
    verify_password(settings, username="owner", password=TEST_PASSWORD)


def test_verify_password_rejects_wrong_password() -> None:
    settings = settings_with_owner()
    with pytest.raises(InvalidCredentialsError):
        verify_password(settings, username="owner", password="wrong password")


def test_verify_password_rejects_wrong_username() -> None:
    settings = settings_with_owner()
    with pytest.raises(InvalidCredentialsError):
        verify_password(settings, username="someone-else", password=TEST_PASSWORD)


def test_verify_password_rejects_when_no_hash_configured() -> None:
    settings = settings_with_owner(admin_password_hash="")
    with pytest.raises(InvalidCredentialsError):
        verify_password(settings, username="owner", password=TEST_PASSWORD)


def test_access_token_roundtrip() -> None:
    settings = settings_with_owner()
    token = create_access_token(settings, subject="owner", groups=frozenset({"zbm-admin"}))
    subject, groups = decode_access_token(settings, token.token)
    assert subject == "owner"
    assert groups == frozenset({"zbm-admin"})


def test_expired_token_is_rejected() -> None:
    settings = settings_with_owner()
    expired_payload = {
        "sub": "owner",
        "groups": ["zbm-admin"],
        "exp": int(time.time()) - 60,
        "iat": int(time.time()) - 3600,
    }
    token = jwt.encode(expired_payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)
    with pytest.raises(InvalidTokenError):
        decode_access_token(settings, token)


def test_token_missing_groups_claim_is_rejected() -> None:
    settings = settings_with_owner()
    payload = {"sub": "owner", "exp": int(time.time()) + 60}
    token = jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)
    with pytest.raises(InvalidTokenError):
        decode_access_token(settings, token)


def test_login_endpoint_issues_session_cookie_and_rejects_bad_credentials() -> None:
    settings = settings_with_owner()
    app = create_app(settings)
    with TestClient(app) as client:
        bad = client.post(
            "/api/admin/login", json={"username": "owner", "password": "wrong password"}
        )
        assert bad.status_code == 401
        assert SESSION_COOKIE_NAME not in bad.cookies

        good = client.post(
            "/api/admin/login", json={"username": "owner", "password": TEST_PASSWORD}
        )
        assert good.status_code == 200
        assert good.json()["subject"] == "owner"
        assert SESSION_COOKIE_NAME in client.cookies

        me = client.get("/api/admin/me")
        assert me.status_code == 200
        assert me.json()["subject"] == "owner"


def test_logout_endpoint_clears_session_cookie() -> None:
    settings = settings_with_owner()
    app = create_app(settings)
    with TestClient(app) as client:
        client.post("/api/admin/login", json={"username": "owner", "password": TEST_PASSWORD})
        assert client.get("/api/admin/me").status_code == 200

        client.post("/api/admin/logout")
        assert client.get("/api/admin/me").status_code == 401
