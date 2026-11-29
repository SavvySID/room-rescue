"""Exercise the native installer offline, without downloading model weights."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux provisioning script")
INSTALLER = Path(__file__).resolve().parents[1] / "tools" / "prepare-model-linux.sh"


@pytest.fixture
def provision(tmp_path):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    uname = binaries / "uname"
    uname.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_CPU"\n')
    uname.chmod(0o755)
    curl = binaries / "curl"
    curl.write_text('#!/bin/sh\necho "Unexpected network access" >&2\nexit 1\n')
    curl.chmod(0o755)

    def run(cpu, cache):
        env = {**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}", "TEST_CPU": cpu}
        return subprocess.run(["sh", INSTALLER, cache], env=env, capture_output=True, text=True)

    return run


@pytest.mark.parametrize(("cpu", "asset"), [("x86_64", "x64"), ("aarch64", "arm64")])
def test_native_archive_must_pass_its_checksum(tmp_path, provision, cpu, asset):
    archive = tmp_path / f"llama-b12845-bin-ubuntu-{asset}.tar.gz"
    archive.write_bytes(b"damaged download")
    result = provision(cpu, tmp_path)
    assert result.returncode != 0
    assert f"{archive.name}: FAILED" in result.stdout
    assert "Unexpected network access" not in result.stderr
    assert not (tmp_path / "b12845" / "llama-server").exists()


def test_moving_an_x64_cache_to_arm_preserves_the_existing_runtime(tmp_path, provision):
    server = tmp_path / "b12845" / "llama-server"
    server.parent.mkdir()
    elf_header = b"\x7fELF" + bytes(14) + (62).to_bytes(2, "little")
    server.write_bytes(elf_header)
    result = provision("aarch64", tmp_path)
    assert result.returncode != 0
    assert "another CPU" in result.stderr
    assert server.read_bytes() == elf_header


def test_unsupported_cpu_leaves_cache_untouched(tmp_path, provision):
    cache = tmp_path / "new-cache"
    result = provision("s390x", cache)
    assert result.returncode != 0
    assert "Unsupported Linux CPU architecture" in result.stderr
    assert not cache.exists()
