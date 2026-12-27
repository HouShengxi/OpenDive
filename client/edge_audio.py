"""OpenDive 端侧语音：Silero VAD + Qwen3-ASR / SenseVoice + 自适应声纹。

- 默认优先使用 ``OPENDIVE_ASR_MODEL`` 指向的 GGUF 模型，经 transcribe.cpp 在本机识别；
  未配置或加载失败时回退到 SenseVoice-Small int8。
- 麦克风音频始终留在本机，仅识别后的文字发送给网关。
- 声纹使用 ERes2NetV2（优先）或 CAM++，按本人 / 不确定 / 陌生人三区判定。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

if __package__:
    from .config import ASR_BACKEND, ASR_MODEL_PATH, ASR_THREADS, MODELS_DIR, SENSEVOICE_DIR, TRANSCRIBE_LIBRARY
else:
    from config import ASR_BACKEND, ASR_MODEL_PATH, ASR_THREADS, MODELS_DIR, SENSEVOICE_DIR, TRANSCRIBE_LIBRARY

SILERO_PATH = MODELS_DIR / "silero_vad.onnx"
CAMPPLUS_PATH = MODELS_DIR / "3dspeaker_campplus.onnx"
ERES2NET_PATH = MODELS_DIR / "3dspeaker_eres2netv2.onnx"

PROFILE_DIR = Path.home() / ".opendive"
VOICEPRINT_STATE_PATH = PROFILE_DIR / "voiceprint.json"

# 声纹模型（优先 ERes2NetV2，缺失时回退 CAM++）；阈值按"档位"设置 (owner, stranger)
SPEAKER_MODELS: dict[str, dict[str, Any]] = {
    "eres2netv2": {
        "path": ERES2NET_PATH,
        "min_size": 70_000_000,
        "title": "ERes2NetV2",
        "thresholds": {"loose": (0.36, 0.22), "standard": (0.45, 0.28), "strict": (0.55, 0.35)},
    },
    "campplus": {
        "path": CAMPPLUS_PATH,
        "min_size": 28_000_000,
        "title": "CAM++",
        "thresholds": {"loose": (0.42, 0.25), "standard": (0.48, 0.30), "strict": (0.56, 0.36)},
    },
}
LEVEL_NAMES = {"loose": "宽松", "standard": "标准", "strict": "严格"}

NON_SPEECH_AED = {"BGM", "Laughter", "Cough", "Applause", "Sneeze", "Cry"}

HALLUCINATION_EXACT = {
    "谢谢观看", "感谢观看", "请订阅", "字幕由", "谢谢大家", "thankyouforwatching",
}

# Common Chinese-English technical-term and homophone fixes.
TECH_HOMOPHONE_MAP: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"sky\s*代|斯凯代|思凯代|死开代", re.I), "Skydive"),
    (re.compile(r"open\s*dive|欧朋代夫|欧鹏代夫|欧喷代夫|欧盆代夫", re.I), "OpenDive"),
    (re.compile(r"ge\s*他\s*hub|给特哈布|给它哈布|git\s*哈布|给特\s*hub|基特哈布", re.I), "GitHub"),
    (re.compile(r"anti\s*gravity|ant\s*gravity|安\s*gravity", re.I), "Antigravity"),
    (re.compile(r"vs\s*扣的|vs\s*考的|v\s*s\s*code", re.I), "VS Code"),
    (re.compile(r"pyython|派森|拍森", re.I), "Python"),
    (re.compile(r"chorme|克罗姆", re.I), "Chrome"),
)


def normalize_tech_homophones(text: str) -> str:
    s = text
    for pat, repl in TECH_HOMOPHONE_MAP:
        s = pat.sub(repl, s)
    return s


@dataclass
class EdgeTranscript:
    text: str
    lang: str = "zh"
    emotion: str = "NEUTRAL"
    aed_tags: list[str] = field(default_factory=list)
    asr_ms: float = 0.0
    voiceprint_score: float | None = None
    voiceprint_zone: str = "uncalibrated"  # "uncalibrated" | "owner" | "uncertain" | "stranger"
    voiceprint_pass: bool = True
    voiceprint_ms: float = 0.0
    is_non_speech_event: bool = False
    embedding: np.ndarray | None = None


def parse_sensevoice_output(raw: str) -> tuple[str, str, str, list[str]]:
    tags = re.findall(r"<\|([^|]+)\|>", raw or "")
    clean = re.sub(r"<\|[^|]+\|>", "", raw or "").strip()
    lang = "zh"
    emotion = "NEUTRAL"
    aed: list[str] = []
    for t in tags:
        tl = t.lower()
        if tl in ("zh", "en", "yue", "ja", "ko", "nospeech"):
            lang = tl
        elif t.upper() in ("NEUTRAL", "HAPPY", "SAD", "ANGRY", "FEARFUL", "DISGUSTED", "SURPRISED", "EMO_UNKNOWN"):
            emotion = t.upper()
        elif t in ("Speech", "BGM", "Laughter", "Cough", "Applause", "Sneeze", "Cry", "Event_UNK"):
            aed.append(t)
    return clean, lang, emotion, aed


def is_junk_text(text: str) -> bool:
    cleaned = re.sub(r"[\W_]+", "", text).lower()
    if not cleaned:
        return True
    if re.search(r"(.)\1{4,}", cleaned):
        return True
    if len(cleaned) >= 4 and len(set(cleaned)) <= 1:
        return True
    return cleaned in HALLUCINATION_EXACT


class AdaptiveVoiceprintLock:
    """端侧声纹识别（ERes2NetV2 / CAM++，192 维，~50ms CPU）。

    - 手动录入（推荐）：控制中心「声纹」标签 / 托盘菜单 → 录 6 秒，保存一条主人模板；
    - 自动学习（兼容旧行为）：未录入时从最初 2 条被确认的指令静默学习；
    - 控制中心与客户端通过 `~/.opendive/voiceprint.json` + 声纹模板文件同步（按文件修改时间热加载）。
    """

    def __init__(self, model_path: Path | None = None, profile_path: Path | None = None):
        self._lock = threading.Lock()
        self._extractor: Any = None
        self._owner_emb: np.ndarray | None = None
        self._seed_embs: list[np.ndarray] = []
        self._pending_embs: dict[str, np.ndarray] = {}
        self._pending_order: deque[str] = deque(maxlen=12)
        self.enabled: bool = True
        self.level: str = "standard"
        self.enrolled: bool = False
        self._samples_seen: int = 0
        if model_path is not None:
            self.model_key = "eres2netv2" if "eres2net" in model_path.name.lower() else "campplus"
            self.model_path = Path(model_path)
        else:
            self.model_key = self._pick_model()
            self.model_path = SPEAKER_MODELS[self.model_key]["path"]
        self.profile_path = profile_path or (PROFILE_DIR / f"owner_voiceprint_{self.model_key}.npy")
        self.owner_threshold, self.stranger_threshold = SPEAKER_MODELS[self.model_key]["thresholds"]["standard"]
        self._settings_mtime: int = -1
        self._profile_mtime: int = -1
        self._init_model()
        self.sync(force=True)

    @staticmethod
    def _pick_model() -> str:
        for key in ("eres2netv2", "campplus"):
            info = SPEAKER_MODELS[key]
            try:
                if info["path"].is_file() and info["path"].stat().st_size >= info["min_size"]:
                    return key
            except OSError:
                continue
        return "campplus"

    def _init_model(self) -> None:
        try:
            if not self.model_path.exists() or self.model_path.stat().st_size < 1_000_000:
                return
            import sherpa_onnx

            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(self.model_path),
                num_threads=2,
                debug=False,
                provider="cpu",
            )
            if cfg.validate():
                self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        except Exception as e:
            print(f"[Voiceprint] init skipped: {e}", flush=True)
            self._extractor = None

    @property
    def model_ready(self) -> bool:
        return self._extractor is not None

    @property
    def model_title(self) -> str:
        return SPEAKER_MODELS[self.model_key]["title"]

    @property
    def is_calibrated(self) -> bool:
        return self._owner_emb is not None

    @property
    def status_label(self) -> str:
        self.sync()
        if not self.model_ready:
            return "模型缺失"
        if not self.enabled:
            return "已暂停"
        if self._owner_emb is not None:
            if self.enrolled:
                return f"已录入·{LEVEL_NAMES.get(self.level, self.level)}"
            return f"自适应已锁定({self._samples_seen}样本)"
        return f"自动学习中({len(self._seed_embs)}/2)"

    # ---------------- 外部状态同步（控制中心 / 命令行写入） ---------------- #
    @staticmethod
    def _stat_mtime(p: Path) -> int:
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0

    @staticmethod
    def _read_state_file() -> dict:
        try:
            data = json.loads(VOICEPRINT_STATE_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_state_file(self, st: dict) -> None:
        try:
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            st = dict(st)
            st["updated_at"] = time.time()
            tmp = VOICEPRINT_STATE_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(VOICEPRINT_STATE_PATH)
            self._settings_mtime = self._stat_mtime(VOICEPRINT_STATE_PATH)
        except OSError:
            pass

    def sync(self, force: bool = False) -> None:
        """状态文件或声纹模板被外部改动（控制中心录入/重置/切档位）时热加载。"""
        sm = self._stat_mtime(VOICEPRINT_STATE_PATH)
        pm = self._stat_mtime(self.profile_path)
        if not force and sm == self._settings_mtime and pm == self._profile_mtime:
            return
        self._settings_mtime, self._profile_mtime = sm, pm
        st = self._read_state_file() if sm else {}
        self.enabled = bool(st.get("enabled", True))
        lvl = st.get("level", "standard")
        self.level = lvl if lvl in LEVEL_NAMES else "standard"
        self.owner_threshold, self.stranger_threshold = SPEAKER_MODELS[self.model_key]["thresholds"][self.level]
        self.enrolled = bool(st.get("enrolled", False))
        self._owner_emb = None
        self._seed_embs.clear()
        if pm:
            self.load_profile()
        if self._owner_emb is not None:
            self._samples_seen = max(self._samples_seen, 2)

    def load_profile(self) -> bool:
        if self.profile_path.exists():
            try:
                emb = np.load(str(self.profile_path)).astype(np.float32).reshape(-1)
                norm = float(np.linalg.norm(emb))
                if emb.size == 192 and norm > 1e-6:
                    self._owner_emb = emb / norm
                    self._samples_seen = max(self._samples_seen, 2)
                    self._profile_mtime = self._stat_mtime(self.profile_path)
                    return True
            except Exception:
                pass
        self._owner_emb = None
        self._profile_mtime = self._stat_mtime(self.profile_path)
        return False

    def _save_profile(self) -> None:
        if self._owner_emb is None:
            return
        try:
            self.profile_path.parent.mkdir(parents=True, exist_ok=True)
            np.save(str(self.profile_path), self._owner_emb.astype(np.float32))
            self._profile_mtime = self._stat_mtime(self.profile_path)
        except Exception:
            pass

    def set_enabled(self, enabled: bool) -> None:
        """开关声纹识别并写回状态文件（控制中心界面同步显示）。"""
        self.sync()
        st = self._read_state_file()
        st.update({"enabled": bool(enabled), "level": self.level, "enrolled": bool(self.enrolled), "model": self.model_key})
        self._write_state_file(st)
        self.enabled = bool(enabled)

    # ---------------- 声纹特征与判定 ---------------- #
    def compute_embedding(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> tuple[np.ndarray | None, float]:
        if self._extractor is None or audio_f32.size < int(0.55 * sample_rate):
            return None, 0.0
        t0 = time.perf_counter()
        with self._lock:
            stream = self._extractor.create_stream()
            stream.accept_waveform(sample_rate, audio_f32.astype(np.float32))
            stream.input_finished()
            if not self._extractor.is_ready(stream):
                return None, (time.perf_counter() - t0) * 1000.0
            emb = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(emb))
        if norm < 1e-6:
            return None, (time.perf_counter() - t0) * 1000.0
        return emb / norm, (time.perf_counter() - t0) * 1000.0

    def stash_candidate(self, utt_id: str, emb: np.ndarray | None) -> None:
        """Keep candidate embedding briefly until server/shortcuts confirm this was a real owner command."""
        if emb is None:
            return
        with self._lock:
            self._pending_embs[utt_id] = emb
            self._pending_order.append(utt_id)
            while len(self._pending_embs) > 12:
                old = self._pending_order.popleft()
                self._pending_embs.pop(old, None)

    def confirm_owner_utterance(self, utt_id: str, emb: np.ndarray | None = None) -> bool:
        """Silently self-learn / EMA-refine owner voiceprint ONLY from verified real commands!"""
        self.sync()
        if not self.enabled or self.enrolled:
            # 已手动录入的主人模板不做自适应改写，避免被带偏
            return False
        with self._lock:
            vec = emb if emb is not None else self._pending_embs.pop(utt_id, None)
            if vec is None:
                return False
            if self._owner_emb is None:
                # Auto-calibrate cleanly after just 2 verified owner commands!
                self._seed_embs.append(vec)
                if len(self._seed_embs) >= 2:
                    mean_e = np.mean(np.stack(self._seed_embs, axis=0), axis=0).astype(np.float32)
                    mean_e /= max(1e-6, float(np.linalg.norm(mean_e)))
                    self._owner_emb = mean_e
                    self._samples_seen = len(self._seed_embs)
                    self._save_profile()
                    return True
                return False
            else:
                # Gentle EMA adaptation only when similarity is healthy (>= 0.45) so strangers never drift it!
                sim = float(np.dot(vec, self._owner_emb))
                if sim >= 0.45:
                    updated = (0.90 * self._owner_emb + 0.10 * vec).astype(np.float32)
                    updated /= max(1e-6, float(np.linalg.norm(updated)))
                    self._owner_emb = updated
                    self._samples_seen += 1
                    self._save_profile()
                    return True
                return False

    def clear_profile(self) -> None:
        with self._lock:
            self._owner_emb = None
            self._seed_embs.clear()
            self._pending_embs.clear()
            self._samples_seen = 0
        try:
            if self.profile_path.exists():
                self.profile_path.unlink()
        except OSError:
            pass
        st = self._read_state_file()
        st.update({"enrolled": False, "enabled": bool(self.enabled), "level": self.level, "model": self.model_key})
        self._write_state_file(st)
        self.enrolled = False
        self._profile_mtime = self._stat_mtime(self.profile_path)

    def evaluate(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> tuple[bool, str, float | None, float, np.ndarray | None]:
        """Flexible 3-Zone Evaluation -> `(should_pass, zone, score, elapsed_ms, embedding)`."""
        self.sync()
        if not self.enabled or self._extractor is None:
            return True, "disabled", None, 0.0, None
        # Ultra-short utterances (<0.55s, e.g. "停!") skip embedding to stay instant & never miss emergency stops
        if audio_f32.size < int(0.55 * sample_rate):
            return True, "short", None, 0.0, None

        emb, ms = self.compute_embedding(audio_f32, sample_rate)
        if emb is None:
            return True, "uncalibrated", None, ms, None

        if self._owner_emb is None:
            # Still auto-learning from first 2 verified commands -> pass & return emb for stashing!
            return True, "learning", None, ms, emb

        score = round(float(np.dot(emb, self._owner_emb)), 3)
        if score >= self.owner_threshold:
            return True, "owner", score, ms, emb
        if score >= self.stranger_threshold:
            # Soft middle zone: don't blindly lock out owner (e.g. leaning back / hoarse), pass with hint!
            return True, "uncertain", score, ms, emb
        return False, "stranger", score, ms, emb


class LocalEdgeEngine:
    """Local GGUF ASR (Qwen3-ASR) with SenseVoice fallback and voiceprint verification."""

    def __init__(self, model_dir: Path = SENSEVOICE_DIR):
        self.model_dir = model_dir
        self._lock = threading.Lock()
        self._recognizer: Any = None
        self._qwen_model: Any = None
        self._qwen_session: Any = None
        self.asr_kind = "unavailable"
        self.engine_name = "未加载"
        self.supports_partial = False
        self.voiceprint = AdaptiveVoiceprintLock()
        self._init_asr()

    def _init_asr(self) -> None:
        if self._init_qwen3():
            return
        self._init_sensevoice()

    def _init_qwen3(self) -> bool:
        path = ASR_MODEL_PATH
        if path is None:
            return False
        if not path.is_file() or path.stat().st_size < 50_000_000:
            print(f"[Qwen3-ASR] model missing: {path}", flush=True)
            return False
        if not TRANSCRIBE_LIBRARY.is_file():
            print(f"[Qwen3-ASR] runtime missing: {TRANSCRIBE_LIBRARY}", flush=True)
            return False

        # The override must be set before importing transcribe_cpp: its native
        # library and sibling ggml backend DLLs are loaded at import time.
        os.environ["TRANSCRIBE_LIBRARY"] = str(TRANSCRIBE_LIBRARY)
        candidates = [ASR_BACKEND]
        if ASR_BACKEND != "cpu":
            candidates.append("cpu")
        last_error: Exception | None = None
        for backend in candidates:
            model = None
            session = None
            try:
                import transcribe_cpp as tc

                model = tc.Model(str(path), backend=backend)
                session = model.session(n_threads=ASR_THREADS)
                self._qwen_model = model
                self._qwen_session = session
                self.asr_kind = "qwen3_asr"
                self.engine_name = path.stem
                self.supports_partial = False  # native Qwen3 ASR is utterance-level, not streaming
                print(
                    f"[Qwen3-ASR] ready: {path.name} | backend={model.backend} | threads={ASR_THREADS}",
                    flush=True,
                )
                return True
            except Exception as e:
                last_error = e
                try:
                    if session is not None:
                        session.close()
                    if model is not None:
                        model.close()
                except Exception:
                    pass
                print(f"[Qwen3-ASR] backend {backend!r} init failed: {e}", flush=True)
        if last_error is not None:
            print(f"[Qwen3-ASR] falling back to SenseVoice: {last_error}", flush=True)
        return False

    def _init_sensevoice(self) -> None:
        mfile = self.model_dir / "model.int8.onnx"
        tfile = self.model_dir / "tokens.txt"
        if not (mfile.exists() and tfile.exists() and mfile.stat().st_size > 10_000_000):
            return
        try:
            import sherpa_onnx

            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(mfile),
                tokens=str(tfile),
                num_threads=4,
                use_itn=True,
                language="zh",
                provider="cpu",
                debug=False,
            )
            self.asr_kind = "sensevoice"
            self.engine_name = "SenseVoice-Small int8"
            self.supports_partial = True
            print("[SenseVoice] ready (fallback)", flush=True)
        except Exception as e:
            print(f"[SenseVoice] init failed: {e}", flush=True)
            self._recognizer = None

    @property
    def ready(self) -> bool:
        return self._qwen_session is not None or self._recognizer is not None

    def close(self) -> None:
        for obj in (self._qwen_session, self._qwen_model):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        self._qwen_session = None
        self._qwen_model = None

    def transcribe_and_verify(
        self,
        audio_f32: np.ndarray,
        sample_rate: int = 16000,
        is_partial: bool = False,
    ) -> EdgeTranscript:
        if not self.ready or audio_f32.size < 2400:
            return EdgeTranscript(text="")

        vp_pass, vp_zone, vp_score, vp_ms, emb = (True, "partial", None, 0.0, None)
        if not is_partial:
            vp_pass, vp_zone, vp_score, vp_ms, emb = self.voiceprint.evaluate(audio_f32, sample_rate)

        t0 = time.perf_counter()
        lang_f = ""
        emo_f = ""
        evt_f = ""
        try:
            with self._lock:
                if self._qwen_session is not None:
                    result = self._qwen_session.run(
                        audio_f32.astype(np.float32, copy=False),
                        timestamps="none",
                    )
                    raw_txt = result.text or ""
                    lang_f = (result.language or "").strip().lower()
                else:
                    stream = self._recognizer.create_stream()
                    stream.accept_waveform(sample_rate, audio_f32.astype(np.float32))
                    self._recognizer.decode_stream(stream)
                    raw_res = stream.result
                    raw_txt = getattr(raw_res, "text", "") or ""
                    lang_f = (getattr(raw_res, "lang", "") or "").strip("<>|").lower()
                    emo_f = (getattr(raw_res, "emotion", "") or "").strip("<>|").upper()
                    evt_f = (getattr(raw_res, "event", "") or "").strip("<>|")
        except Exception as e:
            print(f"[ASR] transcription failed: {type(e).__name__}: {e}", flush=True)
            return EdgeTranscript(
                text="",
                asr_ms=(time.perf_counter() - t0) * 1000.0,
                voiceprint_score=vp_score,
                voiceprint_zone=vp_zone,
                voiceprint_pass=vp_pass,
                voiceprint_ms=vp_ms,
                embedding=emb,
            )
        asr_ms = (time.perf_counter() - t0) * 1000.0

        clean, lang, emotion, aed = parse_sensevoice_output(raw_txt)
        if lang_f:
            lang = lang_f
        elif not re.search(r"[\u4e00-\u9fff]", clean) and re.search(r"[A-Za-z]", clean):
            lang = "en"
        if emo_f:
            emotion = emo_f
        if evt_f and evt_f not in aed:
            aed.append(evt_f)

        # Keep the original Zh/En noise guard for accidental language switches.
        if re.search(r"[\u3040-\u30FF\uAC00-\uD7AF]", clean):
            clean = re.sub(r"[\u3040-\u30FF\uAC00-\uD7AF]+", "", clean).strip()
        if lang in ("ja", "ko") and not re.search(r"[\u4E00-\u9FFF A-Za-z0-9]", clean):
            clean = ""
        if clean:
            clean = normalize_tech_homophones(clean)

        non_speech = (lang == "nospeech") or (
            any(e in NON_SPEECH_AED for e in aed) and len(re.sub(r"[\W_]+", "", clean)) <= 4
        )
        if is_junk_text(clean):
            clean = ""

        return EdgeTranscript(
            text=clean,
            lang=lang,
            emotion=emotion,
            aed_tags=aed,
            asr_ms=asr_ms,
            voiceprint_score=vp_score,
            voiceprint_zone=vp_zone,
            voiceprint_pass=vp_pass,
            voiceprint_ms=vp_ms,
            is_non_speech_event=non_speech,
            embedding=emb,
        )


# Backward-compatible import name for third-party launchers.
LocalSenseVoiceEngine = LocalEdgeEngine


class LocalSileroVAD:
    """Lightweight local Silero VAD v5 wrapper."""

    def __init__(self, model_path: Path = SILERO_PATH, sample_rate: int = 16000, threshold: float = 0.48):
        self.sample_rate = sample_rate
        self._vad: Any = None
        if model_path.exists() and model_path.stat().st_size > 100_000:
            try:
                import sherpa_onnx

                cfg = sherpa_onnx.VadModelConfig()
                cfg.silero_vad.model = str(model_path)
                cfg.silero_vad.threshold = threshold
                cfg.silero_vad.min_silence_duration = 0.25
                cfg.silero_vad.min_speech_duration = 0.14
                cfg.silero_vad.window_size = 512
                cfg.sample_rate = sample_rate
                cfg.num_threads = 1
                cfg.provider = "cpu"
                self._vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=12.0)
            except Exception:
                self._vad = None

    @property
    def ready(self) -> bool:
        return self._vad is not None

    def reset(self) -> None:
        if self._vad is not None:
            self._vad.reset()

    def is_speech_frame(self, frame_512_f32: np.ndarray) -> bool:
        if self._vad is None:
            return float(np.sqrt(np.mean(frame_512_f32 * frame_512_f32) + 1e-12)) > 0.011
        self._vad.accept_waveform(frame_512_f32)
        while not self._vad.empty():
            self._vad.pop()
        return bool(self._vad.is_speech_detected())
