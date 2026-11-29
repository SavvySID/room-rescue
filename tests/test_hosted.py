"""Exercise the public listener and its separate, real loopback browser worker."""
import os
import re
import secrets
import subprocess
import sys
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from rescue.hosted import public_origin
from tools.build_site import build_site
from tools.local_run import LocalRun


class HostedRun(LocalRun):
    def __init__(self, directory, internal_port):
        super().__init__(directory)
        self.token = secrets.token_urlsafe(32)
        self.log_path = directory / "hosted.log"
        self.site_dir = directory / "site"
        build_site(self.site_dir)
        self.env = {
            **os.environ,
            "ROOM_RESCUE_PUBLIC_ORIGIN": self.url,
            "ROOM_RESCUE_OPERATOR_TOKEN": self.token,
            "ROOM_RESCUE_BIND": "127.0.0.1",
            "ROOM_RESCUE_INTERNAL_PORT": str(internal_port),
            "ROOM_RESCUE_DATABASE": str(self.database),
            "ROOM_RESCUE_SITE_DIR": str(self.site_dir),
            "ROOM_RESCUE_MODEL": "rules",
            "PORT": str(self.port),
        }

    def start(self):
        with self.log_path.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "rescue.hosted"], cwd=Path(__file__).resolve().parents[1],
                env=self.env, stdout=log, stderr=subprocess.STDOUT,
            )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError(f"Hosted startup failed. Inspect {self.log_path}")
                try:
                    with self.client.open(self.url + "/healthz", timeout=1) as response:
                        if response.status == 200:
                            return
                except URLError:
                    pass
                time.sleep(.1)
            raise TimeoutError(f"Hosted startup timed out. Inspect {self.log_path}")
        except BaseException:
            self.stop()
            raise


@pytest.fixture
def host(tmp_path, unused_tcp_port_factory):
    with HostedRun(tmp_path, unused_tcp_port_factory()) as server:
        yield server
    assert server.token not in server.log_path.read_text("utf-8", errors="replace")


def test_hosted_origin_accepts_https_and_confines_development_http_to_loopback():
    assert public_origin("https://campus.example.test:443/", "0.0.0.0", 8080) == "https://campus.example.test"
    assert public_origin("http://127.0.0.1:8080", "127.0.0.1", 8080) == "http://127.0.0.1:8080"
    for origin, bind in (("http://campus.example.test:8080", "0.0.0.0"), ("http://127.0.0.1:8080", "0.0.0.0"),
                         ("http://127.0.0.1:8081", "127.0.0.1"), ("https://campus.example.test/desk/", "0.0.0.0")):
        with pytest.raises(ValueError):
            public_origin(origin, bind, 8080)


def test_visitors_can_read_the_guide_and_seek_the_muted_video(host):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 320, "height": 800}, java_script_enabled=False)
            requests = []
            page.on("request", lambda req: requests.append(urlsplit(req.url).netloc))
            response = page.goto(host.url)
            assert response.status == 200
            assert "media-src 'self'" in response.headers["content-security-policy"]
            assert host.token not in response.text()
            expect(page.get_by_role("heading", name="How it works", exact=True)).to_be_visible()
            expect(page.get_by_role("heading", name="Frequently asked questions", exact=True)).to_be_visible()
            launch = page.get_by_role("banner").get_by_role("link", name=re.compile("^Start AI agent$", re.I))
            expect(launch).to_have_attribute("href", "/desk/#sign-in")
            for width in (320, 1440):
                page.set_viewport_size({"width": width, "height": 800})
                page.goto(host.url + "/#main")
                expect(launch).to_be_in_viewport(ratio=1)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            faq = page.locator("#faq details").first
            faq.locator("summary").press("Enter")
            assert faq.evaluate("d => d.open")
            assert set(requests) == {urlsplit(host.url).netloc}

            video = page.request.get(host.url + "/assets/room-rescue.mp4", headers={"Range": "bytes=0-15"})
            assert video.status == 206 and video.headers["content-type"].split(";")[0] == "video/mp4"
            assert video.headers["content-range"].startswith("bytes 0-15/")
            with (host.site_dir / "assets" / "room-rescue.mp4").open("rb") as original:
                assert video.body() == original.read(16)
        finally:
            browser.close()


