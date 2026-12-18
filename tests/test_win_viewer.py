"""Only file fixtures and mocked viewer launches. No real application or window access."""

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from freefall import win_viewer as view


@pytest.fixture
def windows(monkeypatch, tmp_path):
    system = tmp_path / "System32"
    programs = tmp_path / "Program Files"
    api = Mock(system=str(system), errors=(OSError,))
    api.flags = SimpleNamespace(STARTF_USESHOWWINDOW=1, SW_SHOWNOACTIVATE=4, CREATE_UNICODE_ENVIRONMENT=1024)
    api.proc.STARTUPINFO.return_value = SimpleNamespace(dwFlags=0)
    api.proc.CreateProcess.return_value = Mock(), Mock(), 100, 101
    api.target.return_value = SimpleNamespace(path=str(system / "notepad.exe"))
    api.expected.return_value = True
    api.gui.GetWindowText.return_value = "查询结果.txt - 记事本"
    api.gui.EnumWindows.side_effect = lambda cb, arg: [
        cb(i, arg) for i in ([1, 2] if api.proc.CreateProcess.called else [1])
    ]
    monkeypatch.setattr(view.win_targets, "_windows", lambda: api)
    monkeypatch.setattr(view, "_folders", lambda: ((programs,), tmp_path / "Preview"))
    monkeypatch.setattr(view, "_TIMEOUT", 0)
    return api


def artifact(tmp_path, extension="txt"):
    path = tmp_path / ("查询结果." + extension)
    path.write_text("<title>报告 &amp; 结果 · Freefall</title>", encoding="utf8")
    return path


