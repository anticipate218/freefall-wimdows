"""No physical inputs or speakers. Only the last test needs Windows speech packs."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import win_asr, win_asr_install, win_speech as speech


@pytest.fixture(autouse=True)
def audio(monkeypatch):
    """Make a real microphone inaccessible even on an unexpected code path."""
    sd = Mock()
    sd.PortAudioError = type("PortAudioError", (Exception,), {})
    sd.CallbackStop = type("CallbackStop", (Exception,), {})
    sd.CallbackAbort = type("CallbackAbort", (Exception,), {})
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setattr(win_asr_install, "available", lambda: False)
    return sd


def test_enhanced_panel_uses_in_memory_pcm(monkeypatch):
    monkeypatch.setattr(speech, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(win_asr_install, "available", lambda: True)
    monkeypatch.setattr(speech, "_record", lambda *_: b"audio")
    recognize = Mock(return_value="早上好")
    monkeypatch.setattr(win_asr, "recognize", recognize)
    assert speech.transcribe(threading.Event(), lambda _: None) == "早上好"
    recognize.assert_called_once_with(None, b"audio")


def test_pre_cancel_does_not_even_load_audio(audio):
    cancel = threading.Event()
    cancel.set()
    assert speech.transcribe(cancel, pytest.fail) == ""
    audio.RawInputStream.assert_not_called()


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_capture_bounds_and_converts_pcm(audio, rate):
    if rate != 16000:
        audio.check_input_settings.side_effect = audio.PortAudioError()
        audio.query_devices.return_value = {"default_samplerate": rate}
    stream = audio.RawInputStream.return_value

    def feed():
        options = audio.RawInputStream.call_args.kwargs
        assert (options["samplerate"], options["channels"], options["dtype"]) == (rate, 1, "int16")
        options["callback"](b"\x01\x00" * rate, rate, None, False)
        with pytest.raises(audio.CallbackStop):
            options["callback"](b"\x01\x00" * (4 * rate + 1), 4 * rate + 1, None, False)

    stream.start.side_effect = feed
    assert speech._record(threading.Event(), pytest.fail) == b"\x01\x00" * 80000
    stream.close.assert_called_once()


def test_cancel_while_waiting_for_input_closes_device(audio):
    cancel = threading.Event()
    assert speech._record(cancel, lambda message: cancel.set()) == b""
    audio.RawInputStream.return_value.close.assert_called_once()


@pytest.mark.parametrize("problem", ["no-permission", "overflow", "inactive", "timeout"])
def test_device_errors_discard_incomplete_recordings(audio, problem, monkeypatch):
    stream = audio.RawInputStream.return_value

    def start():
        if problem == "no-permission":
            raise audio.PortAudioError()
        if problem == "overflow":
            with pytest.raises(audio.CallbackAbort):
                audio.RawInputStream.call_args.kwargs["callback"](b"\x01\x00", 1, None, True)
        if problem == "inactive":
            stream.active = False
        if problem == "timeout":
            monkeypatch.setattr(speech, "time", SimpleNamespace(monotonic=iter([0.0, 8.0]).__next__))

    stream.start.side_effect = start
    with pytest.raises(RuntimeError, match="麦克风"):
        speech._record(threading.Event(), lambda message: None)
    stream.close.assert_called_once()


def test_missing_voice_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    with pytest.raises(RuntimeError, match="voice"):
        speech._record(threading.Event(), pytest.fail)


@pytest.fixture
def sapi(monkeypatch):
    engine, memory, connection = Mock(), Mock(), Mock()
    dispatch = Mock(side_effect=lambda name: {"SAPI.SpInprocRecognizer": engine, "SAPI.SpMemoryStream": memory}[name])
    com = Mock(com_error=type("COMError", (Exception,), {}))
    for name, module in {
        "pythoncom": com,
        "pywintypes": SimpleNamespace(IID=str),
        "win32com.client.dynamic": SimpleNamespace(Dispatch=dispatch),
        "win32com.client.connect": SimpleNamespace(SimpleConnection=connection),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(speech, "sys", SimpleNamespace(platform="win32"))
    return engine, memory, connection, com


def test_missing_language_pack_prevents_recording(sapi, audio):
    engine, _, _, com = sapi
    engine.GetRecognizers.return_value.Count = 0
    with pytest.raises(RuntimeError, match="语音识别组件"):
        speech.transcribe(threading.Event(), lambda message: None)
    audio.RawInputStream.assert_not_called()
    com.CoUninitialize.assert_called_once()


def test_silence_never_reaches_recognizer(sapi, monkeypatch):
    engine, _, _, _ = sapi
    monkeypatch.setattr(speech, "_record", lambda *args: bytes(160000))
    assert speech.transcribe(threading.Event(), lambda message: None) == ""
    engine.CreateRecoContext.assert_not_called()


@pytest.mark.parametrize("mode", ["finish", "cancel", "timeout", "failure", "partial"])
def test_recognition_lifetime(sapi, mode, monkeypatch):
    engine, memory, connection, com = sapi
    cancel = threading.Event()
    pcm = b"\x01\x00" * 80000
    monkeypatch.setattr(speech, "_record", lambda *args: pcm)

    def pump():
        events = connection.call_args.args[1]
        events.parts.append("第一句")
        if mode == "cancel":
            cancel.set()
            return
        if mode == "failure":
            raise com.com_error("private data")
        if mode == "partial":
            dispatch = sys.modules["win32com.client.dynamic"].Dispatch
            dispatch.side_effect = com.com_error("private data")
            events.Recognition(1, 0, 0, None)
            return
        events.parts.append("第二句")
        events.EndStream(1, len(pcm), True)

    com.PumpWaitingMessages.side_effect = pump
    if mode == "timeout":
        monkeypatch.setattr(speech, "_TIMEOUT", 0)
    errors = {"timeout": "超时", "failure": "语音识别失败", "partial": "结果不完整"}
    if mode in errors:
        with pytest.raises(RuntimeError, match=errors[mode]) as error:
            speech.transcribe(cancel, lambda message: None)
        assert "private data" not in str(error.value)
    else:
        result = speech.transcribe(cancel, lambda message: None)
        assert result == ("" if mode == "cancel" else "第一句 第二句")
    assert engine.AudioInputStream is memory
    memory.SetData.assert_called_once_with(pcm)
    assert engine.State == 3
    connection.return_value.Disconnect.assert_called_once()
    com.CoUninitialize.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="uses Windows SAPI")
def test_windows_synthetic_mandarin_in_memory(monkeypatch):
    from win32com.client.dynamic import Dispatch

    engine = Dispatch("SAPI.SpInprocRecognizer")
    speaker = Dispatch("SAPI.SpVoice")
    voices = speaker.GetVoices("Language=804;Vendor=Microsoft")
    if not voices.Count or not engine.GetRecognizers("Vendor=Microsoft;Language=804").Count:
        pytest.skip("Simplified Chinese speech packs not installed")
    target = Dispatch("SAPI.SpMemoryStream")
    target.Format.Type = 18
    speaker.Voice = voices.Item(0)
    speaker.AudioOutputStream = target
    speaker.Speak("你好世界")
    pcm = bytes(target.GetData()).ljust(160000, b"\x00")[:160000]
    monkeypatch.setattr(speech, "_record", lambda *args: pcm)
    with ThreadPoolExecutor(1) as worker:
        result = worker.submit(speech.transcribe, threading.Event(), lambda message: None).result(timeout=20)
    assert "你好" in result
