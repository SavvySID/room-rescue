"""Loopback operator console and booking portal with per-run worker access."""

import asyncio
import secrets
import time
from pathlib import Path

from aiohttp import web

from . import views
from .store import PolicyError, Store
from .worker import run_worker


SCENARIOS = {"lift", "normal", "no_route", "release", "contended", "lost_ack", "delayed"}


class Control:
    def __init__(self, db_path, model, port):
        self.store = Store(db_path)
        self.model = model
        self.base_url = f"http://127.0.0.1:{port}"
        self.operator_token = secrets.token_urlsafe(32)
        self.wake = asyncio.Event()
        self.stop_lock = asyncio.Lock()
        self.active = None
        self.incident = None
        self.epoch = None
        self.worker_token = None
        self.pending_posts = set()
        self.stop_write_ms = None
        self.stop_cleanup_ms = None

    async def dispatch(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            while claimed := self.store.claim():
                self.incident, self.epoch = claimed
                self.worker_token = secrets.token_urlsafe(32)
                self.active = asyncio.create_task(run_worker(
                    self.incident, self.epoch, self.base_url, self.worker_token,
                    self.store, self.model,
                ))
                try:
                    await self.active
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception as exc:
                    self.store.finish(self.incident, "needs_review", f"Worker interrupted ({type(exc).__name__}); check the event receipt.")
                finally:
                    self.worker_token = self.active = self.incident = self.epoch = None

    async def halt(self):
        async with self.stop_lock:
            start = time.perf_counter()
            self.store.stop()
            self.worker_token = None
            self.stop_write_ms = round((time.perf_counter() - start) * 1000, 2)
            tasks = list(self.pending_posts)
            if self.active is not None:
                tasks.append(self.active)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.stop_cleanup_ms = round((time.perf_counter() - start) * 1000, 2)
            return self.state()

    def state(self):
        return dict(self.store.snapshot(), model=self.model, active_incident=self.incident,
                    stop_write_ms=self.stop_write_ms, stop_cleanup_ms=self.stop_cleanup_ms)


CONTROL = web.AppKey("control", Control)


@web.middleware
async def local_only(request, handler):
    if "http://" + request.host != request.app[CONTROL].base_url:
        raise web.HTTPForbidden(text="Open the loopback address printed by Room Rescue.")
    origin = request.headers.get("Origin")
    if origin and origin != request.app[CONTROL].base_url:
        raise web.HTTPForbidden(text="A different origin cannot use this portal.")
    return await handler(request)


async def security_headers(request, response):
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"


def operator(request, *, ui=False):
    control = request.app[CONTROL]
    key = request.cookies.get("rescue_operator", "") if ui else request.headers.get("X-Operator-Token", "")
    if not key.isascii() or not secrets.compare_digest(key, control.operator_token):
        raise web.HTTPForbidden(text="Open the private operator console link printed in the terminal.")
    return control


def worker(request):
    control = request.app[CONTROL]
    key = request.cookies.get("rescue_worker", "")
    if (control.incident != int(request.match_info["id"]) or not control.worker_token
            or not key.isascii() or not secrets.compare_digest(key, control.worker_token)):
        raise web.HTTPForbidden(text="Worker authorization expired.")
    return control


async def login(request):
    control = request.app[CONTROL]
    key = request.match_info["key"]
    if not key.isascii() or not secrets.compare_digest(key, control.operator_token):
        raise web.HTTPForbidden()
    response = web.HTTPSeeOther("/")
    response.set_cookie("rescue_operator", key, httponly=True, samesite="Strict", path="/")
    raise response


async def dashboard(request):
    control = operator(request, ui=True)
    return web.Response(text=views.dashboard(control.operator_token), content_type="text/html")


async def state(request):
    return web.json_response(operator(request).state())


async def incident_detail(request):
    control = operator(request)
    try:
        detail = control.store.detail(int(request.match_info["id"]))
    except (KeyError, LookupError, ValueError):
        raise web.HTTPNotFound()
    if detail is None:
        raise web.HTTPNotFound()
    return web.json_response(detail)


async def add_notice(request):
    control = operator(request)
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        raise web.HTTPBadRequest(text="Invalid JSON.")
    if not isinstance(data, dict) or set(data) - {"scenario", "notice", "attendance"}:
        raise web.HTTPBadRequest(text="Expected scenario, optional notice and attendance.")
    scenario = data.get("scenario", "lift")
    notice = data.get("notice")
    count = data.get("attendance", 30)
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise web.HTTPBadRequest(text="Unknown scenario.")
    if type(count) is not int or not 1 <= count <= 999:
        raise web.HTTPBadRequest(text="Attendance must be an integer between 1 and 999.")
    if notice is not None and (not isinstance(notice, str) or not 1 <= len(notice.strip()) <= 2000):
        raise web.HTTPBadRequest(text="Notice must contain 1 to 2000 characters.")
    if not control.store.snapshot()["armed"]:
        raise web.HTTPConflict(text="Dispatch is stopped. Re-arm before sending a new incident.")
    incident_id = control.store.create_incident(notice=notice, scenario=scenario, attendance=count)
    control.wake.set()
    return web.json_response({"id": incident_id}, status=201)


async def stop(request):
    return web.json_response(await operator(request).halt())


async def arm(request):
    control = operator(request)
    async with control.stop_lock:
        control.store.arm()
        control.wake.set()
        return web.json_response(control.state())


async def portal(request):
    control = worker(request)
    return web.Response(text=views.portal(control.store.detail(control.incident)), content_type="text/html")


async def book(request):
    control = worker(request)
    incident_id, epoch = control.incident, control.epoch
    form = await request.post()
    room_id = form.get("room_id", "")
    if not isinstance(room_id, str) or len(room_id) > 100:
        raise web.HTTPBadRequest(text="Invalid room.")
    detail = control.store.detail(incident_id)
    if detail["scenario"] == "delayed":
        task = asyncio.current_task()
        control.pending_posts.add(task)
        try:
            control.store.log(incident_id, "submit_pending", "Portal is processing the reservation. Stop can still cancel this request.")
            await asyncio.sleep(5)
        finally:
            control.pending_posts.discard(task)
    try:
        control.store.commit(incident_id, room_id, epoch)
    except PolicyError:
        return web.Response(status=409, text=views.portal(control.store.detail(incident_id)), content_type="text/html")
    if detail["scenario"] == "lost_ack" and not detail["receipt"]:
        raise web.HTTPServiceUnavailable(text="The reservation response was interrupted. Reopen the event.")
    raise web.HTTPSeeOther(f"/portal/{incident_id}")


async def lifecycle(app):
    control = app[CONTROL]
    control.store.recover()
    control.wake.set()
    task = asyncio.create_task(control.dispatch())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def build_app(db_path, model, port):
    app = web.Application(middlewares=[local_only], client_max_size=16 * 1024)
    app[CONTROL] = Control(db_path, model, port)
    app.cleanup_ctx.append(lifecycle)
    app.on_response_prepare.append(security_headers)
    app.add_routes([
        web.get("/", dashboard), web.get("/open/{key}", login),
        web.get("/api/state", state), web.post("/api/incidents", add_notice),
        web.get(r"/api/incidents/{id:\d+}", incident_detail),
        web.post("/api/stop", stop), web.post("/api/arm", arm),
        web.get(r"/portal/{id:\d+}", portal), web.post(r"/portal/{id:\d+}/book", book),
    ])
    app.router.add_static("/static/", Path(__file__).with_name("static"))
    return app