def test_static_bundle_is_self_contained_under_a_path_prefix(tmp_path):
    site = tmp_path / "room-rescue"
    build_site(site)
    assert {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()} == {
        "index.html", "launch.html", "assets/site.css", "assets/console.png", "assets/campus-model.webp", "assets/room-rescue.mp4",
        "near-miss.html", "assets/near-miss-route-replay.json", "assets/route-language-regressions.json",
    }
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(java_script_enabled=False)
                    prefix = f"http://127.0.0.1:{server.server_port}/room-rescue/"
                    page.goto(prefix)
                    canonical_launcher = "https://room-rescue-tau.vercel.app/launch.html"
                    expect(page.get_by_role("link", name=re.compile("^Start AI agent$", re.I))).to_have_attribute("href", canonical_launcher)
                    assert page.locator("input").count() == 0
                    links = page.locator("link[href], a[href], img[src], video, source").evaluate_all(
                        "nodes => nodes.flatMap(n => [n.href, n.src, n.poster].filter(Boolean))"
                    )
                    assert {url for url in links if not url.startswith(prefix)} == {canonical_launcher}
                    assert page.locator("video").count() == 1
                    for url in {url.split("#", 1)[0] for url in links if url.startswith(prefix)}:
                        assert page.request.head(url).ok
                    page.get_by_role("link", name="The Near Miss").click()
                    expect(page.get_by_role("heading", level=1)).to_have_text("The booking was confirmed. The lift was broken.")
                    expect(page.get_by_role("link", name="FileClerk")).to_have_attribute("href", "https://fileclerk.co.uk/")
                    expect(page.get_by_role("link", name="@raptors_hack")).to_be_visible()
                    for width in (320, 1440):
                        page.set_viewport_size({"width": width, "height": 800})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    evidence = page.locator("article a[href$='.json']").evaluate_all("links => links.map(a => a.href)")
                    assert len(evidence) == 2 and all(url.startswith(prefix) for url in evidence)
                    assert all(page.request.get(url).json()["runs"] for url in evidence)
                    page.goto(prefix + "launch.html")
                    expect(page.get_by_role("link", name="How to sign in", exact=True)).to_be_visible()
                    assert "private operator link" in page.locator("main").inner_text().lower()
                    assert page.locator("input, meta[http-equiv='refresh' i]").count() == 0

                    backend = "https://rooms.example.test:9443"
                    build_site(site, backend)
                    page.route(backend + "/**", lambda route: route.fulfill(body="Operator desk"))
                    page.goto(prefix + "launch.html?next=https://other.example.test/#operator=unused")
                    expect(page).to_have_url(backend + "/desk/#sign-in")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server_thread.join()


def test_public_listener_exposes_only_the_intended_interfaces(host):
    with sync_playwright() as playwright:
        http = playwright.request.new_context(base_url=host.url)
        try:
            health = http.get("/healthz")
            assert health.status == 200 and health.json() == {"status": "ok"}
            for path in ("/api/state", "/api/incidents/1", "/api/preview"):
                denied = http.get(path)
                assert denied.status == 403
                assert host.token not in denied.text() and "receipt_count" not in denied.text()
            assert http.post("/api/stop", data={}).status == 403
            for path in ("/portal/1", "/open/unissued", "/var/hosted.log", "/.env"):
                assert http.get(path).status == 404
            assert http.post("/portal/1/book", data={}).status == 404
            operator = {"X-Operator-Token": host.token}
            assert http.post("/api/events", data={}, headers={**operator, "Origin": "https://other.example.test"}).status == 403
            assert http.get("/api/state", headers={**operator, "Host": "other.example.test"}).status == 403
            assert host.api("/api/state")["incidents"] == []
        finally:
            http.dispose()


