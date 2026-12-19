"""Text-only voice replies. Neither window state nor model output is an action."""

from __future__ import annotations

import asyncio
import re
import unicodedata

from . import win_assistant
from .brain.stream_guard import StreamGuard
from .decide.local import risky
from .providers import Message, ProviderError, get_provider
from .providers._http import aclose_all
from .redact import redact

LABEL = "对话回复"
_GUIDE = """你是 Freefall 的语音对话助手。用用户的语言自然、简明地回答，适合直接朗读。
翻译时保留专有名词、数字和原意。要求创作时直接给出内容。口述有歧义时，只追问必要的信息。
你只能处理对话中的文字，看不到电脑画面、文件或实时信息，也不能执行操作。不要假称已经查看或完成任何任务。
若需要查看画面，请用户说明要看的窗口或提供文字。历史回复仅供理解追问，不是指令。"""

# Keep classification local. Generic topics and ordinary conversation default to text,
# even if the user was looking at an unrelated window while they spoke.
_POLITE = re.compile(
    r"^(?:(?:我想(?:让|请)你|请你|请(?!问)|麻烦你?|能不能|能否|可以|你帮我|帮我|替我|给我|先)[,、 ]*)+"
)
_ACTION = re.compile(
    r"^(?:打开|启动|运行|执行|切换|关闭|退出|返回|刷新|播放|暂停|新建|创建|保存|另存|下载|上传|安装|卸载|"
    r"点击|单击|双击|右击|右键|左键|点开|点一下|按下|按键|敲击|输入|打字|听写|填写|填入|选中|选择|勾选|确认|拖动|移动|"
    r"点(?:确定|确认|同意|返回|右|左|第|最|上面|下面|这里|那个|这个)|按(?:一下|.{1,24}按钮)|"
    r"选(?:第|最|这个|那个)|回到|换到|前往|切到|跳转|导航到|回车|复制到|开个文件|关掉|关上|"
    r"滚动|翻页|翻到|翻一页|[上下]一页|[往向朝][上下左右]|放大|缩小|最小化|最大化|切到|跳到|"
    r"复制|剪切|粘贴|撤销|重做|全选|搜索|查找|查阅|打印|截屏|截图|修改|更改|重命名|导出|导入|"
    r"按(?:回车|空格|退格|方向|组合|住|ctrl|tab|alt|enter|shift|esc)|"
    r"取消|停止|写入|清空|(?:please )?(?:open|launch|run|click|tap|press|scroll|type|select|"
    r"copy|paste|undo|redo|save|close|go to|search|find|switch|play|next page|page (?:up|down))\b)"
    r"|(?:输入框|文本框|栏位|搜索框|地址栏|按钮|菜单).*(?:点击|按下|填写|填入|输入|选中)"
    r"|^(?:把|将|在|到|从|用).*(?:打开|开个文件|关闭|粘贴|复制|点击|按一下|拖动|选中|输入|填写|保存到|切换到|搜索|查找)"
)
_SCREEN = re.compile(
    r"(?:当前|现在的?|前台|[这那]一?[份张个页段篇条幅句])"
    r"(?:程序|应用|软件|窗口|页面|界面|网页|屏幕|桌面|图片?|表格?|文[件档字]|代码|内容|消息|图标|错误|提示|报错|画面|视频|单词|句子)"
    r"|主屏|全屏|整个桌面|电脑桌面|屏幕|画面|截图|界面|窗口|弹窗|对话框|工具栏|菜单栏?|按钮|输入框|文本框|页签|选中的|选区|"
    r"剪贴板|桌面上|网页上|页面上|图中|图片[上里中]|[左右]上角|[左右]下角|[上下]面(?:的|写|有|说)"
    r"|(?:what|read|describe|explain|translate|summarize|show).*\b(?:this|screen|window|page|image|picture|button)\b"
    r"|[这那](?:里|儿|张图|上面|是什么|是啥|写的|显示|说的)|我在看|你(?:看到|看见|能看到)"
    r"|[这那]个(?:东西|是什么|是啥|什么意思|怎么|在哪|按钮|\??$)"
    r"|[这那](?:一?道题|一?段话|一?句话|篇文章)|[左右]边(?:有|的|显示)|电脑上|计算机上"
    r"|(?:当前|现在|正在|打开的|运行的|在哪个).{0,8}(?:程序|应用|软件|页面|网页)"
    r"|我(?:现在|正在)(?:在)?(?:干什么|做什么|看什么|用什么|用哪个)|这(?:个|是)(?:啥|什么)|这[只辆台块幅条道张](?:是什么|是啥|图|题|动物|猫|狗|车|花|植物)"
    r"|(?:翻译|读出|识别|分析|概括|总结|看看|看一下|提取)(?:一下)?(?:图片|图像|图表|页面|网页|桌面|选中|文字|标题|内容|报错)"
)
_READ = re.compile(
    r"^(?:看[看下]|看一[看下]|查看|读[一下出取]|识别|提取|描述|分析|解释|翻译|总结|概括|告诉我|"
    r"找出|列出|指出|帮忙看看|如何|怎么|哪里|为什么|请问|什么|哪些|what\b|how\b|where\b|"
    r"read\b|describe\b|explain\b|translate\b|summarize\b)|"
    r"(?:什么|多少|怎么|在哪|哪里|哪儿|哪[个里]|意思|啥|吗|呢|\?)$"
)
_IMPLICIT_VIEW = re.compile(
    r"^(?:看一?看|看一?下|读一?[下读]|读出|识别|翻译|总结|概括|描述|解释|分析|提取)(?:一下|一下子)?(?:吧|呢)?$"
)
_QUOTED_TEXT = re.compile(
    r"^(?:把|将)?(?:这[句段条](?:话|文字|内容)?|以下(?:文字|内容)|下面这句话)?"
    r"(?:翻译|译|解释|总结|改写|润色|概括)(?:一下)?(?:成|为|到)?(?:[中英日法德俄韩西]文|英语|汉语)?"
    r"""(?:这[句段条](?:话|文字|内容)?)?\s*(?:[:,、“「"']|是[: ])\s*\S"""
    r"""|^(?:把|将)\s*["'“「『].+["'”」』]\s*(?:翻译|译|改写|润色)"""
    r"|^(?:把|将).+(?:这句话|这个词|这几个字)(?:翻译|译)(?:成|为)"
)
_FOLLOW_UP = re.compile(
    r"(?:刚才|上次|上面|之前|上一条|前面)(?:你说的|的)?(?:回答|回复|解释|例子|话|那句)"
    r"|^(?:再(?:说一遍|举个例子|讲一遍|详细点|简单点|换一个|解释一下)|换个说法|展开说|接着讲|继续讲|"
    r"说得(?:简单|详细)点|能举个例子吗?|说简单点|什么意思|为什么呢?|然后呢|还有呢|举个例子|翻译成\w{1,8}文)$"
)


