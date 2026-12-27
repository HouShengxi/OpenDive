# OpenDive 技术架构

> 版本：`OpenDive v0.1.0`
>
> 文档语言：[English overview](../README.md) · 简体中文

OpenDive 是基于 [QwenDive](https://github.com/SSS-Sunshine/QwenDive) 衍生的本地优先 Windows 语音视觉助手。当前版本将语音采集、识别和声纹校验放在客户端，把屏幕理解、任务规划和动作编排交给用户配置的网关与 OpenAI 兼容模型服务。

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
    Client <-->|"WSS :8151\n文本 / 控制 / 视频"| Gateway["OpenDive Gateway"]
    Gateway <-->|"OpenAI-compatible HTTP"| LLM["本地或远程模型服务\nBasalt / vLLM / 其他"]
    Gateway --> Client
    Client --> Actions["Win32 键鼠、本地快捷指令\n讲解卡片与后台任务"]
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
- 常见确定性操作由 `client/local_shortcuts.py` 在本地执行。
- 其他动作由网关规划后，通过 Win32 输入、窗口切换和后台任务组件执行。
- 本地 SQLite 记忆与缩略图保存在 `~/.opendive/`，不会包含在源码或发行包中。

## 3. 网关与模型服务

- FastAPI/Uvicorn 提供 HTTPS 健康检查和 WSS 客户端通道。
- `/api/health` 返回服务身份、模型连通性和当前端侧 ASR/声纹模式。
- `OPENDIVE_CPU_GATEWAY=1` 时，语音识别与声纹在 Windows 客户端执行，网关本身不需要 GPU。
- 语言模型只需提供 OpenAI 兼容接口；模型名称、地址和可选 API Key 均由 `.env` 配置。
- `server/voice_pipeline.py` 中保留了可选的服务端语音处理路径，但不是默认本机配置。

## 4. 网络协议

为保持与上游协议的兼容性，WebSocket 路由名仍包含 `skydive`：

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
| `tests/` | 工作流回归测试 |
| `docs/RELEASE_v0.1.0.md` | 中英文发行说明 |

项目采用 MIT 许可，上游版权声明保留在 `LICENSE` 中。
