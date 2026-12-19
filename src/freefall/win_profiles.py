"""Windows API choices. A CC Switch reference never stores a copy of its key."""

from __future__ import annotations

import asyncio
import re
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import win_ccswitch as cc
from . import win_vault
from .config import Config, _is_loopback
from .providers import Message, get_provider
from .providers._http import aclose_all

SERVICES = {
    "responses": "Responses API",
    "compatible": "Chat Completions",
    "openai": "OpenAI · Responses",
    "openrouter": "OpenRouter · Chat",
}
OFFICIAL = {"openai": "https://api.openai.com/v1", "openrouter": "https://openrouter.ai/api/v1"}
VENDORS = {"openai": "openai", "responses": "openai", "openrouter": "openrouter", "compatible": "openai-compatible"}


@dataclass(frozen=True, slots=True)
class Profile:
    name: str
    provider: str
    url: str
    model: str
    key: str = field(default="", repr=False)
    reference: str = field(default="", repr=False)
    database: str = field(default="", repr=False)

    @property
    def description(self):
        return f"{self.name}  ·  {self.model}  /  {urlsplit(self.url).netloc}"

    def checked(self):
        if self.provider not in SERVICES:
            raise ValueError("请选择可用的接口协议。")
        if not self.name or len(self.name) > 100 or not self.name.isprintable() or not self.name.strip():
            raise ValueError("请输入简短的配置名称。")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,159}", self.model):
            raise ValueError("请填写服务商给出的模型 ID，不能包含空格。")
        try:
            parts = urlsplit(self.url)
            if (
                not parts.hostname
                or not self.url.isascii()
                or not self.url.isprintable()
                or parts.scheme not in ("http", "https")
                or parts.port == 0
                or any(c.isspace() or c in "@?#%\\" for c in self.url)
                or (parts.scheme == "http" and not _is_loopback(parts.hostname))
                or parts.netloc.endswith(":")
                or self.url.endswith(("/", "/responses", "/chat/completions"))
                or not re.fullmatch(r"[\w.\-:\[\]]+", parts.netloc)
                or any(x in (".", "..") for x in parts.path.split("/"))
                or httpx.URL(self.url).host != parts.hostname
                or self.url != OFFICIAL.get(self.provider, self.url)
            ):
                raise ValueError
        except (ValueError, httpx.InvalidURL):
            raise ValueError("请使用 HTTPS 基础地址，不含账号、密钥、参数或接口后缀。HTTP 仅允许本机。") from None
        if re.search(r"(?:sk-[\w-]{8,}|eyJ[\w-]+\.)", self.url + " " + self.name + " " + self.model):
            raise ValueError("密钥只能放在 API Key 输入框。")
        if self.reference:
            if (
                self.key
                or self.provider not in ("responses", "compatible")
                or (self.database and not Path(self.database).is_absolute())
            ):
                raise ValueError("CC Switch 引用无效，请重新导入。")
        elif (
            not self.key
            or not self.key.isascii()
            or not self.key.isprintable()
            or any(c.isspace() for c in self.key)
            or len(self.key) > 8192
            or self.key.startswith(("eyJ", "sess-", "rt_", "sk-ant-oat"))
            or self.database
        ):
            raise ValueError("请输入有效的 API Key，请勿使用登录令牌。")
        elif self.key in (self.model, self.url, self.name) or (
            len(self.key) >= 6 and any(self.key in value for value in (self.name, self.model, self.url))
        ):
            raise ValueError("密钥只能放在 API Key 输入框。")
        return self

    @classmethod
    def imported(cls, candidate: cc.Candidate, path: Path | None = None):
        return cls(
            candidate.name,
            candidate.provider,
            candidate.url,
            candidate.model,
            reference=candidate.id,
            database=str(path.absolute()) if path else "",
        ).checked()

    def secret(self):
        self.checked()
        if not self.reference:
            return self.key
        candidate = cc.Candidate(self.reference, self.name, self.provider, self.url, self.model)
        return cc.resolve(candidate, Path(self.database) if self.database else None)

    def config(self):
        self.checked()
        vendor = VENDORS[self.provider]
        return ScopedConfig(
            provider=f"{vendor}:{self.model}",
            decider="local",
            app_notes=False,
            log_sessions=False,
            bound_vendor=vendor,
            endpoint=self.url,
            credential=self.secret(),
        )


@dataclass
class ScopedConfig(Config):
    bound_vendor: str = ""
    endpoint: str = ""
    credential: str = field(default="", repr=False)

    def api_key(self, vendor):
        if vendor != self.bound_vendor or not self.credential:
            raise ValueError("模型服务和授权不一致，请重新配置。")
        return self.credential

    def api_key_source(self, vendor):
        return "Freefall" if vendor == self.bound_vendor else None

    def base_url_unchecked(self, vendor):
        if vendor != self.bound_vendor:
            raise ValueError("没有为此服务授权。")
        return self.endpoint

    def public_dict(self):
        data = super().public_dict()
        data.pop("credential", None)
        return data


