"""Loopback operator console and booking portal with per-run worker access."""

import asyncio
import hmac
import json
import logging
import secrets
import sqlite3
import time
from collections import deque
from ipaddress import ip_address
from math import ceil
from pathlib import Path

from aiohttp import web

from . import views
from .public_site import GUIDE_CSP, SITE_FILES, guide_html
from .store import MAX_ATTENDANCE, MAX_NOTICE, SCENARIOS, PolicyError, SourceKeyConflict, Store
from .worker import run_worker


INGRESS_PER_MINUTE = 60
REARM_PER_MINUTE = 60
STOP_REPLAYS_PER_MINUTE = 10
# A busy console polls state and one case every 600 ms, plus occasional preview frames.
MONITOR_PER_MINUTE = 1800


def admit_ingress(recent, activity="Work intake"):
    now = time.monotonic()
    while recent and recent[0] <= now - 60:
        recent.popleft()
    if len(recent) == recent.maxlen:
        delay = ceil(recent[0] + 60 - now)
        raise web.HTTPTooManyRequests(text=f"{activity} is busy. Retry in {delay} seconds.",
                                      headers={"Retry-After": str(delay)})
    recent.append(now)


def database_busy(error):
    primary_code = getattr(error, "sqlite_errorcode", 0) & 255
    return primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


DISPATCH_FAILURE = ("Dispatcher unavailable. Check the booking database and restart Room Rescue "
                    "with the same database to recover unfinished work.")


class ServiceUnavailable(web.HTTPServiceUnavailable):
    """A known temporary failure with operator-safe recovery instructions."""


