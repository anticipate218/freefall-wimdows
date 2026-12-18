"""Interruptible, offline spoken replies. Run speak() on a worker thread."""

from __future__ import annotations

import sys
import threading

# SAPI SpeechVoiceSpeakFlags. A model reply must always be plain text,
# even if it begins with markup or names an audio file.
_ASYNC_TEXT = 1 | 16  # SVSFlagsAsync | SVSFIsNotXML
_PURGE = 2  # SVSFPurgeBeforeSpeak


def _play(voice, text: str, cancel: threading.Event) -> None:
    voices = voice.GetVoices("Vendor=Microsoft", "Language=804")
    if not voices.Count:
        raise RuntimeError("请在 Windows 语言选项中安装本机语音合成组件。")
    voice.Voice = voices.Item(0)
    if cancel.is_set():
        return
    voice.Speak(text, _ASYNC_TEXT)
    while not cancel.is_set():
        if voice.WaitUntilDone(30):
            return
    voice.Speak("", _ASYNC_TEXT | _PURGE)


def speak(text: str, cancel: threading.Event) -> None:
    """Speak one reply on this thread, or return quietly on cancellation."""
    if cancel.is_set() or not text.strip():
        return
    if sys.platform != "win32":
        raise RuntimeError("本机语音播报需要 Windows。")
    try:
        import pythoncom
        from win32com.client.dynamic import Dispatch
    except ImportError:
        raise RuntimeError("本机语音播报需要 pywin32。") from None
    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            _play(Dispatch("SAPI.SpVoice"), text, cancel)
        finally:
            pythoncom.CoUninitialize()
    except pythoncom.com_error:
        if not cancel.is_set():
            raise RuntimeError("本机播报失败，请检查默认扬声器和 Windows 语音包。") from None
