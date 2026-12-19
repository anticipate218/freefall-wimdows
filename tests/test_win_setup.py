"""First launch, import and profile management in a withdrawn test window."""

import gc
import sys
import threading
import time
from unittest.mock import Mock

import pytest

from freefall import win_assistant, win_ccswitch, win_float, win_panel, win_profiles, win_voice

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI and Tk")
KEY = "synthetic-connection-fixture"
CANDIDATE = win_ccswitch.Candidate("entry", "Test", "responses", "https://test.example/v1", "model1")


@pytest.fixture
def start(hidden_root, tmp_path, monkeypatch):
    gc.collect()
    root = hidden_root
    monkeypatch.setattr(win_float.win_targets.CompanionFocus, "current", lambda _: None)
    monkeypatch.setattr(win_float.win_asr_install, "available", lambda: False)
    windows = []
    errors = []
    monkeypatch.setattr(root, "report_callback_exception", lambda t, v, tb: errors.append(type(v).__name__))
    monkeypatch.setattr(win_voice.win_listen, "listen", pytest.fail)
    monkeypatch.setattr(win_ccswitch, "list_profiles", lambda path: [CANDIDATE])
    monkeypatch.setattr(win_ccswitch, "resolve", lambda *_: KEY)
    monkeypatch.setattr(win_profiles, "probe", lambda *a, **k: "测试成功")

    def factory():
        widget = win_float.tk.Toplevel(root)
        widget.withdraw()
        app = win_float.Companion(widget, onboarding=True, storage=tmp_path / "profiles.bin")
        windows.append(app)
        return app

    yield factory
    for window in windows:
        if not window.closing:
            window.close()
    assert not errors


def wait(app):
    end = time.monotonic() + 5
    while app.setup.cancel:
        app.root.update()
        time.sleep(0.01)
        assert time.monotonic() < end


def test_first_launch_is_interactive_and_offline_by_choice(start, monkeypatch):
    monkeypatch.setattr(win_ccswitch, "list_profiles", pytest.fail)
    a = start()
    assert a.setup.mode == "home" and not a.session
    a.toggle()
    a.compact()
    assert not a.session and not a.mini and not a.storage.exists()
    a.setup.offline.invoke()
    assert not a.setup and a.choice() == "local"
    assert start().setup is None


def test_manual_secret_cannot_be_carried_to_modified_url(start):
    a = start()
    ui = a.setup
    ui.manual()
    ui.url.insert(0, "https://a.example/v1")
    ui.key.insert(0, KEY)
    assert ui.key["show"] and not int(ui.key["exportselection"])
    ui.address.set("https://b.example/v1")
    assert not ui.key.get()
    ui.apply.invoke()
    assert not a.storage.exists()
    ui.protocol.current(2)
    ui._change_protocol()
    assert ui.url.get() == "https://api.openai.com/v1" and str(ui.url["state"]) == "disabled"
    ui.model.insert(0, "model1")
    ui.alias.insert(0, "vision test")
    ui.key.insert(0, KEY)
    ui.test.invoke()
    wait(a)
    assert ui.message == "测试成功" and not a.storage.exists()
    ui.apply.invoke()
    assert not a.setup and KEY.encode() not in a.storage.read_bytes()
    b = start()
    assert b.choice().secret() == KEY
    assert b.choice().name == "vision test"
    b.toggle()
    assert b.session is None and b._pending and "api.openai.com" in b.message
    assert KEY not in b.message and KEY not in repr(b._pending)
    b.connections()
    assert not b._pending
    b.setup.manage()
    b.setup.remove()
    assert len(b.setup.settings.profiles) == 1
    b.setup.remove()
    assert not start().accounts.profiles


def test_import_select_and_revalidate_before_using(start, monkeypatch):
    a = start()
    ui = a.setup
    ui.import_button.invoke()
    wait(a)
    assert ui.profile is None
    ui.apply.invoke()
    assert "选择" in ui.message
    ui.selector.current(0)
    ui._select()
    assert CANDIDATE.url in ui.details["text"] and KEY not in ui.details["text"]
    ui.apply.invoke()
    assert a.choice().reference and not a.choice().key
    b = start()
    assert b.choice() == a.choice()
    b.toggle()
    assert not b.session and b._pending
    monkeypatch.setattr(win_ccswitch, "resolve", Mock(side_effect=ValueError("配置已变化")))
    b.approve()
    assert not b.session and "变化" in b.message
    b.model.set(win_assistant.PROVIDERS["local"])
    b.change_model()
    assert start().choice() == "local"


def test_cancel_unblocks_card_and_no_stale_result(start, monkeypatch):
    a = start()
    ui = a.setup
    ui.manual()
    ui.url.insert(0, CANDIDATE.url)
    ui.model.insert(0, "demo")
    ui.key.insert(0, KEY)
    interrupted = threading.Event()

    def probe(profile, cancel, *, vision):
        if cancel.wait(3):
            interrupted.set()
        return "late"

    monkeypatch.setattr(win_profiles, "probe", probe)
    ui.vision.invoke()
    assert str(ui.apply["state"]) == "disabled"
    ui.back.invoke()
    assert interrupted.wait(2)
    a.root.update()
    assert ui.mode == "home" and ui.message != "late"
    assert not a.storage.exists()


def test_corrupt_settings_are_preserved_until_explicit_reset(start, tmp_path):
    path = tmp_path / "profiles.bin"
    path.write_bytes(b"corrupt")
    a = start()
    assert a.setup.error
    a.setup.reset.invoke()
    assert path.read_bytes() == b"corrupt"
    a.setup.reset.invoke()
    assert not path.exists()
    assert a.setup.mode == "home" and not a.setup.error


def test_manual_panel_shows_correct_bound_endpoint(start, monkeypatch):
    a = start()
    a.setup.import_page()
    wait(a)
    a.setup.selector.current(0)
    a.setup._select()
    a.setup.accept()
    root = win_float.tk.Toplevel(a.root)
    root.withdraw()
    monkeypatch.setattr(win_panel.Panel, "preview", lambda _: None)
    panel = win_panel.Panel(root, win_assistant, a.choice())
    req = panel._request()
    assert req.provider == a.choice() and req.endpoint == CANDIDATE.url
    assert "test.example" in req.destination and KEY not in repr(req)
    root.destroy()
