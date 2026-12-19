"""Exercise real Windows DPAPI exclusively against temporary, synthetic profiles."""

import json
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from freefall import win_vault as vault

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires current-user Windows DPAPI")
KEY = "synthetic-profile-key-test-only"
PROFILE = {"active": "图片", "profiles": [{"name": "图片", "api_key": KEY, "base_url": "https://test.invalid/v1"}]}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def test_first_run_round_trip_overwrite_and_clear(tmp_path):
    path = tmp_path / "Freefall" / "profiles.dpapi"
    assert vault.load() == {}
    vault.clear()
    assert not path.parent.exists()
    vault.save(PROFILE)
    assert vault.load() == PROFILE
    assert list(path.parent.iterdir()) == [path]
    ciphertext = path.read_bytes()
    for field in (KEY, "图片", "test.invalid"):
        assert field.encode() not in ciphertext
        assert field.encode("utf-16-le") not in ciphertext
    vault.save(PROFILE)
    assert path.read_bytes() != ciphertext
    vault.save({"local": True})
    assert vault.load() == {"local": True}
    sibling = path.parent / "keep-me"
    sibling.touch()
    vault.clear()
    vault.clear()
    assert vault.load() == {}
    assert list(path.parent.iterdir()) == [sibling]


def test_dpapi_uses_current_user_without_prompts(monkeypatch, tmp_path):
    import win32crypt
    from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

    protect = win32crypt.CryptProtectData
    unprotect = win32crypt.CryptUnprotectData
    flags = []

    def record(function):
        def wrapped(*args):
            flags.append(args[-1])
            return function(*args)

        return wrapped

    monkeypatch.setattr(win32crypt, "CryptProtectData", record(protect))
    monkeypatch.setattr(win32crypt, "CryptUnprotectData", record(unprotect))
    path = tmp_path / "自定义" / "vault"
    vault.save(PROFILE, path=path)
    assert vault.load(path=path) == PROFILE
    assert flags == [CRYPTPROTECT_UI_FORBIDDEN, CRYPTPROTECT_UI_FORBIDDEN]
    assert vault.load() == {}
    vault.clear(path=path)
    assert not path.exists()


@pytest.mark.parametrize("problem", ["damaged", "foreign", "empty", "oversize", "invalid_json", "wrong_type"])
def test_invalid_profile_is_preserved(tmp_path, problem):
    import win32crypt
    from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN

    path = tmp_path / "vault"
    if problem == "damaged":
        vault.save(PROFILE, path=path)
        raw = bytearray(path.read_bytes())
        raw[-1] ^= 1
    elif problem in ("oversize", "empty"):
        raw = b"x" * (vault._MAX_BYTES + 1) if problem == "oversize" else b""
    else:
        payload = {"foreign": json.dumps(PROFILE), "invalid_json": KEY, "wrong_type": json.dumps([KEY])}[problem]
        name = "Another product" if problem == "foreign" else vault._DESCRIPTION
        raw = win32crypt.CryptProtectData(payload.encode(), name, None, None, None, CRYPTPROTECT_UI_FORBIDDEN)
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="读取") as error:
        vault.load(path=path)
    assert KEY not in "".join(traceback.format_exception(error.value))
    assert path.read_bytes() == raw


@pytest.mark.parametrize("data", [[KEY], {KEY: object()}, {KEY: float("nan")}, {1: KEY}, {KEY: "x" * 1_048_576}])
def test_refuse_data_that_cannot_round_trip(tmp_path, data):
    path = tmp_path / "vault"
    vault.save(PROFILE, path=path)
    with pytest.raises(ValueError, match="保存") as error:
        vault.save(data, path=path)
    assert KEY not in str(error.value)
    assert vault.load(path=path) == PROFILE


def test_failed_replace_leaves_previous_file_and_no_plaintext(tmp_path, monkeypatch):
    path = tmp_path / "vault"
    vault.save({"old": True}, path=path)
    original = path.read_bytes()
    pending = []

    def denied(temporary, target):
        pending.append((temporary.parent, target, temporary.read_bytes()))
        raise PermissionError(KEY)

    monkeypatch.setattr(Path, "replace", denied)
    with pytest.raises(ValueError, match="保存") as error:
        vault.save(PROFILE, path=path)
    assert KEY not in "".join(traceback.format_exception(error.value))
    assert len(pending) == 1
    parent, target, ciphertext = pending[0]
    assert parent == tmp_path and target == path and ciphertext and KEY.encode() not in ciphertext
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == original
    assert vault.load(path=path) == {"old": True}


def test_busy_clear_has_a_safe_error(tmp_path, monkeypatch):
    path = tmp_path / "vault"
    vault.save(PROFILE, path=path)

    def denied(*args, **kwargs):
        raise PermissionError(KEY)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", denied)
        with pytest.raises(ValueError, match="清除") as error:
            vault.clear(path=path)
    assert KEY not in "".join(traceback.format_exception(error.value))
    assert vault.load(path=path) == PROFILE


def test_concurrent_saves_return_complete_profiles(tmp_path):
    path = tmp_path / "vault"
    profiles = [{"active": i, "key": KEY * (i + 1)} for i in range(24)]

    def round_trip(profile):
        vault.save(profile, path=path)
        return vault.load(path=path)

    with ThreadPoolExecutor(max_workers=8) as pool:
        observed = list(pool.map(round_trip, profiles))
    assert all(profile in profiles for profile in observed)
    assert list(tmp_path.iterdir()) == [path]
