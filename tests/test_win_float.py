"""Exercise the actual Tk widgets without mapping a window or using microphone hardware."""

import gc
import threading
import time

import pytest

from freefall import win_float as ui
from freefall import win_voice


@pytest.fixture
def app(monkeypatch, hidden_root):
    # Collect Tk reference cycles on the owner thread before starting another worker.
    gc.collect()
    root = ui.tk.Toplevel(hidden_root)
    root.withdraw()
    errors = []
    monkeypatch.setattr(hidden_root, "report_callback_exception", lambda typ, val, tb: errors.append(str(val)))
    monkeypatch.setattr("tkinter.messagebox._show", lambda *a, **kw: pytest.fail("unexpected modal"))
    monkeypatch.setattr(ui.win_targets, "apps", lambda: ["Fixture"])
    monkeypatch.setattr(ui.win_targets, "single_target", lambda n: ("Fixture", "42:1") if n == "Fixture" else None)
    monkeypatch.setattr(ui.win_targets, "foreground_target", lambda: ("Fixture", "42:1"))
    monkeypatch.setattr(ui.win_targets.CompanionFocus, "current", lambda _: ("Fixture", "42:1"))
    monkeypatch.setattr(ui.win_asr_install, "available", lambda: False)

    def listen(cancel, heard, ready, partial, level):
        ready()
        level(65)
        cancel.wait(5)

    monkeypatch.setattr(win_voice.win_listen, "listen", listen)
    monkeypatch.setattr(win_voice, "execute", lambda *args: "窗口回执")
    test = ui.Companion(root)
    try:
        yield test
    finally:
        if test.session:
            test.session.stop(close=True)
        if not test.closing:
            test.close()
        assert not errors


def wait(app, until):
    deadline = time.monotonic() + 4
    while not until():
        app.root.update()
        assert time.monotonic() < deadline
        time.sleep(0.015)


def test_float_starts_standby_and_one_click_is_enough(app):
    assert app.session is None and not app.wake.get() and not app.readonly.get()
    app.caption.event_generate("<Button-1>")
    assert app.session is None and not app._pending
    app.listen.invoke()
    wait(app, lambda: app.ready)
    app.listen.invoke()
    wait(app, lambda: app.session is None)
    app.compact()
    assert app.mini
    app.toggle_settings()
    app.refresh()
    assert not app.mini and app.expanded
    assert "Fixture" in app.scope.cget("values")
    app.target.set("Ambiguous")
    app.toggle()
    assert app.session is None and "同名" in app.message


def test_activate_and_stop_without_manual_submission(app, monkeypatch):
    app.toggle_settings()
    app.target.set("Fixture")
    app.toggle()
    wait(app, lambda: app.ready)
    assert not app.expanded and app.scope.instate(["disabled"])
    assert app.session.options.pinned == ("Fixture", "42:1")
    app.session.partial("助手点击")
    wait(app, lambda: app.message == "助手点击")
    app.session.heard("助手点击按钮")
    wait(app, lambda: app.message == "窗口回执")
    app.session.heard("关闭语音")
    wait(app, lambda: app.session is None)
    assert app.scope.instate(["readonly"]) and app.message == "窗口回执"
    assert "已关" in app.state.cget("text")


def test_cloud_consent_pins_model_and_server(app, monkeypatch):
    app.model.set(ui.win_assistant.PROVIDERS["responses"])
    changes = iter([("https://one.example/v1", "vision"), ("https://other.example/v1", "vision")])
    monkeypatch.setattr(ui, "route", lambda provider: next(changes))

    app.toggle()
    assert "one.example" in app.message and "vision" in app.message and "控件" in app.message
    assert not app.session
    app.accept.invoke()
    assert not app.session and "已变化" in app.message


def test_mic_failure_returns_to_standby(app, monkeypatch):
    def fail(*a):
        raise RuntimeError("无法使用麦克风")

    monkeypatch.setattr(win_voice.win_listen, "listen", fail)
    monkeypatch.setattr(win_voice, "redact", lambda s: s)
    app.compact()
    app.toggle()
    wait(app, lambda: app.session is None)
    assert app.mini and app.message == "无法使用麦克风"
    app.compact()
    assert str(app.listen["state"]) == "normal"


def test_shutdown_interrupts_in_flight_voice(app, monkeypatch):
    cancelled = threading.Event()
    entered = threading.Event()

    def execute(text, opts, target, cancel, progress):
        entered.set()
        if cancel.wait(3):
            cancelled.set()
        return "late"

    monkeypatch.setattr(win_voice, "execute", execute)
    app.toggle()
    wait(app, lambda: app.ready)
    app.session.heard("助手点击按钮")
    assert entered.wait(2)
    app.close()
    assert cancelled.wait(2)
    wait(app, lambda: app.session is None)


