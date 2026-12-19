"""Synthetic windows and launcher spies only. No actual GUI or input."""

from __future__ import annotations

import ctypes
import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import win_targets as targets


@pytest.fixture
def windows(monkeypatch):
    w = object.__new__(targets._Windows)
    w.gui = Mock()
    w.gui.IsWindowVisible.return_value = True
    w.gui.IsIconic.return_value = False
    w.gui.GetWindowRect.return_value = (1, 1, 50, 50)
    w.gui.GetWindowLong.return_value = 0
    w.gui.GetForegroundWindow.return_value = 123
    w.flags = SimpleNamespace(GWL_EXSTYLE=-20, WS_EX_APPWINDOW=0x40000, WS_EX_TOOLWINDOW=0x80)
    w.system = r"C:\Windows\System32"
    w.errors = (OSError,)
    w.attribute = Mock(return_value=0)
    w.proc = Mock()
    w._process = Mock(return_value=targets._Target(r"C:\Apps\NotePad.exe", 9000001, 23456))
    monkeypatch.setattr(targets, "_windows", lambda: w)
    return w


@pytest.mark.parametrize(
    ("text", "tag"),
    [
        ("打开记事本。", "notepad"),
        ("请 帮我 打开 记事本！", "notepad"),
        ("打開計算機", "calc"),
        ("帮我启动计算器", "calc"),
        ("启动画图工具", "mspaint"),
        ("Open  Calculator", "calc"),
        ("please start Microsoft Paint!", "mspaint"),
        ("OPEN NOTEPAD.", "notepad"),
        ("", None),
        ("不要打开计算器", None),
        ("请打开记事本并输入正文", None),
        ("start notepad.exe", None),
        ("open notepad; quit", None),
        ("open cmd", None),
        ("打开 C:\\Temp\\记事本", None),
        ("请打开计算器？", None),
    ],
)
def test_launch_requires_whole_utterance(text, tag):
    assert targets.parse_launch(text) == tag


@pytest.mark.parametrize("name", ["EXPLORER", "ApplicationFrameHost", "WindowsTerminal", "cmd", "pythonw", "Freefall"])
def test_host_processes_excluded(windows, name):
    windows._process.return_value = targets._Target(f"{name}.exe", 9000001, 1)
    assert targets.foreground() is None


def test_visible_names_only_topmost_label_and_stable_order(windows):
    def enumerate_windows(callback, extra):
        for hwnd in range(5):
            callback(hwnd, extra)

    windows.gui.EnumWindows.side_effect = enumerate_windows
    names = ["", "Zulu.exe", "Zulu.EXE", "alpha.exe", "zulu.exe"]
    windows._process.side_effect = lambda hwnd: targets._Target(names[hwnd], 9000000 + hwnd, 1)
    assert targets.apps() == ["alpha", "Zulu"]
    windows.gui.GetWindowText.assert_not_called()


def test_pin_requires_one_visible_instance(windows):
    windows.gui.EnumWindows.side_effect = lambda cb, arg: [cb(i, arg) for i in (1, 2)]
    assert targets.single_target("NOTEPAD") == ("NotePad", "9000001:23456")
    assert targets.single_target("other") is None
    windows._process.side_effect = lambda hwnd: targets._Target("NotePad.exe", 9000000 + hwnd, 1)
    assert targets.single_target("notepad") is None


def test_foreground_is_pinned_to_start_time_and_pid(windows):
    assert targets.foreground() == "NotePad"
    assert targets.foreground_target() == ("NotePad", "9000001:23456")
    assert targets.matches_foreground("notepad", "9000001:23456")
    assert not targets.matches_foreground("NotePad", "9000001:23455")
    assert not targets.matches_foreground("NotePad", "9000002:23456")
    assert not targets.matches_foreground("Calculator", "9000001:23456")
    windows.gui.GetForegroundWindow.side_effect = [123, 124]
    assert targets.foreground_target() is None


def test_stale_inaccessible_or_self_windows_are_skipped(windows):
    windows._process.side_effect = [OSError("closed"), targets._Target("app.exe", os.getpid(), 10), None]
    for _ in range(3):
        assert targets.foreground() is None


def test_hidden_cloaked_minimized_and_floating_windows_are_skipped(windows):
    windows.attribute.return_value = -1
    assert targets.foreground() is None
    windows.attribute.return_value = 0
    windows.gui.IsWindowVisible.return_value = False
    assert targets.foreground() is None
    windows.gui.IsWindowVisible.return_value = True
    windows.gui.IsIconic.return_value = True
    assert targets.foreground() is None
    windows.gui.IsIconic.return_value = False
    windows.gui.GetWindowLong.return_value = 0x80
    assert targets.foreground() is None
    windows.gui.GetWindowLong.return_value = 0
    windows.gui.GetWindowRect.return_value = (2, 2, 2, 50)
    assert targets.foreground() is None
    windows._process.assert_not_called()


def test_store_app_binds_core_child(windows):
    windows.gui.GetClassName.side_effect = ["ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"]
    windows.gui.EnumChildWindows.side_effect = lambda hwnd, cb, extra: cb(456, extra)
    windows._process.side_effect = [
        targets._Target("ApplicationFrameHost.exe", 9000001, 10),
        targets._Target("CalculatorApp.exe", 9000002, 11),
    ]
    assert targets.foreground_target() == ("CalculatorApp", "9000002:11")


