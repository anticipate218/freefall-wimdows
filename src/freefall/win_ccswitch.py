"""Read explicitly selected Codex API-key profiles from CC Switch.

CC Switch stores a JSON settings_config containing Codex's TOML config.
Only the active provider in that config can supply a destination. Never read
the live CLI login, run a credential command, or fall back to process settings.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .config import _is_loopback


@dataclass(frozen=True, slots=True)
class Candidate:
    """Only displayable values may outlive a scan."""

    id: str
    name: str
    provider: str
    url: str
    model: str


def _unique(items: list[tuple]) -> dict:
    data = dict(items)
    if len(data) != len(items):
        raise ValueError
    return data


def _object(value) -> dict:
    if not isinstance(value, dict):
        raise ValueError
    return value


def _text(value) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError
    return value.strip()


def _one(*values) -> str:
    # Do not pair a key with a guessed destination or silently choose between
    # inconsistent copies left by a partial migration.
    choices = {_text(v) for v in values if v is not None}
    if len(choices) != 1:
        raise ValueError
    return choices.pop()


def _key(settings: dict, config: dict, active: dict, meta: dict) -> str:
    auth = _object(settings.get("auth", {}))
    env = _object(settings.get("env", {}))
    # Managed accounts can have a nonempty placeholder in OPENAI_API_KEY.
    binding = _object(meta.get("authBinding", {}))
    if (
        binding.get("source", "provider_config") != "provider_config"
        or meta.get("githubAccountId")
        or meta.get("providerType") in ("codex_oauth", "github_copilot", "xai_oauth")
    ):
        raise ValueError
    for source in (settings, auth, meta):
        if any(source.get(k) for k in ("tokens", "access_token", "refresh_token", "id_token", "managedAccountId")):
            raise ValueError
        if source.get("auth_mode", "apikey") not in ("apikey", "api_key"):
            raise ValueError
    key = _one(
        auth.get("OPENAI_API_KEY"),
        env.get("OPENAI_API_KEY"),
        settings.get("apiKey"),
        settings.get("api_key"),
        config.get("apiKey"),
        config.get("api_key"),
    )
    if (
        not key.isascii()
        or any(c.isspace() or c in "*$<>{}" for c in key)
        or key.lower() in ("proxy_managed", "sk-your-api-key-here", "your_api_key")
        or key.startswith(("eyJ", "sess-", "rt_", "sk-ant-oat"))
        or active.get("experimental_bearer_token", key) != key
        or active.get("env_key", "OPENAI_API_KEY") != "OPENAI_API_KEY"
    ):
        raise ValueError
    return key


def _destination(url: str, wire: str | None) -> tuple[str, str]:
    parts = urlsplit(url)
    if (
        not parts.hostname
        or parts.hostname.rstrip(".") in ("chatgpt.com", "chat.openai.com", "api.githubcopilot.com")
        or parts.scheme not in ("https", "http")
        or (parts.scheme == "http" and not _is_loopback(parts.hostname))
        or parts.port == 0
        or parts.netloc.endswith(":")
        or any(c.isspace() or c in "@?#%\\" for c in url)
        or any(segment in (".", "..") for segment in parts.path.split("/"))
    ):
        raise ValueError
    url = url.rstrip("/")
    endpoint = None
    for suffix, kind in (("/chat/completions", "compatible"), ("/responses", "responses")):
        if url.endswith(suffix):
            endpoint = kind
            url = url.removesuffix(suffix)
            break
    # CC Switch adds /v1 to a bare origin, preserving custom path prefixes.
    if not parts.path.strip("/"):
        url += "/v1"
    if wire is None:
        return endpoint or "responses", url
    protocol = _text(wire).lower().replace("-", "_")
    if protocol in ("chat", "chat_completions", "openai_chat", "openai_chat_completions"):
        provider = "compatible"
    elif protocol in ("responses", "openai_responses"):
        provider = "responses"
    else:
        raise ValueError
    if endpoint and endpoint != provider:
        raise ValueError
    return provider, url


def _parse(row: tuple) -> tuple[Candidate, str]:
    identifier, name, raw, metadata = row
    settings = _object(json.loads(raw, object_pairs_hook=_unique))
    meta = _object(json.loads(metadata, object_pairs_hook=_unique))
    config = settings.get("config", {})
    config = tomllib.loads(config) if isinstance(config, str) else _object(config)
    providers = _object(config.get("model_providers", {}))
    active = _object(providers[_text(config.get("model_provider"))]) if providers else {}
    key = _key(settings, config, active, meta)
    url = _one(active.get("base_url"), config.get("base_url"), settings.get("base_url"), settings.get("baseURL"))
    # The Codex client may speak Responses to CC Switch while the actual
    # upstream expects Chat Completions. Use its stored upstream format first.
    wire = active.get("wire_api", config.get("wire_api"))
    for source in (meta, settings):
        if "apiFormat" in source or "api_format" in source:
            wire = _one(source.get("apiFormat"), source.get("api_format"))
            break
    provider, url = _destination(url, wire)
    model = _one(config.get("model"), settings.get("model"))
    values = (_text(identifier), _text(name), url, model)
    if any(key in v or re.search(r"\b(?:sk-[\w-]{8,}|eyJ[\w-]+\.)", v) for v in values):
        raise ValueError
    if identifier != values[0] or any(c.isspace() for c in model):
        raise ValueError
    return Candidate(identifier, values[1], provider, url, model), key


@contextmanager
def _rows(path: Path | None, identifier: str | None = None) -> Iterator[sqlite3.Cursor]:
    try:
        location = path if path is not None else Path.home() / ".cc-switch" / "cc-switch.db"
        if str(location).startswith(("\\\\", "//")) or not location.is_file():
            raise FileNotFoundError
        uri = location.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            columns = {row[1] for row in db.execute("PRAGMA table_info(providers)")}
            meta = "coalesce(nullif(meta,''),'{}')" if "meta" in columns else "'{}'"
            sql = f"SELECT id, name, settings_config, {meta} FROM providers WHERE app_type = 'codex'"
            if identifier is None:
                yield db.execute(sql + " ORDER BY name, id")
            else:
                yield db.execute(sql + " AND id = ? LIMIT 2", (identifier,))
    except FileNotFoundError:
        raise ValueError("未找到 CC Switch 数据库，请选择 cc-switch.db 文件。") from None
    except (OSError, sqlite3.Error, RuntimeError, UnicodeError):
        raise ValueError("无法读取 CC Switch 数据库，请检查文件、版本和访问权限后重试。") from None


def list_profiles(path: Path | None = None) -> list[Candidate]:
    """List usable API-key entries without retaining keys or changing CC Switch."""
    candidates = []
    with _rows(path) as rows:
        for row in rows:
            try:
                candidates.append(_parse(row)[0])
            except (ValueError, TypeError, KeyError, RecursionError):
                continue
    return candidates


def resolve(candidate: Candidate, path: Path | None = None) -> str:
    """Re-read only the selected profile. Require another selection if it changed."""
    with _rows(path, candidate.id) as rows:
        try:
            (row,) = rows
            current, key = _parse(row)
            if current == candidate:
                return key
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
    raise ValueError("所选 CC Switch 配置已更改或失效，请刷新后重新选择。")