def test_operator_dialog_checks_private_links_on_the_current_desk(host):
    host.api("/api/stop", {})
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            foreign_requests = []
            mutations = []
            saved_at_check = []

            def observe_request(route):
                request = route.request
                target = urlsplit(request.url)
                if target.netloc != urlsplit(host.url).netloc:
                    foreign_requests.append(target.netloc)
                    route.abort()
                    return
                if request.method not in {"GET", "HEAD"}:
                    mutations.append(target.path)
                if target.path == "/api/state":
                    saved_at_check.append(page.evaluate("Boolean(sessionStorage.getItem('room-rescue-operator'))"))
                route.continue_()

            page.route("**/*", observe_request)
            page.goto(host.url + "/desk/")
            status = page.locator("#system-status")
            expect(status).to_have_text("Operator sign-in required")
            launch = page.get_by_role("banner").get_by_role("button", name=re.compile("^Operator sign in$", re.I))
            dialog = page.get_by_role("dialog", name=re.compile("sign in", re.I))
            field = dialog.get_by_label("Private operator link", exact=True)
            submit = dialog.get_by_role("button", name=re.compile("^Sign in$", re.I))
            error = dialog.get_by_role("alert")
            expect(dialog).to_be_hidden()
            launch.click()
            field.fill(host.url + "/desk/#operator=" + host.token)
            with page.expect_request(lambda req: urlsplit(req.url).path == "/about/") as help_request:
                dialog.get_by_role("link", name="How to sign in", exact=True).click()
            assert help_request.value.url == host.url + "/about/"
            assert "x-operator-token" not in help_request.value.headers
            assert page.url == host.url + "/#operator-access"
            expect(page.locator("#operator-access h2")).to_be_in_viewport()
            assert host.token not in page.content() and not saved_at_check
            page.get_by_role("link", name=re.compile("^Start AI agent$", re.I)).click()
            expect(field).to_be_focused()
            expect(field).to_have_value("")
            field.fill("https://other.example.test/desk/#operator=" + secrets.token_urlsafe(32))
            submit.click()
            expect(error).to_have_text(re.compile(r"\S"))
            field.fill(host.url + "/about/#operator=" + host.token)
            submit.click()
            expect(error).to_be_visible()
            assert not saved_at_check and not foreign_requests

            candidate = secrets.token_urlsafe(32)
            field.fill(host.url + "/desk/#operator=" + candidate)
            with page.expect_response(lambda response: response.url == host.url + "/api/state") as checked:
                submit.click()
            assert checked.value.status == 403 and checked.value.request.method == "HEAD"
            expect(error).to_have_text(re.compile(r"\S"))
            assert candidate not in error.inner_text()
            assert saved_at_check == [False]
            assert page.evaluate("sessionStorage.getItem('room-rescue-operator')") is None
            expect(status).to_have_text("Operator sign-in required")
            dialog.get_by_role("button", name=re.compile("^Cancel$", re.I)).click()
            expect(dialog).to_be_hidden()
            expect(launch).to_be_focused()

            launch.click()
            expect(field).to_have_value("")
            field.fill(host.url + "/desk/#operator=" + host.token)
            with page.expect_response(lambda response: response.url == host.url + "/api/state") as checked:
                submit.click()
            assert checked.value.status == 204 and saved_at_check[:2] == [False, False]
            expect(status).to_have_text("Agent stopped")
            expect(dialog).to_be_hidden()
            assert page.url == host.url + "/desk/"
            page.reload()
            expect(status).to_have_text("Agent stopped")
            assert not mutations and not foreign_requests
            state = host.api("/api/state")
            assert state["operator_stopped"] and state["incidents"] == []
        finally:
            browser.close()


def test_hosted_desk_books_verifies_and_preserves_stop_across_restart(host):
    event = host.api("/api/events", {"scenario": "normal", "event_name": "Studio workshop"})
    assert event["notice_url"] == host.url + f"/notices/{event['id']}"
    issued = host.api(f"/api/events/{event['id']}/delivery", {})
    assert issued["notice_url"] == event["notice_url"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            launch = page.get_by_role("banner").get_by_role("link", name=re.compile("^Start AI agent$", re.I))
            home = page.get_by_role("banner").get_by_role("link", name="Room Rescue home", exact=True)
            page.goto(host.url)
            launch.click()
            expect(page.locator("#system-status")).to_have_text("Operator sign-in required")
            dialog = page.get_by_role("dialog", name=re.compile("sign in", re.I))
            expect(dialog.get_by_label("Private operator link")).to_be_focused()
            page.keyboard.press("Escape")
            home.click()
            assert page.url == host.url + "/"
            page.evaluate("value => sessionStorage.setItem('room-rescue-operator', value)", secrets.token_urlsafe(32))
            launch.click()
            expect(dialog.get_by_label("Private operator link")).to_be_focused()
            assert page.evaluate("sessionStorage.getItem('room-rescue-operator')") is None
            page.keyboard.press("Escape")
            home.click()
            page.goto(host.url + "/desk/#operator=" + host.token)
            expect(page.locator("#system-status")).to_have_text("Agent armed")
            assert page.url == host.url + "/desk/"
            page.reload()
            expect(page.locator("#incident-title")).to_have_text("Studio workshop")
            delivered = page.request.post(
                issued["notice_url"], headers={"Authorization": "Bearer " + issued["delivery_token"]},
                data={"notice": "Facilities confirms Orchid Hall is closed today. The North Elevator is out of service."},
            )
            assert delivered.status == 202
            expect(page.locator("#verification-label")).to_have_text("Independently verified", timeout=30000)
            saved = host.api(f"/api/incidents/{event['id']}")
            assert saved["status"] == "confirmed" and saved["receipt"]["room_id"] == "CDR"
            steps = [row["step"] for row in saved["logs"]]
            assert steps.index("submit") < steps.index("booking.committed") < steps.index("verify")
            page.get_by_role("button", name="Stop agent").click()
            expect(page.locator("#system-status")).to_have_text("Agent stopped")
            host.stop()
            host.start()
            assert host.api("/api/state")["operator_stopped"]
            home.click()
            assert page.url == host.url + "/"
            launch.click()
            expect(page.locator("#system-status")).to_have_text("Agent stopped")
            expect(dialog).to_be_hidden()
            page.get_by_role("button", name="Re-arm agent").click()
            expect(page.locator("#system-status")).to_have_text("Agent armed")
            assert host.api("/api/state")["receipt_count"] == 1
        finally:
            browser.close()