@pytest.mark.parametrize(
    ("path", "tag", "expected"),
    [
        (
            r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator_1.0_x64__8wekyb3d8bbwe\CalculatorApp.exe",
            "calc",
            True,
        ),
        (r"C:\Program Files\WindowsApps\Microsoft.Paint_1.0_x64__8wekyb3d8bbwe\PaintApp\mspaint.exe", "mspaint", True),
        (
            r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad_1.0_x64__8wekyb3d8bbwe\Notepad\Notepad.exe",
            "notepad",
            True,
        ),
        (r"C:\Temp\WindowsApps\Microsoft.WindowsNotepad_1.0_x64__8wekyb3d8bbwe\Notepad\Notepad.exe", "notepad", False),
        (r"C:\Program Files\WindowsApps\Microsoft.Paint_1.0_x64__other\mspaint.exe", "mspaint", False),
        (r"C:\Temp\notepad.exe", "notepad", False),
        (r"C:\Windows\System32\calc.exe", "notepad", False),
    ],
)
def test_expected_foreground_after_launch(windows, path, tag, expected):
    windows._program_files = lambda: r"C:\Program Files"
    assert windows.expected(targets._Target(path, 12, 1234), tag) is expected


def test_pid_binding_preserves_all_filetime_ticks_and_closes_handle(windows):
    handle = Mock()
    handle.__int__ = lambda _: 101
    windows.flags.PROCESS_QUERY_LIMITED_INFORMATION = 4096
    windows.flags.SYNCHRONIZE = 1 << 20
    windows.api = Mock()
    windows.api.OpenProcess.return_value = handle
    windows.proc.GetWindowThreadProcessId.return_value = 1, 919191
    windows.event = SimpleNamespace(WAIT_TIMEOUT=258, WaitForSingleObject=Mock(side_effect=[258, 0]))
    stamp = 134015807348395137

    def image(h, flags, buffer, size):
        buffer.value = r"C:\Windows\System32\notepad.exe"
        return 1

    def times(h, birth, *rest):
        ctypes.cast(birth, ctypes.POINTER(ctypes.c_uint64))[0] = stamp
        return 1

    windows.image, windows.times = image, times
    assert targets._Windows._process(windows, 123).instance == f"919191:{stamp}"
    assert targets._Windows._process(windows, 123) is None
    assert handle.Close.call_count == 2


def test_launch_uses_system_path_and_no_arguments_or_credentials(monkeypatch, windows):
    monkeypatch.setenv("FREEFALL_RESPONSES_API_KEY", "synthetic")
    child, thread = Mock(), Mock()
    windows.proc.CreateProcess.return_value = child, thread, 100, 101
    windows._process.return_value = targets._Target(r"C:\Windows\System32\Notepad.exe", 9000008, 10)
    assert targets.launch("notepad", threading.Event()) == "Notepad"
    args = windows.proc.CreateProcess.call_args.args
    assert args[0] == r"C:\Windows\System32\notepad.exe"
    assert args[1] == f'"{args[0]}"'
    assert not args[4] and "FREEFALL_RESPONSES_API_KEY" not in args[6]
    assert args[7] == windows.system
    child.Close.assert_called_once_with()
    thread.Close.assert_called_once_with()


def test_launch_rejects_unknown_name_and_pre_cancel(windows):
    cancel = threading.Event()
    with pytest.raises(ValueError):
        targets.launch("notepad file.txt", cancel)
    cancel.set()
    with pytest.raises(InterruptedError):
        targets.launch("calc", cancel)
    windows.proc.CreateProcess.assert_not_called()
    windows._process.assert_not_called()


def test_cancel_while_waiting_for_app(windows):
    cancel = threading.Event()
    windows.start = Mock(side_effect=lambda name: cancel.set())
    with pytest.raises(InterruptedError):
        targets.launch("calc", cancel)
    windows._process.assert_not_called()


def test_timeout_when_wrong_app_is_active(windows, monkeypatch):
    windows.start = Mock()
    monkeypatch.setattr(targets, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 15])))
    with pytest.raises(RuntimeError, match="目标窗口"):
        targets.launch("calc", threading.Event())
    windows.start.assert_called_once_with("calc")


@pytest.mark.parametrize(
    ("line", "tag"),
    [
        ("帮我打开浏览器", "msedge"),
        ("请你打开一下谷歌浏览器", "chrome"),
        ("打开火狐", "firefox"),
        ("麻烦你打开Word", "winword"),
        ("打开Excel", "excel"),
        ("打开PPT", "powerpnt"),
    ],
)
def test_fixed_desktop_apps_only(windows, monkeypatch, line, tag):
    assert targets.parse_launch(line) == tag
    assert targets.parse_launch(line + " --extra") is None
    assert targets.parse_launch(line + "并输入内容") is None
    path = "C:\\Program Files\\" + targets._PROGRAMS[tag][0]
    windows._programs = lambda name: [path]
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "isfile", lambda p: p == path)
        windows.proc.CreateProcess.return_value = Mock(), Mock(), 1, 2
        windows.start(tag)
    assert windows.proc.CreateProcess.call_args.args[:2] == (path, f'"{path}"')
    assert windows.expected(targets._Target(path, 33, 77), tag)
    assert not windows.expected(targets._Target("C:\\Other\\" + tag + ".exe", 33, 77), tag)
