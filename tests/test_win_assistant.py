"""Exercise the Windows controller without a screen, microphone, model or network."""

import asyncio
import json
import threading
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock

import pytest
import httpx
from PIL import Image

from freefall import win_assistant as assistant
from freefall.config import Config
from freefall.win_local import LocalConfig, LocalServer


@pytest.fixture
def stop():
    return threading.Event()


def test_local_model_cannot_follow_a_cloud_override(monkeypatch):
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://gateway.example.com/v1")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "external-test")
    cfg = LocalConfig(endpoint="http://127.0.0.1:9000/v1", local_key="ephemeral-test")
    for candidate in [cfg, replace(cfg, app_notes=False)]:
        assert candidate.base_url("openai-compatible") == cfg.endpoint
        assert candidate.api_key("openai-compatible") == "ephemeral-test"
        assert candidate.api_key("openrouter") is None
        assert "ephemeral-test" not in repr(candidate) + str(candidate.public_dict())


@pytest.mark.parametrize("vendor", ["openai", "openrouter"])
def test_official_model_wont_send_to_another_host(monkeypatch, stop, vendor):
    monkeypatch.setenv(vendor.upper() + "_API_KEY", "test-value")
    monkeypatch.setenv(f"FREEFALL_{vendor.upper()}_MODEL", "vision")
    monkeypatch.setenv(f"FREEFALL_{vendor.upper()}_BASE_URL", "https://other.example.com")
    with pytest.raises(ValueError, match="地址"):
        assistant.configuration(vendor, stop, print)


def test_custom_endpoint(monkeypatch, stop):
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_MODEL", "vision:model-1")
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://gateway.example.com/v1")
    cfg = assistant.configuration("compatible", stop, print)
    assert cfg.provider == "openai-compatible:vision:model-1"
    assert cfg.decider == "local" and not cfg.log_sessions and not cfg.drive_allowed


@pytest.fixture
def responses(monkeypatch):
    monkeypatch.setenv("FREEFALL_RESPONSES_MODEL", "test-vision")
    monkeypatch.setenv("FREEFALL_RESPONSES_BASE_URL", "https://gateway.example.com/v1/")
    monkeypatch.setenv("FREEFALL_RESPONSES_API_KEY", "gateway-test-value")
    monkeypatch.setenv("OPENAI_API_KEY", "official-test-value")
    monkeypatch.setenv("FREEFALL_OPENAI_BASE_URL", "https://other.example.com")


def test_custom_responses_only_uses_its_own_credentials(responses, monkeypatch, stop):
    cfg = assistant.configuration("responses", stop, print)
    assert cfg.provider == "openai:test-vision"
    assert not cfg.log_sessions and not cfg.drive_allowed and cfg.decider == "local"
    for candidate in (cfg, replace(cfg, confirmations=True)):
        assert "gateway-test-value" not in repr(candidate) + str(candidate.public_dict())
        assert candidate.base_url("openai") == "https://gateway.example.com/v1"
        assert candidate.api_key("openai") == "gateway-test-value"
    monkeypatch.delenv("FREEFALL_RESPONSES_API_KEY")
    with pytest.raises(ValueError, match="FREEFALL_RESPONSES_API_KEY"):
        assistant.get_provider(cfg.provider, cfg)
    with pytest.raises(ValueError, match="FREEFALL_RESPONSES_API_KEY"):
        assistant.configuration("responses", stop, print)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://example.org",
        "https://user:secret@example.org",
        "https://example.org?key=secret",
        "https://example.org/v1/responses",
        "https://example.org/#secret",
        "https://example.org:bad",
        "https://a\\b",
    ],
)
def test_responses_rejects_bad_destination(responses, monkeypatch, stop, url):
    monkeypatch.setenv("FREEFALL_RESPONSES_BASE_URL", url)
    with pytest.raises(ValueError, match="FREEFALL_RESPONSES_BASE_URL") as exc:
        assistant.configuration("responses", stop, print)
    assert "secret" not in str(exc.value)


