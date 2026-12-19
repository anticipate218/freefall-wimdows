"""Compile a complete spoken request into ordered Windows operations before any side effect."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from . import win_dialog, win_system, win_targets, win_tasks, win_write
from .decide.local import risky


@dataclass(frozen=True)
class Step:
    action: str
    value: str = ""
    app: str = ""


@dataclass(frozen=True)
class Flow:
    steps: tuple[Step, ...]
    location: str = "作品"
    error: str = ""

    @property
    def model(self):
        return any(s.action in {"read", "act", "write", "compose"} for s in self.steps)

    @property
    def foreground(self):
        return any(s.action in {"read", "act"} and not s.app for s in self.steps)

    @property
    def readonly(self):
        return all(s.action in {"query", "read", "recall"} for s in self.steps)


_FORMATS = {
    "xlsx": r"(?:excel|xlsx|电子)?(?:数据)?表格|电子表|excel(?:工作簿)?|xlsx",
    "docx": r"(?:word|docx)(?:文档|报告)?|文档|文字报告|书面报告",
    "html": r"(?:html|交互式?|可视化|图文|网页)(?:的)?(?:报告|图表|页面|网页)?|图表|仪表盘|看板|报告",
    "txt": r"文本文件|纯文本|文本|txt|笔记",
}
_FORMAT = "|".join(f"(?:{item})" for item in _FORMATS.values())
_CREATE = r"(?:再|并|并且|同时)?(?:请)?(?:把|将)?(?:刚才的?|上面的?|这些|全部|所有|查询的?)?(?:结果|数据|内容|信息|它们|它)?(?:分别|一起|都)?(?:整理|汇总|导出|输出|生成|做|做成|存|保存|建|创建|写|写入|制作|制成|转|转换|放入|放进|放到|放在|记到|做出|制作为|生成一个)(?:为|成|到|个|一份|一个|张|一张|一下)?(?:一份|一个|一张)?"
_DEST = re.compile(
    r"(?:并且|然后|并|再)?(?:(?:把|将)(?:结果|它们?|文件))?(?:保存|存放|放|存)(?:在|到|至)(?:我的)?(桌面|文档(?:目录|文件夹)?)"
)
_TOP = r"(?:请你?|麻烦你?)?(?:帮我|给我|替我)?(?:先)?"
_QUERY = r"(?:各个?|每个|所有|全部|本地)?(?:硬盘|磁盘|盘符|分区|内存|物理内存|系统版本|windows版本|[a-z]盘)"
_REF = r"(?:刚才|上次|上一步|之前|前面)(?:的)?(?:结果|数据|内容|信息|报告)"
_READ = r"(?:请)?(?:读取|读出|读一下|识别|提取|总结|概括|描述|分析|查看|看看|看一下|解释|翻译|找出|列出|告诉我|获取|这是什么|有多少)"
_APP = re.compile(r"^(?:在|从|到|切换到)([\w .+()-]{1,64}?)(?:里面|中|里|内|上|窗口[,，]?)(.+)$")
APP_NAMES = {
    "记事本": "notepad",
    "画图": "mspaint",
    "计算器": "calculatorapp",
    "浏览器": "msedge",
    "微软浏览器": "msedge",
    "edge": "msedge",
    "谷歌浏览器": "chrome",
    "谷歌浏览器chrome": "chrome",
    "chrome": "chrome",
    "微信": "weixin",
    "word": "winword",
    "文档编辑器": "winword",
    "表格": "excel",
    "excel": "excel",
    "火狐": "firefox",
    "火狐浏览器": "firefox",
    "小红书": "xiaohongshu",
    "飞书": "feishu",
    "钉钉": "dingtalk",
    "vscode": "code",
    "vs code": "code",
    "ppt": "powerpnt",
    "powerpoint": "powerpnt",
}
_KNOWN = "(?:" + "|".join(map(re.escape, sorted(APP_NAMES.keys() - {"表格"}, key=len, reverse=True))) + ")"
_OBSERVE_APP = re.compile(
    rf"^({_READ}|看下|读读|看一看)(?:一下)?\s*({_KNOWN})\s*(?:里面|里|中|上|内|的|当前|窗口|页面|网页|显示)(.*)$",
    re.I,
)
_SUBJECT = re.compile(rf"^({_KNOWN})\s*(?:里面|里|中|上|窗口)[,， ]*(.+)$", re.I)
_DENY = re.compile(
    r"不要|先别|不用|别再|禁止|请勿|不允许|取消|停止|不必|覆盖|替换|清空|删除|上传|发给|发送|下载|付款|转账|密码|密钥|登录|注册表|运行脚本|运行命令|运行代码|执行代码|https?://|[\\/$<>|&]|[a-z]:",
    re.I,
)


def _format(word):
    return next((key for key, pattern in _FORMATS.items() if re.fullmatch(pattern, word, re.I)), None)


def _query(word):
    word = re.sub(r"^(?:把|将)?(?:这台电脑的|我的电脑的|电脑的|本机的)", "", word)
    if re.fullmatch(
        r"(?:查看|检查|查询|收集|看看|获取|统计|做个|做一次)?(?:这台|我的|本机)?(?:电脑|系统)(?:体检|概况|概览|信息|资源使用情况)",
        word,
    ):
        return [Step("query", kind) for kind in ("version", "disk", "memory")]
    parts = re.split(r"(?:以及|和|与|、|及|还有|并且|并)(?=(?:查看|检查|查询|看看)?" + _QUERY + ")", word)
    kinds = [win_system.match(p) for p in parts]
    if kinds and all(kinds):
        return [Step("query", kind) for kind in kinds]
    return []


def _split(line):
    # Split only at operation boundaries, keeping writing prompts and quoted text intact.
    head = r"(?:在|从|切换到|用|打开|启动|查看|检查|查一下|看看|查询|读取|识别|总结|提取|另存|保存|写|生成|做|创建|制作|整理|汇总|放到|转成|导出|把|将|展示|预览|播放|显示|输出|并|再|最后|接着|然后|同时|并且|以及|按|点击|输入|下一页|上一页|向下|向上|读出|执行|删除|发送|关闭|上传)"
    sep = re.compile(
        r"(?:[,，。；;、]\s*(?:然后|接着|最后|随后|再|并且|同时|并|以及)?|(?:然后|接着|最后|随后|再|并且|同时|并|以及))\s*(?:帮我|给我|替我)?(?="
        + head
        + r")",
        re.I,
    )
    chunks = []
    start = 0
    for match in sep.finditer(line):
        if match.start() == start:
            continue
        left = line[start : match.start()]
        if left.count("“") > left.count("”") or left.count("「") > left.count("」") or left.count('"') % 2:
            continue
        chunks.append(left.strip())
        start = match.end()
    chunks.append(line[start:].strip())
    return chunks


def _app(word):
    if match := _OBSERVE_APP.fullmatch(word):
        if not re.search(r"然后|接着|并且|再(?:点击|输入|打开|保存)|点击|填写|输入文字|打开应用", word):
            return Step("read", word, match[2])
        return None
    match = _APP.fullmatch(word)
    if not match:
        match = _SUBJECT.fullmatch(word)
    if not match:
        return None
    app, command = match.groups()
    name = app.strip()
    command = command.strip(" ,")
    if not command or not name:
        return None
    if name in {
        "本机",
        "终端",
        "桌面",
        "电脑",
        "系统",
        "我的文档",
        "此电脑",
        "命令行",
        "当前页面",
        "屏幕",
        "主屏",
        "这个屏幕",
    }:
        return None
    reading = bool(re.match(_READ, command) or win_dialog.visual_question(command))
    if not reading and not re.match(
        r"点击|点开|单击|双击|点一下|输入|向下|向上|往下|往上|上一页|下一页|翻到|按下|选中|选择|填写|填入|把|将|搜索|查找|打开|粘贴|复制|滚动|切换|按|缩小|放大|修改|在.{1,50}(?:输入|填写)|click\b|type\b|scroll\b|press\b",
        command,
        re.I,
    ):
        return None
    return Step(
        "read" if reading else "act",
        command.strip(" ,"),
        "" if name in {"当前应用", "当前窗口", "前台", "前台应用", "当前"} else name,
    )


def _compile(text: str) -> Flow | None:
    line = unicodedata.normalize("NFKC", text).strip(" 。.!！")
    if not line or len(line) > 500 or not line.isprintable() or win_dialog.supplied_text(text):
        return None
    line = re.sub("^" + _TOP, "", line, count=1)
    line = re.sub(r"^(?:跨应用|跨软件|连续执行|工作流)[, :]*", "", line)
    compact = line.replace(" ", "").lower()
    if win_tasks.plan(text) or win_targets.parse_launch(text):
        return None
    # Plain writing requests belong to the document editor. Preserve the original text exactly.
    chunks = _split(line)
    named = _app(chunks[0])
    reference = re.match(r"(?:把|将)?" + _REF, compact)
    explicit = bool(
        reference
        or named
        or (len(chunks) > 1 and win_targets.parse_launch(chunks[0]))
        or re.search(r"(?:跨软件|跨应用|工作流|连续执行)", compact)
    )
    if compact.startswith(
        ("如何", "怎样", "怎么", "是否", "为什么", "请问", "不要", "别", "听写", "输入文字", "输入文本")
    ):
        return None
    system_first = bool(
        re.match(
            r"(?:在终端|用终端|通过终端|操作终端|用powershell|(?:查看|检查|查询|收集|看看|统计|获取|做个|做一次|把|将)?(?:这台|我的|本机)?(?:电脑的|电脑体检|系统概况|系统信息|电脑概况|电脑信息|系统概览|"
            + _QUERY
            + r"))",
            compact,
        )
    )
    read_first = bool(re.match(_READ, compact))
    wants_output = bool(
        re.search(
            r"记事本|(?:生成|导出|做成|写入|转成|保存|存到|整理成|写成|打开)(?:一份|一个|一张|个)?(?:"
            + _FORMAT
            + r"|桌面|我的文档|它|结果)",
            compact,
        )
    )
    if (
        not explicit
        and not system_first
        and not (read_first and wants_output)
        and not (
            re.match(r"打开|启动|写|创作|制作|生成|做|新建|拟定", compact)
            and (
                any(re.match(r"打开|启动|切换到|从|在|导出|生成|预览|再打开|保存为|写入", p) for p in chunks[1:])
                or "记事本" in compact
            )
        )
    ):
        return None
    if compact.startswith(("打开", "启动")) and len(chunks) == 1 and not re.search("记事本|计算器|画图", compact):
        return None
    if (
        not explicit
        and len(chunks) == 1
        and not wants_output
        and not _query(compact)
        and not re.search(r"计算器和|记事本和|画图和", compact)
    ):
        return None
    if (
        risky(text)
        or _DENY.search(compact)
        or (compact.endswith(("?", "吗")) and not (named and named.action == "read" and len(chunks) == 1))
    ):
        return Flow((), error="这条组合指令包含不明确或需确认的操作，未执行任何步骤。")
    locations = {"桌面" if m[1] == "桌面" else "文档" for m in _DEST.finditer(compact)}
    if len(locations) > 1:
        return Flow((), error="请指定一个保存位置。")
    location = next(iter(locations), "作品")
    steps = []
    data = False
    outputs = []
    active = ""

    def save(kind):
        if kind not in outputs:
            steps.append(Step("save", kind))
            outputs.append(kind)

    for raw in chunks:
        part = _DEST.sub("", raw).strip(" ,")
        lower = part.replace(" ", "").lower()
        if not lower:
            continue
        if not steps and reference:
            steps.append(Step("recall"))
            data = True
            lower = re.sub(r"^(?:把|将)?" + _REF, "", lower)
            if not lower:
                continue
        if found := _query(lower):
            steps.extend(found)
            data = True
            continue
        # SAPI may emit one unpunctuated sequence even for multi-step instructions.
        if not data and system_first:
            split = re.search(r"(?=生成|整理成|做成|写入|转成|导出|保存为|制作|写成)", lower)
            if split and (found := _query(lower[: split.start()].removeprefix("把").removeprefix("将"))):
                steps.extend(found)
                data = True
                lower = lower[split.start() :]
        if data:
            if re.fullmatch(
                r"(?:根据(?:上述|以上|这些|刚才的)?(?:结果|数据|内容))?(?:分析|总结|概括|提炼|翻译|归纳|起草|写一份|撰写|改写|整理出).{0,180}",
                lower,
            ):
                steps.append(Step("compose", part))
                if re.search("报告|文档|word|文章|简报", lower):
                    save("docx")
                continue
            if re.fullmatch(_CREATE + r"(?:一个)?(?:新)?记事本(?:中|里)?", lower) or lower in {
                "打开记事本",
                "用记事本打开",
                "用记事本打开结果",
            }:
                save("txt")
                steps.append(Step("view", "txt"))
                continue
            if re.fullmatch(
                r"(?:(?:在|用)(?:浏览器|edge|word|excel)(?:中|里)?)?(?:再)?(?:打开|预览|展示|显示)(?:生成的|刚才的|这份)?(?:它|结果|文件|成品|"
                + _FORMAT
                + r")?",
                lower,
            ):
                obj = re.split("打开|预览|展示|显示", lower)[-1]
                kind = _format(obj)
                if obj == "报告" and "html" not in outputs and "docx" in outputs:
                    kind = "docx"
                if not outputs and not kind:
                    kind = "txt"
                if kind and kind not in outputs:
                    save(kind)
                steps.append(Step("view", kind or outputs[-1]))
                continue
            match = re.fullmatch(
                _CREATE + r"((?:" + _FORMAT + r")(?:(?:和|及|、|与|以及)(?:" + _FORMAT + r"))*)", lower
            )
            if match:
                for fmt in re.split("和|以及|及|、|与", match[1]):
                    kind = _format(fmt)
                    if kind is None:
                        return Flow((), error="未识别输出格式，未执行。")
                    save(kind)
                continue
        apps = re.split(r"(?:和|与|、|以及)(?=(?:打开)?(?:计算器|记事本|画图))", lower)
        tags = [
            win_targets.parse_launch(a if i == 0 or a.startswith("打开") else "打开" + a) for i, a in enumerate(apps)
        ]
        if all(tags):
            for tag in tags:
                steps.append(Step("launch", tag))
            active = tags[-1]
            continue
        if named_step := _app(part):
            if (
                named_step.action == "act"
                and not data
                and re.fullmatch("(?:输入|填写)(?:刚才的|上一步的|以上|这些)?(?:结果|内容)", named_step.value)
            ):
                return Flow((), error="请先说明需要输入的数据来源。")
            steps.append(named_step)
            data = data or named_step.action == "read"
            active = named_step.app
            continue
        if plan := win_tasks.plan(part):
            if plan.lesson:
                steps.append(Step("sort", part))
                data = True
                continue
        if re.match(_READ, part) and not system_first:
            steps.append(Step("read", part, active))
            data = True
            continue
        if active and re.match(r"点击|输入|向下|向上|上一页|下一页|翻到|按下|选中|填写|把|将", part):
            steps.append(Step("act", part, active))
            continue
        if not data and win_write.requested(part):
            win_write.destination(part)
            steps.append(Step("write", part))
            data = True
            save("docx")
            continue
        return Flow((), error=f"未执行。还无法处理「{part[:30]}」，请说明要操作的应用或要生成的文件。")
    if not steps:
        return None
    if data and locations and not outputs:
        save("txt")
    if len(steps) > 14 or len(set(s.app for s in steps if s.app)) > 5:
        return Flow((), error="任务过长，请拆为两次。每条最多 14 步、5 个指定应用。")
    return Flow(tuple(steps), location)


def plan(text: str) -> Flow | None:
    try:
        return _compile(text)
    except ValueError as exc:
        return Flow((), error=str(exc))