def test_typed_word_returns_to_idle_without_starting_listener(app, monkeypatch):
    calls = []

    def write(text, opts, target, cancel, progress):
        assert target is None
        calls.append(text)
        progress("排版中")
        return "已保存到桌面并校验通过\n示例.docx"

    monkeypatch.setattr(win_voice, "execute", write)
    monkeypatch.setattr(win_voice.win_listen, "listen", pytest.fail)
    app.request.insert(0, "写一个故事")
    app.send_button.invoke()
    wait(app, lambda: app.session is None)
    assert app.message.endswith("示例.docx") and calls == ["写一个故事"]
    assert not app.ready and not app.busy and str(app.request["state"]) == "normal"


def test_avatar_drag_is_distinct_from_tap_and_busy_interrupt(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "toggle", lambda: calls.append("listen"))
    monkeypatch.setattr(app, "interrupt", lambda: calls.append("stop"))
    app._moved = True
    app.avatar_click(None)
    assert not calls
    app._moved = False
    app.compact()
    assert app._avatar_key[0] == 80
    app.avatar_click(None)
    assert app.mini and app._avatar_key[0] == 80
    app.compact()
    assert not app.mini and app._avatar_key[0] == 62
    app.busy = True
    app.draw_avatar()
    assert app._avatar_key[1] == "busy"
    app.avatar_click(None)
    assert calls == ["listen", "stop"]


def test_general_entry_offline_even_when_selected_cloud_is_unconfigured(app, monkeypatch):
    monkeypatch.setattr(ui, "route", lambda *_: pytest.fail("offline"))
    monkeypatch.setattr(win_voice.win_listen, "listen", lambda *_: pytest.fail("typed task"))
    app.model.set(ui.win_assistant.PROVIDERS["openai"])
    app.request.insert(0, "我桌面的此电脑看看我的各个盘符还有多少")
    app.send()
    wait(app, lambda: app.session is None)
    assert app.message == "窗口回执" and not app._pending
    assert not app.request.get()
    assert "用时" in app.detail.cget("text")


def test_compact_can_stop_typed_job_while_listening(app, monkeypatch):
    started = threading.Event()

    def work(text, opts, target, cancel, progress):
        started.set()
        assert cancel.wait(3)
        return "过期结果"

    monkeypatch.setattr(win_voice, "execute", work)
    app.avatar_click(None)
    wait(app, lambda: app.ready)
    app.request.insert(0, "查看磁盘空间")
    app.send()
    assert started.wait(1)
    app.compact()
    app.session.partial("停止")
    app.session.heard("停止")
    wait(app, lambda: not app.busy)
    assert app.ready and app.mini and "过期" not in app.message
    app.avatar_click(None)
    wait(app, lambda: app.session is None)
    assert app.mini


def test_pin_and_long_result_do_not_open_windows(app):
    assert app.pinned
    app.pin.invoke()
    assert not app.pinned
    app.pin.invoke()
    assert app.pinned
    app.show("长结果\n" * 21)
    assert not any(isinstance(w, ui.tk.Toplevel) for w in app.root.winfo_children())
    assert "长结果" in app.caption.get("1.0", "end")


def test_inline_cloud_denial_or_edit_does_not_send(app, monkeypatch):
    app.model.set(ui.win_assistant.PROVIDERS["responses"])
    monkeypatch.setattr(ui, "route", lambda _: ("https://demo.example/v1", "demo"))
    app.request.insert(0, "写一篇故事")
    app.send()
    assert app._pending and "仅发送写作" in app.message
    app.interrupt()
    assert not app._pending and not app.session
    app.send()
    app.request.insert("end", "吧")
    app.approve()
    assert not app.session and "变化" in app.message


def test_revise_transcript_in_place_does_not_retry_or_overwrite(app):
    app.toggle()
    wait(app, lambda: app.ready)
    app.session.heard("把明天翻译成英语")
    wait(app, lambda: app.message == "窗口回执" and not app.busy)
    assert app.transcript == "把明天翻译成英语"
    app.heard_line.invoke()
    assert app.request.get() == app.transcript and not app.busy
    app.request.insert("end", "。")
    app.heard_line.invoke()
    assert app.request.get().endswith("。")
    app.session.heard("关麦")
    wait(app, lambda: not app.session)
    assert not app.transcript and not app.heard_line["text"]


def test_cloud_scope_is_immutable_and_screen_starts_off(app, monkeypatch):
    assert not app.screen.get()
    app.model.set(ui.win_assistant.PROVIDERS["responses"])
    monkeypatch.setattr(ui, "route", lambda _: ("https://demo.example/v1", "demo"))
    app.screen.set(True)
    app.toggle()
    assert app._pending and "主屏截图" in app.message
    app.screen.set(False)
    app.approve()
    assert not app.session and "变化" in app.message
    app.screen.set(True)
    app.request.insert(0, "把早上好翻译成英文")
    app.send()
    assert app._pending and "仅发送本次问题" in app.message and "主屏截图" not in app.message
