#!/usr/bin/env python3
"""Download OpenDive edge ONNX models into ``client/models/``.

Models:
  1. Silero VAD v5 (``silero_vad.onnx``, ~630 KB)
  2. 3D-Speaker ERes2NetV2 voiceprint (~68 MiB, SHA256 verified)
  3. 3D-Speaker CAM++ voiceprint fallback (~27 MB)
  4. SenseVoice-Small int8 ASR fallback (~228 MB)

Qwen3-ASR GGUF weights and the transcribe.cpp native runtime are distributed
separately; see README.md or README_zh.md for setup instructions.
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

# Direct script execution places scripts/ on sys.path instead of the repository root.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client.config import MODELS_DIR, SENSEVOICE_DIR

SILERO_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
SENSEVOICE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
)
# The upstream k2-fsa release tag intentionally uses `speaker-recongition-models`.
SPEAKER_RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
ERES2NET_URL = SPEAKER_RELEASE + "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx"
ERES2NET_SHA256 = "eda0bf86422a9725a3523d5a1d3d75dedf340664e0ba65cfc1c7b2a78b6cf0b5"
CAMPPLUS_URL = SPEAKER_RELEASE + "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"


def _download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".part")
    print(f"[Download] {url}\n        -> {dst}")

    def _progress(block_num: int, block_size: int, total_size: int) -> None:
        if total_size <= 0:
            return
        done = min(block_num * block_size, total_size)
        pct = done * 100.0 / total_size
        print(f"\r  {done / 1e6:6.1f} / {total_size / 1e6:6.1f} MB ({pct:5.1f}%)", end="", flush=True)

    urllib.request.urlretrieve(url, tmp, reporthook=_progress)
    print()
    tmp.replace(dst)


def _verify_eres2net(path: Path) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    actual = digest.hexdigest()
    if actual != ERES2NET_SHA256:
        path.unlink(missing_ok=True)
        raise RuntimeError(f"ERes2NetV2 SHA256 mismatch: expected {ERES2NET_SHA256}, got {actual}")


def main() -> None:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    SENSEVOICE_DIR.mkdir(parents=True, exist_ok=True)

    silero_dst = MODELS_DIR / "silero_vad.onnx"
    if not silero_dst.exists() or silero_dst.stat().st_size < 100_000:
        _download(SILERO_URL, silero_dst)
    else:
        print(f"[Skip] Already present: {silero_dst}")

    eres2net_dst = MODELS_DIR / "3dspeaker_eres2netv2.onnx"
    if not eres2net_dst.exists() or eres2net_dst.stat().st_size < 70_000_000:
        _download(ERES2NET_URL, eres2net_dst)
        _verify_eres2net(eres2net_dst)
    else:
        print(f"[Skip] Already present: {eres2net_dst}")

    campplus_dst = MODELS_DIR / "3dspeaker_campplus.onnx"
    if not campplus_dst.exists() or campplus_dst.stat().st_size < 10_000_000:
        _download(CAMPPLUS_URL, campplus_dst)
    else:
        print(f"[Skip] Already present: {campplus_dst}")

    sv_model = SENSEVOICE_DIR / "model.int8.onnx"
    sv_tokens = SENSEVOICE_DIR / "tokens.txt"
    if not (
        sv_model.exists()
        and sv_tokens.exists()
        and sv_tokens.stat().st_size
        and sv_model.stat().st_size > 100_000_000
    ):
        archive = MODELS_DIR / "sense-voice-int8.tar.bz2"
        _download(SENSEVOICE_URL, archive)
        print(f"[Extract] {archive} -> {SENSEVOICE_DIR}")
        with tarfile.open(archive, "r:bz2") as tf:
            for member in tf.getmembers():
                base = Path(member.name).name
                if base in ("model.int8.onnx", "tokens.txt") and member.isfile():
                    src_f = tf.extractfile(member)
                    if src_f is not None:
                        with open(SENSEVOICE_DIR / base, "wb") as out_f:
                            shutil.copyfileobj(src_f, out_f)
        if not all(path.is_file() and path.stat().st_size for path in (sv_model, sv_tokens)):
            raise RuntimeError(f"Missing SenseVoice model or tokens in {archive}")
        archive.unlink(missing_ok=True)
    else:
        print(f"[Skip] Already present: {sv_model}")

    print("\n[OK] All OpenDive edge ONNX models are ready in:", MODELS_DIR)


if __name__ == "__main__":
    main()
