# app/middleware/tenant_middleware.py

import uuid
from starlette.types import ASGIApp, Receive, Scope, Send
from app.core.tenant import set_current_tenant


class TenantMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }

        # 1. Parse direct UUID header if supplied
        tenant_header = headers.get("x-tenant-id")
        school_id = None
        if tenant_header:
            try:
                school_id = uuid.UUID(tenant_header)
            except ValueError:
                pass

        # 2. Extract domain/subdomain from HTTP Host header
        raw_host = headers.get("x-tenant-domain") or headers.get("host", "")
        domain = raw_host.split(":")[0].lower()

        subdomain = headers.get("x-tenant-subdomain")
        if not subdomain:
            if "localhost" in domain or "127.0.0.1" in domain or "testserver" in domain:
                subdomain = "default"
            else:
                parts = domain.split(".")
                subdomain = parts[0] if len(parts) > 2 else domain

        # 3. Bind to ASGI Scope State (exposed via request.state) & ContextVars
        state = scope.setdefault("state", {})
        state["school_id"] = school_id
        state["tenant_domain"] = domain
        state["tenant_subdomain"] = subdomain

        set_current_tenant(
            school_id=school_id,
            subdomain=subdomain,
            domain=domain,
        )

        await self.app(scope, receive, send)