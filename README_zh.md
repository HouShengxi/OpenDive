<h1 align="center"><img src="assets/hero.svg" width="100%" alt="OpenDive"></h1>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="https://github.com/HouShengxi/OpenDive/releases">发行版</a> ·
  <a href="docs/ARCHITECTURE.md">架构说明</a> ·
  <a href="docs/FULL_DUPLEX.md">多路并发全双工</a> ·
  <a href="LICENSE">MIT 许可</a>
</p>

> **OpenDive 平替 SkyDive。**
>
> 本地优先、可随时打断的 Windows 语音视觉桌面助手。按 `Alt+D` 圈选控件并提问；任务执行中可以纠正目标、暂停或追加下一步。

OpenDive 结合端侧语音处理、个人声纹校验、Windows UI 自动化、屏幕理解与 OpenAI 兼容大模型接口。客户端和网关可以运行在同一台 Windows 电脑，也可以连接局域网内的另一台网关。

## 功能特点

| 能力 | 实现方式 |
| --- | --- |
| 中英文语音识别 | 通过 transcribe.cpp 运行 Qwen3-ASR GGUF，保留 SenseVoice-Small int8 ONNX 回退 |
| 个人声纹锁 | 3D-Speaker ERes2NetV2，支持显式录入、三档阈值和 CAM++ 回退 |
| 边做边听 | 自动按需扩容至最多 8 路并发全双工通道（`OPENDIVE_MAX_LANES`），跨通道共享上下文（`SharedDuplexContext`），支持句中预判与排队引导 |
| Windows 语义化 OS 接口 | 原生 WinRT OCR `click_text`、`window_op`、`browser_op`、`system_op`（`ms-settings:*` 直达）、开始菜单应用目录、按前台场景动态注入的技能卡、Alt+Tab 级前台切窗、UIPI 检测与一键 UAC 提权 |
| 画面与控件理解 | 1080p 屏幕画面、Windows UI Automation 控件树与 OCR 词级定位 |
| 连续键鼠与拖拽 | 受限时长按键/鼠标长按、平滑拖拽、相对位移，具备失焦、超时和急停自动释键保护 |
| 常用操作快速执行 | 高频 Windows 操作直接走本地快捷指令，无需调用大模型 |
| 本地反馈与回归记录 | 本机记录失败案例和口头纠正，可导出不含原始输入的脱敏草稿（见 [docs/DESKTOP_FEEDBACK_zh.md](docs/DESKTOP_FEEDBACK_zh.md)） |
| 自由选择大模型 | 支持任意 OpenAI 兼容接口，包括本机 Basalt 或 vLLM 服务，并可用 `OPENDIVE_VLLM_URLS` 配置多端点负载均衡 |

## 数据与隐私边界

麦克风音频、声纹特征和本地记忆保存在 Windows 客户端。助手唤醒后，屏幕画面会发送到你配置的网关；需要大模型处理的请求还可能包含转写文本、窗口与控件信息、声纹分数和近期操作摘要。

请勿提交 `.env`、API Key、访问令牌、证书、声纹模板或记忆数据库；`.gitignore` 已排除这些文件。

## 下载与运行

