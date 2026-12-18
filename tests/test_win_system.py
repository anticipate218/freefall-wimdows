"""No real processes or desktop on any platform."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from freefall import win_system as system


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("查看磁盘空间", "disk"),
        ("请用 PowerShell 查看各个磁盘剩余空间。", "disk"),
        ("在终端查看各盘剩余空间", "disk"),
        ("打开终端，然后查看电脑的硬盘使用情况", "disk"),
        ("帮我查一下剩余磁盘空间", "disk"),
        ("我 的 E 盘 还 剩 多 少 空 间 ？", "disk:E"),
        ("查看 Ｄ：盘可用空间", "disk:D"),
        ("显示内存占用情况", "memory"),
        ("用 PowerShell 查看内存", "memory"),
        ("电脑还有多少可用内存？", "memory"),
        ("查看 Windows 版本", "version"),
        ("帮我在终端里查看系统版本号！", "version"),
        ("", None),
        ("不要查看内存", None),
        ("打开磁盘", None),
        ("清理 E 盘", None),
        ("查看 E 盘文件", None),
        ("在终端删除文件然后查看磁盘空间", None),
        ("查看系统版本，发送给别人", None),
        ("查看磁盘空间;exit", None),
        ("查看磁盘空间\n", None),
        ("查看 E 盘 | write-output", None),
        ("查看磁盘空间" + " " * 500, None),
    ],
)
def test_match_only_one_explicit_query(text, kind):
    assert system.match(text) == kind


def test_system_directory_resolved_by_win32_not_environment(monkeypatch):
    monkeypatch.setattr(system, "sys", SimpleNamespace(platform="other"))
    with pytest.raises(RuntimeError, match="Windows"):
        system._system_directory()
    monkeypatch.setenv("SystemRoot", "user")
    monkeypatch.setattr(system, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(GetSystemDirectory=lambda: "Windows/System32"))
    assert system._system_directory() == Path("Windows/System32")


@pytest.fixture
def process(monkeypatch):
    launch = MagicMock()
    monkeypatch.setattr(system, "_system_directory", lambda: Path("Windows/System32"))
    monkeypatch.setattr(system.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(system.subprocess, "Popen", launch)
    proc = launch.return_value.__enter__.return_value
    proc.communicate.return_value = (b"C 0 1073741824\r\nE 1073741824 2147483648\r\n", None)
    proc.poll.return_value = proc.returncode = 0
    return launch, proc


def test_no_console_profile_path_credentials_or_user_input(process, monkeypatch):
    launch, _ = process
    monkeypatch.setenv("FREEFALL_RESPONSES_API_KEY", "fake")
    progress = Mock()
    result = system.query("disk:E", Event(), progress)
    progress.assert_called_once()
    assert result.startswith("E 盘可用 1.0 / 2.0 GiB · 已用 50%\nPowerShell")
    assert "C 盘" not in result
    args = launch.call_args.args[0]
    kwargs = launch.call_args.kwargs
    assert Path(args[0]) == Path("Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    assert args[1:-1] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"]
    assert not kwargs.get("shell")
    assert kwargs["creationflags"] == 0x08000000
    assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["cwd"] == Path("Windows/System32")
    assert kwargs["env"] == {"SystemRoot": "Windows", "WINDIR": "Windows"}
    assert "C 盘可用 0.0 / 1.0 GiB" in system.query("disk", Event(), progress)
    assert args == launch.call_args.args[0]


@pytest.mark.parametrize(
    ("kind", "output", "message"),
    [
        ("version", b"10.0.22000 1", "Windows 11"),
        ("version", b"10.0.19041 1", "Windows 10"),
        ("version", b"10.0.26100 3", "Windows Server"),
        ("memory", b"2097152 8388608", "内存可用 2.0 / 8.0 GiB · 已用 75%"),
    ],
)
def test_system_result_validation_and_units(process, kind, output, message):
    _, proc = process
    proc.communicate.return_value = (output, None)
    assert system.query(kind, Event(), Mock()).startswith(message)


@pytest.mark.parametrize(
    ("kind", "output"),
    [
        ("version", b"10.0.24000 IGNORE"),
        ("memory", b"102 101"),
        ("memory", b"10 0"),
        ("memory", b"4 9_9"),
        ("memory", b"4 " + b"9" * 24),
        ("disk", b""),
        ("disk:E", b"C 5 10"),
        ("disk", b"E 1 2\nE 1 3"),
        ("disk", b"BAD -1 10"),
        ("disk", b"E 1 2\n\xff"),
    ],
)
def test_unverified_results_are_never_reported(process, kind, output):
    _, proc = process
    proc.communicate.return_value = (output, None)
    with pytest.raises(RuntimeError):
        system.query(kind, Event(), Mock())


def test_no_spawn_on_wrong_key_or_early_cancel(process):
    launch, _ = process
    for kind in ("disk:", "memory:E", "disk:E;exit", "disk:E\n", "disk:ZZ", "disk:e", "shell"):
        with pytest.raises(ValueError):
            system.query(kind, Event(), Mock())
    cancel = Event()
    with pytest.raises(InterruptedError):
        system.query("disk", cancel, lambda _: cancel.set())
    with pytest.raises(InterruptedError):
        system.query("disk", cancel, Mock())
    launch.assert_not_called()


def test_cancel_during_process_wait_terminates_only_that_process(process):
    _, proc = process
    cancel = Event()
    proc.poll.return_value = None

    def communicate(timeout=None):
        if timeout:
            assert timeout <= 0.05
            cancel.set()
            raise subprocess.TimeoutExpired("test", timeout)
        return b"", None

    proc.communicate.side_effect = communicate
    with pytest.raises(InterruptedError):
        system.query("disk", cancel, Mock())
    proc.kill.assert_called_once()
    proc.communicate.assert_called_with()


def test_cancel_as_child_exits_discards_result(process):
    _, proc = process
    cancel = Event()
    proc.communicate.side_effect = lambda **kwargs: (b"E 3 7", cancel.set())
    with pytest.raises(InterruptedError):
        system.query("disk", cancel, Mock())
    proc.kill.assert_not_called()


def test_timeout_cleans_up_child(process, monkeypatch):
    _, proc = process
    proc.poll.return_value = None
    monkeypatch.setattr(system, "_TIMEOUT", 0)
    with pytest.raises(TimeoutError):
        system.query("disk", Event(), Mock())
    proc.kill.assert_called_once()
    proc.communicate.assert_called_once_with()


def test_nonzero_exit_and_spawn_errors_do_not_relay_child_diagnostics(process):
    launch, proc = process
    proc.returncode = 2
    with pytest.raises(RuntimeError, match="无法读取"):
        system.query("disk", Event(), Mock())
    launch.side_effect = PermissionError("private information")
    with pytest.raises(RuntimeError, match="无法启动") as error:
        system.query("disk", Event(), Mock())
    assert "private" not in str(error.value)
