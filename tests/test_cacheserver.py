import json
import os
import subprocess
import sys
import urllib.request

import pytest

from robotpy_installer.cacheserver import CacheServer
from robotpy_installer.installer import RobotpyInstaller
from robotpy_installer.sshcontroller import LocalController
from test_offline_format import wheel


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    cache = CacheServer(LocalController(), tmp_path / "cache")
    cache.start()
    try:
        yield cache
    finally:
        cache.close()


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-8"])
def test_pip_reads_mapped_requirements(tmp_path, server, encoding, monkeypatch):
    # Windows PowerShell redirects pip freeze to BOM-marked UTF-16 with CRLF.
    text = "# café\r\nfirst==1.0\r\nsecond==2.0\r\n"
    if encoding != "utf-8":
        text = "\ufeff" + text
    data = text.encode(encoding)
    req = tmp_path / "requirements.txt"
    req.write_bytes(data)
    for name, version in [("first", "1.0"), ("second", "2.0")]:
        (tmp_path / f"{name}-{version}-py3-none-any.whl").write_bytes(
            wheel(name, version)
        )

    installer = RobotpyInstaller(cache_root=server.cache_root)
    args = []
    installer._extend_pip_args(
        args,
        server,
        force_reinstall=False,
        ignore_installed=True,
        no_deps=True,
        pre=False,
        requirements=[req],
    )
    assert args[-2:] == [
        "-r",
        f"http://localhost:{server.port}/requirements/{req.name}",
    ]

    with urllib.request.urlopen(args[-1], timeout=5) as response:
        assert response.read() == data

    report = tmp_path / "report.json"
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "--isolated",
            "install",
            "--dry-run",
            "--no-index",
            "--find-links",
            str(tmp_path),
            "--report",
            str(report),
            *args,
        ],
        check=True,
        timeout=30,
    )
    packages = json.loads(report.read_text(encoding="utf-8"))["install"]
    assert {p["metadata"]["name"]: p["metadata"]["version"] for p in packages} == {
        "first": "1.0",
        "second": "2.0",
    }
    assert req.read_bytes() == data


@pytest.mark.parametrize("data", [b"example==1.0\n", b"", b"\xff\xfe\x00\x00"])
def test_other_requirements(tmp_path, server, data):
    file = tmp_path / "requirements.txt"
    file.write_bytes(data)
    server.add_mapping("/requirements/requirements.txt", str(file))
    with urllib.request.urlopen(
        f"http://localhost:{server.port}/requirements/requirements.txt", timeout=5
    ) as response:
        assert response.headers["Content-Type"] == "text/plain"
        assert response.read() == data


def test_binary_mapping(tmp_path, server):
    file = tmp_path / "example.whl"
    file.write_bytes(b"\xff\xfe\x00\x01")
    server.add_mapping("/extra/example.whl", str(file))
    with urllib.request.urlopen(
        f"http://localhost:{server.port}/extra/example.whl", timeout=5
    ) as response:
        assert response.headers.get_content_charset() is None
        assert response.read() == file.read_bytes()