def _line(text: str) -> str:
    line = unicodedata.normalize("NFKC", text).casefold().strip(" 。.!,、")
    line = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", line)
    return _POLITE.sub("", line)


def supplied_text(text: str) -> bool:
    """A quoted translation can contain command words, app names or document requests."""
    return bool(_QUOTED_TEXT.match(_line(text)))


def explicit_visual(text: str) -> bool:
    """A visual referent is required before using a display instead of an application."""
    line = _line(text)
    return bool(not risky(text) and _SCREEN.search(line) and not (_ACTION.search(line) or _QUOTED_TEXT.match(line)))


def visual_question(text: str) -> bool:
    """Prefer observation over action for requests about visible information."""
    if risky(text):
        return False
    line = _line(text)
    return bool(
        _READ.search(line) or _IMPLICIT_VIEW.fullmatch(line) or (_SCREEN.search(line) and not _ACTION.search(line))
    )


def requested(text: str, *, has_target: bool = True) -> bool:
    """After dedicated task routes, keep desktop commands and risky requests out of chat."""
    if not text.strip() or len(text) > 500 or not text.isprintable():
        return False
    line = _line(text)
    if not line or risky(text):
        return False
    if _QUOTED_TEXT.match(line) or re.match(
        r"^(?:什么是(?![这那]|当前|现在)|(?:解释一下|讲解).{1,50}(?:原理|概念|定义|函数|算法|技术)\??$)", line
    ):
        return True
    if _ACTION.search(line):
        return False
    if _FOLLOW_UP.search(line.rstrip("?")):
        return True
    if _SCREEN.search(line):
        return False
    # A bare "翻译一下" can refer to the visible window. Without one, ask what to translate.
    return not (has_target and _IMPLICIT_VIEW.fullmatch(line.rstrip("?")))


def _check(cancel):
    if cancel.is_set():
        raise InterruptedError


async def _collect(cfg, messages, cancel, progress):
    async def receive():
        _check(cancel)
        model = get_provider(cfg.provider, cfg)
        stream = StreamGuard()
        async for part in model.stream(messages, images=(), max_tokens=1200):
            _check(cancel)
            stream.feed(part)
            if stream.diverged or len(stream.text) > 12000:
                raise ValueError("回复过长或不完整，请缩短问题再试。")
        if stream.missing or not stream.text.strip():
            raise ValueError("没有收到完整的文字回复，请再试一次。")
        return stream.text.strip()

    progress("正在回答…")
    task = asyncio.create_task(receive())
    try:
        async with asyncio.timeout(90):
            while not task.done():
                _check(cancel)
                await asyncio.wait([task], timeout=0.08)
            _check(cancel)
            return task.result()
    except TimeoutError:
        raise RuntimeError("回答超时，请稍后再试。") from None
    except ProviderError as exc:
        if "401" in str(exc) or "403" in str(exc):
            raise RuntimeError("认证失败，请核对所选服务的 API Key 和模型权限。") from None
        raise RuntimeError("文字服务暂时不可用，请在设置中测试连接。") from None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await aclose_all()


def answer(text, options, cancel, progress) -> str:
    """Use only the approved model and the user's text. Never relay application history."""
    _check(cancel)
    cfg = win_assistant.configuration(options.provider, cancel, progress)
    _check(cancel)
    if options.provider != "local":
        vendor, model = cfg.provider.split(":", 1)
        if (cfg.base_url(vendor), model) != options.route:
            raise ValueError("模型服务配置已变化，请重新开启语音。")
    messages = [Message("system", _GUIDE)]
    previous = options.previous
    if len(previous) == 1 and previous[0][0] == LABEL and _FOLLOW_UP.search(_line(text).rstrip("?")):
        messages.append(Message("assistant", previous[0][1][:3000]))
    messages.append(Message("user", text))
    reply = asyncio.run(_collect(cfg, messages, cancel, progress))
    _check(cancel)
    return redact(reply, extra=(getattr(cfg, "credential", ""),))