class Control:
    def __init__(self, db_path, model, port, model_dir=None):
        self.store = Store(db_path, timeout=0)
        self.model = model
        self.base_url = f"http://127.0.0.1:{port}"
        self.operator_token = secrets.token_urlsafe(32)
        self.operator_ingress = deque(maxlen=INGRESS_PER_MINUTE)
        self.bulletin_ingress = deque(maxlen=INGRESS_PER_MINUTE)
        self.rearms = deque(maxlen=REARM_PER_MINUTE)
        self.stop_replays = deque(maxlen=STOP_REPLAYS_PER_MINUTE)
        self.monitor_reads = deque(maxlen=MONITOR_PER_MINUTE)
        self.wake = asyncio.Event()
        self.dispatch_task = None
        self.stop_marker = Path(str(self.store.path.resolve()) + ".stop-pending")
        self.recovered_stop = self.stop_marker.exists()
        self.store.stop_pending = self.recovered_stop
        self.stop_task = None
        self.operator_stop_seen = False
        self.stop_origin = None
        self.stop_error = None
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
        self.preview_nonce = None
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
        self.preview_nonce = secrets.token_urlsafe(24)

    async def when_writable(self, operation, *args):
        while not self.store.stop_pending:
            try:
                return operation(*args)
            except sqlite3.OperationalError as exc:
                if not database_busy(exc):
                    raise
                await asyncio.sleep(.1)

    async def dispatch(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            while claimed := await self.when_writable(self.store.claim):
                self.incident, self.epoch = claimed
                self.worker_token = secrets.token_urlsafe(32)
                self.active = asyncio.create_task(self.work())
                try:
                    await self.active
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except Exception as exc:
                    await self.when_writable(self.store.finish, self.incident, "needs_review",
                                             f"Worker interrupted ({type(exc).__name__}). Check model setup and the event receipt.",
                                             self.epoch)
                finally:
                    self.worker_token = self.active = self.incident = self.epoch = None

    @property
    def dispatch_error(self):
        if self.dispatch_task is not None and self.dispatch_task.done():
            return DISPATCH_FAILURE
        return None

    def require_accepting_work(self):
        if self.store.stop_pending:
            raise web.HTTPConflict(text="Stop is pending. Retry Stop before re-arming.")
        if self.dispatch_error:
            raise ServiceUnavailable(text=self.dispatch_error)

    async def halt(self):
        result, _ = await self.stop_receipt()
        return result

    async def stop_receipt(self, *, operator_request=False):
        if self.stop_task is None or (self.stop_task.done() and self.store.stop_pending):
            if self.stop_origin is None:
                self.stop_origin = (time.perf_counter(), self.incident, self.runtime.pid if self.runtime else None)
                self.stop_cleanup_ms = self.stop_write_ms = None
            self.store.stop_pending = True
            self.worker_token = None
            tasks = list(self.pending_posts)
            if self.active is not None:
                tasks.append(self.active)
            for task in tasks:
                task.cancel()
            self.stop_task = asyncio.create_task(self._finish_stop_receipt(tasks))
        elif operator_request and self.operator_stop_seen and self.stop_task.done():
            # Only replaying a completed receipt costs budget. In-flight callers share the task.
            receipt = self.stop_task.result()
            admit_ingress(self.stop_replays, "Stop is already confirmed. Receipt replay")
            return receipt
        if operator_request:
            self.operator_stop_seen = True
        # Losing the operator HTTP connection must not abandon the stop operation.
        return await asyncio.shield(self.stop_task)

    async def _finish_stop_receipt(self, tasks):
        await self._finish_stop(tasks)
        try:
            result = self.state()
            return result, json.dumps(result).encode("utf-8")
        except Exception as exc:
            # Monitoring can fail after the durable Stop or a retryable cleanup step.
            logging.getLogger(__name__).warning("Stop monitoring data unavailable (%s)", type(exc).__name__)
            result = self._describe_state(dict(armed=None if self.store.stop_pending else False,
                                               epoch=None, receipt_count=None, incidents=[], logs=[]))
            return result, json.dumps(result).encode("utf-8")

    async def _finish_stop(self, tasks):
        start, stopped_id, owned_pid = self.stop_origin
        previous_error, self.stop_error = self.stop_error, None
        try:
            self.stop_marker.touch()
            marker_saved = True
        except OSError:
            marker_saved = False
        try:
            if self.stop_write_ms is None:
                self.store.stop(timeout=0)
                self.stop_write_ms = round((time.perf_counter() - start) * 1000, 2)
        except sqlite3.Error as exc:
            logging.getLogger(__name__).warning("Could not persist operator Stop (%s)", type(exc).__name__)
            self.stop_error = ("Work is paused. The stop could not be saved. Retry Stop. "
                               + ("A restart will also retry Stop." if marker_saved else
                                  "Keep the service running until Stop succeeds."))
        if self.runtime is not None:
            try:
                await self.runtime.stop()
            except Exception:
                self.stop_error = ((self.stop_error or "") + " Could not confirm inference process exit. Retry Stop.").strip()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        if any(isinstance(e, BaseException) and not isinstance(e, asyncio.CancelledError) for e in outcomes):
            self.stop_error = ((self.stop_error or "") + " A pending task reported a cleanup error. Retry Stop.").strip()
        if self.stop_error:
            return
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        try:
            evidence = {
                "write_barrier_ms": self.stop_write_ms, "cleanup_ms": elapsed,
                "model_process": ("owned process stopped" if self.runtime is not None else
                                  "externally managed" if self.model == "local" else "rules baseline"),
                "reaped_pid": owned_pid,
            }
            if previous_error:
                evidence["previous_stop_error"] = previous_error
            if self.recovered_stop:
                evidence.update(recovered_marker=True, model_process="prior process exit unknown",
                                recovery_write_ms=evidence.pop("write_barrier_ms"),
                                recovery_cleanup_ms=evidence.pop("cleanup_ms"))
            self.store.log(stopped_id, "operator.cleanup", evidence, timeout=0)
            self.stop_marker.unlink(missing_ok=True)
        except (OSError, sqlite3.Error):
            self.stop_error = "Stop is engaged. Cleanup evidence could not be finalized. Retry Stop."
            return
        if self.recovered_stop:
            self.stop_write_ms = None
        else:
            self.stop_cleanup_ms = elapsed
        self.stop_origin = None
        self.store.stop_pending = False
        self.recovered_stop = False

    def state(self):
        try:
            snapshot = self.store.snapshot()
        except sqlite3.Error:
            if not self.store.stop_pending and not self.dispatch_error:
                raise
            snapshot = dict(armed=None, epoch=None, receipt_count=None, incidents=[], logs=[])
        return self._describe_state(snapshot)

    def _describe_state(self, snapshot):
        operator_stopped = None if snapshot["armed"] is None else not snapshot["armed"]
        if self.store.stop_pending or self.dispatch_error:
            snapshot["armed"] = False
        return dict(snapshot, model=self.model, active_incident=self.incident,
                    operator_stopped=operator_stopped, dispatch_error=self.dispatch_error,
                    model_owner="service" if self.runtime is not None else "external" if self.model == "local" else "none",
                    preview_seq=self.preview_seq, preview_incident=self.preview_incident,
                    stop_write_ms=self.stop_write_ms, stop_cleanup_ms=self.stop_cleanup_ms,
                    stop_pending=self.store.stop_pending, stop_error=self.stop_error)


CONTROL = web.AppKey("control", Control)
PUBLIC_ORIGIN = web.AppKey("public_origin", str)


@web.middleware
async def local_only(request, handler):
    try:
        peer_is_local = ip_address(request.remote).is_loopback
    except ValueError:
        peer_is_local = False
    if not peer_is_local or "http://" + request.host != request.app[CONTROL].base_url:
        raise web.HTTPForbidden(text="Open the loopback address printed by Room Rescue.")
    origin = request.headers.get("Origin")
    if origin and origin != request.app[CONTROL].base_url:
        raise web.HTTPForbidden(text="A different origin cannot use this portal.")
    return await handler(request)


@web.middleware
async def public_errors(request, handler):
    try:
        return await handler(request)
    except Exception as exc:
        if isinstance(exc, web.HTTPException) and (exc.status < 500 or isinstance(exc, ServiceUnavailable)):
            raise
        # The route template is safe to log even when the URL or exception contains a credential.
        resource = request.match_info.route.resource
        logging.getLogger(__name__).error("Hosted request failed on %s (%s)",
                                          resource.canonical if resource is not None else "unknown route",
                                          type(exc).__name__)
        if request.path == "/api/stop":
            message = "Stop could not be confirmed. Retry Stop and check the operator desk."
        elif request.method in {"GET", "HEAD"}:
            message = "This information is temporarily unavailable. Refresh to try again."
        else:
            message = "This action could not be confirmed. Check its status before retrying."
        return web.Response(status=exc.status if isinstance(exc, web.HTTPException) else 500, text=message)


@web.middleware
async def handle_database_busy(request, handler):
    try:
        return await handler(request)
    except sqlite3.OperationalError as exc:
        if database_busy(exc):
            raise ServiceUnavailable(text="The booking service is busy. Retry the request.") from exc
        raise


async def security_headers(request, response):
    # Chromium uses this policy to construct Origin on a native booking form POST.
    response.headers["Referrer-Policy"] = "same-origin" if request.path.startswith("/portal/") else "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
        "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    if request.path in ("/about/", "/about/near-miss.html"):
        response.headers["Content-Security-Policy"] = GUIDE_CSP + "; frame-ancestors 'none'"


def operator(request):
    control = request.app[CONTROL]
    key = request.headers.get("X-Operator-Token", "")
    if not key.isascii() or not secrets.compare_digest(key, control.operator_token):
        raise web.HTTPForbidden(text="Sign in with your current private operator link.")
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
    return await dashboard(request)


async def dashboard(request):
    return web.Response(text=views.dashboard(), content_type="text/html")


async def local_guide(request):
    if request.path == "/about":
        raise web.HTTPFound("/about/")
    if request.path == "/about/near-miss.html":
        return web.FileResponse(SITE_FILES["near-miss.html"])
    if request.path == "/about/launch.html":
        raise web.HTTPFound("/#sign-in")
    return web.Response(text=guide_html(SITE_FILES["index.html"], "/#sign-in"), content_type="text/html")


async def local_guide_asset(request):
    path = SITE_FILES.get("assets/" + request.match_info["name"])
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path)


