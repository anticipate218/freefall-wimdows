# Windows 安装与构建

发布包使用本地 Python 环境，包含编译好的 Windows x64 客户端。首次安装使用 PyPI、锁定的依赖版本和 SHA-256 校验。默认下载约 240 MB 的 SenseVoiceSmall 语音模型，使用 Install.cmd --basic 可跳过。Install.cmd --asr 要求增强语音安装成功，使用 Install.cmd --check --asr 可离线核验。视觉与写作模型单独安装。不要在安装后移动虚拟环境，换目录时请重新解压安装。

## 源码构建

准备 Windows x64、Python 3.13 x64、Tcl/Tk、Visual C++ 运行库、Rust MSVC 和 Visual Studio C++ Build Tools（含 Windows SDK）。在项目根目录运行以下命令。开发版验证使用 Rust 1.95.0。

```powershell
.\Install.cmd
.\Freefall.cmd --check
.\Freefall.cmd
```

安装程序在缺少客户端时用 Cargo 依据 `clients/Cargo.lock` 编译。可选的 `Install.cmd --model` 还会下载[固定版本的模型和引擎](windows-notices/README.md)。安装脚本位于 [scripts/setup_windows.py](scripts/setup_windows.py)。若模型下载中断，重试同一命令会重新核验已完成的文件。

## 开发测试

建议在单独的开发目录执行。Python 专项测试使用模拟目标与合成语音，部分用例依赖简体中文语音组件。请勿为自动测试启用全桌面输入或屏幕捕获。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,voice]"
.\.venv\Scripts\python.exe -m pytest tests/test_win_flow.py tests/test_win_voice.py tests/test_win_exports.py tests/test_win_viewer.py tests/test_win_listen.py
.\.venv\Scripts\python.exe -m pytest tests/test_win_profiles.py tests/test_win_setup.py tests/test_win_vault.py tests/test_win_ccswitch.py
.\.venv\Scripts\python.exe -m pytest tests/test_win_asr.py tests/test_win_asr_install.py tests/test_win_dialog.py tests/test_win_observe.py
.\.venv\Scripts\python.exe -I -B -X utf8 scripts/bench_windows_speech.py --baseline
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-windows --lib
```

## 发布 Windows ZIP

在干净的 Git 工作区构建。下列命令使用默认 Cargo 主目录，若已自定义请相应调整。发布前应对照锁文件更新 [Rust 许可清单](windows-notices/rust-client.md)。

```powershell
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$PWD=freefall" + [char]31 + "--remap-path-prefix=$env:USERPROFILE\.cargo=cargo" + [char]31 + "--remap-path-prefix=$env:USERPROFILE=home"
cargo build --release --locked --manifest-path clients/Cargo.toml -p freefall-windows --bin freefall-windows
py -3.13 -I -B scripts/package_windows.py dist/windows
```

发布资产包括 `Freefall-Windows-x64.zip` 和 `SHA256SUMS.txt`。请在独立目录解压，运行安装及自检，核对文件名和校验值后再发布。原项目的跨平台工作流保留为手动触发，Windows ZIP 使用这里的打包脚本。
