"""Static checks for the frontend image's nginx security headers (#28).

The built React bundle is served by nginx. These tests pin the response
headers in ``frontend/nginx/default.conf.template`` and how the Dockerfile
wires it in. The behavioural check — the app loading and calling the API
with zero CSP violations — needs Docker and a browser, so it lives in the
PR verification, like ``test_docker.py``'s container checks.
"""

import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
TEMPLATE = FRONTEND / "nginx" / "default.conf.template"
DOCKERFILE = FRONTEND / "Dockerfile"


def _headers() -> dict[str, str]:
    """``add_header`` name → value (quotes stripped) from the template."""
    found = re.findall(
        r'^\s*add_header\s+([\w-]+)\s+"([^"]*)"\s+always;', TEMPLATE.read_text(), re.M
    )
    return {name.lower(): value for name, value in found}


def _csp() -> dict[str, list[str]]:
    """Parse the Content-Security-Policy header into directive → sources."""
    policy = _headers()["content-security-policy"]
    directives = [part.split() for part in policy.split(";") if part.strip()]
    return {d[0]: d[1:] for d in directives}


def test_every_add_header_uses_always() -> None:
    """Without ``always`` nginx drops the header on 4xx/5xx responses."""
    lines = re.findall(r"^\s*add_header\b.*$", TEMPLATE.read_text(), re.M)
    assert lines
    assert all(line.rstrip().endswith("always;") for line in lines), lines


def test_no_add_header_inside_location_blocks() -> None:
    """nginx drops ALL inherited add_header lines in a block that adds its own."""
    text = TEMPLATE.read_text()
    for block in re.findall(r"location\b[^{]*\{([^}]*)\}", text):
        assert "add_header" not in block


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("x-content-type-options", "nosniff"),
        ("referrer-policy", "no-referrer"),
        ("x-frame-options", "DENY"),
    ],
)
def test_baseline_headers(header: str, value: str) -> None:
    """Classic hardening headers the issue asks for."""
    assert _headers()[header] == value


def test_csp_is_locked_to_self_with_no_framing() -> None:
    """Same-origin assets only; nothing may frame the app; no plugins."""
    csp = _csp()
    assert csp["default-src"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["form-action"] == ["'self'"]


def test_csp_scripts_allow_no_inline_or_eval() -> None:
    """The Vite bundle needs neither, so the main XSS escape hatches stay shut."""
    script_src = _csp()["script-src"]
    assert script_src == ["'self'"]


def test_csp_connect_src_allows_the_configured_api_origin() -> None:
    """The bundle calls VITE_API_URL; the CSP must allow exactly that origin."""
    assert _csp()["connect-src"] == ["'self'", "${API_ORIGIN}"]


def test_dockerfile_installs_template_and_sets_api_origin() -> None:
    """The template is rendered by the nginx image's envsubst entrypoint."""
    text = DOCKERFILE.read_text()
    assert "/etc/nginx/templates/default.conf.template" in text
    # Same build arg the bundle was built with, so CSP and bundle agree.
    assert re.search(r"^ENV API_ORIGIN=\$\{VITE_API_URL\}", text, re.M)


# --------------------------------------------------------------------------
# Streamed answers (#167): nothing between browser and API may buffer them
# --------------------------------------------------------------------------

VITE_CONFIG = FRONTEND / "vite.config.ts"


def test_template_never_gzips_event_streams() -> None:
    """gzip holds output until a buffer fills, so tokens would arrive in lumps."""
    gzip_types = re.findall(r"^\s*gzip_types\b([^;]*);", TEMPLATE.read_text(), re.M)
    assert all("text/event-stream" not in types for types in gzip_types)


def test_any_proxied_location_disables_buffering() -> None:
    """Today the bundle calls the API origin directly and nginx proxies
    nothing; if a ``proxy_pass`` is ever added, it must not buffer the
    ``/query/stream`` answer."""
    for block in re.findall(r"location\b[^{]*\{([^}]*)\}", TEMPLATE.read_text()):
        if "proxy_pass" in block:
            assert re.search(r"proxy_buffering\s+off;", block), block


def test_vite_dev_proxy_forwards_the_stream_route() -> None:
    """The dev server proxies ``/query/stream`` to the backend explicitly."""
    assert re.search(r'"/query/stream":\s*backendTarget', VITE_CONFIG.read_text())


# --------------------------------------------------------------------------
# Every backend route prefix is reachable from the dev server and the e2e fake
# --------------------------------------------------------------------------

FAKE_BACKEND = FRONTEND / "e2e" / "fakeBackend.ts"
#: Prefixes the browser never calls: FastAPI's own docs. The admin API is
#: called by the owner's admin page since #185, so it is proxied like the rest.
NOT_CALLED_BY_THE_UI = {"/docs", "/redoc", "/openapi.json"}


def _backend_route_prefixes() -> set[str]:
    """First path segment of every route in the app's OpenAPI schema.

    Read from the schema, not ``app.routes``: FastAPI nests included
    routers there, and the schema is the flat, public list of paths.
    """
    from app.main import app

    paths = app.openapi()["paths"]
    prefixes = {"/" + path.strip("/").split("/")[0] for path in paths}
    return prefixes - NOT_CALLED_BY_THE_UI


def test_vite_dev_proxy_covers_every_backend_route_prefix() -> None:
    """A new router must be added to the Vite proxy (#183), or the dev
    server answers its calls with index.html instead of the API."""
    proxied = set(re.findall(r'"(/[\w-]+)":\s*backendTarget', VITE_CONFIG.read_text()))

    assert _backend_route_prefixes() <= proxied


def test_e2e_fake_backend_intercepts_every_backend_route_prefix() -> None:
    """The Playwright fake mirrors the proxy list, so specs fail loudly
    (HTTP 599) on an unhandled call instead of hitting a real server."""
    block = re.search(r"BACKEND_PREFIXES = \[(.*?)\];", FAKE_BACKEND.read_text(), re.S)
    assert block is not None
    faked = set(re.findall(r'"(/[\w-]+)"', block.group(1)))

    assert _backend_route_prefixes() <= faked