async def state(request):
    control = operator(request)
    if request.method == "HEAD":
        return web.Response(status=204)
    admit_ingress(control.monitor_reads, "Monitoring")
    return web.json_response({**control.state(), "preview_nonce": control.preview_nonce})


async def preview(request):
    control = operator(request)
    admit_ingress(control.monitor_reads, "Monitoring")
    frame = control.preview
    if not frame:
        raise web.HTTPNotFound()
    nonces = request.headers.getall("X-Preview-Nonce", [])
    if (request.query.getall("v", []) != [str(control.preview_seq)]
            or request.query.getall("incident", []) != [str(control.preview_incident)]
            or len(nonces) != 1 or not nonces[0].isascii()
            or not secrets.compare_digest(nonces[0], control.preview_nonce)):
        return web.Response(status=409)
    return web.Response(body=frame, content_type="image/jpeg")


async def incident_detail(request):
    control = operator(request)
    admit_ingress(control.monitor_reads, "Monitoring")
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
    # Rotating the operator secret invalidates all event-bound delivery links.
    return hmac.digest(control.operator_token.encode(), f"notice/{incident_id}".encode(), "sha256").hex()


def delivery_info(request, incident_id):
    control = request.app[CONTROL]
    origin = request.app.get(PUBLIC_ORIGIN, control.base_url)
    return {"id": incident_id, "notice_url": f"{origin}/notices/{incident_id}",
            "delivery_token": delivery_key(control, incident_id)}


