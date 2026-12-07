"""CORS behaviour of the FastAPI app for the supported frontend origins.

The browser only lets the React app call the API if the preflight response
echoes its origin. Two frontends are supported out of the box: the Vite dev
server on :5175 and the Docker Compose nginx build on :3000 (#12).
``httpx.ASGITransport`` skips the app lifespan, so no database is needed.
"""

import httpx
import pytest

from app.main import app


async def _preflight(origin: str) -> httpx.Response:
    """Send the CORS preflight a browser makes before ``POST /query``."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        return await client.options(
            "/query",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5175",  # Vite dev server (vite.config.ts)
        "http://localhost:3000",  # Docker Compose frontend (docker-compose.yml)
        "http://127.0.0.1:3000",
    ],
)
async def test_supported_frontends_pass_cors_preflight(origin: str) -> None:
    """Each supported frontend origin gets a 200 preflight echoing the origin."""
    response = await _preflight(origin)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        # Vite's own default ports: another dev server there is not this app
        # (#258). The project serves only :5175 (Vite) and :3000 (Compose).
        "http://localhost:5173",
        "http://127.0.0.1:5174",
    ],
)
async def test_unknown_origin_is_rejected(origin: str) -> None:
    """Origins outside the allowlist get no CORS grant (allowlist, not ``*``)."""
    response = await _preflight(origin)

    assert "access-control-allow-origin" not in response.headers
