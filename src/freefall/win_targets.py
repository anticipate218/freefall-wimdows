"""Window ownership for hands-free use. No captions, pixels or keyboard input."""

from __future__ import annotations

import ctypes
import ntpath
import os
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

# The native client shares all visible windows of one app instance. In
# particular, explorer.exe includes the desktop and taskbar, and terminal
# hosts and Store frame hosts can contain several unrelated applications.
_EXCLUDED = frozenset(
    "explorer applicationframehost shellhost shellexperiencehost startmenuexperiencehost "
    "searchhost searchapp searchui textinputhost taskhostw systemsettings systemsettingsadminflows "
    "lockapp logonui consent credentialuibroker securityhealthsystray sechealthui "
    "dwm winlogon rundll32 taskmgr regedit mmc dllhost svchost "
    "windowsterminal windowsterminalpreview conhost openconsole powershell powershell_ise pwsh cmd "
    "wt wsl bash mintty wezterm-gui alacritty putty conemu conemu64 python pythonw "
    "freefall freefall-windows llama-server".split()
)

# The recognition result can select a key here. It never supplies an
# executable, path, argument, file name or URL.
_ALIASES = {
    "notepad": ("记事本", "記事本", "notepad"),
    "calc": ("计算器", "計算機", "計算器", "calculator", "calc"),
    "mspaint": ("画图", "画图工具", "小画家", "小畫家", "paint", "mspaint", "microsoft paint"),
    "msedge": ("浏览器", "微软浏览器", "微软edge", "edge", "microsoft edge"),
    "chrome": ("谷歌浏览器", "chrome", "google chrome"),
    "firefox": ("火狐", "火狐浏览器", "firefox"),
    "winword": ("word", "微软word", "microsoft word"),
    "excel": ("excel", "微软excel", "microsoft excel"),
    "powerpnt": ("powerpoint", "ppt", "microsoft powerpoint"),
}
_PROGRAMS = {
    "msedge": (r"Microsoft\Edge\Application\msedge.exe",),
    "chrome": (r"Google\Chrome\Application\chrome.exe",),
    "firefox": (r"Mozilla Firefox\firefox.exe",),
    **{
        name: tuple(rf"Microsoft Office\{sub}\{name}.exe" for sub in (r"root\Office16", "Office16"))
        for name in ("winword", "excel", "powerpnt")
    },
}
_PACKAGES = {
    "notepad": ("microsoft.windowsnotepad", {"notepad"}),
    "calc": ("microsoft.windowscalculator", {"calculatorapp", "calculator"}),
    "mspaint": ("microsoft.paint", {"mspaint"}),
}


def parse_launch(text: str) -> str | None:
    """Match an entire, unambiguous app-opening utterance."""
    words = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(" 。.!！")
    match = re.fullmatch(
        r"(?:(?:请你?|請|麻烦你?)? ?(?:帮我|幫我|给我)? ?(?:打开|打開|启动|啟動)(?:一下)?|(?:please )?(?:open|launch|start) )(.+)",
        words,
    )
    if not match:
        return None
    name = match[1].strip()
    for tag, aliases in _ALIASES.items():
        if name in aliases or any(not alias.isascii() and name.replace(" ", "") == alias for alias in aliases):
            return tag
    return None


@dataclass(frozen=True)
class _Target:
    path: str
    pid: int
    born: int

    @property
    def name(self) -> str:
        return ntpath.splitext(ntpath.basename(self.path))[0]

    @property
    def instance(self) -> str:
        return f"{self.pid}:{self.born}"

    def shareable(self) -> bool:
        from .win_bridge import _target

        if self.pid in (0, os.getpid()) or not self.born or self.name.casefold() in _EXCLUDED:
            return False
        try:
            return self.path.lower().endswith(".exe") and _target(self.name) == self.name
        except ValueError:
            return False


