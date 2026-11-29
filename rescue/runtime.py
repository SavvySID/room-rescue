"""Own the local inference process so an operator stop can reap it."""

import asyncio
import os
import secrets
import socket
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import aiohttp

from .model import LOCAL_MODEL

SERVER_BINARY = "llama-server.exe" if os.name == "nt" else "llama-server"
_MODEL_ENV = (
    "PATH", "SystemRoot", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "ProgramData",
    "HOME", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
)


@contextmanager
def windows_model_credentials(key):
    import _winapi
    import ctypes
    import msvcrt
    from ctypes import wintypes

    system = ctypes.WinDLL("kernel32", use_last_error=True)
    address = r"\\.\pipe\room-rescue-" + secrets.token_hex(24)
    # Outbound, first instance, local clients only; the OS handle is noninheritable.
    raw = _winapi.CreateNamedPipe(address, 0x2 | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE, 0x8,
                                  1, 4096, 0, 0, _winapi.NULL)
    try:
        fd = msvcrt.open_osfhandle(raw, os.O_BINARY | os.O_WRONLY | os.O_NOINHERIT)
    except OSError:
        _winapi.CloseHandle(raw)
        raise
    with os.fdopen(fd, "wb", buffering=0) as writer, tempfile.TemporaryDirectory() as private:
        marker = Path(private) / "delivered"

        def confirm_consumed(duplicate):
            # A separate handle keeps cancellation from racing a blocking kernel flush.
            with duplicate:
                handle = wintypes.HANDLE(msvcrt.get_osfhandle(duplicate.fileno()))
                if not system.FlushFileBuffers(handle):
                    raise ctypes.WinError(ctypes.get_last_error())

        async def deliver(process):
            peer = wintypes.ULONG()
            while not system.GetNamedPipeClientProcessId(wintypes.HANDLE(raw), ctypes.byref(peer)):
                if ctypes.get_last_error() not in (233, 536, 1168) or process.poll() is not None:
                    raise RuntimeError("Model failed to connect to its credential pipe.")
                await asyncio.sleep(0.01)
            if peer.value != process.pid:
                raise RuntimeError("Unexpected client on the model credential pipe.")
            payload = (key + "\n").encode("ascii")
            if writer.write(payload) != len(payload):
                raise RuntimeError("Model credential handoff was incomplete.")
            await asyncio.to_thread(confirm_consumed, os.fdopen(os.dup(fd), "wb", buffering=0))
            # b12845 accepts an empty key file. Require a second file which only
            # exists after this particular child has consumed all credential bytes.
            marker.touch(exist_ok=False)
            writer.close()

        yield ["--api-key-file", address, "--api-key-file", str(marker)], subprocess.DEVNULL, deliver


@contextmanager
def model_credentials(key):
    if os.name == "nt":
        with windows_model_credentials(key) as source:
            yield source
        return
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as reader:
        with os.fdopen(write_fd, "wb") as writer:
            writer.write((key + "\n").encode("ascii"))
        yield ["--api-key-file", "/dev/stdin"], reader, None


class OwnedModel:
    """Launch from a verified native runtime cache. All methods share one event loop."""

    def __init__(self, model_dir):
        self.directory = Path(model_dir).resolve()
        self.port = self.api_key = None
        self._process = self._startup = self._shutdown = None

    @property
    def pid(self):
        return self._process.pid if self._process and self._process.poll() is None else None

    async def start(self):
        if self._shutdown is not None:
            raise RuntimeError("Owned model is stopping.")
        process = self._process
        try:
            with ExitStack() as startup_resources:
                if self.pid is None:
                    process = self._launch(startup_resources)
                return await asyncio.shield(self._startup)
        except BaseException:
            if process is not None and self._process is process:
                await self.stop()
            raise

    def _launch(self, startup_resources):
        executable = self.directory / "b12845" / SERVER_BINARY
        weights = self.directory / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
        if not executable.is_file() or not weights.is_file():
            raise RuntimeError("Owned model cache is incomplete. Follow the model setup for your OS in the README.")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        key = secrets.token_urlsafe(32)
        tag = secrets.token_hex(16)
        auth_args, stdin, deliver = startup_resources.enter_context(model_credentials(key))
        # A per-launch tag identifies the child if the chosen port is claimed before bind.
        process = subprocess.Popen(
            [str(executable), "-m", str(weights), "--alias", LOCAL_MODEL, "--tags", tag,
             "--host", "127.0.0.1", "--port", str(port), "-c", "4096", "-np", "1",
             "-ngl", "99" if os.name == "nt" else "0", *auth_args,
             "--offline", "--no-agent", "--no-ui", "--cors-origins", f"http://127.0.0.1:{port}"],
            cwd=executable.parent, stdin=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={name: os.environ[name] for name in _MODEL_ENV if name in os.environ},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.port = self.api_key = None
        self._process = process
        self._startup = asyncio.create_task(self._ready(process, port, key, tag, deliver))
        return process

    async def _ready(self, process, port, key, tag, deliver=None):
        url = f"http://127.0.0.1:{port}"
        async with asyncio.timeout(60), aiohttp.ClientSession(
            headers={"Authorization": "Bearer " + key}, trust_env=False,
            timeout=aiohttp.ClientTimeout(total=1),
        ) as client:
            if deliver is not None:
                await deliver(process)
            while process.poll() is None:
                try:
                    async with client.get(url + "/health", allow_redirects=False) as health:
                        ready = health.status == 200 and (await health.json()).get("status") == "ok"
                    if ready:
                        async with client.get(url + "/v1/models", allow_redirects=False) as response:
                            models = (await response.json()).get("data", []) if response.status == 200 else []
                        if not any(m.get("id") == LOCAL_MODEL and tag in m.get("tags", []) for m in models):
                            raise RuntimeError("Endpoint identity differs from the owned inference process.")
                        if process.poll() is None:
                            self.port, self.api_key = port, key
                            return port
                except (aiohttp.ClientConnectionError, TimeoutError):
                    pass
                await asyncio.sleep(0.1)
        raise RuntimeError(f"Owned inference process exited with status {process.returncode}.")

    async def stop(self):
        process = self._process
        if process is None:
            return
        if self._shutdown is None:
            self.port = self.api_key = None
            if not self._startup.done():
                self._startup.cancel()
            if process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            self._shutdown = asyncio.create_task(self._reap(process))
        await asyncio.shield(self._shutdown)

    async def _reap(self, process):
        try:
            await asyncio.to_thread(process.wait, timeout=8)
        finally:
            if process.poll() is not None:
                self._process = self._startup = None
            self._shutdown = None