def test_responses_stream_uses_visual_input(responses, monkeypatch, stop):
    def handle(request):
        assert str(request.url) == "https://gateway.example.com/v1/responses"
        assert request.headers["authorization"] == "Bearer gateway-test-value"
        data = json.loads(request.content)
        assert data["stream"] and data["store"] is False and data["model"] == "test-vision"
        assert data["input"][-1]["content"][-1]["type"] == "input_image"
        assert b"gateway-test-value" not in request.content
        delta = {"type": "response.output_text.delta", "delta": '{"answer":"ok","points":[]}'}
        return httpx.Response(200, text=f"data: {json.dumps(delta)}\n\ndata: [DONE]\n\n")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)
    assert assistant.analyze(Image.new("RGB", (10, 10)), "test", "responses", stop, print) == ("ok", [])


def test_local_missing_engine_and_cancel(stop, tmp_path):
    service = LocalServer(tmp_path)
    with pytest.raises(FileNotFoundError):
        service.config(stop, print)
    stop.set()
    with pytest.raises(InterruptedError):
        service.config(stop, print)
    service.close()


def test_local_reuses_process_and_stops_it(stop, monkeypatch):
    service = LocalServer()
    proc = Mock()
    proc.poll.return_value = None
    calls = []

    def start(cancel, progress, gpu):
        calls.append(gpu)
        if gpu:
            return False
        service._child = proc
        return True

    monkeypatch.setattr(service, "_start", start)
    service.config(stop, print)
    service.config(stop, print)
    service.close()
    service.close()
    assert calls == [True, False]
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once()


def test_rgb_file_preview_and_exif_rotation(tmp_path, stop):
    path = tmp_path / "image.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (400, 200)).save(path, exif=exif)
    img = assistant.preview("image", str(path), stop, print)
    assert img.size == (200, 400)
    path.write_bytes(b"not an image")
    with pytest.raises(ValueError, match="读取图片"):
        assistant.preview("image", str(path), stop, print)
    with pytest.raises(ValueError):
        assistant.preview("desktop", "", stop, print)


def test_parse_points_drops_invalid_coordinates():
    markers = [
        dict(x=0, y=1000, label="bottom"),
        dict(x=True, y=400, label="boolean"),
        dict(x=500, y=500, label="middle"),
        dict(x=1001, y=10, label="out"),
        dict(x=40, y=0, label=" "),
    ]
    text = json.dumps({"answer": "ok", "points": markers})
    assert assistant._parse(text, (501, 301)) == ("ok", [(0, 300, "bottom"), (250, 150, "middle")])


@pytest.mark.parametrize("text", ["", "[]", "null", "{}", '{"answer":', '{"answer":"  "}'])
def test_invalid_responses_rejected(text):
    with pytest.raises(ValueError):
        assistant._parse(text, (800, 600))


def test_only_pixels_sent_to_the_model(monkeypatch, stop):
    im = Image.new("RGB", (2400, 1200))
    im.info.update(freefall_instance="123:456", comment=b"local note")

    async def stream(messages, *, images, **kwargs):
        assert len(images) == 1
        assert b"local note" not in images[0].jpeg
        assert "123:456" not in str(messages)
        with Image.open(BytesIO(images[0].jpeg)) as image:
            assert image.size == (1440, 720)
        yield '{"answer":"'
        yield 'ok","points":[]}'

    monkeypatch.setattr(assistant, "get_provider", lambda *a: Mock(stream=stream))
    monkeypatch.setattr(assistant, "configuration", lambda *a: Config())
    assert assistant.analyze(im, "check", "local", stop, print) == ("ok", [])
    assert im.info["freefall_instance"] == "123:456"


def test_cancel_interrupts_pending_stream(monkeypatch, stop):
    closed = threading.Event()

    async def stream(*args, **kwargs):
        try:
            stop.set()
            await asyncio.sleep(60)
            yield "late"
        finally:
            closed.set()

    monkeypatch.setattr(assistant, "get_provider", lambda *a: Mock(stream=stream))
    with pytest.raises(InterruptedError):
        asyncio.run(assistant._inference(Config(), Image.new("RGB", (100, 100)), "ask", stop, print))
    assert closed.is_set()
