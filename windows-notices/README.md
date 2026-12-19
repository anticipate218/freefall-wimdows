# Windows 版第三方组件

[Rust 客户端依赖许可](rust-client.md)随 Windows 安装包提供。Python、依赖包和可选模型从各自的来源安装。本目录记录本地推理所用的模型、引擎和相关上游组件。Freefall 自身的许可见安装目录下的 `LICENSE`。下面列出的文件均沿用其上游许可。

## SenseVoiceSmall

[阿里巴巴 FunASR 团队的 SenseVoiceSmall](https://github.com/FunAudioLLM/SenseVoice) 使用 [FunASR 模型许可](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE)。安装器从 [csukuangfj 为 sherpa-onnx 转换的 INT8 版本](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07) 取得模型及词表。先尝试 Hugging Face，再尝试 hf-mirror.com。安装时按[固定摘要](../src/freefall/win_asr_install.py)核验。发布 ZIP 不含权重。推理使用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 和 [NumPy](https://numpy.org)，依赖版本与哈希见[安装锁文件](../scripts/asr-windows.txt)。

## Qwen3-VL-2B-Instruct-GGUF

[Qwen 在 ModelScope 发布的模型](https://modelscope.cn/models/Qwen/Qwen3-VL-2B-Instruct-GGUF)由语言模型和视觉编码器两部分组成。本机模型安装程序直接使用上游的 Q4_K_M 和 Q8_0 文件，未重新量化或修改权重。

这两个文件对应的[仓库版本](https://modelscope.cn/api/v1/models/Qwen/Qwen3-VL-2B-Instruct-GGUF/repo/files?Revision=1d49f1a70c0c1ea52f82fd46ea44b388183aa16c&Recursive=true)为 `1d49f1a70c0c1ea52f82fd46ea44b388183aa16c`。[该版本的模型卡](https://modelscope.cn/api/v1/models/Qwen/Qwen3-VL-2B-Instruct-GGUF/repo?Revision=1d49f1a70c0c1ea52f82fd46ea44b388183aa16c&FilePath=README.md)声明适用 Apache License 2.0。仓库没有单列许可证文件，本目录的 [LICENSE-Qwen](LICENSE-Qwen) 取自 [Apache 软件基金会的许可原文](https://www.apache.org/licenses/LICENSE-2.0.txt)。

## llama.cpp

[Windows x64 Vulkan 发布包 b13418](https://github.com/ggml-org/llama.cpp/releases/tag/b13418) 对应提交 [b06819177df7a0d97d7dbe69a9247c018278393d](https://github.com/ggml-org/llama.cpp/tree/b06819177df7a0d97d7dbe69a9247c018278393d)。本机模型安装程序提取了服务器、运行库与相关后端，保留上游二进制文件原样。

- [LICENSE-llama.cpp](LICENSE-llama.cpp) 是该提交的 [MIT 许可证](https://github.com/ggml-org/llama.cpp/blob/b06819177df7a0d97d7dbe69a9247c018278393d/LICENSE)，版权归 The ggml authors 所有。
- [llama.cpp](llama.cpp/) 子目录按上游路径保留相关依赖和网页界面的许可原文。各子项目均沿用自己的声明。列出某个子项目并不表示 Freefall 启用了它。
- 发布包中的 `LICENSE-LLVM-OpenMP` 与 `libomp.dll` 位于本机模型安装程序的 `.scratch/win-review/model/vulkan/` 目录。

## 文件校验

下表中的 SHA-256 来自 GitHub 的[发布记录](https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/b13418)及上述 ModelScope 仓库版本。构建时校验原始 ZIP，本机模型安装程序仅保留需要的解压文件。可以在安装目录运行 `.\Freefall.cmd --check` 来重新校验两个模型文件。

| 原始文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| [llama-b13418-bin-win-vulkan-x64.zip](https://github.com/ggml-org/llama.cpp/releases/download/b13418/llama-b13418-bin-win-vulkan-x64.zip) | 30,913,214 | `a11727d76da7202156f9f06b46a06b043d09c6071465c590301c45f25cb8ea0a` |
| [Qwen3VL-2B-Instruct-Q4_K_M.gguf](https://modelscope.cn/api/v1/models/Qwen/Qwen3-VL-2B-Instruct-GGUF/repo?Revision=1d49f1a70c0c1ea52f82fd46ea44b388183aa16c&FilePath=Qwen3VL-2B-Instruct-Q4_K_M.gguf) | 1,107,409,952 | `089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae` |
| [mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf](https://modelscope.cn/api/v1/models/Qwen/Qwen3-VL-2B-Instruct-GGUF/repo?Revision=1d49f1a70c0c1ea52f82fd46ea44b388183aa16c&FilePath=mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf) | 445,053,216 | `f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82` |