async def refresh_delivery(request):
    control = operator(request)
    control.require_accepting_work()
    admit_ingress(control.operator_ingress)
    incident_id = int(request.match_info["id"])
    try:
        record = control.store.detail(incident_id)
    except KeyError:
        raise web.HTTPNotFound()
    if record["status"] != "awaiting_notice":
        raise web.HTTPConflict(text="A delivery link can only be issued for a staged event.")
    return web.json_response(delivery_info(request, incident_id))


async def add_notice(request):
    control = operator(request)
    control.require_accepting_work()
    admit_ingress(control.operator_ingress)
    staged = request.path == "/api/events"
    schedule_fields = {"event_name", "start", "end"}
    fields = {"scenario", "attendance"} | schedule_fields if staged else {"scenario", "attendance", "notice"}
    data = await json_object(request, fields)
    schedule = {key: data[key] for key in schedule_fields if key in data}
    if any(value is None for value in schedule.values()):
        raise web.HTTPBadRequest(text="Omit optional event fields or provide valid values.")
    scenario = data.get("scenario", "lift")
    notice = data.get("notice")
    count = data.get("attendance", 30)
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise web.HTTPBadRequest(text="Unknown scenario.")
    if type(count) is not int or not 1 <= count <= MAX_ATTENDANCE:
        raise web.HTTPBadRequest(text=f"Attendance must be an integer between 1 and {MAX_ATTENDANCE}.")
    if notice is not None and (not isinstance(notice, str) or not notice.strip() or len(notice) > MAX_NOTICE):
        raise web.HTTPBadRequest(text=f"Notice must contain 1 to {MAX_NOTICE} characters.")
    control.require_accepting_work()
    if not control.store.snapshot()["armed"]:
        raise web.HTTPConflict(text="Dispatch is stopped. Re-arm before sending a new incident.")
    try:
        incident_id = control.store.create_incident(
            notice=notice, scenario=scenario, attendance=count,
            source_key=request.headers.get("Idempotency-Key"), staged=staged, **schedule,
        )
    except SourceKeyConflict as exc:
        raise web.HTTPConflict(text=str(exc))
    except PolicyError as exc:
        raise web.HTTPBadRequest(text=str(exc))
    if staged:
        return web.json_response(delivery_info(request, incident_id), status=201)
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
    control.require_accepting_work()
    admit_ingress(control.bulletin_ingress)
    try:
        notice = await read_bulletin(request)
        control.require_accepting_work()
        try:
            control.store.deliver_notice(incident_id, notice)
        except PolicyError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
    except KeyError:
        raise web.HTTPNotFound()
    except (web.HTTPBadRequest, web.HTTPConflict, web.HTTPRequestEntityTooLarge, web.HTTPUnsupportedMediaType) as exc:
        control.require_accepting_work()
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
    result, body = await operator(request).stop_receipt(operator_request=True)
    return web.Response(body=body, content_type="application/json", charset="utf-8",
                        status=202 if result["stop_pending"] else 200)


