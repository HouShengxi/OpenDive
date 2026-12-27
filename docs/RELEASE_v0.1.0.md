# OpenDive v0.1.0

## 中文

**OpenDive 平替 SkyDive：本地优先、可随时打断的 Windows 语音视觉桌面助手。**

这是 OpenDive 的首个公开版本，基于 QwenDive 衍生并保留上游 MIT 许可。

### 本版内容

- 支持通过 transcribe.cpp 0.4.2 使用 Qwen3-ASR GGUF，本地识别中英文语音。
- 使用 3D-Speaker ERes2NetV2 声纹模型，支持录入、测试、重置和三档阈值，保留 CAM++ 回退。
- 提供 OpenDive 控制中心、托盘客户端、本地网关和桌面快捷方式。
- 支持屏幕与 UI Automation 控件树、全双工中断、本地快捷指令和 OpenAI 兼容模型接口。
- 提供中英文 README 与通用 `.env.example` 配置模板。

### 安装

1. 下载并解压 `OpenDive-v0.1.0-win-x64.zip`。
2. 运行 `OpenDiveControl.exe`，执行「一键配置」。
3. 在「参数设置」中填写你的 OpenAI 兼容接口和模型名，保存并应用。
4. 如需 Qwen3-ASR，在 `.env` 中设置 `OPENDIVE_ASR_MODEL` 为 GGUF 文件路径。

发行包包含控制中心和 transcribe.cpp 运行时，不包含大模型、Qwen3-ASR GGUF、ONNX 权重、API Key、声纹或个人数据。首次配置需要联网下载依赖和 ONNX 模型。

### 校验

下载 `SHA256SUMS.txt` 核对发行包完整性。这是早期版本，建议先在本机环境测试。

---

## English

**OpenDive — an open-source alternative to SkyDive: a local-first, interruptible voice-and-vision copilot for Windows.**

This is the first public OpenDive release. It is derived from QwenDive and retains the upstream MIT license.

### Included

- Local Chinese and English speech recognition with Qwen3-ASR GGUF through transcribe.cpp 0.4.2.
- 3D-Speaker ERes2NetV2 voiceprint enrollment, testing, reset, and three security levels, with CAM++ fallback.
- OpenDive Control Center, tray client, local gateway, and desktop shortcuts.
- Screen and UI Automation context, full-duplex interruption, local shortcuts, and OpenAI-compatible model endpoints.
- Chinese and English README files plus a generic `.env.example` template.

### Installation

1. Download and extract `OpenDive-v0.1.0-win-x64.zip`.
2. Run `OpenDiveControl.exe` and choose **One-click setup**.
3. Enter your OpenAI-compatible endpoint and model name in **Settings**, then save and apply.
4. To use Qwen3-ASR, set `OPENDIVE_ASR_MODEL` in `.env` to your GGUF model path.

The package contains the control center and transcribe.cpp runtime. It does not include LLM weights, the Qwen3-ASR GGUF file, ONNX weights, API keys, voiceprints, or personal data. An internet connection is required for first-time dependency and ONNX model downloads.

### Integrity

Use `SHA256SUMS.txt` to verify the package. This is an early release; test it in your own environment before relying on it for critical work.
