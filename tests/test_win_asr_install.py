"""Offline tests for local speech model installation. No external downloads or devices."""

import hashlib
import sys
import threading

import httpx
import pytest

from freefall import win_asr_install as installer


def _sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def weights(tmp_path, monkeypatch):
    root = tmp_path / "语音"
    files = {"tokens.txt": b"abc", "model.int8.onnx": b"0123456789"}
    monkeypatch.setattr(installer, "DIRECTORY", root)
    monkeypatch.setattr(installer, "_FILES", {name: (len(raw), _sha(raw)) for name, raw in files.items()})
    monkeypatch.setattr(installer, "_SOURCES", ("https://primary.example", "https://second.example"))
    monkeypatch.setattr(installer, "_CHUNK", 4)
    monkeypatch.setattr(installer.importlib.util, "find_spec", lambda name: True)
    return files


def _mock(monkeypatch, handler):
    client = httpx.Client
    monkeypatch.setattr(installer.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


def _serve(req, files):
    content = files[req.url.path.split("/")[-1]]
    if "range" not in req.headers:
        return httpx.Response(200, content=content)
    start, last = map(int, req.headers["range"].removeprefix("bytes=").split("-"))
    return httpx.Response(
        206,
        headers={"Content-Range": f"bytes {start}-{last}/{len(content)}"},
        content=content[start : last + 1],
    )


def test_install_pinned_ranges_cache_and_repair(weights, monkeypatch):
    requests = []
    messages = []

    def handler(req):
        assert req.url.scheme == "https"
        assert installer._REVISION in req.url.path
        requests.append((req.url.host, req.headers.get("range")))
        if req.url.host == "primary.example":
            raise httpx.ConnectTimeout("offline")
        return _serve(req, weights)

    _mock(monkeypatch, handler)
    assert not installer.available()
    installer.install(progress=messages.append)
    assert installer.available()
    assert requests[0] == ("primary.example", None)
    assert requests[1] == ("second.example", None)
    assert sorted(r for _, r in requests[2:]) == ["bytes=0-3", "bytes=4-7", "bytes=8-9"]
    assert any("100%" in m for m in messages)
    for name, raw in weights.items():
        assert (installer.DIRECTORY / name).read_bytes() == raw
    requests.clear()
    installer.install()
    assert not requests
    (installer.DIRECTORY / "model.int8.onnx").write_bytes(b"corrupt")
    assert not installer.available()
    installer.install()
    assert installer.available()
    assert all(r for _, r in requests)
    monkeypatch.setattr(installer.importlib.util, "find_spec", lambda name: None)
    assert not installer.available()


@pytest.mark.parametrize("fault", ["hash", "range", "too-long", "short", "downgrade", "loop", "timeout", "status"])
def test_bad_response_never_replaces_existing_model(weights, monkeypatch, fault):
    installer.DIRECTORY.mkdir()
    dest = installer.DIRECTORY / "model.int8.onnx"
    dest.write_bytes(b"original")

    def handler(req):
        assert req.url.scheme == "https"
        if req.url.path.endswith("tokens.txt"):
            return _serve(req, weights)
        if fault == "downgrade":
            return httpx.Response(302, headers={"Location": "http://blocked.example/weight"})
        if fault == "loop":
            return httpx.Response(302, headers={"Location": str(req.url)})
        if fault == "status":
            return httpx.Response(403)
        if fault == "range":
            return httpx.Response(200, content=weights[dest.name])
        if fault == "timeout":
            if req.headers["range"] == "bytes=0-3":
                return _serve(req, weights)
            raise httpx.ReadTimeout("timeout")
        if fault == "hash":
            return _serve(req, {dest.name: b"x" * 10})
        return httpx.Response(
            206,
            content=b"x" * (3 if fault == "short" else 5),
            headers={"Content-Range": "bytes 0-3/10"},
        )

    _mock(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="下载或校验失败"):
        installer.install()
    assert dest.read_bytes() == b"original"
    assert {p.name for p in installer.DIRECTORY.iterdir()} == set(weights)
    assert not installer.available()


def test_pre_cancelled_or_mid_download(weights, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        installer.install(cancel=cancel)
    assert not installer.DIRECTORY.exists()
    cancel.clear()

    def handler(req):
        if req.headers.get("range") == "bytes=4-7":
            cancel.set()
        return _serve(req, weights)

    _mock(monkeypatch, handler)
    with pytest.raises(InterruptedError):
        installer.install(cancel=cancel)
    assert {p.name for p in installer.DIRECTORY.iterdir()} == {"tokens.txt"}


def test_cli_check_never_downloads_and_redirect_keeps_range(weights, monkeypatch):
    requests = []

    def handler(req):
        requests.append(req.url.host)
        if req.url.host == "primary.example":
            return httpx.Response(302, headers={"Location": "https://cdn.example" + req.url.path})
        return _serve(req, weights)

    _mock(monkeypatch, handler)
    monkeypatch.setattr(sys, "argv", ["setup", "--check"])
    with pytest.raises(SystemExit, match="未安装完整"):
        installer.main()
    assert not requests
    monkeypatch.setattr(sys, "argv", ["setup"])
    installer.main()
    assert "cdn.example" in requests
    requests.clear()
    monkeypatch.setattr(sys, "argv", ["setup", "--check"])
    installer.main()
    assert not requests
