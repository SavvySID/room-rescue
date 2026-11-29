"""Loopback operator console and booking portal with per-run worker access."""

import asyncio
import hmac
import secrets
import sqlite3
import time
from pathlib import Path

from aiohttp import web

from . import views
from .store import MAX_ATTENDANCE, MAX_NOTICE, SCENARIOS, PolicyError, SourceKeyConflict, Store
from .worker import run_worker


class Control:
    def __init__(self, db_path, model, port, model_dir=None):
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
        self.preview = None
        self.preview_seq = 0
        self.preview_incident = None
        self.runtime = None
        if model_dir is not None:
            from .runtime import OwnedModel
            self.runtime = OwnedModel(model_dir)

    async def work(self):
        options = {"on_preview": self.accept_preview}
        if self.runtime is not None:
            self.store.log(self.incident, "model.starting", "Preparing a private local inference process.")
            await self.runtime.start()
            options.update(model_port=self.runtime.port, model_api_key=self.runtime.api_key)
            self.store.log(self.incident, "model.ready", "Private inference process ready.")
        await run_worker(self.incident, self.epoch, self.base_url, self.worker_token,
                         self.store, self.model, **options)

    async def accept_preview(self, frame):
        self.preview = frame
        self.preview_incident = self.incident
        self.preview_seq += 1

    async def dispatch(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            while claimed := self.store.claim():
                self.incident, self.epoch = claimed
                self.worker_token = secrets.token_urlsafe(32)
                self.active = asyncio.create_task(self.work())
                try:
                    await self.active
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception as exc:
                    self.store.finish(self.incident, "needs_review",
                                      f"Worker interrupted ({type(exc).__name__}). Check model setup and the event receipt.",
                                      epoch=self.epoch)
                finally:
                    self.worker_token = self.active = self.incident = self.epoch = None

    async def halt(self):
        async with self.stop_lock:
            start = time.perf_counter()
            stopped_id = self.incident
            self.store.stop()
            self.worker_token = None
            self.stop_cleanup_ms = None
            self.stop_write_ms = round((time.perf_counter() - start) * 1000, 2)
            owned_pid = self.runtime.pid if self.runtime is not None else None
            tasks = list(self.pending_posts)
            if self.active is not None:
                tasks.append(self.active)
            for task in tasks:
                task.cancel()
            if self.runtime is not None:
                # Reap only our private process, including when a local inference is in flight.
                await self.runtime.stop()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.stop_cleanup_ms = round((time.perf_counter() - start) * 1000, 2)
            self.store.log(stopped_id, "operator.cleanup", {
                "write_barrier_ms": self.stop_write_ms, "cleanup_ms": self.stop_cleanup_ms,
                "model_process": ("owned process stopped" if self.runtime is not None else
                                  "externally managed" if self.model == "local" else "rules baseline"),
                "reaped_pid": owned_pid,
            })
            return self.state()

    def state(self):
        return dict(self.store.snapshot(), model=self.model, active_incident=self.incident,
                    model_owner="service" if self.runtime is not None else "external" if self.model == "local" else "none",
                    preview_seq=self.preview_seq, preview_incident=self.preview_incident,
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
    # Chromium uses this policy to construct Origin on a native booking form POST.
    response.headers["Referrer-Policy"] = "same-origin" if request.path.startswith("/portal/") else "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"


def operator(request):
    control = request.app[CONTROL]
    key = request.headers.get("X-Operator-Token", "")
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
    return web.Response(text=views.dashboard(key), content_type="text/html")


async def dashboard(request):
    return web.Response(text=views.dashboard(""), content_type="text/html")


async def state(request):
    return web.json_response(operator(request).state())


async def preview(request):
    control = operator(request)
    if (request.query.get("v", str(control.preview_seq)) != str(control.preview_seq)
            or request.query.get("incident", str(control.preview_incident)) != str(control.preview_incident)):
        raise web.HTTPConflict(text="The browser frame has changed.")
    frame = control.preview
    if not frame:
        raise web.HTTPNotFound()
    return web.Response(body=frame, content_type="image/jpeg")


async def incident_detail(request):
    control = operator(request)
    try:
        detail = control.store.detail(int(request.match_info["id"]))
    except (LookupError, ValueError):
        raise web.HTTPNotFound()
    if detail is None:
        raise web.HTTPNotFound()
    return web.json_response(detail)


async def json_object(request, fields):
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType()
    try:
        data = await request.json()
    except (ValueError, UnicodeError):
        raise web.HTTPBadRequest(text="Invalid JSON.")
    if not isinstance(data, dict) or set(data) - fields:
        raise web.HTTPBadRequest(text="Unsupported request fields.")
    return data


def delivery_key(control, incident_id):
    # Event-bound capability. Restart rotates the operator secret and all delivery links.
    return hmac.digest(control.operator_token.encode(), f"notice/{incident_id}".encode(), "sha256").hex()


def delivery_info(control, incident_id):
    return {"id": incident_id, "notice_url": f"{control.base_url}/notices/{incident_id}",
            "delivery_token": delivery_key(control, incident_id)}


async def refresh_delivery(request):
    control = operator(request)
    incident_id = int(request.match_info["id"])
    try:
        record = control.store.detail(incident_id)
    except KeyError:
        raise web.HTTPNotFound()
    if record["status"] != "awaiting_notice":
        raise web.HTTPConflict(text="A delivery link can only be issued for a staged event.")
    return web.json_response(delivery_info(control, incident_id))


async def add_notice(request):
    control = operator(request)
    staged = request.path == "/api/events"
    fields = {"scenario", "attendance"} if staged else {"scenario", "attendance", "notice"}
    data = await json_object(request, fields)
    scenario = data.get("scenario", "lift")
    notice = data.get("notice")
    count = data.get("attendance", 30)
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise web.HTTPBadRequest(text="Unknown scenario.")
    if type(count) is not int or not 1 <= count <= MAX_ATTENDANCE:
        raise web.HTTPBadRequest(text=f"Attendance must be an integer between 1 and {MAX_ATTENDANCE}.")
    if notice is not None and (not isinstance(notice, str) or not notice.strip() or len(notice) > MAX_NOTICE):
        raise web.HTTPBadRequest(text=f"Notice must contain 1 to {MAX_NOTICE} characters.")
    if not control.store.snapshot()["armed"]:
        raise web.HTTPConflict(text="Dispatch is stopped. Re-arm before sending a new incident.")
    try:
        incident_id = control.store.create_incident(
            notice=notice, scenario=scenario, attendance=count,
            source_key=request.headers.get("Idempotency-Key"), staged=staged,
        )
    except SourceKeyConflict as exc:
        raise web.HTTPConflict(text=str(exc))
    except PolicyError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    if staged:
        return web.json_response(delivery_info(control, incident_id), status=201)
    control.wake.set()
    return web.json_response({"id": incident_id}, status=201)


async def read_bulletin(request):
    if request.content_type == "text/plain":
        try:
            notice = (await request.read()).decode("utf-8")
        except UnicodeDecodeError:
            raise web.HTTPBadRequest(text="Not a UTF-8 bulletin.")
    else:
        data = await json_object(request, {"notice"})
        notice = data.get("notice")
    if not isinstance(notice, str) or not notice.strip() or len(notice) > MAX_NOTICE:
        raise web.HTTPBadRequest(text="Invalid notice text.")
    return notice


async def deliver(request):
    control = request.app[CONTROL]
    incident_id = int(request.match_info["id"])
    supplied = request.headers.get("Authorization", "")
    if not supplied.isascii() or not secrets.compare_digest(supplied, "Bearer " + delivery_key(control, incident_id)):
        raise web.HTTPForbidden(text="Invalid event delivery authorization.")
    try:
        notice = await read_bulletin(request)
        try:
            control.store.deliver_notice(incident_id, notice)
        except PolicyError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
    except KeyError:
        raise web.HTTPNotFound()
    except (web.HTTPBadRequest, web.HTTPConflict, web.HTTPRequestEntityTooLarge, web.HTTPUnsupportedMediaType) as exc:
        reasons = {400: "invalid_bulletin", 409: "delivery_conflict", 413: "body_too_large", 415: "unsupported_media_type"}
        media = request.content_type
        known_media = {"application/json", "text/plain", "text/markdown", "text/csv", "message/rfc822"}
        control.store.log_rejected_notice(incident_id, {
            "status": exc.status, "reason": reasons[exc.status],
            "media_type": media if media in known_media else "other", "declared_bytes": request.content_length,
        })
        raise
    control.wake.set()
    return web.json_response({"id": incident_id}, status=202)


async def stop(request):
    return web.json_response(await operator(request).halt())


async def arm(request):
    control = operator(request)
    async with control.stop_lock:
        control.store.arm()
        control.stop_write_ms = control.stop_cleanup_ms = None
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
    # Hold an OS-backed SQLite lock on a separate file throughout recovery and dispatch.
    # A crashed process releases it without blocking transactions in the booking database.
    owner = sqlite3.connect(str(control.store.path.resolve()) + ".owner.sqlite", timeout=0)
    try:
        try:
            owner.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Could not acquire sole ownership of this booking database.") from exc
        control.store.recover()
        control.wake.set()
        task = asyncio.create_task(control.dispatch())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if control.runtime is not None:
                await control.runtime.stop()
    finally:
        owner.close()


def build_app(db_path, model, port, model_dir=None):
    app = web.Application(middlewares=[local_only], client_max_size=16 * 1024)
    app[CONTROL] = Control(db_path, model, port, model_dir)
    app.cleanup_ctx.append(lifecycle)
    app.on_response_prepare.append(security_headers)
    app.add_routes([
        web.get("/", dashboard), web.get("/open/{key}", login),
        web.get("/api/state", state), web.get("/api/preview", preview), web.post("/api/incidents", add_notice),
        web.post("/api/events", add_notice), web.post(r"/notices/{id:\d+}", deliver),
        web.post(r"/api/events/{id:\d+}/delivery", refresh_delivery),
        web.get(r"/api/incidents/{id:\d+}", incident_detail),
        web.post("/api/stop", stop), web.post("/api/arm", arm),
        web.get(r"/portal/{id:\d+}", portal), web.post(r"/portal/{id:\d+}/book", book),
    ])
    app.router.add_static("/static/", Path(__file__).with_name("static"))
    return app
