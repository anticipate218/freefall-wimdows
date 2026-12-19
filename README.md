<div align="center">

# Freefall for Windows

**点一下机器人，说出任务。它会在几个应用之间接着做，直到交付文件。**

[**下载 Windows x64**](https://github.com/anticipate218/freefall-wimdows/releases/latest/download/Freefall-Windows-x64.zip)　·　[**Tell Codex**](#tell-codex)　·　[使用手册](WINDOWS.md)　·　[实测记录](WINDOWS-TESTS.md)　·　[MIT](LICENSE)

<img src="assets/windows/voice-demo.gif" width="880" alt="语音演示。点击机器人，查询磁盘与内存，导出表格和网页，并用语音停止后续任务。">

<sub>简体中文语音识别在本机完成 · 启动时关麦 · 动图使用示例数据，按演示节奏合成</sub>

</div>

## Tell Codex

复制这段话给有权操作你电脑的 Codex，即可让它下载、安装并自检。

```text
请在我的 Windows x64 电脑上安装 Freefall。
从 https://github.com/anticipate218/freefall-wimdows/releases/latest
下载 Freefall-Windows-x64.zip 和 SHA256SUMS.txt。校验 SHA-256，不一致就停止。
解压到用户可写的新目录，不覆盖旧版本。检查 64 位 Python 3.13、py 启动器、
Tcl/Tk 和微软 VC++ x64 运行库。缺依赖时先告诉我，使用官方来源。
检查安装脚本后运行 Install.cmd --asr，安装约 240 MB 的本地语音模型。
运行 Freefall.cmd --check，核对 Speech 显示 SenseVoiceSmall。
确认看到 Freefall Windows OK 后启动 Freefall.cmd，保持麦克风关闭。
首次进入「连接你的 AI」时让我自己选择 CC Switch、手填密钥或本机模式。
不要读取、打印或代填密钥，不要录音。告诉我安装路径和第一条可以试的语音口令。
如需离线视觉和写作，先询问我是否下载约 1.6 GB 模型和引擎，再运行 Install.cmd --model。
```

## 首次启动，连接你的 AI

<p align="center">
  <img src="assets/windows/connect.png" width="43%" alt="首次打开选择 CC Switch、手动填写或仅用本机功能">
  <img src="assets/windows/import.png" width="43%" alt="核对示例中的 Codex 服务、模型和地址，可分别测试文字与图片">
</p>

**已有 [CC Switch](https://github.com/farion1231/cc-switch)**　点「从 CC Switch 导入」，选择 Codex 的 API Key 配置，核对网址和模型，点「测试连接」或「测试识图」，再点「保存并启用」。Freefall 只保存引用，不复制密钥、不切换原服务。登录账号和托管凭据不支持导入。

**手动填写**　可选择 OpenAI、OpenRouter、自定义 Responses API 或 Chat Completions。手填的密钥由当前 Windows 账户通过 DPAPI 加密保存。测试会向所选服务发出小额请求，可能计费。识图测试仅发送内置示例图。

**只想试语音**　选择「仅用本机功能」即可。关麦后可在设置中随时切换模型、添加或移除配置。[详细操作和隐私说明](WINDOWS.md#首次配置)

## 可以直接问，也可以让它看

| 你说 | 助手会做什么 |
| --- | --- |
| 把早上好翻译成英文 | 直接回答，随后可说「换个说法」。无需切换应用 |
| 这个报错是什么意思 | 读取刚才使用的应用。点击机器人后，仍会检查原窗口是否有效 |
| 帮我读一下记事本里的内容 | 按名称寻找可见的记事本，不需要先把它切到前台 |
| 看看屏幕上有什么 | 打开设置中的「允许读屏」后，可按需查看一次主屏。云端模型会收到截图 |
| 停一下、关闭语音 | 分别中断当前任务或结束语音会话 |

默认优先使用本地 **SenseVoiceSmall**。说完可点「听到 … · 修改」把原话放回输入框，按 Enter 才重新提交。转写、翻译和识图都可能出错，重要内容请核对。

## 试试这一句

> 查看磁盘空间和内存，生成表格和可视化报告，然后打开报告。

点机器人，等它显示「正在聆听」后说出这句话。Freefall 会用 PowerShell 读出本机数据，生成 Excel 和离线网页，再打开独立的 Edge 窗口。两份文件使用同一批数据，保存在安装目录旁的 `Freefall-作品`。这个例子无需 API Key 或模型。

![测试窗口和报告。用示例数据展示从口令到可视化报告的五步操作。](assets/windows/demo.png)

| 你可以说 | 助手会做什么 |
| --- | --- |
| 把刚才的结果写入记事本 | 在同一轮聆听中复用数据，生成新文本并用记事本打开 |
| 打开排序算法可视化 | 保存并校验 Python 源码和离线 HTML，在 Edge 中演示三种排序 |
| 帮我写一份爱情短剧剧本，排好版保存到桌面 | 用本机或所选云端模型完成写作、排版和 Word 文件校验 |
| 停止 | 中断当前任务，继续聆听。已完成的步骤会保留 |
| 关闭语音 | 停止任务、关麦并清除本轮追问数据 |

<details>
<summary><strong>查看排序实验室的 Edge 实测截图</strong></summary>

![离线排序实验室的冒泡排序界面，带有单步、倍速、回看和 Python 行高亮](assets/windows/sorting.png)

</details>

## 手动安装

1. 准备 Windows x64、[64 位 Python 3.13](https://www.python.org/downloads/windows/)（含 Python Launcher、Tcl/Tk）和 [Visual C++ x64 运行库](https://aka.ms/vs/17/release/vc_redist.x64.exe)。语音需要麦克风权限，备用系统听写需要 Windows 简体中文语音识别组件。也可直接打字。
2. 从 [Releases](https://github.com/anticipate218/freefall-wimdows/releases/latest) 下载 **Freefall-Windows-x64.zip** 和 **SHA256SUMS.txt**。在 PowerShell 中运行 `Get-FileHash .\Freefall-Windows-x64.zip -Algorithm SHA256`，与校验文件对照。此预览版尚未进行代码签名。
3. 解压至用户可写的新目录，双击 **Install.cmd**。它会在项目内创建独立 Python 环境，从 PyPI 安装锁定版本并校验哈希。首次安装需要联网，默认还会下载约 240 MB 的本地语音模型。下载失败可运行 Install.cmd --asr 重试，只用系统听写可用 Install.cmd --basic。
4. 双击 **Freefall.cmd**，在连接页选好服务或本机模式。点头像开麦，右键收起或展开，拖动移动，图钉切换置顶。随时可在同一张卡片里打字。

需要本机视觉分析或写作时，在解压目录打开 PowerShell，执行以下命令。安装器会从 GitHub 和 ModelScope 获取固定版本的 llama.cpp、Qwen3-VL-2B 和视觉编码器，核对 SHA-256 后安装。下载约 1.6 GB，建议预留 4 GB 空间。

```powershell
.\Install.cmd --model
.\Freefall.cmd --check
```

可选云端支持 OpenRouter、OpenAI、兼容 Chat Completions 和 Responses 的服务，配置见[模型与隐私说明](WINDOWS.md)。不需要 Skydive 账号。

## 执行边界与实测

- 常用指令由本机解析器组合。每条最多 14 步、5 个指定应用。目标进程变化或无法确认操作时，助手会停下来。遇到复杂页面、多个同名窗口或长停顿可能失败。
- 仅在需要时开麦。环境声音也可能触发动作，可在设置中打开唤醒词。云端模式可能向所选服务发送任务文本、步骤结果、目标窗口画面和控件内容。请避开敏感窗口。
- 独立窗口实测中，合成口令识别后约 **0.83 秒**完成查盘、读取内存、写出两份文件和确认 Edge 窗口。两个独立测试程序分别填表、点击，再查盘和导表，约 **1.95 秒**。时间为单机样例，未计入真人说话和环境噪声。[完整测试范围](WINDOWS-TESTS.md)

## 从源码运行

源码包含 Python 控制器、Rust Windows 客户端、测试、打包脚本和上游其他平台代码。GitHub 自动生成的源码压缩包不含预编译客户端。从源码安装还需 [Rust MSVC](https://rustup.rs/) 与 Visual Studio C++ Build Tools 和 Windows SDK。

```powershell
git clone https://github.com/anticipate218/freefall-wimdows.git
Set-Location freefall-wimdows
.\Install.cmd
.\Freefall.cmd --check
.\Freefall.cmd
```

[增强语音](src/freefall/win_asr.py) · [问答与翻译](src/freefall/win_dialog.py) · [系统听写](src/freefall/win_listen.py) · [任务解析](src/freefall/win_flow.py) · [跨应用执行](src/freefall/win_workflow.py) · [文件导出](src/freefall/win_exports.py) · [Windows 客户端](clients/windows) · [打包说明](BUILD-WINDOWS.md)

## 致谢与许可

本项目基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall/tree/4ddb9ab5ba59b7576f63ae4d8a7423344bd25bee) 开发，保留原项目代码与版权声明。Windows 版增加了中文悬浮助手、连续语音、多步骤执行及本机报表导出。交互参考 [OpenAI Skydive 的公开介绍](https://openai.com/index/meet-skydive/)，本项目独立维护。

Freefall 源码遵循 [MIT](LICENSE)。模型、推理引擎和第三方依赖沿用各自的[许可](windows-notices/README.md)。
