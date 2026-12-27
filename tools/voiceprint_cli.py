#!/usr/bin/env python3
"""OpenDive 声纹识别命令行工具（供控制中心 / 托盘客户端调用）。

模型：3D-Speaker ERes2NetV2（3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx，192 维，端侧 CPU）；
      旧机器没有 ERes2NetV2 时自动回退到 CAM++（3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx）。
原理：CAM++/ERes2NetV2 把一段语音编码成 192 维归一化声纹向量，余弦相似度衡量"是不是同一个人"。
      录入（enroll）保存一条主人声纹模板；识别时三区判定：
        相似度 >= owner_threshold      -> owner（本人）
        stranger <= 分数 < owner        -> uncertain（不确定，交大模型结合上下文再判断）
        相似度 <  stranger_threshold   -> stranger（陌生人，直接忽略）

用法：
  voiceprint_cli.py status
  voiceprint_cli.py enroll [--seconds 6] [--wav file.wav]
  voiceprint_cli.py test   [--seconds 3] [--wav file.wav]
  voiceprint_cli.py reset
  voiceprint_cli.py set [--enable|--disable] [--level loose|standard|strict]

输出协议（给控制中心/客户端解析）：
  PROGRESS <0..1> <说明>      录音/处理进度
  RESULT {json}               最终结果（最后一行）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "client" / "models"
PROFILE_DIR = Path.home() / ".opendive"
STATE_PATH = PROFILE_DIR / "voiceprint.json"
SAMPLE_RATE = 16000

# key -> (文件名, 最小文件大小, 展示名, 各档位阈值 (owner, stranger))
MODELS: dict[str, tuple[str, int, str, dict[str, tuple[float, float]]]] = {
    "eres2netv2": (
        "3dspeaker_eres2netv2.onnx",
        70_000_000,
        "ERes2NetV2（3D-Speaker 中文 16k · 192 维）",
        {"loose": (0.36, 0.22), "standard": (0.45, 0.28), "strict": (0.55, 0.35)},
    ),
    "campplus": (
        "3dspeaker_campplus.onnx",
        28_000_000,
        "CAM++（3D-Speaker 中文 16k · 192 维）",
        {"loose": (0.42, 0.25), "standard": (0.48, 0.30), "strict": (0.56, 0.36)},
    ),
}
LEVEL_LABELS = {"loose": "宽松", "standard": "标准", "strict": "严格"}
DEFAULT_LEVEL = "standard"

_EXTRACTORS: dict[str, object] = {}


# --------------------------------------------------------------------------- #
# 输出协议
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(msg, flush=True)


def progress(frac: float, text: str = "") -> None:
    print(f"PROGRESS {max(0.0, min(1.0, frac)):.3f} {text}", flush=True)


def emit(obj: dict) -> None:
    print("RESULT " + json.dumps(obj, ensure_ascii=False), flush=True)


# --------------------------------------------------------------------------- #
# 状态与模型
# --------------------------------------------------------------------------- #
def pick_model_key() -> str | None:
    """优先 ERes2NetV2，其次 CAM++；都没有返回 None。"""
    for key in ("eres2netv2", "campplus"):
        fname, min_size, _title, _lv = MODELS[key]
        p = MODEL_DIR / fname
        try:
            if p.is_file() and p.stat().st_size >= min_size:
                return key
        except OSError:
            continue
    return None


def profile_path(key: str) -> Path:
    return PROFILE_DIR / f"owner_voiceprint_{key}.npy"


def read_state(key: str | None = None) -> dict:
    key = key or pick_model_key() or "eres2netv2"
    st: dict = {
        "enabled": True,
        "level": DEFAULT_LEVEL,
        "enrolled": False,
        "model": key,
        "updated_at": 0,
    }
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            st.update({k: data[k] for k in ("enabled", "level", "enrolled", "model", "updated_at") if k in data})
    except (OSError, ValueError):
        pass
    if st["level"] not in LEVEL_LABELS:
        st["level"] = DEFAULT_LEVEL
    if st["model"] not in MODELS:
        st["model"] = key
    return st


def write_state(st: dict) -> None:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    st = dict(st)
    st["updated_at"] = time.time()
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def thresholds(key: str, level: str) -> tuple[float, float]:
    lv = MODELS[key][3]
    return lv.get(level, lv[DEFAULT_LEVEL])


def load_profile(key: str) -> np.ndarray | None:
    p = profile_path(key)
    if not p.is_file():
        return None
    try:
        v = np.load(str(p)).astype(np.float32).reshape(-1)
        if v.size != 192:
            return None
        n = float(np.linalg.norm(v))
        if not np.isfinite(n) or n <= 1e-6:
            return None
        return v / n
    except Exception:  # noqa: BLE001
        return None


def get_extractor(key: str):
    if key in _EXTRACTORS:
        return _EXTRACTORS[key]
    import sherpa_onnx

    fname = MODELS[key][0]
    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(MODEL_DIR / fname), num_threads=2, debug=False, provider="cpu"
    )
    if not cfg.validate():
        raise RuntimeError(f"声纹模型加载失败：{fname}")
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    _EXTRACTORS[key] = ex
    return ex


def embed(key: str, audio: np.ndarray) -> np.ndarray | None:
    """计算一段 16k 单声道 float32 音频的归一化 192 维声纹向量。"""
    if audio.size < int(0.35 * SAMPLE_RATE):
        return None
    ex = get_extractor(key)
    stream = ex.create_stream()
    stream.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio, dtype=np.float32))
    stream.input_finished()
    if not ex.is_ready(stream):
        return None
    v = np.asarray(ex.compute(stream), dtype=np.float32).reshape(-1)
    if v.size != 192:
        return None
    n = float(np.linalg.norm(v))
    if not np.isfinite(n) or n <= 1e-6:
        return None
    return v / n


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.clip(float(np.dot(a, b)), -1.0, 1.0))


# --------------------------------------------------------------------------- #
# 录音 / WAV 读取 / 有效人声检测
# --------------------------------------------------------------------------- #
def record_audio(seconds: float) -> np.ndarray:
    import sounddevice as sd

    chunks: list[np.ndarray] = []
    state = {"err": None}

    def cb(indata, _frames, _t, status):  # noqa: ANN001
        if status:
            state["err"] = str(status)
        chunks.append(indata[:, 0].astype(np.float32).copy())

    try:
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=1024, callback=cb):
            t0 = time.time()
            while True:
                el = time.time() - t0
                progress(min(0.99, el / max(0.5, seconds)), f"正在录音 {el:.1f} / {seconds:.0f} 秒…")
                if el >= seconds:
                    break
                time.sleep(0.08)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            f"无法打开麦克风（{type(e).__name__}: {e}）。请确认电脑有可用的麦克风，"
            "并在 系统设置 → 隐私 → 麦克风 中允许应用访问麦克风。"
        ) from e
    if not chunks:
        raise RuntimeError("麦克风没有采集到任何数据。")
    audio = np.concatenate(chunks).astype(np.float32)
    if audio.size > int(seconds * SAMPLE_RATE):
        audio = audio[: int(seconds * SAMPLE_RATE)]
    return audio


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        ch, width, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        raise RuntimeError("只支持 16-bit PCM WAV")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != SAMPLE_RATE and data.size > 1:
        new_n = int(round(data.size * SAMPLE_RATE / sr))
        x_old = np.linspace(0.0, 1.0, num=data.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=new_n, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return data.astype(np.float32)


def speech_span(audio: np.ndarray, frame: int = 320) -> tuple[int, int, float, float]:
    """返回 (起, 止, 有效人声秒数, 峰值)。用相对能量阈值找出说话区域。"""
    if audio.size < frame:
        return 0, 0, 0.0, 0.0
    n_frames = audio.size // frame
    frames = audio[: n_frames * frame].reshape(n_frames, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    peak = float(np.max(np.abs(audio)))
    thr = max(0.0035, float(np.percentile(rms, 90)) * 0.18, peak * 0.04)
    active = rms > thr
    # 合并 120ms 以内的停顿
    gap = 6
    idx = np.flatnonzero(active)
    if idx.size == 0:
        return 0, 0, 0.0, peak
    groups: list[list[int]] = [[int(idx[0]), int(idx[0])]]
    for i in idx[1:]:
        i = int(i)
        if i - groups[-1][1] <= gap:
            groups[-1][1] = i
        else:
            groups.append([i, i])
    # 只保留不短于 120ms 的语音段
    groups = [g for g in groups if (g[1] - g[0] + 1) * frame / SAMPLE_RATE >= 0.12]
    if not groups:
        return 0, 0, 0.0, peak
    voiced_s = sum((g[1] - g[0] + 1) * frame for g in groups) / SAMPLE_RATE
    start = max(0, groups[0][0] * frame - frame * 2)
    end = min(audio.size, (groups[-1][1] + 1) * frame + frame * 2)
    return start, end, float(voiced_s), peak


def audio_from_args(args) -> np.ndarray:
    wav = getattr(args, "wav", None)
    if wav:
        p = Path(wav)
        if not p.is_file():
            raise RuntimeError(f"找不到音频文件：{p}")
        progress(0.5, "读取音频文件…")
        return read_wav(p)
    return record_audio(float(args.seconds))


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #
def cmd_status(_args) -> int:
    key = pick_model_key()
    st = read_state(key)
    if key is None:
        emit(
            {
                "ok": False,
                "message": "还没有声纹模型文件（client\\models\\3dspeaker_eres2netv2.onnx）。请到「一键配置」点一下「一键配置本机」自动下载。",
                "model_ready": False,
            }
        )
        return 1
    owner_thr, stranger_thr = thresholds(key, st["level"])
    has_profile = load_profile(key) is not None
    enrolled = bool(st.get("enrolled")) and has_profile
    model_file = MODEL_DIR / MODELS[key][0]
    size_mb = model_file.stat().st_size / 1024 / 1024 if model_file.is_file() else 0.0
    info = {
        "ok": True,
        "model": key,
        "model_title": MODELS[key][2],
        "model_ready": True,
        "model_size_mb": round(size_mb, 1),
        "enabled": bool(st.get("enabled", True)),
        "level": st["level"],
        "level_label": LEVEL_LABELS[st["level"]],
        "owner_threshold": owner_thr,
        "stranger_threshold": stranger_thr,
        "enrolled": enrolled,
        "has_profile": has_profile,
        "profile_path": str(profile_path(key)),
        "updated_at": st.get("updated_at") or 0,
        "saved_model": st.get("model"),
        "message": ("已录入声纹" if enrolled else "尚未录入声纹"),
    }
    emit(info)
    return 0


def cmd_enroll(args) -> int:
    key = pick_model_key()
    if key is None:
        emit({"ok": False, "message": "声纹模型缺失，请先到「一键配置」里点「一键配置本机」下载模型。"})
        return 1
    try:
        audio = audio_from_args(args)
    except RuntimeError as e:
        emit({"ok": False, "message": str(e)})
        return 2
    if not args.wav:
        log("录音结束，正在提取声纹…")
        progress(0.92, "正在提取声纹特征…")
    start, end, voiced_s, peak = speech_span(audio)
    log(f"检测到有效人声约 {voiced_s:.1f} 秒（峰值 {peak:.3f}）")
    if voiced_s < 1.5:
        emit(
            {
                "ok": False,
                "message": f"有效人声只有 {voiced_s:.1f} 秒，太短了。请在安静环境里用平常的音量连续说几句话（约 4~6 秒）再试一次。",
            }
        )
        return 3
    trimmed = audio[start:end]
    emb_full = embed(key, trimmed)
    if emb_full is None:
        emit({"ok": False, "message": "声纹提取失败：语音太短或模型无法处理这段音频。"})
        return 3
    parts = [emb_full]
    consistency = None
    mid = trimmed.size // 2
    h1, h2 = trimmed[:mid], trimmed[mid:]
    if h1.size >= int(0.8 * SAMPLE_RATE) and h2.size >= int(0.8 * SAMPLE_RATE):
        e1, e2 = embed(key, h1), embed(key, h2)
        if e1 is not None and e2 is not None:
            consistency = cosine(e1, e2)
            parts = [e1, e2]
            log(f"前后两段一致性：{consistency:.2f}")
    mean = np.mean(np.stack(parts, axis=0), axis=0).astype(np.float32)
    n = float(np.linalg.norm(mean))
    if not np.isfinite(n) or n <= 1e-6:
        emit({"ok": False, "message": "声纹模板无效，请重新录入。"})
        return 3
    mean /= n
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    np.save(str(profile_path(key)), mean.astype(np.float32))
    st = read_state(key)
    st.update({"model": key, "enrolled": True, "enabled": True})
    write_state(st)
    # 自检：用整段语音对比刚保存的模板
    self_score = cosine(emb_full, mean)
    warn = ""
    if consistency is not None and consistency < 0.35:
        warn = "（前后两次一致性偏低，建议安静环境下重录）"
    emit(
        {
            "ok": True,
            "model": key,
            "model_title": MODELS[key][2],
            "enrolled": True,
            "voiced_s": round(voiced_s, 2),
            "consistency": round(consistency, 3) if consistency is not None else None,
            "self_score": round(self_score, 3),
            "level": st["level"],
            "message": f"声纹录入成功 ✓ 已保存 {MODELS[key][2].split('（')[0]} 主人模板（有效人声 {voiced_s:.1f} 秒）{warn}",
        }
    )
    return 0


def cmd_test(args) -> int:
    key = pick_model_key()
    if key is None:
        emit({"ok": False, "message": "声纹模型缺失，请先到「一键配置」里点「一键配置本机」下载模型。"})
        return 1
    st = read_state(key)
    profile = load_profile(key)
    if profile is None:
        emit({"ok": False, "message": "还没有录入声纹，请先点「录入我的声纹」。"})
        return 1
    try:
        audio = audio_from_args(args)
    except RuntimeError as e:
        emit({"ok": False, "message": str(e)})
        return 2
    if not args.wav:
        progress(0.95, "正在比对声纹…")
    start, end, voiced_s, _peak = speech_span(audio)
    if voiced_s < 0.45:
        emit({"ok": False, "message": f"有效人声只有 {voiced_s:.1f} 秒，请至少说 1 句话（0.5 秒以上）再测。"})
        return 3
    emb = embed(key, audio[start:end])
    if emb is None:
        emit({"ok": False, "message": "声纹提取失败，请靠近麦克风重试。"})
        return 3
    owner_thr, stranger_thr = thresholds(key, st["level"])
    score = cosine(emb, profile)
    if not st.get("enabled", True):
        zone, verdict = "disabled", "声纹识别当前已暂停（仅测试，不参与过滤）"
    elif score >= owner_thr:
        zone, verdict = "owner", "匹配：这是主人的声音 ✓"
    elif score >= stranger_thr:
        zone, verdict = "uncertain", "不确定：有点像主人，但把握不大（会交大模型结合上下文判断）"
    else:
        zone, verdict = "stranger", "不匹配：不是已录入的主人声音（会被忽略）"
    emit(
        {
            "ok": True,
            "model": key,
            "score": round(score, 3),
            "zone": zone,
            "enabled": bool(st.get("enabled", True)),
            "level": st["level"],
            "level_label": LEVEL_LABELS[st["level"]],
            "owner_threshold": owner_thr,
            "stranger_threshold": stranger_thr,
            "voiced_s": round(voiced_s, 2),
            "message": f"相似度 {score:.2f}（本人≥{owner_thr:.2f}，陌生人<{stranger_thr:.2f}，档位：{LEVEL_LABELS[st['level']]}）→ {verdict}",
        }
    )
    return 0


def cmd_reset(_args) -> int:
    key = pick_model_key() or "eres2netv2"
    removed = 0
    if PROFILE_DIR.is_dir():
        for p in PROFILE_DIR.glob("owner_voiceprint_*.npy"):
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    st = read_state(key)
    st.update({"enrolled": False})
    write_state(st)
    emit({"ok": True, "removed": removed, "enrolled": False, "message": "已重置声纹模板，接下来会回到自动学习（或重新录入）。"})
    return 0


def cmd_set(args) -> int:
    key = pick_model_key() or "eres2netv2"
    st = read_state(key)
    if args.level:
        if args.level not in LEVEL_LABELS:
            emit({"ok": False, "message": f"未知档位：{args.level}"})
            return 1
        st["level"] = args.level
    if args.enable:
        st["enabled"] = True
    if args.disable:
        st["enabled"] = False
    write_state(st)
    owner_thr, stranger_thr = thresholds(key, st["level"])
    emit(
        {
            "ok": True,
            "enabled": bool(st.get("enabled", True)),
            "level": st["level"],
            "level_label": LEVEL_LABELS[st["level"]],
            "owner_threshold": owner_thr,
            "stranger_threshold": stranger_thr,
            "message": f"已更新：声纹{'启用' if st.get('enabled', True) else '暂停'}，档位 {LEVEL_LABELS[st['level']]}（本人≥{owner_thr:.2f}，陌生人<{stranger_thr:.2f}）",
        }
    )
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="OpenDive 声纹识别工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")

    p_en = sub.add_parser("enroll")
    p_en.add_argument("--seconds", type=float, default=6.0)
    p_en.add_argument("--wav")

    p_te = sub.add_parser("test")
    p_te.add_argument("--seconds", type=float, default=3.0)
    p_te.add_argument("--wav")

    sub.add_parser("reset")

    p_set = sub.add_parser("set")
    p_set.add_argument("--level", choices=("loose", "standard", "strict"))
    p_set.add_argument("--enable", action="store_true")
    p_set.add_argument("--disable", action="store_true")

    args = ap.parse_args()
    handlers = {"status": cmd_status, "enroll": cmd_enroll, "test": cmd_test, "reset": cmd_reset, "set": cmd_set}
    try:
        return int(handlers[args.cmd](args))
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "message": f"{type(e).__name__}: {e}"})
        return 9


if __name__ == "__main__":
    raise SystemExit(main())