1. 打开[发行版页面](https://github.com/HouShengxi/OpenDive/releases)，下载 `OpenDive-v0.2.0-win-x64.zip`。
2. 解压到有写入权限的目录，例如 `D:\OpenDive`。
3. 运行 `OpenDiveControl.exe`，进入「一键配置」。程序会下载源码、Python 依赖、FFmpeg 和 ONNX 语音模型。
4. 在「参数设置」中填写 OpenAI 兼容接口地址、模型名和可选 API Key，然后点击「保存并应用」。
5. 可在「声纹」页录入自己的声音；单击托盘图标唤醒或休眠助手。

发行包包含控制中心和 transcribe.cpp 运行时，**不包含**大语言模型权重、Qwen3-ASR GGUF 文件、ONNX 模型权重、用户配置或个人数据。首次配置会单独下载 ONNX 模型。

本版更新说明见 [docs/RELEASE_v0.2.0.md](docs/RELEASE_v0.2.0.md)。

### 启用 Qwen3-ASR

将 `Qwen3-ASR-0.6B-Q8_0.gguf` 放到本机可读路径，并在 `.env` 中设置：

```dotenv
OPENDIVE_ASR_MODEL=C:\path\to\Qwen3-ASR-0.6B-Q8_0.gguf
OPENDIVE_ASR_BACKEND=cpu
OPENDIVE_ASR_THREADS=4
```

Windows 发行包已在 `vendor\transcribe` 中包含 transcribe.cpp 0.4.2 运行时。如果只下载源代码，请从 [transcribe.cpp v0.4.2](https://github.com/handy-computer/transcribe.cpp/releases/tag/v0.4.2) 下载对应的 Windows x86_64 运行时并解压到该目录。GGUF 模型或运行时不可用时，OpenDive 会回退到 SenseVoice-Small int8。

## 从源代码构建

要求：Windows 10/11 x64、Python 3.10–3.12，以及一个 OpenAI 兼容模型接口。

```powershell
git clone https://github.com/HouShengxi/OpenDive.git
cd OpenDive
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-client.txt -r requirements-server.txt pylnk3 cryptography
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts\download_models.py
.\.venv\Scripts\python.exe tools\control_center.py
```

安装 FFmpeg 用于屏幕抓取，编辑 `.env`，再通过控制中心启动网关和客户端。默认网关监听 `127.0.0.1:8151`；大模型接口是另一项独立服务。

## 配置说明

复制 `.env.example` 为 `.env`。主要配置项：

| 变量 | 用途 |
| --- | --- |
| `OPENDIVE_SERVER` | 客户端 WebSocket 地址，本机通常为 `wss://127.0.0.1:8151/ws/skydive-native` |
| `OPENDIVE_TOKEN` | 网关共享令牌，请替换为强随机值 |
| `OPENDIVE_VLLM_URL` | OpenAI 兼容接口地址，例如 `http://127.0.0.1:8080/v1` |
| `OPENDIVE_VLLM_URLS` | 可选，逗号分隔的多个模型接口地址，按在途请求数做负载均衡 |
| `OPENDIVE_VLLM_MODEL` | 接口暴露的模型标识 |
| `OPENDIVE_VLLM_API_KEY` | 模型接口的可选 API Key |
| `OPENDIVE_MAX_LANES` | 每会话全双工并发通道上限（1–8 自动扩容，默认 `8`） |
| `OPENDIVE_ASR_MODEL` | 可选的 Qwen3-ASR GGUF 模型路径 |
| `OPENDIVE_ASR_BACKEND` | transcribe.cpp 后端，稳妥默认值为 `cpu` |
| `OPENDIVE_ASR_THREADS` | ASR CPU 线程数，通常为 4 |
| `OPENDIVE_CPU_GATEWAY` | 保持为 `1` 时，语音处理在 Windows 客户端执行 |

## 已验证的识别测试

在开发笔记本上，使用 Qwen3-ASR-0.6B-Q8_0 和 4 个 CPU 线程，三段 16 kHz 中英文测试语音均转写正确，最终识别耗时约 **每段 1.1–2.1 秒**。实际延迟会受语句长度、硬件和系统负载影响。Qwen3-ASR 按完整语句输出结果，不像回退引擎那样频繁产生中间转写。

## 文档

- [技术架构](docs/ARCHITECTURE.md)
- [多路并发全双工架构](docs/FULL_DUPLEX.md)
- [反馈与回归记录](docs/DESKTOP_FEEDBACK_zh.md)
- [连续键鼠与拖拽协议](docs/INPUT.md)
- [v0.2.0 发行说明](docs/RELEASE_v0.2.0.md)

## 项目状态与致谢

OpenDive 是独立开源项目，采用 MIT 许可，原始版权声明保留在 `LICENSE` 中。

OpenDive 与 SkyDive 及其他产品不存在官方关联或背书；相关名称归各自权利人所有。

感谢 Qwen、vLLM、transcribe.cpp、sherpa-onnx、SenseVoice、Silero VAD、3D-Speaker 等开源项目。