@dataclass(frozen=True)
class Settings:
    profiles: tuple[Profile, ...] = ()
    active: int = -1
    initialized: bool = False

    @property
    def current(self):
        return self.profiles[self.active] if self.active >= 0 else None

    def select(self, index):
        if not -1 <= index < len(self.profiles):
            raise ValueError("找不到所选配置。")
        return replace(self, active=index, initialized=True)

    def add(self, profile):
        profile.checked()
        rows = list(self.profiles)
        for i, old in enumerate(rows):
            if (profile.reference and (old.reference, old.database) == (profile.reference, profile.database)) or (
                not profile.reference
                and not old.reference
                and (old.name, old.url, old.provider, old.model)
                == (profile.name, profile.url, profile.provider, profile.model)
            ):
                rows[i] = profile
                return Settings(tuple(rows), i, True)
        if len(rows) >= 32:
            raise ValueError("最多保存 32 个配置，请先移除不用的配置。")
        return Settings((*rows, profile), len(rows), True)

    def remove(self, index):
        if not 0 <= index < len(self.profiles):
            raise ValueError("请选择要移除的配置。")
        active = -1 if index == self.active else self.active - int(index < self.active)
        return Settings(self.profiles[:index] + self.profiles[index + 1 :], active, True)

    def save(self, *, path=None):
        if not -1 <= self.active < len(self.profiles) or len(self.profiles) > 32:
            raise ValueError("保存配置失败，请检查所选服务。")
        data = []
        for p in self.profiles:
            p.checked()
            data.append(
                dict(
                    name=p.name,
                    provider=p.provider,
                    url=p.url,
                    model=p.model,
                    key=p.key,
                    reference=p.reference,
                    database=p.database,
                )
            )
        win_vault.save({"version": 1, "profiles": data, "active": self.active}, path=path)

    @classmethod
    def load(cls, *, path=None):
        raw = win_vault.load(path=path)
        if not raw:
            return cls()
        try:
            if raw["version"] != 1 or type(raw["active"]) is not int or len(raw["profiles"]) > 32:
                raise ValueError
            rows = []
            for item in raw["profiles"]:
                if not isinstance(item, dict) or not all(isinstance(v, str) for v in item.values()):
                    raise ValueError
                rows.append(Profile(**item).checked())
            return cls(tuple(rows)).select(raw["active"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("配置内容不可用，请重新设置。") from None


def probe(profile: Profile, cancel: threading.Event, *, vision: bool = False) -> str:
    """Send a fixed, non-user sample using exactly the adapter the assistant uses."""
    from .win_assistant import _inference, sample

    if cancel.is_set():
        raise InterruptedError
    cfg = profile.config()
    start = time.monotonic()

    async def check():
        if vision:
            result = await _inference(cfg, sample(), "只返回图片中的任务编号和导出格式。", cancel, lambda _: None)
            if not ("HJ-7924" in result and "PDF" in result.upper()):
                raise ValueError("服务已响应，但未读对测试图。请确认模型支持图片。")
            return
        model = get_provider(cfg.provider, cfg)
        pieces = []
        try:
            async for part in model.stream([Message("user", "Reply with exactly OK.")], images=(), max_tokens=96):
                if cancel.is_set():
                    raise InterruptedError
                pieces.append(part)
        finally:
            await aclose_all()
        if not "".join(pieces).strip():
            raise ValueError("接口未返回文本，请核对协议和模型。")

    async def run():
        task = asyncio.create_task(check())
        try:
            async with asyncio.timeout(35):
                while not task.done():
                    if cancel.is_set():
                        raise InterruptedError
                    await asyncio.wait([task], timeout=0.08)
                task.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(run())
    except InterruptedError:
        raise
    except Exception as exc:
        reason = str(exc)
        if isinstance(exc, TimeoutError | httpx.TimeoutException):
            message = "连接超时，请检查网络或稍后再试。"
        elif re.search(r"\b(401|403)\b|拒绝认证", reason):
            message = "认证失败，请核对密钥和模型权限。"
        elif "429" in reason:
            message = "服务限流或额度不足，稍后再试。"
        elif "404" in reason:
            message = "找不到接口或模型，请检查基础地址和协议。"
        elif "未读对测试图" in reason:
            message = "服务已响应，但未读对测试图。请确认模型支持图片。"
        else:
            message = "未获得有效响应，请检查网络、模型和接口协议。"
        raise ValueError(message) from None
    if cancel.is_set():
        raise InterruptedError
    return ("识图通过" if vision else "文字连接成功") + f" · {time.monotonic() - start:.2f} 秒"