async def arm(request):
    control = operator(request)
    control.require_accepting_work()
    admit_ingress(control.rearms, "Re-arm")
    control.store.arm()
    control.stop_task = None
    control.operator_stop_seen = False
    control.stop_write_ms = control.stop_cleanup_ms = None
    control.wake.set()
    return web.json_response(control.state())


async def portal(request):
    control = worker(request)
    return web.Response(text=views.portal(control.store.detail(control.incident)), content_type="text/html")


async def book(request):
    control = worker(request)
    if request.headers.getall("Origin", []) != [control.base_url]:
        raise web.HTTPForbidden(text="The booking form must be submitted from its campus portal.")
    incident_id, epoch = control.incident, control.epoch
    task = asyncio.current_task()
    control.pending_posts.add(task)
    try:
        return await finish_booking(request, control, incident_id, epoch)
    finally:
        control.pending_posts.discard(task)


async def finish_booking(request, control, incident_id, epoch):
    form = await request.post()
    room_id = form.get("room_id", "")
    if not isinstance(room_id, str) or len(room_id) > 100:
        raise web.HTTPBadRequest(text="Invalid room.")
    detail = control.store.detail(incident_id)
    if detail["scenario"] == "delayed":
        control.store.log(incident_id, "submit_pending", "Portal is processing the reservation. Stop can still cancel this request.")
        await asyncio.sleep(5)
    control.require_accepting_work()
    try:
        control.store.commit(incident_id, room_id, epoch)
    except PolicyError:
        return web.Response(status=409, text=views.portal(control.store.detail(incident_id)), content_type="text/html")
    if detail["scenario"] == "lost_ack" and not detail["receipt"]:
        raise ServiceUnavailable(text="The reservation response was interrupted. Reopen the event.")
    raise web.HTTPSeeOther(f"/portal/{incident_id}")


def log_dispatch_exit(task):
    if not task.cancelled():
        error = task.exception()
        logging.getLogger(__name__).error("%s (%s)", DISPATCH_FAILURE, type(error).__name__ if error else "early exit")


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
        if control.stop_marker.exists():
            # Resolve a prior process's saved stop intent before claiming any work.
            control.recovered_stop = control.store.stop_pending = True
            await control.halt()
        control.store.recover()
        control.wake.set()
        control.dispatch_task = asyncio.create_task(control.dispatch())
        control.dispatch_task.add_done_callback(log_dispatch_exit)
        try:
            yield
        finally:
            control.dispatch_task.cancel()
            await asyncio.gather(control.dispatch_task, return_exceptions=True)
            if control.stop_task is not None:
                await asyncio.shield(control.stop_task)
            if control.runtime is not None:
                await control.runtime.stop()
    finally:
        owner.close()


def operator_routes():
    return [
        web.get("/api/state", state), web.get("/api/preview", preview), web.post("/api/incidents", add_notice),
        web.post("/api/events", add_notice), web.post(r"/notices/{id:\d+}", deliver),
        web.post(r"/api/events/{id:\d+}/delivery", refresh_delivery),
        web.get(r"/api/incidents/{id:\d+}", incident_detail),
        web.post("/api/stop", stop), web.post("/api/arm", arm),
    ]


def build_app(db_path, model, port, model_dir=None):
    app = web.Application(middlewares=[local_only, handle_database_busy], client_max_size=16 * 1024)
    app[CONTROL] = Control(db_path, model, port, model_dir)
    app.cleanup_ctx.append(lifecycle)
    app.on_response_prepare.append(security_headers)
    app.add_routes(operator_routes())
    app.add_routes([
        web.get("/", dashboard), web.get("/open/{key}", login),
        web.get("/about", local_guide), web.get("/about/", local_guide),
        web.get("/about/near-miss.html", local_guide),
        web.get("/about/launch.html", local_guide),
        web.get("/about/assets/{name}", local_guide_asset),
        web.get(r"/portal/{id:\d+}", portal), web.post(r"/portal/{id:\d+}/book", book),
    ])
    app.router.add_static("/static/", Path(__file__).with_name("static"))
    return app
