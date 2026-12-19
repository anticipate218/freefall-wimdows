"""Synthetic CC Switch databases only. No live profile, network or UI."""

import json
import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path

import pytest

from freefall import win_ccswitch as cc

_KEY = "example-value-for-unit-tests"
_URL = "https://example.org/custom/v1"
_CONFIG = f"""
model_provider = "gateway"
model = "text-model"
[model_providers.other]
base_url = "https://ignored.example/v1"
wire_api = "chat"
[model_providers.gateway]
name = "gateway"
base_url = "{_URL}/"
wire_api = "responses"
requires_openai_auth = true
"""


def _settings(**changes):
    return {"auth": {"OPENAI_API_KEY": _KEY}, "config": _CONFIG, **changes}


def _write(path, settings, *, uid="first", name="图片", app="codex", meta=None):
    raw = settings if isinstance(settings, str) else json.dumps(settings)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT OR REPLACE INTO providers(id, name, app_type, settings_config, meta) VALUES (?,?,?,?,?)",
            (uid, name, app, raw, json.dumps(meta or {})),
        )


@pytest.fixture
def db(tmp_path, monkeypatch):
    home = tmp_path / "Windows 用户 #1"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    path = home / ".cc-switch" / "cc-switch.db"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "CREATE TABLE providers(id TEXT, name TEXT, app_type TEXT, settings_config TEXT, meta TEXT, "
            "PRIMARY KEY(id, app_type))"
        )
    return path


def test_default_path_read_only_and_no_credentials_in_list(db, monkeypatch):
    _write(db, _settings())
    _write(db, _settings(), app="claude")
    _write(db, _settings(auth={"OPENAI_API_KEY": "second-fake-key"}), uid="second")
    before = db.read_bytes()
    monkeypatch.setenv("OPENAI_API_KEY", "irrelevant")
    monkeypatch.setenv("FREEFALL_OPENAI_BASE_URL", "https://ignored.example/v1")
    first, second = cc.list_profiles()
    assert first == cc.Candidate("first", "图片", "responses", _URL, "text-model")
    assert second == replace(first, id="second")
    assert _KEY not in repr(first) + str(asdict(first))
    with pytest.raises(FrozenInstanceError):
        first.name = "different"
    assert cc.resolve(second) == "second-fake-key"
    assert cc.resolve(first) == _KEY
    assert db.read_bytes() == before
    assert list(db.parent.iterdir()) == [db]
    db.rename(db.with_suffix(".renamed"))


def test_only_read_selected_row_when_resolving(db, monkeypatch):
    _write(db, _settings(), uid="a")
    _write(db, _settings(), uid="b")
    selected = cc.list_profiles(db)[1]
    original = cc._parse
    parsed = []

    def tracked(row):
        parsed.append(row[0])
        return original(row)

    monkeypatch.setattr(cc, "_parse", tracked)
    _write(db, _settings(auth={"OPENAI_API_KEY": "rotated-value"}), uid="b")
    assert cc.resolve(selected, db) == "rotated-value"
    assert parsed == ["b"]


@pytest.mark.parametrize(
    ("settings", "meta", "provider", "url"),
    [
        (_settings(config=_CONFIG.replace("responses", "chat")), {}, "compatible", _URL),
        (_settings(), {"apiFormat": "openai_chat"}, "compatible", _URL),
        (_settings(api_format="openai_chat_completions"), {}, "compatible", _URL),
        (_settings(api_format="openai_chat"), {"apiFormat": "openai_responses"}, "responses", _URL),
        (
            _settings(config={"model": "m", "base_url": "https://example.org"}),
            {},
            "responses",
            "https://example.org/v1",
        ),
        (_settings(config={"model": "m", "base_url": _URL + "/responses"}), {}, "responses", _URL),
        (_settings(config={"model": "m", "base_url": _URL + "/chat/completions/"}), {}, "compatible", _URL),
        (_settings(config='model = "m"', baseURL=_URL), {}, "responses", _URL),
        (
            _settings(config='model = "m"', base_url="http://127.0.0.1:8181/v1"),
            {},
            "responses",
            "http://127.0.0.1:8181/v1",
        ),
        (_settings(config='model = "m"', base_url="http://[::1]:8123/v1"), {}, "responses", "http://[::1]:8123/v1"),
    ],
)
def test_real_upstream_format_and_url(db, settings, meta, provider, url):
    _write(db, settings, meta=meta)
    (item,) = cc.list_profiles(db)
    assert (item.provider, item.url) == (provider, url)
    assert cc.resolve(item, db) == _KEY


