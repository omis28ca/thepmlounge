from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.security import AdminIdentity, RequestContextMiddleware, SESSION_COOKIE_NAME, require_admin
from app.services.auth import create_access_token


def production_settings(**overrides) -> Settings:
    values = {
        "app_env": "production",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "admin_username": "owner@example.com",
        "admin_password_hash": "x" * 32,
        "jwt_secret": "y" * 32,
        "required_admin_group": "zbm-admin",
        "allowed_admin_origin": "https://admin.zoomblackmagic.com",
        "playout_api_token": "x" * 32,
        "readiness_check_storage": False,
    }
    values.update(overrides)
    return Settings(**values)


def secured_app(settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware, settings=settings)

    @app.get("/api/admin/me")
    async def get_me(identity: AdminIdentity = Depends(require_admin)):
        return {"subject": identity.subject}

    @app.patch("/api/admin/resource")
    async def mutate(identity: AdminIdentity = Depends(require_admin)):
        return {"subject": identity.subject}

    return app


def session_cookies(settings: Settings, *, subject: str = "owner@example.com") -> dict[str, str]:
    token = create_access_token(
        settings, subject=subject, groups=frozenset({settings.required_admin_group})
    )
    return {SESSION_COOKIE_NAME: token.token}


def test_valid_session_cookie_is_accepted() -> None:
    settings = production_settings()
    with TestClient(secured_app(settings)) as client:
        client.cookies.update(session_cookies(settings))
        response = client.get("/api/admin/me")
    assert response.status_code == 200
    assert response.json() == {"subject": "owner@example.com"}
    assert response.headers["X-Request-ID"]


def test_admin_mutation_requires_exact_origin_csrf_and_same_origin_fetch() -> None:
    settings = production_settings()
    app = secured_app(settings)
    with TestClient(app) as client:
        client.cookies.update(session_cookies(settings))
        assert client.patch("/api/admin/resource").status_code == 403
        wrong = {
            "Origin": "https://evil.example",
            "X-ZBM-CSRF": "1",
            "Sec-Fetch-Site": "cross-site",
        }
        assert client.patch("/api/admin/resource", headers=wrong).status_code == 403
        allowed = {
            "Origin": "https://admin.zoomblackmagic.com",
            "X-ZBM-CSRF": "1",
            "Sec-Fetch-Site": "same-origin",
        }
        assert client.patch("/api/admin/resource", headers=allowed).status_code == 200


def test_missing_session_cookie_is_rejected() -> None:
    with TestClient(secured_app(production_settings())) as client:
        response = client.get("/api/admin/me")
    assert response.status_code == 401


def test_tampered_session_cookie_is_rejected() -> None:
    settings = production_settings()
    cookies = session_cookies(settings)
    cookies[SESSION_COOKIE_NAME] = cookies[SESSION_COOKIE_NAME][:-1] + (
        "a" if cookies[SESSION_COOKIE_NAME][-1] != "a" else "b"
    )
    with TestClient(secured_app(settings)) as client:
        client.cookies.update(cookies)
        response = client.get("/api/admin/me")
    assert response.status_code == 401


def test_session_cookie_signed_with_a_different_secret_is_rejected() -> None:
    settings = production_settings()
    other_settings = production_settings(jwt_secret="z" * 32)
    with TestClient(secured_app(settings)) as client:
        client.cookies.update(session_cookies(other_settings))
        response = client.get("/api/admin/me")
    assert response.status_code == 401


def test_session_for_a_different_subject_is_denied() -> None:
    settings = production_settings()
    with TestClient(secured_app(settings)) as client:
        client.cookies.update(session_cookies(settings, subject="someone-else@example.com"))
        response = client.get("/api/admin/me")
    assert response.status_code == 403


def test_development_bypass_is_rejected_in_production() -> None:
    try:
        production_settings(dev_auth_bypass=True)
    except ValidationError:
        pass
    else:
        raise AssertionError("production settings unexpectedly accepted DEV_AUTH_BYPASS")