class _Windows:
    def __init__(self):
        import pywintypes
        import win32api
        import win32con
        import win32event
        import win32gui
        import win32process

        self.gui, self.proc, self.api = win32gui, win32process, win32api
        self.flags, self.event = win32con, win32event
        self.errors = (OSError, pywintypes.error, pywintypes.com_error)
        self.system = win32api.GetSystemDirectory()
        kernel = ctypes.WinDLL("kernel32")
        dword = ctypes.c_uint32
        self.image = kernel.QueryFullProcessImageNameW
        self.image.argtypes = (ctypes.c_void_p, dword, ctypes.c_wchar_p, ctypes.POINTER(dword))
        self.times = kernel.GetProcessTimes
        self.times.argtypes = (ctypes.c_void_p,) + (ctypes.POINTER(ctypes.c_uint64),) * 4
        self.attribute = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute
        self.attribute.argtypes = (ctypes.c_void_p, dword, ctypes.c_void_p, dword)

    def _process(self, hwnd: int) -> _Target | None:
        # Same PID and FILETIME ticks as clients/windows/src/win/probe.rs.
        pid = self.proc.GetWindowThreadProcessId(hwnd)[1]
        if not pid or pid == os.getpid():
            return None
        handle = self.api.OpenProcess(self.flags.PROCESS_QUERY_LIMITED_INFORMATION | self.flags.SYNCHRONIZE, False, pid)
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = ctypes.c_uint32(len(buffer))
            times = [ctypes.c_uint64() for _ in range(4)]
            if not self.image(int(handle), 0, buffer, ctypes.byref(size)):
                return None
            if not self.times(int(handle), *(ctypes.byref(t) for t in times)):
                return None
            if self.event.WaitForSingleObject(handle, 0) != self.event.WAIT_TIMEOUT:
                return None
            return _Target(buffer.value, pid, times[0].value)
        finally:
            handle.Close()

    def target(self, hwnd: int) -> _Target | None:
        try:
            if not hwnd or not self.gui.IsWindowVisible(hwnd) or self.gui.IsIconic(hwnd):
                return None
            cloaked = ctypes.c_uint32()
            if self.attribute(hwnd, 14, ctypes.byref(cloaked), 4) or cloaked.value:  # DWMWA_CLOAKED
                return None
            left, top, right, bottom = self.gui.GetWindowRect(hwnd)
            if left >= right or top >= bottom:
                return None
            style = self.gui.GetWindowLong(hwnd, self.flags.GWL_EXSTYLE)
            if style & self.flags.WS_EX_TOOLWINDOW and not style & self.flags.WS_EX_APPWINDOW:
                return None
            owner = self._process(hwnd)
            if owner and owner.name.casefold() == "applicationframehost":
                # Match winlist::owner for Windows Store apps such as Calculator.
                if self.gui.GetClassName(hwnd) != "ApplicationFrameWindow":
                    return None
                children: list[int] = []
                self.gui.EnumChildWindows(hwnd, lambda child, _: children.append(child) or True, None)
                for child in children:
                    if self.gui.GetClassName(child) == "Windows.UI.Core.CoreWindow":
                        client = self._process(child)
                        if client is None or client.pid != owner.pid:
                            owner = client
                            break
            return owner if owner and owner.shareable() else None
        except self.errors:  # Closed window or an inaccessible process.
            return None

    def active(self) -> _Target | None:
        try:
            hwnd = self.gui.GetForegroundWindow()
            target = self.target(hwnd)
            return target if hwnd == self.gui.GetForegroundWindow() else None
        except self.errors:
            return None

    def visible(self) -> list[_Target]:
        handles: list[int] = []
        try:
            self.gui.EnumWindows(lambda hwnd, _: handles.append(hwnd) or True, None)
        except self.errors:
            return []
        return [target for hwnd in handles if (target := self.target(hwnd))]

    def names(self) -> list[str]:
        names = {}
        for target in self.visible():
            names.setdefault(target.name.casefold(), target.name)
        return sorted(names.values(), key=str.casefold)

    def start(self, tag: str) -> None:
        if tag in _PROGRAMS:
            path = next((p for p in self._programs(tag) if os.path.isfile(p)), None)
            if not path:
                raise ValueError(f"标准安装目录中没有找到 {_ALIASES[tag][0]}。")
        elif tag in _PACKAGES:
            path = ntpath.join(self.system, tag + ".exe")
        else:
            raise ValueError("不支持直接启动这个应用。")
        keep = ("SystemRoot", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "ProgramFiles")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        try:
            proc, thread, _, _ = self.proc.CreateProcess(
                path, f'"{path}"', None, None, False, 0, env, self.system, self.proc.STARTUPINFO()
            )
        except self.errors:
            raise RuntimeError("无法启动此应用，请检查 Windows 是否已安装该应用。") from None
        thread.Close()
        proc.Close()

    @staticmethod
    def _programs(tag):
        from win32com.shell import shell, shellcon

        for folder in (shellcon.CSIDL_PROGRAM_FILES, shellcon.CSIDL_PROGRAM_FILESX86):
            root = shell.SHGetFolderPath(0, folder, 0, 0)
            if ntpath.isabs(root):
                for relative in _PROGRAMS[tag]:
                    yield ntpath.join(root, relative)

    @staticmethod
    def _program_files() -> str:
        from win32com.shell import shell, shellcon

        return shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAM_FILES, 0, 0)

    def expected(self, target: _Target, tag: str) -> bool:
        # These system executables can forward activation to an existing
        # instance or a packaged Windows app with a different PID and name.
        image = ntpath.normcase(target.path)
        if tag in _PROGRAMS:
            return target.name.casefold() == tag and any(ntpath.normcase(p) == image for p in self._programs(tag))
        package, names = _PACKAGES[tag]
        if image == ntpath.normcase(ntpath.join(self.system, tag + ".exe")):
            return True
        if target.name.casefold() not in names:
            return False
        try:
            programs = self._program_files()
        except self.errors:
            return False
        if not programs:
            return False
        root = ntpath.normcase(ntpath.join(programs, "WindowsApps", ""))
        folder = image.removeprefix(root).partition("\\")[0]
        return image.startswith(root) and folder.startswith(package + "_") and folder.endswith("__8wekyb3d8bbwe")


