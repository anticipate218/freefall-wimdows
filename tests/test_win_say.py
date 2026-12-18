"""Exercise spoken replies with fakes and an in-memory output stream only."""

import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from freefall import win_say


@pytest.fixture
def sapi(monkeypatch):
    voice = Mock()
    dispatch = Mock(return_value=voice)
    com = Mock(com_error=type("COMError", (Exception,), {}))
    monkeypatch.setattr(win_say, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "pythoncom", com)
    monkeypatch.setitem(sys.modules, "win32com.client.dynamic", SimpleNamespace(Dispatch=dispatch))
    return voice, com


def test_empty_and_cancelled_skip_com(sapi):
    _, com = sapi
    cancel = threading.Event()
    win_say.speak("  ", cancel)
    cancel.set()
    win_say.speak("停止", cancel)
    com.CoInitializeEx.assert_not_called()


def test_speaks_literal_text_and_waits_for_completion(sapi):
    voice, com = sapi
    voice.WaitUntilDone.side_effect = [False, True]
    text = "<speak>已完成</speak>"
    win_say.speak(text, threading.Event())
    voice.GetVoices.assert_called_once_with("Vendor=Microsoft", "Language=804")
    assert voice.Voice is voice.GetVoices.return_value.Item.return_value
    voice.Speak.assert_called_once_with(text, 17)
    assert voice.WaitUntilDone.call_count == 2
    com.CoUninitialize.assert_called_once()


def test_stop_purges_playback(sapi):
    voice, com = sapi
    cancel = threading.Event()
    voice.WaitUntilDone.side_effect = lambda _: cancel.set()
    win_say.speak("第一句", cancel)
    assert voice.Speak.call_args_list == [call("第一句", 17), call("", 19)]
    com.CoUninitialize.assert_called_once()


def test_unavailable_and_failed_playback_do_not_expose_reply(sapi):
    voice, com = sapi
    voice.GetVoices.return_value.Count = 0
    with pytest.raises(RuntimeError, match="语音合成组件"):
        win_say.speak("private", threading.Event())
    voice.Speak.assert_not_called()
    voice.GetVoices.return_value.Count = 1
    voice.Speak.side_effect = com.com_error("private")
    with pytest.raises(RuntimeError, match="播报失败") as error:
        win_say.speak("private", threading.Event())
    assert "private" not in str(error.value)
    assert com.CoUninitialize.call_count == 2


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows SAPI")
def test_windows_spoken_feedback_in_memory():
    from win32com.client.dynamic import Dispatch

    voice = Dispatch("SAPI.SpVoice")
    if not voice.GetVoices("Vendor=Microsoft").Count:
        pytest.skip("Microsoft SAPI voice not installed")
    target = Dispatch("SAPI.SpMemoryStream")
    target.Format.Type = 18
    voice.AudioOutputStream = target
    win_say._play(voice, "你好，操作完成。", threading.Event())
    assert any(bytes(target.GetData()))
