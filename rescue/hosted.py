"""Serve the visitor website and operator desk alongside a private loopback worker portal."""

import os
import re
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import service
from .public_site import GUIDE_CSP, SITE_FILES, guide_html
from .runtime import SERVER_BINARY


def port_number(value, name):
    if not value.isascii() or not value.isdigit() or not 0 < int(value) < 65536:
        raise ValueError(f"{name} must be a port between 1 and 65535.")
    return int(value)


def public_origin(value, bind=None, port=None):
    setting = "ROOM_RESCUE_SITE_ORIGIN" if bind is None else "ROOM_RESCUE_PUBLIC_ORIGIN"
    if not re.fullmatch(r"https?://(?:\[[\da-fA-F:]+\]|[a-zA-Z0-9.-]+)(?::[0-9]+)?/?", value):
        raise ValueError(f"Set {setting} to the site's HTTPS origin without a path.")
    parts = urlsplit(value)
    hostname = parts.hostname
    if parts.port == 0:
        raise ValueError("Invalid public origin port.")
    if parts.scheme == "http":
        if bind is None:
            raise ValueError(f"{setting} must use HTTPS.")
        try:
            local = ip_address(bind).is_loopback and (hostname == "localhost" or ip_address(hostname).is_loopback)
        except ValueError:
            local = False
        if not local or (parts.port or 80) != port:
            raise ValueError("HTTP development requires a loopback origin and bind address on the listening port.")
    authority = f"[{hostname}]" if ":" in hostname else hostname
    if parts.port and parts.port != (443 if parts.scheme == "https" else 80):
        authority += f":{parts.port}"
    return f"{parts.scheme}://{authority}"


@web.middleware
async def require_site_origin(request, handler):
    origin = request.app[service.PUBLIC_ORIGIN]
    hosts = request.headers.getall("Host", [])
    if len(hosts) != 1 or hosts[0].lower() != urlsplit(origin).netloc:
        raise web.HTTPForbidden(text="Use the configured Room Rescue address.")
    if request.headers.getall("Origin", []) not in ([], [origin]):
        raise web.HTTPForbidden(text="This request came from a different origin.")
    return await handler(request)


async def public_headers(request, response):
    await service.security_headers(request, response)
    if request.path in ("/", "/index.html", "/near-miss.html"):
        response.headers["Content-Security-Policy"] = GUIDE_CSP + "; frame-ancestors 'none'"
    if request.app[service.PUBLIC_ORIGIN].startswith("https://"):
        response.headers["Strict-Transport-Security"] = "max-age=31536000"


async def health(request):
    control = request.app[service.CONTROL]
    ready = control.dispatch_task is not None and not control.dispatch_task.done()
    return web.json_response({"status": "ok" if ready else "unavailable"}, status=200 if ready else 503)


def build_hosted_app(origin, token, database, private_port, model, model_dir, site_dir, *, site_origin=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise ValueError("Set ROOM_RESCUE_OPERATOR_TOKEN to a random URL-safe secret of 32 to 128 characters.")
    if model not in {"rules", "local"}:
        raise ValueError("Choose local or rules for ROOM_RESCUE_MODEL.")
    if model == "local":
        if model_dir is None or not all((model_dir / name).is_file() for name in (
            f"b12845/{SERVER_BINARY}", "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        )):
            raise ValueError("ROOM_RESCUE_MODEL_DIR must contain the prepared Room Rescue model cache.")
    visitor_origin = public_origin(site_origin) if site_origin else origin
    visitor_home = "/" if visitor_origin == origin else visitor_origin + "/"
    assets = {"/" + name: site_dir / name for name in SITE_FILES}
    if not all(path.is_file() for path in assets.values()):
        raise ValueError("Public website files are missing. Build dist/site or set ROOM_RESCUE_SITE_DIR.")
    home = guide_html(assets.pop("/index.html"), "/desk/#sign-in")
    assets.pop("/launch.html")
    console_dir = Path(__file__).with_name("static")
    assets.update({"/static/" + name: console_dir / name for name in ("console.js", "console.css", "campus-model.webp")})

    private = service.build_app(database, model, private_port, model_dir if model == "local" else None)
    control = private[service.CONTROL]
    control.operator_token = token
    app = web.Application(
        middlewares=[service.public_errors, require_site_origin, service.handle_database_busy],
        client_max_size=16 * 1024,
    )
    app[service.CONTROL] = control
    app[service.PUBLIC_ORIGIN] = origin
    app.on_response_prepare.append(public_headers)

    async def worker_listener(_app):
        runner = web.AppRunner(private, access_log=None)
        try:
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", private_port).start()
            yield
        finally:
            await runner.cleanup()

    async def landing(_request):
        return web.Response(text=home, content_type="text/html")

    async def redirect(request):
        if request.path == "/launch.html":
            raise web.HTTPFound("/desk/#sign-in")
        raise web.HTTPFound("/desk/" if request.path == "/desk" else visitor_home)

    async def asset(request):
        return web.FileResponse(assets[request.path])

    app.cleanup_ctx.append(worker_listener)
    app.add_routes([
        web.get("/", landing), web.get("/index.html", landing),
        web.get("/about", redirect), web.get("/about/", redirect), web.get("/launch.html", redirect),
        web.get("/healthz", health), web.get("/desk", redirect), web.get("/desk/", service.dashboard),
        *(web.get(route, asset) for route in assets),
        *service.operator_routes(),
    ])
    return app


def main():
    try:
        bind = os.environ.get("ROOM_RESCUE_BIND", "127.0.0.1")
        if not bind.strip():
            raise ValueError("ROOM_RESCUE_BIND must name a listening address.")
        port = port_number(os.environ.get("PORT", "8080"), "PORT")
        private_port = port_number(os.environ.get("ROOM_RESCUE_INTERNAL_PORT", "8765"), "ROOM_RESCUE_INTERNAL_PORT")
        if port == private_port:
            raise ValueError("The public and loopback worker ports must differ.")
        origin = public_origin(os.environ.get("ROOM_RESCUE_PUBLIC_ORIGIN", ""), bind, port)
        # Read the operator secret before starting any browser or model subprocess.
        token = os.environ.pop("ROOM_RESCUE_OPERATOR_TOKEN", "")
        database = Path(os.environ.get("ROOM_RESCUE_DATABASE", "var/room-rescue.sqlite"))
        mode = os.environ.get("ROOM_RESCUE_MODEL", "local")
        model_dir = os.environ.get("ROOM_RESCUE_MODEL_DIR")
        website = Path(os.environ.get("ROOM_RESCUE_SITE_DIR", "dist/site"))
        app = build_hosted_app(
            origin, token, database, private_port, mode, Path(model_dir) if model_dir else None, website,
            site_origin=os.environ.get("ROOM_RESCUE_SITE_ORIGIN"),
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    web.run_app(app, host=bind, port=port, access_log=None, print=None)


if __name__ == "__main__":
    main()
