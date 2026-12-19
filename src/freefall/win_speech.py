"""One local, push-to-record utterance for the Windows panel.

Run on the panel worker thread. SAPI sees only the bounded memory stream.
It never owns the microphone, sends text to an application, or opens a file.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

from .audio.sources import resample

_SECONDS = 5
_RATE = 16_000
_TIMEOUT = 12.0
_Progress = Callable[[str], None]


def _record(cancel: threading.Event, progress: _Progress) -> bytes:
    try:
        import sounddevice as sd
    except (ImportError, OSError) as exc:
        raise RuntimeError("录音需要安装 Freefall 的 voice 可选组件（sounddevice）。") from exc

    # Some Windows drivers only support recording at the device's native rate.
    rate = _RATE
    data = bytearray()
    finished = threading.Event()
    try:
        try:
            sd.check_input_settings(channels=1, dtype="int16", samplerate=rate)
        except sd.PortAudioError:
            rate = int(sd.query_devices(kind="input")["default_samplerate"])
        limit = 2 * rate * _SECONDS

        def collect(block, frames, timing, status):
            if cancel.is_set() or status:
                finished.set()
                raise sd.CallbackAbort
            data.extend(block[: limit - len(data)])
            if len(data) == limit:
                finished.set()
                raise sd.CallbackStop

        if cancel.is_set():
            return b""
        stream = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16", callback=collect)
        try:
            if cancel.is_set():
                return b""
            stream.start()
            deadline = time.monotonic() + _SECONDS + 2
            last = 0
            while not cancel.is_set() and not finished.is_set():
                remaining = _SECONDS - len(data) // (rate * 2)
                if remaining != last:
                    progress(f"正在录音，还剩 {remaining} 秒。可随时取消。")
                    last = remaining
                if time.monotonic() >= deadline or not stream.active:
                    break
                finished.wait(0.03)
        finally:
            stream.close()
    except (sd.PortAudioError, OSError) as exc:
        raise RuntimeError("无法录音，请检查 Windows 的默认麦克风和桌面应用麦克风权限。") from exc
    if cancel.is_set():
        return b""
    if len(data) != limit:
        raise RuntimeError("录音中断，请检查麦克风后重试。")
    return resample(bytes(data), rate, _RATE)


class _Events:
    """Minimal _ISpeechRecoContextEvents sink without generating a COM cache."""

    _public_methods_ = ["Recognition", "EndStream"]
    _dispid_to_func_ = {7: "Recognition", 2: "EndStream"}

    def __init__(self) -> None:
        import pywintypes

        self.CLSID = pywintypes.IID("{7B8FCB42-0E9D-4F00-A048-7B04D6179D3D}")
        self.parts: list[str] = []
        self.done = False
        self.failed = False

    def _query_interface_(self, iid):
        from win32com.server.util import wrap

        if iid == self.CLSID:
            return wrap(self)

    def Recognition(self, stream, position, kind, result) -> None:
        import pythoncom
        from win32com.client.dynamic import Dispatch

        # COM callbacks cannot propagate errors back to the worker. Reject a
        # partial draft if a recognized phrase could not be read.
        try:
            self.parts.append(Dispatch(result).PhraseInfo.GetText().strip())
        except pythoncom.com_error:
            self.failed = True
            self.done = True

    def EndStream(self, stream, position, released) -> None:
        self.done = True


def _recognize(engine, pcm: bytes, cancel: threading.Event) -> str:
    import pythoncom
    from win32com.client.connect import SimpleConnection
    from win32com.client.dynamic import Dispatch

    audio = Dispatch("SAPI.SpMemoryStream")
    audio.Format.Type = 18  # SAFT16kHz16BitMono
    audio.SetData(pcm)
    audio.Seek(0, 0)
    engine.AllowAudioInputFormatChangesOnNextSet = False
    engine.AudioInputStream = audio
    engine.SetPropertyNumber("AdaptationOn", 0)
    engine.SetPropertyNumber("PersistedBackgroundAdaptation", 0)
    context = engine.CreateRecoContext()
    context.EventInterests = 1 | 16  # SREStreamEnd | SRERecognition
    events = _Events()
    connection = SimpleConnection(context, events)
    try:
        grammar = context.CreateGrammar()
        grammar.DictationLoad()
        if cancel.is_set():
            return ""
        grammar.DictationSetState(1)
        deadline = time.monotonic() + _TIMEOUT
        while not events.done:
            if cancel.wait(0.015):
                return ""
            if time.monotonic() >= deadline:
                raise RuntimeError("本地语音识别超时，请重试。")
            pythoncom.PumpWaitingMessages()
        if events.failed:
            raise RuntimeError("本地语音识别结果不完整，请重试。")
        return "" if cancel.is_set() else " ".join(events.parts).strip()
    finally:
        connection.Disconnect()
        engine.State = 3  # SRSInactiveWithPurge


def _dictate(cancel: threading.Event, progress: _Progress) -> str:
    from win32com.client.dynamic import Dispatch

    # Only the Microsoft desktop engine, preferring Simplified Chinese (0x804).
    # Check availability before opening any input device.
    engine = Dispatch("SAPI.SpInprocRecognizer")
    choices = engine.GetRecognizers("Vendor=Microsoft", "Language=804")
    if choices.Count == 0:
        raise RuntimeError("请在 Windows 语言选项中安装语音识别组件。")
    engine.Recognizer = choices.Item(0)
    if cancel.is_set():
        return ""
    pcm = _record(cancel, progress)
    if cancel.is_set() or not any(pcm):
        return ""
    progress("录音已停止，正在本机识别…")
    return "" if cancel.is_set() else _recognize(engine, pcm, cancel)


def transcribe(cancel: threading.Event, progress: _Progress) -> str:
    """Return draft text for manual review. Cancellation discards the whole draft."""
    if cancel.is_set():
        return ""
    if sys.platform != "win32":
        raise RuntimeError("此语音输入需要 Windows。")
    from . import win_asr_install

    if win_asr_install.available():
        from . import win_asr

        pcm = _record(cancel, progress)
        if not pcm or cancel.is_set():
            return ""
        progress("录音已停止，正在本机识别…")
        text = win_asr.recognize(None, pcm)
        return "" if cancel.is_set() else text
    import pythoncom

    progress("正在准备本机语音识别…")
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    try:
        return _dictate(cancel, progress)
    except pythoncom.com_error as exc:
        raise RuntimeError("Windows 本机语音识别失败，请检查已安装的语音语言包。") from exc
    finally:
        pythoncom.CoUninitialize()
