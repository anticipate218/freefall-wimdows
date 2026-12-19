"""Headless Windows panel tests. Inputs are synthetic, workers are fakes."""

import gc
import threading
import time

import pytest
from PIL import Image

from freefall import win_panel as panel


@pytest.mark.parametrize(
    "source, canvas, size, start, end",
    [
        ((1920, 1080), (824, 624), (800, 450), (12, 87), (811, 536)),
        ((100, 200), (300, 400), (100, 200), (100, 100), (199, 299)),
        ((1, 1111), (1, 1), (1, 1), (0, 0), (0, 0)),
        ((51, 100), (125, 124), (51, 100), (37, 12), (87, 111)),
    ],
)
def test_preview_letterboxes_and_maps_pixel_centres(source, canvas, size, start, end):
    view = panel._Preview.fit(source, canvas)
    assert view.size == size
    assert view.point(0, 0) == start
    assert view.point(source[0] - 1, source[1] - 1) == end
    assert view.point(-1, 0) is None
    assert view.point(0, -1) is None
    assert view.point(source[0], 0) is None
    assert view.point(0, source[1]) is None


def test_job_isolated_from_ui_and_other_workers():
    ui = threading.current_thread()

    def work(cancel, progress):
        assert threading.current_thread() is not ui
        progress("first")
        assert cancel.wait(timeout=5)
        return "late"

    first = panel._Job(work)
    assert first.events.get(timeout=5) == ("progress", "first")
    other = panel._Job(lambda cancel, progress: "fresh")
    first.cancel.set()
    assert other.events.get(timeout=5) == ("result", "fresh")
    assert first.events.get(timeout=5) == ("result", "late")
    assert not other.cancel.is_set()


class Fake:
    PROVIDERS = {"local": "本地模型", "openrouter": "OpenRouter", "responses": "自定义 · Responses API"}

    def responses_destination(self):
        return "https://gateway.example.com/v1", "test-vision"

    def __init__(self):
        self.calls = []

    def preview(self, source, target, cancel, progress):
        self.calls.append(("preview", source, target))
        image = Image.new("RGB", (300, 197), "white")
        if source == "app":
            image.info["freefall_instance"] = "4242:1"
        return image

    def analyze(self, image, prompt, provider, cancel, progress):
        self.calls.append(("analyze", image, prompt, provider))
        progress("processing")
        return "回答", [(99, 96, "确定")]

    def background(self, target, prompt, provider, cancel, progress, *, instance):
        assert instance == "4242:1"
        self.calls.append(("background", target, prompt, provider))
        return "执行完毕"

    def transcribe(self, cancel, progress):
        self.calls.append(("transcribe",))
        return "你好"


def settle(app):
    until = time.monotonic() + 5
    while app.job is not None:
        app.root.update()
        if time.monotonic() > until:
            pytest.fail("panel did not return to idle")
        time.sleep(0.005)
    app.root.update()


@pytest.fixture(scope="module")
def hidden_root():
    gc.collect()
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if "display" in str(exc).lower():
            pytest.skip(f"Tk display unavailable: {exc}")
        raise
    root.withdraw()
    yield root
    root.destroy()
    gc.collect()


@pytest.fixture
def app(monkeypatch, hidden_root):
    gc.collect()
    import tkinter as tk
    from tkinter import messagebox

    # No system dialogs or desktop input, even when a guard regresses.
    monkeypatch.setattr(messagebox, "askokcancel", lambda *a, **kw: pytest.fail("unexpected confirmation"))
    root = tk.Toplevel(hidden_root)
    root.withdraw()
    errors = []
    monkeypatch.setattr("freefall.redact.configured_secrets", lambda: [])
    monkeypatch.setattr("freefall.redact.proxy_passwords", lambda: [])
    monkeypatch.setattr(hidden_root, "report_callback_exception", lambda kind, exc, trace: errors.append(exc))
    try:
        app = panel.Panel(root, Fake())
        settle(app)
        assert root.state() == "withdrawn"
        yield app
    finally:
        if root.winfo_exists():
            root.destroy()
        assert not errors


def target_app(app):
    app.source.current(2)
    app._source_changed()
    app.application.set("fixture")
    app.preview()
    settle(app)
    app.start()
    settle(app)


def test_confirmation_requires_a_bound_preview(app):
    target_app(app)
    app.viewer.image.info.clear()
    app.execute()
    assert app.job is None
    assert app.viewer.image is None
    assert app.backend.calls[-1][0] == "analyze"


def test_sample_is_local_and_never_enables_actions(app):
    assert app.backend.calls == [("preview", "sample", "")]
    assert app.viewer.image.size == (300, 197)
    initial = app.viewer.photo
    app.start()
    settle(app)
    assert app.viewer.photo is initial
    assert app.viewer.points == [(99, 96, "确定")]
    assert "确定" in app.reply.get("1.0", "end")
    assert app.act.instate(["disabled"])
    app.execute()
    assert [c[0] for c in app.backend.calls] == ["preview", "analyze"]