@lru_cache(maxsize=1)
def _windows() -> _Windows:
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows 应用窗口。")
    return _Windows()


def apps() -> list[str]:
    """Visible candidate process names. The Rust client verifies ownership again."""
    return _windows().names()


def single_target(name: str) -> tuple[str, str] | None:
    """Do not silently select among separate instances with the same name."""
    choices = {t.instance: t.name for t in _windows().visible() if t.name.casefold() == name.casefold()}
    if len(choices) != 1:
        return None
    instance, stem = choices.popitem()
    return stem, instance


def foreground_target() -> tuple[str, str] | None:
    """Return the foreground application's name and native instance binding."""
    item = _windows().active()
    return (item.name, item.instance) if item else None


def foreground() -> str | None:
    current = foreground_target()
    return current[0] if current else None


def matches_foreground(name: str, instance: str) -> bool:
    current = foreground_target()
    return current is not None and current[0].casefold() == name.casefold() and current[1] == instance


class CompanionFocus:
    """Preserve a known window across a click on our own card, never guess from Z-order."""

    def __init__(self):
        self.last = None
        self._lock = threading.Lock()

    def current(self):
        if sys.platform != "win32":
            return None
        with self._lock:
            return self._resolve()

    def _resolve(self):
        w = _windows()
        try:
            hwnd = w.gui.GetForegroundWindow()
            if not hwnd:
                self.last = None
                return None
            if w.proc.GetWindowThreadProcessId(hwnd)[1] != os.getpid():
                owner = w.target(hwnd)
                if hwnd != w.gui.GetForegroundWindow():
                    self.last = None
                    return None
                self.last = (hwnd, owner)
            saved = self.last
            if not saved or not saved[1]:
                return None
            handle, owner = saved
            if (handle != hwnd and w.target(handle) != owner) or hwnd != w.gui.GetForegroundWindow():
                self.last = None
                return None
            return owner.name, owner.instance
        except w.errors:
            self.last = None
            return None


def launch_target(name: str, cancel: threading.Event) -> tuple[str, str]:
    """Start one allowlisted app, then wait for its own foreground window."""
    if name not in _ALIASES:
        raise ValueError("不支持直接启动这个应用。")
    windows = _windows()
    if cancel.is_set():
        raise InterruptedError("已取消。")
    windows.start(name)
    until = time.monotonic() + 10
    while not cancel.wait(0.1):
        target = windows.active()
        if target and windows.expected(target, name) and not cancel.is_set():
            return target.name, target.instance
        if time.monotonic() >= until:
            raise RuntimeError("应用已启动，但未确认目标窗口。请切到目标应用后再试。")
    raise InterruptedError("已取消。")


def launch(name: str, cancel: threading.Event) -> str:
    return launch_target(name, cancel)[0]
