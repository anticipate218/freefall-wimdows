"""Launch a task's generated artifact with a fixed local viewer, without shell associations."""

from __future__ import annotations

import hashlib
import html
import os
import re
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import win_targets

_KINDS = {".html", ".txt", ".xlsx", ".docx"}
_ENV = {
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMDATA",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "HOMEDRIVE",
    "HOMEPATH",
    "USERNAME",
}
_TIMEOUT = 6.0


@dataclass(frozen=True)
class FileStamp:
    path: Path
    identity: tuple[int, int]
    digest: bytes


def _local(path: Path) -> bool:
    if sys.platform != "win32":
        return True
    import win32file

    return bool(re.fullmatch(r"[a-zA-Z]:", path.drive)) and win32file.GetDriveType(path.anchor) in (2, 3)


def capture(path: Path) -> FileStamp:
    """Keep this receipt within one workflow and pass it back when opening its output."""
    if (
        not path.is_absolute()
        or path.suffix.lower() not in _KINDS
        or not _local(path)
        or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])
    ):
        raise ValueError("仅可打开本次生成的本地网页、文本、表格或文档。")
    for parent in reversed(path.parents):
        if getattr(parent.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or parent.is_symlink():
            raise ValueError("不能通过链接目录打开文件。")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("只能打开本次生成的普通文件。")
    with path.open("rb") as f:
        if not os.path.samestat(info, os.fstat(f.fileno())):
            raise ValueError("文件已变化，取消打开。")
        digest = hashlib.file_digest(f, "sha256").digest()
    return FileStamp(path, (info.st_dev, info.st_ino), digest)


@dataclass(frozen=True)
class _Viewer:
    name: str
    exe: Path
    args: tuple[str, ...]

    def owner(self, windows, hwnd):
        # The automation allowlist deliberately excludes .bin processes.
        # Check soffice.bin for this read-only receipt without changing it.
        if self.name == "LibreOffice":
            if not windows.gui.IsWindowVisible(hwnd) or windows.gui.IsIconic(hwnd):
                return None
            target = windows._process(hwnd)
            if target and Path(target.path) in (self.exe, self.exe.with_name("soffice.bin")):
                return target
            return None
        target = windows.target(hwnd)
        if not target:
            return None
        if self.name == "记事本":
            return target if windows.expected(target, "notepad") else None
        return target if Path(target.path) == self.exe else None


def _folders():
    from win32com.shell import shell, shellcon

    def known(code):
        value = shell.SHGetFolderPath(0, code, 0, 0)
        if not value or not Path(value).is_absolute():
            raise RuntimeError("找不到 Windows 应用目录。")
        return Path(value)

    roots = (known(shellcon.CSIDL_PROGRAM_FILES), known(shellcon.CSIDL_PROGRAM_FILESX86))
    return roots, known(shellcon.CSIDL_LOCAL_APPDATA) / "Freefall" / "Preview"


def _select(path: Path, windows) -> _Viewer:
    kind = path.suffix.lower()
    if kind == ".txt":
        return _Viewer("记事本", Path(windows.system) / "notepad.exe", (str(path),))
    roots, profile = _folders()
    if kind == ".html":
        for root in roots:
            edge = root / "Microsoft/Edge/Application/msedge.exe"
            if edge.is_file():
                return _Viewer(
                    "Edge",
                    edge,
                    (
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-sync",
                        "--disable-background-networking",
                        "--disable-extensions",
                        f"--user-data-dir={profile / 'Edge'}",
                        "--app=" + path.as_uri(),
                    ),
                )
        raise FileNotFoundError("没有找到 Microsoft Edge，请手动打开保存的 HTML。")
    excel = kind == ".xlsx"
    name, exe, flags = ("Excel", "EXCEL.EXE", ("/x", "/r")) if excel else ("Word", "WINWORD.EXE", ("/n", "/m", "/q"))
    for root in roots:
        for folder in ("Microsoft Office/root/Office16", "Microsoft Office/Office16"):
            office = root / folder / exe
            if office.is_file():
                return _Viewer(name, office, (*flags, str(path)))
    for root in roots:
        office = root / "LibreOffice/program/soffice.exe"
        if office.is_file():
            return _Viewer(
                "LibreOffice",
                office,
                (
                    "-env:UserInstallation=" + (profile / "LibreOffice").as_uri(),
                    "--nologo",
                    "--norestore",
                    "--view",
                    str(path),
                ),
            )
    raise FileNotFoundError(f"没有找到 {name} 或 LibreOffice，文件已保存，可手动打开。")


def _start(viewer: _Viewer, windows):
    # Supply the executable separately and never inherit handles or API settings.
    startup = windows.proc.STARTUPINFO()
    startup.dwFlags |= windows.flags.STARTF_USESHOWWINDOW
    startup.wShowWindow = windows.flags.SW_SHOWNOACTIVATE
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV}
    command = subprocess.list2cmdline([str(viewer.exe), *viewer.args])
    try:
        process, thread, _, _ = windows.proc.CreateProcess(
            str(viewer.exe),
            command,
            None,
            None,
            False,
            windows.flags.CREATE_UNICODE_ENVIRONMENT,
            env,
            str(viewer.exe.parent),
            startup,
        )
    except windows.errors:
        raise RuntimeError(f"无法启动{viewer.name}，文件已保存。") from None
    thread.Close()
    process.Close()


def _handles(windows):
    result = set()
    windows.gui.EnumWindows(lambda hwnd, _: result.add(hwnd) or True, None)
    return result


def _titles(path):
    if path.suffix.lower() == ".html":
        with path.open("r", encoding="utf-8-sig") as f:
            match = re.search(r"<title>([^<]+)</title>", f.read(8192), re.I)
        return (html.unescape(match[1]).strip(),) if match else (path.name,)
    return path.name, path.stem


def _seen(windows, viewer, previous, titles):
    for hwnd in _handles(windows) - previous:
        try:
            owner = viewer.owner(windows, hwnd)
            if not owner:
                continue
            caption = windows.gui.GetWindowText(hwnd)
            if viewer.owner(windows, hwnd) != owner:
                continue
        except windows.errors:
            continue
        if any(
            t
            and (
                caption == t or caption.startswith((t + " - ", t + " — ", t + " [", t + " (只读)", t + " (read-only)"))
            )
            for t in titles
        ):
            return True
    return False


def open_file(path: Path, cancel: threading.Event, *, stamp: FileStamp | None = None) -> str:
    """The caller selects a Path only from the current run's freshly generated files."""
    if cancel.is_set():
        raise InterruptedError("已停止")
    if stamp is not None and stamp.path != path:
        raise ValueError("无法核对本次生成的文件。")
    initial = capture(path)
    if stamp is not None and initial != stamp:
        raise ValueError("文件已变化，取消打开。")
    windows = win_targets._windows()
    viewer = _select(path, windows)
    previous = _handles(windows)
    titles = _titles(path)
    if initial != capture(path):
        raise ValueError("文件已变化，取消打开。")
    if cancel.is_set():
        raise InterruptedError("已停止")
    _start(viewer, windows)
    deadline = time.monotonic() + _TIMEOUT
    while not cancel.wait(0.08):
        if _seen(windows, viewer, previous, titles):
            return f"已确认{viewer.name}新窗口 · {path.name}"
        if time.monotonic() >= deadline:
            return f"已请求{viewer.name}打开 {path.name}，尚未确认新窗口。"
    raise InterruptedError("已停止等待，已打开的应用将保留。")
