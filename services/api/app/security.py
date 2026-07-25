from __future__ import annotations

import hmac
import ipaddress
import re
import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.config import Settings

IDENTITY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+\-:]{0,253}$")


@dataclass(frozen=True, slots=True)
class AdminIdentity:
    subject: str
    source: str
    groups: frozenset[str]


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Establish request IDs and accept identity only from explicit proxy networks."""

    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        self.identity_header = settings.proxy_identity_header.casefold().encode("ascii")
        self.groups_header = settings.proxy_groups_header.casefold().encode("ascii")

    def _peer_is_trusted(self, peer: str | None) -> bool:
        if not peer:
            return False
        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            return False
        return any(address in network for network in self.settings.trusted_proxy_networks)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.request_id = uuid.uuid4().hex
        request.state.identity = None
        peer = request.client.host if request.client else None
        request.state.peer_ip = peer

        raw_values = [
            value.decode("latin-1")
            for key, value in request.scope.get("headers", [])
            if key.lower() == self.identity_header
        ]
        raw_group_values = [
            value.decode("latin-1")
            for key, value in request.scope.get("headers", [])
            if key.lower() == self.groups_header
        ]
        if len(raw_values) > 1 or len(raw_group_values) > 1:
            return self._error(request, "duplicate authentication headers are forbidden")

        forwarded_subject = raw_values[0].strip() if raw_values else ""
        forwarded_groups = raw_group_values[0].strip() if raw_group_values else ""
        if forwarded_subject or forwarded_groups:
            if not self._peer_is_trusted(peer):
                return self._error(request, "authentication header received from an untrusted peer")
            if not forwarded_subject:
                return self._error(request, "groups header requires an identity header")
            if not IDENTITY_PATTERN.fullmatch(forwarded_subject):
                return self._error(request, "invalid identity header")
            groups = frozenset(
                group.strip() for group in forwarded_groups.split(",") if group.strip()
            )
            if any(not IDENTITY_PATTERN.fullmatch(group) for group in groups):
                return self._error(request, "invalid groups header")
            request.state.identity = AdminIdentity(forwarded_subject, "trusted_proxy", groups)
        elif self.settings.dev_auth_bypass:
            request.state.identity = AdminIdentity(
                self.settings.dev_auth_subject,
                "dev_bypass",
                frozenset({self.settings.required_admin_group}),
            )

        if (
            self.settings.app_env in {"staging", "production"}
            and request.url.path.startswith("/api/admin")
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
        ):
            csrf_error = self._validate_admin_mutation(request)
            if csrf_error:
                return self._error(request, csrf_error, status.HTTP_403_FORBIDDEN)

        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = (
            "no-store"
            if request.url.path.startswith(("/admin", "/internal", "/api/admin", "/api/internal"))
            else "no-cache"
        )
        return response

    def _validate_admin_mutation(self, request: Request) -> str | None:
        def values(name: bytes) -> list[str]:
            return [
                value.decode("latin-1").strip()
                for key, value in request.scope.get("headers", [])
                if key.lower() == name
            ]

        origins = values(b"origin")
        csrf_values = values(b"x-zbm-csrf")
        fetch_sites = values(b"sec-fetch-site")
        if len(origins) != 1 or len(csrf_values) != 1 or len(fetch_sites) > 1:
            return "admin mutation headers missing or duplicated"
        origin = origins[0]
        expected = self.settings.allowed_admin_origin or ""
        if not origin or not hmac.compare_digest(origin, expected):
            return "admin mutation origin rejected"
        if not hmac.compare_digest(csrf_values[0], "1"):
            return "admin CSRF header missing or invalid"
        fetch_site = fetch_sites[0] if fetch_sites else None
        if fetch_site and fetch_site != "same-origin":
            return "cross-site admin mutation rejected"
        return None

    @staticmethod
    def _error(
        request: Request, detail: str, status_code: int = status.HTTP_400_BAD_REQUEST
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status_code,
            content={"detail": detail, "request_id": request.state.request_id},
            headers={"X-Request-ID": request.state.request_id, "Cache-Control": "no-store"},
        )


def get_settings_from_request(request: Request) -> Settings:
    return request.app.state.settings


async def require_admin(
    request: Request,
    settings: Settings = Depends(get_settings_from_request),
) -> AdminIdentity:
    identity: AdminIdentity | None = getattr(request.state, "identity", None)
    if not identity:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="administrator authentication required",
        )
    if settings.admin_subject and not hmac.compare_digest(identity.subject, settings.admin_subject):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="administrator access denied"
        )
    if settings.required_admin_group not in identity.groups:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="administrator group membership required",
        )
    return identity


async def require_playout_token(
    request: Request,
    settings: Settings = Depends(get_settings_from_request),
) -> None:
    expected = settings.playout_api_token.get_secret_value()
    supplied_values = [
        value.decode("latin-1")
        for key, value in request.scope.get("headers", [])
        if key.lower() == b"x-playout-token"
    ]
    supplied = supplied_values[0] if len(supplied_values) == 1 else ""
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid playout token"
        )
