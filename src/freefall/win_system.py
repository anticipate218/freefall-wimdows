"""Small, local, read-only queries. No typed, spoken or generated shell code."""

from __future__ import annotations

import re
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from threading import Event

_TIMEOUT = 8.0
_PREFIX = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我)?(?:(?:用|使用|在|打开|运行|通过|操作)?"
    r"(?:windows)?(?:powershell|终端|命令行)(?:中|里)?[,、]?(?:并|然后)?)?"
    r"(?:执行命令|运行命令|输入命令)?(?:查看|检查|显示|查询|查查|查|看看|看|告诉我)?(?:一下)?"
    r"(?:我(?:的)?)?(?:这台)?(?:电脑|计算机|本机)?(?:的)?"
)
_SPACE = r"(?:还剩(?:下)?|剩余|还有|可用|空闲|剩下)?(?:多少|多大)?(?:的)?(?:可用|空闲|剩余)?"
_DISK = re.compile(
    r"(?:可用|剩余|空闲)?(?:(?:各个?|每个|所有|全部|本地)(?:磁盘|硬盘|分区|盘符|盘)"
    r"|磁盘|硬盘|分区|盘符|([a-z]):?盘)(?:的)?"
    + _SPACE
    + r"(?:空间|容量|大小|存储空间|使用情况|占用情况|使用率)?(?:还剩多少|有多少|是多少)?"
)
_MEMORY = re.compile(
    _SPACE + r"(?:物理)?内存(?:的)?" + _SPACE + r"(?:容量|大小|空间|占用|使用率|使用情况|占用情况|有多少|是多少)?"
)


def match(text: str) -> str | None:
    """Only accept an entire request for a known statistic."""
    text = unicodedata.normalize("NFKC", text).casefold()
    if not text.isprintable() or len(text) > 500:
        return None
    words = re.sub(" +", "", text).rstrip("。!?.")
    words = re.sub(r"^(?:请)?(?:帮我)?(?:打开|在|点开)?(?:我(?:的)?桌面(?:上)?的?)?此电脑[,、]?(?:里面|里)?", "", words)
    body = _PREFIX.sub("", words, count=1)
    if found := _DISK.fullmatch(body):
        letter = found[1]
        return "disk:" + letter.upper() if letter else "disk"
    if _MEMORY.fullmatch(body):
        return "memory"
    if re.fullmatch(r"(?:windows(?:系统)?|系统)(?:的)?版本(?:号)?(?:是多少|是什么)?", body):
        return "version"
    return None


# ASCII only, at most 26 short records. Exclude network paths and unreadable media.
_SCRIPTS = {
    "disk": """
foreach ($d in [IO.DriveInfo]::GetDrives()) {
    if ($d.DriveType -in 'Fixed','Removable' -and $d.IsReady) {
        [Console]::WriteLine(('{0} {1} {2}' -f $d.Name[0],$d.AvailableFreeSpace,$d.TotalSize))
    }
}
""",
    "memory": """
$m = [wmi]'Win32_OperatingSystem=@'
[Console]::WriteLine(('{0} {1}' -f $m.FreePhysicalMemory,$m.TotalVisibleMemorySize))
""",
    "version": """
$os = [wmi]'Win32_OperatingSystem=@'
[Console]::WriteLine(('{0} {1}' -f $os.Version,$os.ProductType))
""",
}
_NAMES = {"disk": "磁盘空间", "memory": "可用内存", "version": "Windows 版本"}


def _system_directory() -> Path:
    if sys.platform != "win32":
        raise RuntimeError("本机系统查询需要 Windows。")
    import win32api

    return Path(win32api.GetSystemDirectory())


def _run(key: str, cancel: Event) -> bytes:
    # Resolve from the OS, never PATH, a profile, the application folder or a voice argument.
    directory = _system_directory()
    exe = directory / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = "$ErrorActionPreference='Stop'\n" + _SCRIPTS[key]
    deadline = time.monotonic() + _TIMEOUT
    with subprocess.Popen(
        [str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=directory,
        env={"SystemRoot": str(directory.parent), "WINDIR": str(directory.parent)},
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as proc:
        try:
            while not cancel.is_set():
                if time.monotonic() >= deadline:
                    raise TimeoutError("PowerShell 查询超时，已停止。")
                try:
                    output, _ = proc.communicate(timeout=0.05)
                except subprocess.TimeoutExpired:
                    continue
                if proc.returncode:
                    raise RuntimeError("PowerShell 无法读取本机信息，请检查系统权限。")
                return output
            raise InterruptedError("查询已取消。")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


def _capacity(free: str, total: str, unit: int) -> str:
    if not (free.isdecimal() and total.isdecimal() and max(len(free), len(total)) <= 20):
        raise ValueError
    available, size = int(free), int(total)
    if not 0 <= available <= size or not size:
        raise ValueError
    return f"可用 {available / unit:.1f} / {size / unit:.1f} GiB · 已用 {1 - available / size:.0%}"


def _format(key: str, drive: str, output: bytes) -> str:
    data = output.decode("ascii").strip()
    if key == "version":
        version = re.fullmatch(r"([0-9]{1,2}\.[0-9]{1,2}\.[0-9]{1,6}) ([123])", data)
        if not version:
            raise ValueError
        major, _, build = map(int, version[1].split("."))
        name = "Windows Server" if version[2] != "1" else "Windows"
        if name == "Windows" and major == 10:
            name += " 11" if build >= 22000 else " 10"
        return f"{name} · 版本 {version[1]}"
    if key == "memory":
        free, total = data.split()
        return "内存" + _capacity(free, total, 1024**2)  # WMI reports KiB.
    disks = {}
    for line in data.splitlines():
        letter, free, total = line.split()
        if not re.fullmatch("[A-Z]", letter) or letter in disks:
            raise ValueError
        disks[letter] = f"{letter} 盘" + _capacity(free, total, 1024**3)
    if drive and drive not in disks:
        raise RuntimeError(f"未找到可用的本地 {drive} 盘。")
    if not disks:
        raise RuntimeError("未找到可读取的本地磁盘。")
    return disks[drive] if drive else "\n".join(disks.values())


def query(kind: str, cancel: Event, progress: Callable[[str], None]) -> str:
    """Run one of the fixed commands in a hidden process and return a verified result."""
    if kind not in _SCRIPTS and not re.fullmatch("disk:[A-Z]", kind):
        raise ValueError("未知的系统查询。")
    if cancel.is_set():
        raise InterruptedError
    key, _, drive = kind.partition(":")
    progress(f"正在用 PowerShell 查看{_NAMES[key]}…")
    if cancel.is_set():
        raise InterruptedError
    start = time.monotonic()
    try:
        output = _run(key, cancel)
        if cancel.is_set():
            raise InterruptedError
        result = _format(key, drive, output)
    except (InterruptedError, TimeoutError):
        raise
    except OSError:
        raise RuntimeError("无法启动 Windows PowerShell，请检查系统权限。") from None
    except ValueError:
        raise RuntimeError("未能核对 PowerShell 的查询结果，请重试。") from None
    return f"{result}\nPowerShell · {time.monotonic() - start:.2f} 秒"
