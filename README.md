<h1 align="center"><img src="assets/hero.svg" width="100%" alt="OpenDive"></h1>

<p align="center">
  <a href="README_zh.md">简体中文</a> ·
  <a href="https://github.com/HouShengxi/OpenDive/releases">Releases</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="LICENSE">MIT License</a>
</p>

> **OpenDive — an open-source alternative to SkyDive.**
>
> A local-first, interruptible voice-and-vision copilot for Windows. Press `Alt+D`, select a control, ask a question, and correct or stop a task while it is running.

OpenDive combines on-device speech processing, personal voiceprint verification, Windows UI Automation, screen understanding, and an OpenAI-compatible language-model endpoint. It can run the client and gateway on one Windows PC, or connect to a separate gateway on your LAN.

## Highlights

| Capability | Implementation |
| --- | --- |
| Chinese and English speech recognition | Qwen3-ASR GGUF through transcribe.cpp, with SenseVoice-Small int8 as an ONNX fallback |
| Personal voiceprint lock | 3D-Speaker ERes2NetV2 with explicit enrollment, three security levels, and CAM++ fallback |
| Full-duplex interaction | Silero VAD, interruptible sessions, mid-task corrections, and queued commands |
| Screen and control awareness | 1080p screen capture plus the Windows UI Automation tree |
| Fast everyday actions | Local Windows shortcuts for common operations without an LLM round trip |
| Choice of language model | Any OpenAI-compatible endpoint, including a local Basalt or vLLM service |

## Privacy boundaries

Microphone audio, voiceprint embeddings, and local memory stay on the Windows client. While OpenDive is awake, screen frames are sent to your configured gateway. Requests that require the language model can include transcripts, window/control metadata, speaker scores, and recent activity summaries.

Never commit `.env`, API keys, tokens, certificates, voiceprint templates, or memory databases. They are excluded by `.gitignore`.

## Download and run

1. Open [Releases](https://github.com/HouShengxi/OpenDive/releases) and download `OpenDive-v0.1.0-win-x64.zip`.
2. Extract it to a writable folder, for example `D:\OpenDive`.
3. Run `OpenDiveControl.exe` and open **One-click setup**. The installer downloads the source, Python dependencies, FFmpeg, and ONNX speech models.
4. In **Settings**, enter your OpenAI-compatible endpoint, model name, and API key if required, then choose **Save and apply**.
5. Optionally enroll your voice in **Voiceprint**. Use the tray icon to wake or suspend the assistant.

The release contains the control center and the transcribe.cpp runtime. It does **not** contain LLM weights, the Qwen3-ASR GGUF file, ONNX model weights, user configuration, or personal data. First-time setup downloads the ONNX models separately.

### Enable Qwen3-ASR

Place `Qwen3-ASR-0.6B-Q8_0.gguf` at a readable local path and set this in `.env`:

```dotenv
OPENDIVE_ASR_MODEL=C:\path\to\Qwen3-ASR-0.6B-Q8_0.gguf
OPENDIVE_ASR_BACKEND=cpu
OPENDIVE_ASR_THREADS=4
```

The Windows release already includes the transcribe.cpp 0.4.2 runtime under `vendor\transcribe`. For a source-only checkout, download the matching Windows x86_64 runtime from [transcribe.cpp v0.4.2](https://github.com/handy-computer/transcribe.cpp/releases/tag/v0.4.2) and extract it to the same directory. If the GGUF model or runtime is unavailable, OpenDive uses SenseVoice-Small int8 instead.

## Build from source

Requirements: Windows 10/11 x64, Python 3.10–3.12, and an OpenAI-compatible model endpoint.

```powershell
git clone https://github.com/HouShengxi/OpenDive.git
cd OpenDive
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-client.txt -r requirements-server.txt pylnk3 cryptography
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts\download_models.py
.\.venv\Scripts\python.exe tools\control_center.py
```

Install FFmpeg for screen capture, edit `.env`, and use the control center to start the gateway and client. The default gateway listens on `127.0.0.1:8151`; the model endpoint is a separate service.

## Configuration

Copy `.env.example` to `.env`. Important settings:

| Variable | Purpose |
| --- | --- |
| `OPENDIVE_SERVER` | Client WebSocket URL, normally `wss://127.0.0.1:8151/ws/skydive-native` |
| `OPENDIVE_TOKEN` | Shared gateway token; replace the example with a strong random value |
| `OPENDIVE_VLLM_URL` | OpenAI-compatible base URL, such as `http://127.0.0.1:8080/v1` |
| `OPENDIVE_VLLM_MODEL` | Model identifier exposed by that endpoint |
| `OPENDIVE_VLLM_API_KEY` | Optional API key for the model endpoint |
| `OPENDIVE_ASR_MODEL` | Optional path to a Qwen3-ASR GGUF model |
| `OPENDIVE_ASR_BACKEND` | transcribe.cpp backend; `cpu` is the safe default |
| `OPENDIVE_ASR_THREADS` | ASR CPU threads, normally 4 |
| `OPENDIVE_CPU_GATEWAY` | Keep at `1` to run speech processing on the Windows client |

## Verified speech tests

On the development laptop, three 16 kHz Chinese/English test clips were transcribed correctly with Qwen3-ASR-0.6B-Q8_0 using four CPU threads. Final transcription took approximately **1.1–2.1 seconds per clip**. Actual latency depends on utterance length, hardware, and system load. Unlike the fallback engine, Qwen3-ASR transcribes complete utterances rather than producing frequent partial hypotheses.

## Project status and attribution

This is an early open-source release derived from [QwenDive](https://github.com/SSS-Sunshine/QwenDive), with OpenDive renaming, voiceprint enrollment, Qwen3-ASR integration, and Windows control-center improvements. The upstream MIT copyright notice is retained in `LICENSE`.

OpenDive is an independent project. SkyDive and other product names belong to their respective owners; no affiliation or endorsement is implied.

Thanks to QwenDive, Qwen, vLLM, transcribe.cpp, sherpa-onnx, SenseVoice, Silero VAD, 3D-Speaker, and the other projects acknowledged by upstream.
