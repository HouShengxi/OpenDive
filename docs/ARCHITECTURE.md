# OpenDive 技术架构

> 版本：`OpenDive v0.2.0`
>
> 文档语言：[English overview](../README.md) · 简体中文

OpenDive 是本地优先的 Windows 语音视觉助手。当前版本将语音采集、识别和声纹校验放在客户端，把多路并发会话、屏幕理解、任务规划和动作编排交给用户配置的网关与 OpenAI 兼容模型服务。

## 1. 总体结构

```mermaid
flowchart LR
    Mic["麦克风\n16 kHz mono"] --> VAD["Silero VAD v5\n语音活动检测"]
    VAD --> ASR["Qwen3-ASR GGUF\ntranscribe.cpp\nSenseVoice int8 回退"]
    VAD --> VP["ERes2NetV2 声纹\nCAM++ 回退"]
    ASR --> Client["OpenDive Windows 客户端"]
    VP --> Client
    Screen["FFmpeg 屏幕采集"] --> Client
    UIA["Windows UI Automation"] --> Client
    OCR["WinRT OCR 词级定位"] --> Client
    Client <-->|"WSS :8151\n文本 / 控制 / 视频"| Gateway["OpenDive Gateway"]
    Gateway <-->|"OpenAI-compatible HTTP"| LLM["本地或远程模型服务\nBasalt / vLLM / 其他"]
    Gateway --> Client
    Client --> Actions["Win32 键鼠与连续输入、窗口/浏览器/系统原语\nWinRT OCR click_text、本地快捷指令、讲解卡片与后台任务"]
```

网关与模型服务是两个独立进程。默认网关地址为 `https://127.0.0.1:8151`，模型接口可以是本机 `http://127.0.0.1:8080/v1`，也可以是其他 OpenAI 兼容端点。

## 2. Windows 客户端

### 2.1 语音采集与识别

- `sounddevice` 采集 16 kHz 单声道音频。
- Silero VAD 检测语音开始和结束，支持会话执行期间继续聆听。
- 配置 `OPENDIVE_ASR_MODEL` 后，通过 transcribe.cpp 0.4.2 加载 Qwen3-ASR GGUF。
- Qwen3-ASR 按完整语句生成最终文本，不进行高频中间转写，避免识别任务堆积。
- 未配置 GGUF、模型缺失或运行时不可用时，回退到 sherpa-onnx 的 SenseVoice-Small int8。
- 回退引擎保留中英文技术词归一化和非语音事件过滤。

### 2.2 声纹识别

- 首选 3D-Speaker ERes2NetV2，输出 192 维声纹特征；缺少模型时回退到 CAM++。
- 支持控制中心或托盘菜单显式录入、测试和重置。
- 宽松、标准、严格三档分别配置主人与陌生人阈值，并保留“不确定”中间区。
- 配置和模板保存在当前用户的 `~/.opendive/`。客户端根据文件修改时间热加载变更。
- 已显式录入的主人模板不再被自动学习流程改写。

### 2.3 屏幕、控件与执行

- FFmpeg 抓取屏幕并编码为 H.264，经独立 WebSocket 通道发送到网关。
- Windows UI Automation 提供可见控件及其位置，与屏幕画面互补。
- 常见确定性操作由 `client/local_shortcuts.py` 在本地执行，包括本机应用目录优先检索与网页回退。
- 语义化 OS 原语：原生 WinRT OCR `click_text`（`client/win_ocr.py`）、`window_op` / `browser_op` / `system_op`（`client/win_os_interface.py`）。
- 连续键鼠与拖拽：受限时长长按、平滑拖拽、相对位移，以及失焦、超时和急停释键保护（`client/gestures.py`）。
- 前台切换按 Alt+Tab 级标准处理，过滤不可见窗口并检测 UIPI 提权窗口，支持一键 UAC 提权重启。
- 其他动作由网关规划后，通过 Win32 输入、窗口切换和后台任务组件执行。
- 本地反馈记录保存在 `~/.opendive/`，可导出脱敏草稿（`client/feedback.py`、`client/feedback_ui.py`）。
- 本地 SQLite 记忆与缩略图保存在 `~/.opendive/`，不会包含在源码或发行包中。

