"""Only synthetic profiles, temporary DPAPI files and a loopback model."""

import json
import asyncio
import os
import sys
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from freefall import win_assistant, win_ccswitch, win_profiles, win_vault, win_voice
from freefall.win_profiles import Profile, Settings, probe
from freefall.providers import Message, ProviderError, get_provider

FIXTURE = "synthetic-test-only"
URL = "https://example.org/v1"
BASE = Profile("模拟", "responses", URL, "demo-model", FIXTURE)
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://example.com",
        "https://user@my.example",
        "https://my.example:0",
        "https://example.org/path?key=x",
        "https://example.org/#bad",
        "https://host\\test",
        "https://host/../v1",
        "https://host/%2e%2e",
        "https://host/v1/responses",
        "https://host/v1/chat/completions",
        "https://host name",
        "http://localhost.faked.test",
    ],
)
def test_url_binding_cannot_be_overridden(url, monkeypatch):
    monkeypatch.setenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", "1")
    with pytest.raises(ValueError) as error:
        replace(BASE, url=url).config()
    assert FIXTURE not in str(error.value)


@pytest.mark.parametrize(
    "change",
    [
        dict(key=""),
        dict(name=""),
        dict(key="token with whitespace"),
        dict(model="a\nb"),
        dict(provider="openai"),
        dict(provider="openrouter"),
        dict(provider="unsupported"),
        dict(key="sess-abc"),
        dict(name=FIXTURE),
        dict(key="eyJfixture"),
        dict(reference="x"),
    ],
)
def test_incomplete_and_unsafe_profiles(change):
    with pytest.raises(ValueError):
        replace(BASE, **change).config()


@pytest.mark.parametrize("kind", list(win_profiles.SERVICES))
def test_route_survives_background_copy(kind, monkeypatch):
    p = replace(BASE, provider=kind, url=win_profiles.OFFICIAL.get(kind, URL))
    monkeypatch.setenv("OPENAI_API_KEY", "wrong")
    monkeypatch.setenv("FREEFALL_OPENAI_BASE_URL", "https://other.example")
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://other.example")
    cfg = win_assistant.configuration(p, threading.Event(), pytest.fail)
    assert win_voice.route(p) == (p.url, p.model)
    vendor = win_profiles.VENDORS[kind]
    for item in [cfg, replace(cfg, drive_allowed=False)]:
        assert item.api_key(vendor) == FIXTURE
        assert item.base_url(vendor) == p.url
        assert FIXTURE not in repr(item) + str(item.public_dict()) + repr(p)
        with pytest.raises(ValueError):
            item.api_key("anthropic")
        with pytest.raises(ValueError):
            item.base_url("different")
    assert os.environ["OPENAI_API_KEY"] == "wrong"


@WINDOWS
def test_restart_select_update_remove_and_deduplicate(tmp_path):
    file = tmp_path / "user.bin"
    a = Settings.load(path=file)
    assert not a.initialized
    b = a.add(BASE).add(replace(BASE, key="updated")).add(replace(BASE, name="next"))
    assert len(b.profiles) == 2
    b.select(0).save(path=file)
    assert b"updated" not in file.read_bytes()
    c = Settings.load(path=file)
    assert c.current.secret() == "updated"
    assert c.remove(0).current is None
    assert c.select(1).remove(0).current.name == "next"
    assert c.select(-1).current is None
    assert len(c.add(replace(BASE, name="other")).profiles) == 3
    with pytest.raises(ValueError):
        c.select(3)
    with pytest.raises(ValueError):
        c.remove(-1)


@WINDOWS
def test_no_imported_key_in_decrypted_preferences(tmp_path, monkeypatch):
    candidate = win_ccswitch.Candidate("one", "测试", "responses", URL, "test")
    resolve = Mock(return_value=FIXTURE)
    monkeypatch.setattr(win_ccswitch, "resolve", resolve)
    p = Profile.imported(candidate, tmp_path / "cc-switch.db")
    prefs = tmp_path / "user.bin"
    Settings().add(p).save(path=prefs)
    assert FIXTURE not in json.dumps(win_vault.load(path=prefs))
    assert not resolve.called
    assert Settings.load(path=prefs).current.secret() == FIXTURE
    resolve.side_effect = ValueError("已变化")
    with pytest.raises(ValueError, match="已变化"):
        win_voice.route(p)


@pytest.mark.parametrize(
    "value",
    [
        {"version": 1, "profiles": [], "active": 0},
        {"version": 4},
        {"version": 1, "profiles": [{"name": FIXTURE}], "active": 0},
    ],
)
def test_invalid_envelope_is_not_replaced(value, monkeypatch):
    monkeypatch.setattr(win_vault, "load", lambda **kw: value)
    with pytest.raises(ValueError) as error:
        Settings.load()
    assert FIXTURE not in str(error.value)


@pytest.fixture
def loopback():
    calls = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body, self.headers["Authorization"]))
            if body["model"] == "reject":
                self.send_error(401, FIXTURE)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            reply = "HJ-7924 PDF" if "image_url" in json.dumps(body) else "OK"
            if self.path.endswith("/responses"):
                packet = {"type": "response.output_text.delta", "delta": reply}
            else:
                packet = {"choices": [{"delta": {"content": reply}}]}
            self.wfile.write(("data: " + json.dumps(packet) + "\n\ndata: [DONE]\n\n").encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield replace(BASE, url=f"http://127.0.0.1:{server.server_port}/v1"), calls
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize(("provider", "suffix"), [("responses", "/responses"), ("compatible", "/chat/completions")])
def test_text_and_vision_use_real_adapters(loopback, provider, suffix):
    profile, calls = loopback
    profile = replace(profile, provider=provider)
    assert "成功" in probe(profile, threading.Event())
    assert "通过" in probe(profile, threading.Event(), vision=True)
    assert len(calls) == 2
    for path, body, authentication in calls:
        assert path == "/v1" + suffix and authentication == "Bearer " + FIXTURE
        assert body["model"] == BASE.model and body["stream"] and not body.get("store")
    assert "image_url" not in json.dumps(calls[0][1])
    assert "image_url" in json.dumps(calls[1][1])


def test_probe_redacts_server_reply_and_precancel(loopback):
    profile, calls = loopback
    cancel = threading.Event()
    with pytest.raises(ValueError, match="认证") as error:
        probe(replace(profile, model="reject"), cancel)
    assert FIXTURE not in str(error.value)
    cancel.set()
    with pytest.raises(InterruptedError):
        probe(profile, cancel)
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["responses", "compatible"])
def test_adapter_redacts_nonstandard_profile_key_on_error(loopback, kind):
    cfg = replace(loopback[0], provider=kind, model="reject").config()
    model = get_provider(cfg.provider, cfg)

    async def query():
        try:
            async for _ in model.stream([Message("user", "check")]):
                pytest.fail("error response cannot be text")
        finally:
            await win_profiles.aclose_all()

    with pytest.raises(ProviderError, match="401") as error:
        asyncio.run(query())
    assert FIXTURE not in str(error.value)