def program(relative):
    (root,), _ = view._folders()
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def test_note_closes_handles_limits_env_and_ignores_existing_windows(windows, tmp_path, monkeypatch):
    path = artifact(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("FREEFALL_RESPONSES_API_KEY", "fixture")
    monkeypatch.setenv("USERNAME", "test")
    assert "已确认" in view.open_file(path, threading.Event(), stamp=view.capture(path))
    exe, cmd, _, _, inherit, _, env, cwd, startup = windows.proc.CreateProcess.call_args.args
    assert Path(exe) == Path(windows.system) / "notepad.exe"
    assert str(path) in cmd and not inherit and cwd == windows.system
    assert "fixture" not in env.values() and env["USERNAME"] == "test"
    assert startup.wShowWindow == 4
    for handle in windows.proc.CreateProcess.return_value[:2]:
        handle.Close.assert_called_once()
    windows.gui.GetWindowText.assert_called_once_with(2)
    windows.gui.SetForegroundWindow.assert_not_called()


def test_edge_uses_private_profile_and_escaped_file_url(windows, tmp_path):
    path = artifact(tmp_path, "html")
    edge = program("Microsoft/Edge/Application/msedge.exe")
    windows.target.return_value = SimpleNamespace(path=str(edge))
    windows.gui.GetWindowText.return_value = "报告 & 结果 · Freefall"
    assert "已确认Edge" in view.open_file(path, threading.Event())
    exe, cmd, *_ = windows.proc.CreateProcess.call_args.args
    assert exe == str(edge)
    assert "--app=" + path.as_uri() in cmd
    assert "--user-data-dir=" in cmd and "--disable-sync" in cmd


@pytest.mark.parametrize(
    ("extension", "executable", "flag"), [("xlsx", "EXCEL.EXE", "/x"), ("docx", "WINWORD.EXE", "/n")]
)
def test_office_launches_new_instance(windows, tmp_path, extension, executable, flag):
    path = artifact(tmp_path, extension)
    office = program("Microsoft Office/root/Office16/" + executable)
    windows.target.return_value = SimpleNamespace(path=str(office))
    windows.gui.GetWindowText.return_value = path.name + " - Office"
    assert "已确认" in view.open_file(path, threading.Event())
    exe, cmd, *_ = windows.proc.CreateProcess.call_args.args
    assert exe == str(office) and flag in cmd and str(path) in cmd


def test_calc_uses_separate_read_only_profile(windows, tmp_path):
    path = artifact(tmp_path, "xlsx")
    office = program("LibreOffice/program/soffice.exe")
    windows.gui.IsWindowVisible.return_value = True
    windows.gui.IsIconic.return_value = False
    windows._process.return_value = SimpleNamespace(path=str(office.with_suffix(".bin")))
    windows.gui.GetWindowText.return_value = path.name + " (只读) - LibreOffice Calc"
    assert "已确认LibreOffice" in view.open_file(path, threading.Event())
    exe, cmd, *_ = windows.proc.CreateProcess.call_args.args
    assert exe == str(office) and "--view" in cmd
    assert "-env:UserInstallation=" in cmd and "Preview" in cmd


@pytest.mark.parametrize("kind", ["hidden", "minimized", "other", "vanished"])
def test_libreoffice_does_not_look_at_unrelated_captions(windows, tmp_path, kind):
    path = artifact(tmp_path, "docx")
    office = program("LibreOffice/program/soffice.exe")
    windows.gui.IsWindowVisible.return_value = kind != "hidden"
    windows.gui.IsIconic.return_value = kind == "minimized"
    if kind == "vanished":
        windows._process.side_effect = OSError
    else:
        image = tmp_path / "soffice.bin" if kind == "other" else office
        windows._process.return_value = SimpleNamespace(path=str(image))
    assert "尚未确认" in view.open_file(path, threading.Event())
    windows.gui.GetWindowText.assert_not_called()


@pytest.mark.parametrize("kind", ["html", "xlsx", "docx"])
def test_no_association_fallback(windows, tmp_path, kind):
    with pytest.raises(FileNotFoundError):
        view.open_file(artifact(tmp_path, kind), threading.Event())
    windows.proc.CreateProcess.assert_not_called()


@pytest.mark.parametrize("kind", ["exe", "lnk", "html.exe", "docm", "xlsx.cmd", "bat", "py", "url"])
def test_denies_other_filetypes(windows, tmp_path, kind):
    with pytest.raises(ValueError):
        view.open_file(artifact(tmp_path, kind), threading.Event())
    windows.proc.CreateProcess.assert_not_called()


def test_refuses_hard_link(windows, tmp_path):
    path = artifact(tmp_path)
    (tmp_path / "mirror.txt").hardlink_to(path)
    with pytest.raises(ValueError):
        view.open_file(path, threading.Event())
    windows.proc.CreateProcess.assert_not_called()


@pytest.mark.parametrize("change", ["rename", "content", "identity"])
def test_replaced_after_generation(windows, tmp_path, change):
    path = artifact(tmp_path)
    stamp = view.capture(path)
    if change == "rename":
        path = path.rename(tmp_path / "新文件.txt")
    elif change == "content":
        path.write_text("modified", encoding="utf-8")
    else:
        path.rename(tmp_path / "old.txt")
        artifact(tmp_path)
    with pytest.raises(ValueError):
        view.open_file(path, threading.Event(), stamp=stamp)
    windows.proc.CreateProcess.assert_not_called()


def test_existing_unrelated_and_invisible_windows_are_ignored(windows, tmp_path):
    windows.expected.return_value = False
    assert "尚未确认" in view.open_file(artifact(tmp_path), threading.Event())
    windows.gui.GetWindowText.assert_not_called()


@pytest.mark.parametrize("title", ["查询结果.txt.bak", "其他文件", "查询结果 (2).txt - 记事本"])
def test_another_document_is_not_a_confirmation(windows, tmp_path, title):
    windows.gui.GetWindowText.return_value = title
    assert "尚未确认" in view.open_file(artifact(tmp_path), threading.Event())


def test_pid_change_after_title_read(windows, tmp_path):
    windows.target.side_effect = ["old", "new"]
    assert "尚未确认" in view.open_file(artifact(tmp_path), threading.Event())


def test_cancel_before_launch(windows, tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError):
        view.open_file(artifact(tmp_path), cancel)
    windows.proc.CreateProcess.assert_not_called()


def test_cancel_while_waiting_leaves_viewer_untouched(windows, tmp_path):
    cancel = threading.Event()

    def start(*args):
        cancel.set()
        return Mock(), Mock(), 100, 101

    windows.proc.CreateProcess.side_effect = start
    with pytest.raises(InterruptedError):
        view.open_file(artifact(tmp_path), cancel)
    windows.gui.GetWindowText.assert_not_called()
    windows.proc.TerminateProcess.assert_not_called()