@pytest.mark.parametrize(
    "source",
    [
        {"apiKey": _KEY},
        {"api_key": _KEY},
        {"env": {"OPENAI_API_KEY": _KEY}},
        {"auth": {"OPENAI_API_KEY": _KEY, "auth_mode": "apikey"}},
    ],
)
def test_explicit_keys_and_older_database_without_meta(tmp_path, source):
    path = tmp_path / "other.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE providers(id TEXT, name TEXT, app_type TEXT, settings_config TEXT)")
        conn.execute(
            "INSERT INTO providers VALUES ('x','First','codex',?)", (json.dumps(dict(config=_CONFIG, **source)),)
        )
    (item,) = cc.list_profiles(path)
    assert cc.resolve(item, path) == _KEY


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.example/v1",
        "http://localhost.example/v1",
        "https://username:password@remote.example/v1",
        "https://example.org/v1?api_key=sensitive",
        "https://example.org/v1#sensitive",
        "https://example.org/v1/../v2",
        "https://example.org:%31",
        "https://example.org:0",
        "https://example.org:70000",
        "https://example.org:bad",
        "https://example.org#",
        "https://example.org?",
        "https://example.org/%61bc",
        "https://example.org/a b",
        "https://example.org/path\\more",
        f"https://example.org/{_KEY}/v1",
        "https://example.org/sk-123456789012345/v1",
        "https://chatgpt.com/backend-api/codex",
        "https://api.githubcopilot.com",
        "ftp://example.org/",
        "file:///folder",
        "",
    ],
)
def test_unsafe_destinations_are_skipped_even_with_environment_overrides(db, monkeypatch, url):
    monkeypatch.setenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", "1")
    _write(db, _settings(config={"model": "m", "base_url": url}))
    assert cc.list_profiles(db) == []


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        [],
        "invalid",
        '{"auth":{}, "auth":{}}',
        _settings(config="invalid TOML"),
        _settings(config=None),
        _settings(config=_CONFIG.replace('model = "text-model"', "")),
        _settings(config=_CONFIG.replace('model_provider = "gateway"', "")),
        _settings(config=_CONFIG.replace('model_provider = "gateway"', 'model_provider = "missing"')),
        _settings(config=_CONFIG.replace(_URL, "")),
        _settings(config=_CONFIG.replace("text-model", _KEY)),
        _settings(config=_CONFIG.replace("responses", "anthropic")),
        _settings(config=_CONFIG + 'experimental_bearer_token = "different"'),
        _settings(config=_CONFIG + 'env_key = "DIFFERENT_KEY"'),
        _settings(apiFormat="anthropic_messages"),
        _settings(base_url="https://different.example"),
        _settings(model="other-model"),
        _settings(env={"OPENAI_API_KEY": "different"}),
        _settings(auth={"tokens": {"access_token": "test"}}),
        _settings(auth={"OPENAI_API_KEY": _KEY, "auth_mode": "chatgpt"}),
        _settings(auth={"OPENAI_API_KEY": _KEY, "tokens": {"refresh_token": "test"}}),
        _settings(auth={"OPENAI_API_KEY": "PROXY_MANAGED"}),
        _settings(auth={"OPENAI_API_KEY": "eyJtest.oauth.session"}),
        _settings(auth={"OPENAI_API_KEY": "sess-example"}),
        _settings(auth={"OPENAI_API_KEY": "Bearer session"}),
        _settings(auth={"OPENAI_API_KEY": "bad\r\nheader"}),
        _settings(auth={"OPENAI_API_KEY": "${OPENAI_API_KEY}"}),
        _settings(auth={"OPENAI_API_KEY": ""}),
        _settings(auth={}),
    ],
)
def test_malformed_or_ambiguous_row_does_not_hide_valid_entries(db, monkeypatch, invalid):
    monkeypatch.setenv("OPENAI_API_KEY", _KEY)
    _write(db, invalid)
    _write(db, _settings(), uid="good")
    (item,) = cc.list_profiles(db)
    assert item.id == "good"


@pytest.mark.parametrize(
    "meta",
    [
        {"authBinding": {"source": "managed_account", "authProvider": "codex_oauth"}},
        {"providerType": "xai_oauth"},
        {"providerType": "codex_oauth"},
        {"providerType": "github_copilot"},
        {"githubAccountId": "unused"},
    ],
)
def test_managed_account_with_nonempty_key_is_not_importable(db, meta):
    _write(db, _settings(), meta=meta)
    assert cc.list_profiles(db) == []


def test_wal_sees_committed_edits_even_while_cc_switch_remains_open(db):
    with closing(sqlite3.connect(db)) as owner:
        owner.execute("PRAGMA journal_mode=WAL")
        _write(db, _settings())
        (candidate,) = cc.list_profiles(db)
        assert cc.resolve(candidate, db) == _KEY
        owner.execute("UPDATE providers SET name = 'new'")
        # The selection remains valid until the owner commits the change.
        assert cc.resolve(candidate, db) == _KEY
        owner.commit()
        with pytest.raises(ValueError, match="重新选择"):
            cc.resolve(candidate, db)


@pytest.mark.parametrize("field", ["id", "name", "url", "model", "provider"])
def test_cannot_resolve_a_modified_candidate(db, field):
    _write(db, _settings())
    (selected,) = cc.list_profiles(db)
    with pytest.raises(ValueError, match="重新选择") as exc:
        cc.resolve(replace(selected, **{field: _KEY}), db)
    assert _KEY not in str(exc.value)


@pytest.mark.parametrize(
    "changed", [_CONFIG.replace(_URL, "https://other.example"), _CONFIG.replace("text-model", "m"), "bad"]
)
def test_changed_record_requires_a_fresh_selection(db, changed):
    _write(db, _settings())
    (item,) = cc.list_profiles(db)
    _write(db, _settings(config=changed))
    with pytest.raises(ValueError, match="重新选择") as exc:
        cc.resolve(item, db)
    assert _KEY not in str(exc.value)


def test_missing_or_bad_database_is_never_created_or_repaired(tmp_path):
    path = tmp_path / _KEY
    with pytest.raises(ValueError, match="未找到") as exc:
        cc.list_profiles(path)
    assert _KEY not in str(exc.value) and not path.exists()
    path.write_bytes(b"not SQLite")
    with pytest.raises(ValueError, match="无法读取") as exc:
        cc.list_profiles(path)
    assert _KEY not in str(exc.value)
    assert path.read_bytes() == b"not SQLite"


def test_secrets_cannot_appear_in_names_or_identifiers(db):
    _write(db, _settings(), name=f"gateway {_KEY}")
    _write(db, _settings(), uid=_KEY)
    assert cc.list_profiles(db) == []
