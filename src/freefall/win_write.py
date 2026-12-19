"""Create new, editable Word documents from a single request without desktop input."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import unicodedata
from pathlib import Path

from . import win_docx
from .providers import Message, get_provider
from .providers._http import aclose_all
from .providers.openai_compatible import OpenAICompatibleProvider
from .win_local import LocalConfig

_KIND = re.compile(
    r"文档|文件(?!夹)|剧本|短剧|报告|方案|计划书?|发言稿|演讲稿|小说|故事|文章|作文|策划|邀请函|说明书|申请书|心得|散文|简历|通知|总结|教案|诗歌?|word\b|docx\b",
    re.I,
)
_VERB = re.compile(
    r"写|创作|拟定|拟一|起草|生成|新建|制作|做一|建个|编一|撰一|整理成|出一|create\b|write\b|draft\b", re.I
)
_SCRIPT = re.compile(r"剧本|短剧|剧作|screenplay", re.I)
_BLOCK = re.compile(
    r"^\s*(title|subtitle|heading|body|bullet|scene|action|speaker|dialogue|end|finish)\s*[|｜]\s*(.*?)\s*$", re.I
)
_GUIDE = """你是一位中文编辑。按用户要求直接创作一份完整、可以交给读者的成品。你只负责写作，不操作电脑。
用户未给主题细节时请自行拟题和构思。标题用简短中文，不带书名号、句号或装饰。正文有具体细节，删掉套话。
严禁用“此处填写”“略”“待补充”或省略号代替内容。不要虚构真实统计或引用。不要声称已保存文件。
每行用一个英文标签和半角竖线开头，竖线后是段落文字。不要 Markdown、代码框、空行、页码或额外解释。
第一行 title|标题。第二行可用 subtitle|副标题。最后一行必须为 finish|完成。
普通文稿用 heading|章节名、body|正文段落、bullet|条目。无特别要求写 600 到 1000 汉字，文章需有结尾。
剧本用 subtitle|体裁与时长、heading|人物、body|人物及简洁介绍、scene|场次 地点 内外 日夜、
action|可见的动作、speaker|说话人、dialogue|台词。speaker 与 dialogue 必须逐行成对，每次说话都写角色行。
剧本最后写 end|剧终，再写 finish|完成。剧本默认写 3 到 4 场，2 到 3 位成年角色，约 750 到 1100 汉字。
开场出现具体矛盾，人物有不同欲望。用动作与自然对白推进，用结尾的具体选择呼应开场。避免旁白说教。
除非用户明确要求，不写前言、梗概、导演阐释或写作建议。"""


def requested(text: str) -> bool:
    from .win_dialog import supplied_text

    if supplied_text(text):
        return False
    line = re.sub(r"\s+", "", text)
    if re.search(r"文件夹|目录结构|^请?(?:不要|别|勿|不必)|^新建(?:一个)?空白", line):
        return False
    if re.search(
        r"^(?:如何|怎么|请问|教我|不要|别|取消|不用|请勿|停止|听写|输入文字|输入文本)|[?？]$|不要(?:写|建|创作|生成|保存)",
        line,
    ):
        return False
    return bool(_KIND.search(line) and _VERB.search(text))


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError("任务已取消。")


def destination(text: str) -> str:
    # No path or output format from a model is accepted.
    if re.search(
        r"[A-Za-z][:：][\\/]|\\\\|[A-Za-z]盘|下载目录|其他文件夹|覆盖|替换原|发送给|发给|上传|删除|邮件发|(?<![a-z])(?:pdf|pptx?|xlsx?|txt)(?![a-z])",
        text,
        re.I,
    ):
        raise ValueError("写作任务只新建 Word 文档，可选桌面或文档目录，不覆盖、发送或删除文件。")
    if re.search(r"根据(?:当前|这份|已有|屏幕)|读取|现有文件|打开.*(?:文档|文件)|修改原|之前的文件", text):
        raise ValueError("新建文稿不会读取已有文件，请直接说明写作主题和要求。")
    return "文档" if re.search(r"(?:我的文档|文档目录|文档文件夹)", text) and "桌面" not in text else "桌面"


def folder(location):
    from win32com.shell import shell, shellcon

    code = shellcon.CSIDL_DESKTOPDIRECTORY if location == "桌面" else shellcon.CSIDL_PERSONAL
    path = Path(shell.SHGetFolderPath(0, code, 0, 0))
    if not path.is_absolute() or not path.is_dir():
        raise RuntimeError("找不到 Windows 保存目录。")
    return path


def parse(raw: str, script: bool):
    """Validate a finished stream before touching the destination folder."""
    rows = []
    for line in raw.splitlines():
        if not line.strip() or line.strip().startswith("```"):
            continue
        match = _BLOCK.fullmatch(line)
        if not match or not match[2] or len(match[2]) > 3500 or len(rows) >= 450:
            raise ValueError("文稿格式不完整")
        rows.append((match[1].lower(), match[2]))
    if len(rows) < 3 or rows[0][0] != "title" or rows[-1] != ("finish", "完成"):
        raise ValueError("缺少标题或结束标记")
    title = rows[0][1].strip("《》「」“” ")
    blocks = rows[1:-1]
    if not 1 <= len(title) <= 96 or not title.isprintable() or any(k in ("title", "finish") for k, _ in blocks):
        raise ValueError("文稿标题不规范")
    kinds = [k for k, _ in blocks]
    if not set(kinds).intersection({"body", "dialogue", "bullet", "action"}):
        raise ValueError("没有正文")
    if script:
        if "scene" not in kinds or "dialogue" not in kinds or kinds[-1] != "end":
            raise ValueError("剧本缺少场次、对白或结尾")
        for i, tag in enumerate(kinds):
            if tag == "speaker" and (i + 1 >= len(kinds) or kinds[i + 1] != "dialogue"):
                raise ValueError("角色与对白没有成对")
            if tag == "dialogue" and (not i or kinds[i - 1] != "speaker"):
                raise ValueError("对白没有角色")
    return title, blocks


_COMMON = r"""
char ::= [^\x00-\x1f|]
title ::= "title|" char{1,32} "\n"
text ::= char{1,150} "\n"
"""
_PLAY = r"""root ::= title ("subtitle|" text)? ("heading|人物\n" ("body|" text){1,4})? scene scene scene? scene? "end|剧终\nfinish|完成"
scene ::= "scene|" text "action|" text pair pair ("action|" text | pair){0,7}
pair ::= "speaker|" char{1,12} "\ndialogue|" text
"""
_PROSE = r"""root ::= title ("subtitle|" text)? section section? section? section? "finish|完成"
section ::= ("heading|" text)? paragraph{1,5}
paragraph ::= ("body|" | "bullet|") text
"""


class _LocalWriter(OpenAICompatibleProvider):
    """Constrain only the bundled llama.cpp writer. Other gateways retain their own protocol."""

    def __init__(self, cfg, script):
        super().__init__(
            cfg.provider.split(":", 1)[1], cfg.api_key("openai-compatible"), cfg.base_url("openai-compatible")
        )
        self.grammar = (_PLAY if script else _PROSE) + _COMMON

    def payload(self, messages, images, max_tokens):
        payload = super().payload(messages, images, max_tokens)
        payload.update(grammar=self.grammar, temperature=0.65, repeat_penalty=1.12)
        return payload


async def _draft(cfg, prompt, cancel, progress):
    script = bool(_SCRIPT.search(prompt))
    model = _LocalWriter(cfg, script) if isinstance(cfg, LocalConfig) else get_provider(cfg.provider, cfg)

    async def collect(messages):
        parts = []
        size = 0
        async for token in model.stream(messages, images=(), max_tokens=4800):
            _check(cancel)
            parts.append(token)
            size += len(token)
            if size > 45000:
                raise RuntimeError("文稿过长，请缩短要求。")
            if size // 240 != (size - len(token)) // 240:
                progress(f"正在写作，已生成约 {size} 字符…")
        return "".join(parts)

    try:
        for attempt in range(2):
            _check(cancel)
            guide = _GUIDE
            if attempt:
                progress("正在修订段落结构…")
                guide += "\n上次未通过格式检查。请重新写得紧凑一些，严格使用指定的逐行标签，务必以 finish|完成 结束。"
            task = asyncio.create_task(collect([Message("system", guide), Message("user", prompt)]))
            try:
                async with asyncio.timeout(200):
                    while not task.done():
                        _check(cancel)
                        await asyncio.wait([task], timeout=0.08)
                    raw = task.result()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            _check(cancel)
            try:
                return parse(raw, script)
            except ValueError as exc:
                if attempt:
                    raise ValueError(f"文稿未保存。{exc}，请换用更强的模型或缩短要求。") from None
    except TimeoutError:
        raise RuntimeError("写作超时，本次未保存文件。") from None
    finally:
        await aclose_all()


def save(directory: Path, title: str, blocks: list[tuple[str, str]], cancel) -> Path:
    """Publish a verified file without replacing an existing name, including a concurrent save."""
    _check(cancel)
    name = unicodedata.normalize("NFKC", title)
    name = re.sub(r"[^\w\u3400-\u9fff \-·]", " ", name)
    name = " ".join(name.split())[:54].strip() or "新文稿"
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM\d|LPT\d", name, re.I):
        name = "文稿 " + name
    data = win_docx.render(title, blocks)
    _check(cancel)
    fd, filename = tempfile.mkstemp(prefix=".freefall-", suffix=".tmp", dir=directory)
    pending = Path(filename)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        win_docx.verify(pending.read_bytes(), title, blocks)
        for index in range(1, 1001):
            _check(cancel)
            path = directory / (name + ("" if index == 1 else f" ({index})") + ".docx")
            try:
                if os.name == "nt":
                    pending.rename(path)  # On Windows, rename never replaces an existing file.
                else:
                    os.link(pending, path)
            except FileExistsError:
                continue
            win_docx.verify(path.read_bytes(), title, blocks)
            return path
        raise FileExistsError("该文件名已有太多版本，请更换标题。")
    finally:
        pending.unlink(missing_ok=True)


def draft(text, options, cancel, progress):
    from .win_assistant import configuration

    if options.readonly or options.pinned:
        raise ValueError("新建文档请使用「跟随前台应用」和「语音控制」。")
    _check(cancel)
    progress("正在构思文稿…")
    cfg = configuration(options.provider, cancel, progress)
    if options.provider != "local":
        vendor, model = cfg.provider.split(":", 1)
        if (cfg.base_url(vendor), model) != options.route:
            raise ValueError("模型服务已变化，请重新授权。")
    return asyncio.run(_draft(cfg, text, cancel, progress))


def create(text, options, cancel, progress):
    if options.readonly or options.pinned:
        raise ValueError("新建文档请使用「跟随前台应用」和「语音控制」。")
    location = destination(text)
    _check(cancel)
    directory = folder(location)
    title, blocks = draft(text, options, cancel, progress)
    _check(cancel)
    progress("正在排版并核对 Word 文档…")
    path = save(directory, title, blocks, cancel)
    return f"已保存到{location}并校验通过\n{path.name}"