def test_file_picker_cancellation_and_cloud_consent(app, monkeypatch):
    app.source.current(1)
    app._source_changed()
    monkeypatch.setattr("tkinter.filedialog.askopenfilename", lambda **kw: "")
    app.preview()
    assert app.viewer.image is None
    monkeypatch.setattr("tkinter.filedialog.askopenfilename", lambda **kw: "D:/合成.png")
    app.preview()
    settle(app)
    assert app.backend.calls[-1] == ("preview", "image", "D:/合成.png")
    app.provider.current(1)
    app._provider_changed()
    monkeypatch.setattr("tkinter.messagebox.askokcancel", lambda *a, **kw: False)
    app.start()
    assert app.job is None
    assert len(app.backend.calls) == 2
    monkeypatch.setattr("tkinter.messagebox.askokcancel", lambda *a, **kw: kw["default"] == "cancel")
    app.start()
    settle(app)
    assert app.backend.calls[-1][-1] == "openrouter"
    assert app.act.instate(["disabled"])


def test_responses_consent_shows_model_and_host_and_expires_on_url_change(app, monkeypatch):
    app.provider.current(2)
    app._provider_changed()

    def confirm(title, text, **kw):
        assert "test-vision" in text and "gateway.example.com" in text and kw["default"] == "cancel"
        return True

    monkeypatch.setattr("tkinter.messagebox.askokcancel", confirm)
    target_app(app)
    assert app.backend.calls[-1][-1] == "responses"
    monkeypatch.setattr(app.backend, "responses_destination", lambda: ("https://gateway.example.com/v2", "test-vision"))
    app.execute()
    assert app.job is None and app.backend.calls[-1][0] == "analyze"


def test_application_requires_target_analysis_and_fresh_consent(app, monkeypatch):
    app.source.current(2)
    app._source_changed()
    app.preview()
    assert app.job is None
    target_app(app)
    assert app.act.instate(["!disabled"])
    monkeypatch.setattr("tkinter.messagebox.askokcancel", lambda *a, **kw: False)
    app.execute()
    assert app.job is None
    assert app.backend.calls[-1][0] == "analyze"
    monkeypatch.setattr(
        "tkinter.messagebox.askokcancel", lambda *a, **kw: "fixture" in a[1] and kw["default"] == "cancel"
    )
    app.execute()
    settle(app)
    assert app.backend.calls[-1] == ("background", "fixture", panel._SAMPLE_TASK, "local")
    assert app.viewer.image is None
    assert app.analyze.instate(["disabled"])
    assert app.act.instate(["disabled"])
    app.execute()
    assert app.job is None


@pytest.mark.parametrize("field", ["prompt", "provider", "target"])
def test_analysis_expires_on_any_edit(app, field):
    target_app(app)
    if field == "prompt":
        app.prompt.insert("end", "修改")
    if field == "provider":
        app.provider.current(1)
        app._provider_changed()
    if field == "target":
        app.application.set("another")
        assert app.viewer.image is None
    app.root.update()
    assert app.act.instate(["disabled"])
    app.execute()
    assert app.backend.calls[-1][0] == "analyze"


def test_no_race_if_target_changes_during_confirmation(app, monkeypatch):
    target_app(app)

    def switch(*args, **kwargs):
        app.application.set("another")
        return True

    monkeypatch.setattr("tkinter.messagebox.askokcancel", switch)
    app.execute()
    assert app.job is None
    assert app.backend.calls[-1][0] == "analyze"


def test_dictation_never_submits(app):
    app.dictate()
    settle(app)
    assert app._request().prompt == "你好"
    assert app.backend.calls[-1] == ("transcribe",)


def test_cancel_drops_delayed_response_and_disables_double_submit(app):
    def delayed(image, prompt, provider, cancel, progress):
        assert cancel.wait(timeout=4)
        return "old", []

    app.backend.analyze = delayed
    app.start()
    first = app.job
    app.start()
    assert app.job is first
    app.cancel()
    settle(app)
    assert "old" not in app.reply.get("1.0", "end")
    assert "取消" in app.status.get()
    assert app.analyze.instate(["!disabled"])


def test_errors_restore_controls_without_confirming(app):
    def fail(*args):
        raise RuntimeError("not available sk-or-v1-synthetic-test")

    app.backend.analyze = fail
    target_app(app)
    assert "not available" in app.reply.get("1.0", "end")
    assert "synthetic-test" not in app.reply.get("1.0", "end")
    assert app.act.instate(["disabled"])
    assert app.analyze.instate(["!disabled"])


def test_close_cancels_and_waits_for_worker_cleanup(app):
    def speech(cancel, progress):
        assert cancel.wait(timeout=4)
        return "late"

    app.backend.transcribe = speech
    app.dictate()
    job = app.job
    app.close()
    assert job.cancel.is_set()
    settle(app)
    assert not app.root.winfo_exists()


def test_no_analysis_with_preview_from_different_source(app):
    app.application.set("fixture")
    app.preview()
    settle(app)
    app.source.current(2)
    app.start()
    assert app.job is None
    assert app.viewer.image is None
    assert app.backend.calls[-1] == ("preview", "sample", "")


@pytest.mark.parametrize("marks", [[], [(300, 3, "bad")], [(-1, 2, "bad"), (3.2, 92, "bad")]])
def test_invalid_model_output_cannot_unlock_actions(app, marks):
    app.backend.analyze = lambda *args: (" ", marks)
    target_app(app)
    assert app.reviewed is None
    assert app.act.instate(["disabled"])
    assert not app.viewer.points
    assert "有效回复" in app.status.get()


def test_mixed_markers_and_legend_agree(app):
    app.backend.analyze = lambda *args: ("请核对", [(299, 197, "bad"), (299, 196, "right")])
    app.start()
    settle(app)
    assert app.viewer.points == [(299, 196, "right")]
    assert "1   right" in app.reply.get("1.0", "end")
    assert "bad" not in app.reply.get("1.0", "end")