## 3. 网关与模型服务

- FastAPI/Uvicorn 提供 HTTPS 健康检查和 WSS 客户端通道。
- `/api/health` 返回服务身份、模型连通性和当前端侧 ASR/声纹模式。
- `OPENDIVE_CPU_GATEWAY=1` 时，语音识别与声纹在 Windows 客户端执行，网关本身不需要 GPU。
- 语言模型只需提供 OpenAI 兼容接口；模型名称、地址和可选 API Key 均由 `.env` 配置。
- 多路并发全双工：`server/duplex_lanes.py` 按需把每会话扩容到最多 8 路通道（`OPENDIVE_MAX_LANES`），1 路执行器独占键鼠，其余锁无关通道并行处理视觉问答与讲解卡片，并通过 `SharedDuplexContext` 共享上下文；模型接口可用 `OPENDIVE_VLLM_URLS` 配置多端点负载均衡。
- 语义化 OS 策略与技能卡由 `server/desktop_policy.py`、`server/windows_skills.py`、`server/utterance.py` 提供。
- `server/voice_pipeline.py` 中保留了可选的服务端语音处理路径，但不是默认本机配置。

## 4. 网络协议

为保持协议兼容，WebSocket 路由名仍包含 `skydive`：

| 路由 | 用途 |
| --- | --- |
| `/ws/skydive-native` | 文本、状态、控制与动作消息 |
| `/ws/skydive-video` | 屏幕视频帧 |

这些路由名只是协议标识，不代表与 SkyDive 存在官方关联。客户端与网关共享 `OPENDIVE_TOKEN`，本机部署默认只监听 `127.0.0.1`。

## 5. 数据边界

| 数据 | 默认处理位置 |
| --- | --- |
| 麦克风原始音频 | Windows 客户端，本地处理 |
| 声纹模板与开关配置 | 当前用户 `~/.opendive/` |
| 本地记忆与缩略图 | 当前用户 `~/.opendive/` |
| 屏幕画面 | 唤醒后发送到用户配置的网关 |
| 转写文本、控件与上下文摘要 | 需要规划时发送到网关及所配置的模型接口 |
| `.env`、证书和密钥 | 仅本机，不进入 Git 或发行包 |

## 6. 当前验证结果

在开发笔记本上，Qwen3-ASR-0.6B-Q8_0 使用 transcribe.cpp CPU 4 线程，三段 16 kHz 中英文测试语音均转写正确，最终识别耗时约 1.1–2.1 秒。该数据只代表当前开发环境，不构成所有硬件上的性能保证。

声纹流程已验证录入、同人/异人样本判定、档位切换、开关与客户端热加载。实际麦克风效果仍受录音距离、环境噪声和说话时长影响。

## 7. 目录说明

| 路径 | 内容 |
| --- | --- |
| `client/` | Windows 客户端、音频、声纹、UIA、记忆与本地动作 |
| `server/` | 网关与可选服务端语音管线 |
| `tools/` | 控制中心、一键配置和声纹命令行工具 |
| `scripts/download_models.py` | ONNX 模型下载与 ERes2NetV2 哈希校验 |
| `vendor/transcribe/` | 仅发行包包含的 transcribe.cpp 原生运行时 |
| `tests/` | 工作流、多路并发、语义接口、反馈与回归测试 |
| `docs/FULL_DUPLEX.md` | 多路并发全双工运行时说明 |
| `docs/DESKTOP_FEEDBACK_zh.md` | 桌面操作、插话与本机反馈说明 |
| `docs/INPUT.md` | 连续键鼠与拖拽协议 |
| `docs/RELEASE_v0.2.0.md` | 当前版本中英文发行说明 |
| `docs/RELEASE_v0.1.0.md` | 首个公开版本发行说明 |

项目采用 MIT 许可，版权声明保留在 `LICENSE` 中。
