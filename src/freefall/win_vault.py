"""One current-user DPAPI envelope for the Windows assistant's API profiles."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_DESCRIPTION = "Freefall API profiles v1"
_MAX_BYTES = 1024 * 1024


def _location(path: Path | None) -> Path:
    if path is not None:
        return path
    root = Path(os.environ["LOCALAPPDATA"])
    if not root.is_absolute():
        raise ValueError
    return root / "Freefall" / "profiles.dpapi"


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    # Windows readers can prevent a replace. Serialize even across app instances,
    # without leaving a lock file behind if the app closes unexpectedly.
    import win32event

    identifier = hashlib.sha256(os.fsencode(os.path.normcase(path.absolute()))).hexdigest()
    mutex = win32event.CreateMutex(None, False, "Local\\FreefallProfiles-" + identifier)
    try:
        status = win32event.WaitForSingleObject(mutex, 3000)
        if status not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise TimeoutError
        try:
            yield
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


def _replace(path: Path, ciphertext: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".profiles-", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(ciphertext)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save(data: dict, *, path: Path | None = None) -> None:
    """Replace the saved profiles only after DPAPI has protected all fields."""
    try:
        import win32crypt
        from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

        target = _location(path)
        if not isinstance(data, dict):
            raise ValueError
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(raw) > _MAX_BYTES or json.loads(raw) != data:
            raise ValueError
        protected = win32crypt.CryptProtectData(raw, _DESCRIPTION, None, None, None, CRYPTPROTECT_UI_FORBIDDEN)
        if not protected or len(protected) > _MAX_BYTES:
            raise ValueError
        with _locked(target):
            _replace(target, protected)
    except Exception:
        raise ValueError("无法加密保存 API 配置，请检查当前 Windows 账户和目录权限。") from None


def load(*, path: Path | None = None) -> dict:
    """An absent file means first launch. Corrupt or inaccessible files stay intact."""
    try:
        target = _location(path)
        with _locked(target):
            try:
                with target.open("rb") as stream:
                    protected = stream.read(_MAX_BYTES + 1)
            except FileNotFoundError:
                return {}
        if not protected or len(protected) > _MAX_BYTES:
            raise ValueError

        import win32crypt
        from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

        description, raw = win32crypt.CryptUnprotectData(protected, None, None, None, CRYPTPROTECT_UI_FORBIDDEN)
        if description != _DESCRIPTION:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except Exception:
        raise ValueError("无法读取加密的 API 配置，请使用保存时的 Windows 账户，或重新配置。") from None


def clear(*, path: Path | None = None) -> None:
    """Remove only Freefall's encrypted file, leaving imported sources alone."""
    try:
        target = _location(path)
        with _locked(target):
            target.unlink(missing_ok=True)
    except Exception:
        raise ValueError("无法清除 API 配置，请检查目录权限。") from None
