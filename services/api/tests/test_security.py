from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.security import AdminIdentity, RequestContextMiddleware, require_admin


def production_settings(**overrides) -> Settings:
    values = {
        "app_env": "production",
        "database_url": "sqlite+aiosqlite:///:memory:",
        "trusted_proxy_cidrs": "127.0.0.1/32",
        "admin_subject": "owner@example.com",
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


def auth_headers() -> dict[str, str]:
    return {
        "X-Authenticated-User": "owner@example.com",
        "X-Authenticated-Groups": "zbm-admin",
    }


def test_proxy_bytes_headers_are_parsed_and_admin_is_accepted() -> None:
    with TestClient(secured_app(production_settings()), client=("127.0.0.1", 50000)) as client:
        response = client.get("/api/admin/me", headers=auth_headers())
    assert response.status_code == 200
    assert response.json() == {"subject": "owner@example.com"}
    assert response.headers["X-Request-ID"]


def test_admin_mutation_requires_exact_origin_csrf_and_same_origin_fetch() -> None:
    app = secured_app(production_settings())
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.patch("/api/admin/resource", headers=auth_headers()).status_code == 403
        wrong = {
            **auth_headers(),
            "Origin": "https://evil.example",
            "X-ZBM-CSRF": "1",
            "Sec-Fetch-Site": "cross-site",
        }
        assert client.patch("/api/admin/resource", headers=wrong).status_code == 403
        allowed = {
            **auth_headers(),
            "Origin": "https://admin.zoomblackmagic.com",
            "X-ZBM-CSRF": "1",
            "Sec-Fetch-Site": "same-origin",
        }
        assert client.patch("/api/admin/resource", headers=allowed).status_code == 200


def test_untrusted_peer_cannot_assert_identity() -> None:
    with TestClient(secured_app(production_settings()), client=("203.0.113.9", 50000)) as client:
        response = client.get("/api/admin/me", headers=auth_headers())
    assert response.status_code == 400


def test_development_bypass_is_rejected_in_production() -> None:
    try:
        production_settings(dev_auth_bypass=True)
    except ValidationError:
        pass
    else:
        raise AssertionError("production settings unexpectedly accepted DEV_AUTH_BYPASS")
