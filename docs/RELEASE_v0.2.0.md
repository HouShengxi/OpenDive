# OpenDive v0.2.0

## 中文

**OpenDive 平替 SkyDive：本地优先、可随时打断的 Windows 语音视觉桌面助手。**

v0.2.0 在 v0.1.0 的端侧 Qwen3-ASR、ERes2NetV2 声纹和控制中心基础上，加入多路并发全双工与 Windows 语义化 OS 接口。

### 本版更新

- **多路并发全双工**：每会话按需自动扩容至最多 8 路并发推理通道（`OPENDIVE_MAX_LANES`，默认 8），1 路独占键鼠执行桌面操作，其余锁无关通道并行处理视觉问答、讲解卡片和流式输出；`SharedDuplexContext` 让所有通道同步最近对话与任务状态，执行中可随时插话、纠偏或追问；支持句中推测性预热与排队引导。
- **Windows 语义化 OS 接口**：原生 WinRT OCR `click_text`（零额外模型下载，按词定位并取词中心点）；`window_op`（最大化/最小化/贴靠/关闭/切换）、`browser_op`（标签页/跳转/查找/刷新/后退）、`system_op`（`ms-settings:*` 直达、64 位安全剪贴板、资源管理器路径、音量与媒体）；开始菜单本机应用目录优先检索；按前台场景动态注入 Windows 技能卡；Alt+Tab 级前台切窗、UIPI 提权窗口检测与一键 UAC 提权重启。
- **更精细的意图路由**：区分句中听写、引导、真正并行提问与紧急停止，避免把滚动/评论等操作指令误判为只读问答。
- **连续键鼠与拖拽**：受限时长的按键/鼠标长按、平滑拖拽与相对位移，带失焦、超时和急停自动释键保护。
- **本地反馈与回归记录**：托盘或悬浮球打开「本机反馈记录」，记录失败与口头纠正，导出不含原始输入的脱敏草稿；新增 13 组回归测试，当前共 137 项测试通过。
- **多端点负载均衡**：可选 `OPENDIVE_VLLM_URLS` 配置多个 OpenAI 兼容模型接口，按在途请求数调度。
- **网关版本**：协议版本升至 `5.1.0`，`/api/health` 返回 `max_lanes`、`intent_policy` 与后端负载信息。

### 安装

1. 下载并解压 `OpenDive-v0.2.0-win-x64.zip`。
2. 运行 `OpenDiveControl.exe`，执行「一键配置」。
3. 在「参数设置」中填写你的 OpenAI 兼容接口和模型名，保存并应用。
4. 如需 Qwen3-ASR，在 `.env` 中设置 `OPENDIVE_ASR_MODEL` 为 GGUF 文件路径。

发行包包含控制中心和 transcribe.cpp 运行时，不包含大模型、Qwen3-ASR GGUF、ONNX 权重、API Key、声纹或个人数据。首次配置需要联网下载依赖和 ONNX 模型。

### 校验

下载 `SHA256SUMS.txt` 核对发行包完整性。

---

## English

**OpenDive — an open-source alternative to SkyDive: a local-first, interruptible voice-and-vision copilot for Windows.**

v0.2.0 builds on the v0.1.0 on-device Qwen3-ASR, ERes2NetV2 voiceprint, and Windows control center with a multi-lane full-duplex runtime and a semantic Windows OS interface.

### What's new

- **Multi-lane full-duplex runtime**: each session auto-scales from 1 up to 8 concurrent inference lanes (`OPENDIVE_MAX_LANES`, default 8). One actuator lane owns the keyboard and mouse; lock-free QA/callout lanes answer questions and stream callouts in parallel. `SharedDuplexContext` keeps every lane synchronized on recent dialogue and live tasks so you can interrupt, steer, or follow up mid-flight. Includes mid-sentence speculative prefill and queued steering.
- **Windows semantic OS interface**: native WinRT OCR `click_text` (no extra model downloads, word-span centering); `window_op` (maximize/minimize/snap/close/switch), `browser_op` (tabs/goto/find/refresh/back), `system_op` (`ms-settings:*` URIs, 64-bit safe clipboard, Explorer paths, volume and media); Start Menu app discovery; dynamic per-app Windows skill playbooks; Alt+Tab-grade foreground activation; UIPI detection with one-click UAC elevation.
- **Refined intent routing**: separates mid-sentence dictation, steering, genuine parallel questions, and emergency stop, so UI scroll/comment actions are no longer hijacked into read-only QA.
- **Continuous input and drag**: bounded keyboard/mouse holds, smooth drag, and relative motion with automatic focus-loss, timeout, and emergency key release.
- **Local feedback and regression harness**: open *Local Feedback* from the tray or orb to record failures and spoken corrections and export sanitized drafts without raw inputs. 13 new regression test modules were added; 137 tests pass.
- **Multi-endpoint load balancing**: optional `OPENDIVE_VLLM_URLS` accepts comma-separated OpenAI-compatible endpoints, scheduled by in-flight request count.
- **Gateway protocol**: bumped to `5.1.0`; `/api/health` now reports `max_lanes`, `intent_policy`, and backend load information.

### Installation

1. Download and extract `OpenDive-v0.2.0-win-x64.zip`.
2. Run `OpenDiveControl.exe` and choose **One-click setup**.
3. Enter your OpenAI-compatible endpoint and model name in **Settings**, then save and apply.
4. To use Qwen3-ASR, set `OPENDIVE_ASR_MODEL` in `.env` to your GGUF model path.

The package contains the control center and transcribe.cpp runtime. It does not include LLM weights, the Qwen3-ASR GGUF file, ONNX weights, API keys, voiceprints, or personal data. An internet connection is required for first-time dependency and ONNX model downloads.

### Integrity

Use `SHA256SUMS.txt` to verify the package.
