"""Microphone capture helpers and async Web Control Panel session for owner voiceprint."""

from __future__ import annotations

from collections import deque
import queue
import threading
import time
from typing import TYPE_CHECKING, Any

import numpy as np
import sounddevice as sd

from friday.config import get_mic_device, get_voiceprint_threshold
from friday.voice.wasapi_comm_mic import WasapiCommunicationsInputStream

if TYPE_CHECKING:
    from friday.voice.voiceprint import VoiceprintEngine

SAMPLE_RATE = 16000

WIZARD_STEPS: tuple[dict[str, Any], ...] = (
    {
        "title": "Шаг 1 из 5 · Обычный спокойный голос",
        "phrase": "Пятница, привет! Подскажи, какая сегодня погода за окном и который сейчас час.",
        "hint": "Говори как обычно за компьютером, в нормальном темпе (~3–4 сек)",
        "pre_delay": 0.5,
        "wait_trigger": False,
    },
    {
        "title": "Шаг 2 из 5 · Уверенная команда",
        "phrase": "Пятница, открой браузер, включи мою любимую музыку и сделай звук чуть тише.",
        "hint": "Чуть энергичнее и чётче, как даёшь команду вслух",
        "pre_delay": 0.8,
        "wait_trigger": False,
    },
    {
        "title": "Шаг 3 из 5 · Спокойно и вполголоса",
        "phrase": "Слушай, Пятница, напомни мне через двадцать минут проверить почту и сообщения.",
        "hint": "Чуть тише и мягче, как утром или поздно вечером",
        "pre_delay": 0.8,
        "wait_trigger": False,
    },
    {
        "title": "Шаг 4 из 5 · Чуть дальше от микрофона",
        "phrase": "Пятница, проверь загрузку процессора, поставь паузу и скажи какие окна открыты.",
        "hint": "Откинься на спинку кресла или чуть отвернись от микрофона (1–2 метра)",
        "pre_delay": 1.6,
        "wait_trigger": False,
    },
    {
        "title": "Шаг 5 из 5 · С шумом на фоне (по желанию)",
        "phrase": "Пятница, найди мой сериал, запусти следующую серию и разверни видео на весь экран.",
        "hint": "Включи тихое видео или музыку на 20–30% и нажми «Записать шаг» — или «Завершить», 4 шагов уже достаточно",
        "pre_delay": 0.4,
        "wait_trigger": True,
    },
)


def compute_voiceprint_quality(steps_done: int, total_steps: int = 5) -> tuple[int, str]:
    """Return estimated (quality_pct, quality_label) for enrolled wizard clips."""
    done = max(0, int(steps_done))
    tot = max(1, int(total_steps))
    if done <= 0:
        return 0, ""
    if done >= tot:
        return 97, "Максимум"
    table = {1: (26, "Начальный"), 2: (48, "Средний"), 3: (68, "Хороший"), 4: (86, "Отличный")}
    if done in table:
        return table[done]
    pct = min(96, int(round((done / float(tot)) * 95.0)))
    return pct, "Отличный" if pct >= 80 else "Хороший"


def _open_capture_stream(on_pcm_16k: Any) -> Any:
    """Open WASAPI Communications mic (or sounddevice fallback) pushing 16 kHz PCM chunks."""
    from friday.voice.listener import _downsample_to_16k

    mic_dev = get_mic_device()
    sr_box = [SAMPLE_RATE]
    comm_ref: list[Any] = [None]

    def _on_audio(indata: bytes, _frames: int, _time_info: Any, _status: Any) -> None:
        active_sr = comm_ref[0].sample_rate if comm_ref[0] is not None else sr_box[0]
        on_pcm_16k(_downsample_to_16k(bytes(indata), active_sr))

    if mic_dev is None:
        try:
            comm = WasapiCommunicationsInputStream(callback=_on_audio)
            comm_ref[0] = comm
            comm.start()
            sr_box[0] = comm.sample_rate
            return comm
        except Exception:
            comm_ref[0] = None

    if mic_dev is not None:
        try:
            dev = sd.query_devices(mic_dev)
            native_sr = int(round(float(dev.get("default_samplerate", SAMPLE_RATE))))
            sr_box[0] = native_sr if native_sr > 0 else SAMPLE_RATE
        except Exception:
            sr_box[0] = SAMPLE_RATE
    blk = max(160, int(round(sr_box[0] * 0.1)))
    raw_stream = sd.RawInputStream(
        samplerate=sr_box[0],
        blocksize=blk,
        dtype="int16",
        channels=1,
        device=mic_dev,
        callback=_on_audio,
    )
    raw_stream.start()
    return raw_stream


def _capture_mic_pcm(
    duration_sec: float,
    cancel_event: threading.Event,
    on_progress: Any = None,
) -> bytes:
    """Capture 16 kHz mono int16 PCM for a fixed duration."""
    from friday.voice.listener import _calc_rms

    chunks: list[bytes] = []
    chunks_lock = threading.Lock()

    def _push(pcm16: bytes) -> None:
        if cancel_event.is_set():
            return
        with chunks_lock:
            chunks.append(pcm16)

    stream = _open_capture_stream(_push)
    try:
        t0 = time.monotonic()
        last_cnt = 0
        while not cancel_event.is_set():
            elapsed = time.monotonic() - t0
            if elapsed >= duration_sec:
                break
            rms_now = 0
            with chunks_lock:
                if len(chunks) > last_cnt:
                    last_cnt = len(chunks)
                    rms_now = _calc_rms(chunks[-1])
            if on_progress is not None:
                on_progress(min(1.0, elapsed / max(0.1, duration_sec)), rms_now)
            cancel_event.wait(0.1)
    finally:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    with chunks_lock:
        return b"".join(chunks)


def _capture_single_phrase_detailed(
    max_wait_sec: float,
    max_speech_sec: float,
    cancel_event: threading.Event,
    on_progress: Any = None,
) -> tuple[bytes, float, bool, str]:
    """Capture a spoken phrase with dead-mic early abort, quiet-mic sensitivity, and wall-clock deadline."""
    from friday.voice.listener import _calc_rms

    q_chunks: queue.Queue[bytes] = queue.Queue(maxsize=120)

    def _push(pcm16: bytes) -> None:
        if cancel_event.is_set():
            return
        try:
            q_chunks.put_nowait(pcm16)
        except queue.Full:
            pass

    stream = _open_capture_stream(_push)
    pre_roll: deque[bytes] = deque(maxlen=4)
    recorded: list[bytes] = []
    ambient_samples: list[float] = []
    ambient_rms = 22.0
    triggered = False
    onset_streak = 0
    speech_chunks = 0
    silence_chunks = 0
    total_chunks = 0
    dead_chunks = 0
    max_wait_chunks = max(10, int(round(max_wait_sec * 10)))
    max_speech_chunks = max(10, int(round(max_speech_sec * 10)))
    t_start = time.monotonic()
    hard_deadline = max(2.0, float(max_wait_sec) + float(max_speech_sec) + 2.0)

    try:
        while not cancel_event.is_set():
            elapsed = time.monotonic() - t_start
            if not triggered and elapsed >= max_wait_sec:
                return b"", 0.0, False, ("dead_mic" if dead_chunks >= 12 else "too_quiet")
            if elapsed >= hard_deadline:
                break

            try:
                chunk = q_chunks.get(timeout=0.15)
            except queue.Empty:
                if not triggered:
                    dead_chunks += 1
                    if dead_chunks >= 25:
                        return b"", 0.0, False, "dead_mic"
                continue

            rms = float(_calc_rms(chunk))
            total_chunks += 1
            if not triggered:
                if rms <= 3.0:
                    dead_chunks += 1
                    if dead_chunks >= 25:
                        return b"", 0.0, False, "dead_mic"
                else:
                    dead_chunks = 0

                if len(ambient_samples) < 3:
                    ambient_samples.append(rms)
                    ambient_rms = max(8.0, min(420.0, float(np.median(ambient_samples))))
                thr = max(36.0, ambient_rms * 1.9)
                pre_roll.append(chunk)
                if rms >= thr:
                    onset_streak += 1
                    if onset_streak >= 2:
                        triggered = True
                        recorded.extend(pre_roll)
                        speech_chunks = len(pre_roll)
                        silence_chunks = 0
                else:
                    onset_streak = 0
                    if total_chunks <= max_wait_chunks and rms < thr * 0.85:
                        ambient_rms = max(8.0, min(420.0, ambient_rms * 0.92 + rms * 0.08))
                if on_progress is not None:
                    frac = min(0.45, (total_chunks / float(max_wait_chunks)) * 0.45)
                    on_progress(frac, int(rms), False)
                if not triggered and total_chunks >= max_wait_chunks:
                    return b"", 0.0, False, "too_quiet"
            else:
                thr = max(30.0, ambient_rms * 1.65)
                recorded.append(chunk)
                if rms >= thr:
                    speech_chunks += 1
                    silence_chunks = 0
                else:
                    silence_chunks += 1
                if on_progress is not None:
                    frac = min(1.0, 0.45 + (len(recorded) / float(max_speech_chunks)) * 0.55)
                    on_progress(frac, int(rms), True)
                if (speech_chunks >= 6 and silence_chunks >= 8) or len(recorded) >= max_speech_chunks:
                    break
    finally:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    if cancel_event.is_set():
        return b"", 0.0, False, "cancelled"
    pcm = b"".join(recorded) if recorded else b""
    ok = bool(triggered and speech_chunks >= 4)
    return pcm, round(speech_chunks * 0.1, 2), ok, ("ok" if ok else "too_short")


def _capture_single_phrase_pcm(
    max_wait_sec: float,
    max_speech_sec: float,
    cancel_event: threading.Event,
    on_progress: Any = None,
) -> tuple[bytes, float, bool]:
    """Capture a single spoken phrase with VAD/RMS onset + automatic end-of-phrase stop."""
    pcm, speech_sec, ok, _reason = _capture_single_phrase_detailed(
        max_wait_sec=max_wait_sec,
        max_speech_sec=max_speech_sec,
        cancel_event=cancel_event,
        on_progress=on_progress,
    )
    return pcm, speech_sec, ok


class WebVoiceprintSession:
    """Async Web Control Panel controller for guided Google-style wizard, append, and live test."""

    def __init__(self, engine: VoiceprintEngine | None = None) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._step_trigger = threading.Event()
        self._finish_early = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "active": False,
            "mode": "idle",  # idle | wizard | enroll | test
            "phase": "idle",  # idle | preparing | waiting_trigger | recording | retry | processing | done | error
            "prompt": "",
            "message": "",
            "progress": 0.0,
            "last_rms": 0,
            "step_index": 0,
            "total_steps": 0,
            "steps_done": 0,
            "step_title": "",
            "step_phrase": "",
            "can_finish_early": False,
            "quality_pct": 0,
            "quality_label": "",
            "dead_mic": False,
            "test_score": None,
            "test_verified": None,
            "test_threshold": None,
            "error": "",
        }

    def _get_engine(self, voice_listener: Any) -> VoiceprintEngine:
        if voice_listener is not None and getattr(voice_listener, "_voiceprint", None) is not None:
            return voice_listener._voiceprint
        if self._engine is None:
            from friday.voice.voiceprint import VoiceprintEngine

            self._engine = VoiceprintEngine()
        return self._engine

    def _set_state(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def start_enroll(self, voice_listener: Any = None, *, append: bool = False) -> dict[str, Any]:
        """Start asynchronous 10s (or 5s append) voiceprint capture from configured microphone."""
        with self._lock:
            if self._state["active"]:
                return {"ok": False, "error": "Запись или тест уже выполняется."}
            self._cancel_event.clear()
            dur = 5.0 if append else 10.0
            prompt = (
                "Скажи 2–3 раза: «Пятница, проверь телегу / включи сериал» (например с дивана)"
                if append
                else "Говори естественно 10 секунд — например: «Пятница, какая погода? Пятница, включи музыку»"
            )
            self._state.update(
                {
                    "active": True,
                    "mode": "enroll",
                    "phase": "recording",
                    "prompt": prompt,
                    "message": f"Идёт запись с микрофона ({int(dur)} сек)...",
                    "progress": 0.0,
                    "last_rms": 0,
                    "test_score": None,
                    "test_verified": None,
                    "error": "",
                }
            )

        def _worker() -> None:
            eng = self._get_engine(voice_listener)
            paused = False
            try:
                if voice_listener is not None:
                    voice_listener.pause_for_training()
                    paused = True

                def _on_prog(frac: float, rms: int) -> None:
                    sec_left = max(0.0, dur * (1.0 - frac))
                    self._set_state(
                        progress=round(frac * 80.0, 1),
                        last_rms=int(rms) if rms > 0 else self._state.get("last_rms", 0),
                        message=f"Слушаю тебя... осталось {sec_left:.1f} с",
                    )

                pcm = _capture_mic_pcm(dur, self._cancel_event, on_progress=_on_prog)
                if self._cancel_event.is_set():
                    self._set_state(active=False, phase="idle", mode="idle", message="Отменено.")
                    return

                self._set_state(
                    phase="processing",
                    progress=85.0,
                    message="Извлекаю отпечаток голоса (ONNX CPU)...",
                )
                res = eng.enroll_from_pcm(pcm, append=append)
                if not res.get("ok"):
                    err = str(res.get("error") or "Ошибка записи отпечатка.")
                    self._set_state(
                        active=False,
                        phase="error",
                        error=err,
                        message=err,
                        progress=0.0,
                    )
                    return

                if voice_listener is not None and hasattr(voice_listener, "reload_voiceprint"):
                    voice_listener.reload_voiceprint()

                self._set_state(
                    active=False,
                    phase="done",
                    progress=100.0,
                    message=(
                        f"Готово! Запомнила голос ({res.get('voiced_sec', 0)} с речи, "
                        f"слепков в базе: {res.get('total_windows', 1)})."
                    ),
                )
            except Exception as exc:
                self._set_state(
                    active=False,
                    phase="error",
                    error=str(exc),
                    message=f"Ошибка микрофона: {exc}",
                    progress=0.0,
                )
            finally:
                if paused and voice_listener is not None:
                    voice_listener.resume_after_training()

        self._thread = threading.Thread(target=_worker, name="friday-vp-enroll", daemon=True)
        self._thread.start()
        return {"ok": True}

    def start_test(self, voice_listener: Any = None) -> dict[str, Any]:
        """Record 3.2 seconds and return similarity score against stored voiceprint."""
        eng = self._get_engine(voice_listener)
        if not eng.is_enrolled:
            return {"ok": False, "error": "Сначала запиши свой голос."}
        with self._lock:
            if self._state["active"]:
                return {"ok": False, "error": "Запись или тест уже выполняется."}
            self._cancel_event.clear()
            self._state.update(
                {
                    "active": True,
                    "mode": "test",
                    "phase": "recording",
                    "prompt": "Скажи «Пятница» (или включи YouTube / чужой голос к микрофону для проверки)",
                    "message": "Слушаю 3.2 сек для проверки...",
                    "progress": 0.0,
                    "last_rms": 0,
                    "test_score": None,
                    "test_verified": None,
                    "error": "",
                }
            )

        def _worker() -> None:
            paused = False
            dur = 3.2
            try:
                if voice_listener is not None:
                    voice_listener.pause_for_training()
                    paused = True

                def _on_prog(frac: float, rms: int) -> None:
                    sec_left = max(0.0, dur * (1.0 - frac))
                    self._set_state(
                        progress=round(frac * 85.0, 1),
                        last_rms=int(rms) if rms > 0 else self._state.get("last_rms", 0),
                        message=f"Проверяю голос... {sec_left:.1f} с",
                    )

                pcm = _capture_mic_pcm(dur, self._cancel_event, on_progress=_on_prog)
                if self._cancel_event.is_set():
                    self._set_state(active=False, phase="idle", mode="idle", message="Отменено.")
                    return

                self._set_state(phase="processing", progress=92.0, message="Сравниваю тембр...")
                thr = get_voiceprint_threshold()
                matched, score, reason = eng.verify_pcm(pcm, threshold=thr)
                if reason == "too_short":
                    self._set_state(
                        active=False,
                        phase="error",
                        error="Речь не обнаружена (фон/шум отсечён) — скажи фразу чётче.",
                        message="Речь не обнаружена (фон/шум отсечён) — скажи фразу чётче.",
                        progress=0.0,
                    )
                    return

                pct = int(round(max(0.0, min(1.0, score)) * 100.0))
                thr_pct = int(round(thr * 100.0))
                vsec = float(getattr(eng, "_last_voiced_sec", 0.0) or 0.0)
                verdict = (
                    f"Твой голос: {pct}% ✓ (порог {thr_pct}%, речи {vsec:.1f}с)"
                    if matched
                    else f"Чужой голос: {pct}% ✗ (отклонено, порог {thr_pct}%, речи {vsec:.1f}с)"
                )
                self._set_state(
                    active=False,
                    phase="done",
                    progress=100.0,
                    test_score=round(score, 3),
                    test_verified=bool(matched),
                    test_threshold=thr,
                    message=verdict,
                )
            except Exception as exc:
                self._set_state(
                    active=False,
                    phase="error",
                    error=str(exc),
                    message=f"Ошибка теста: {exc}",
                    progress=0.0,
                )
            finally:
                if paused and voice_listener is not None:
                    voice_listener.resume_after_training()

        self._thread = threading.Thread(target=_worker, name="friday-vp-test", daemon=True)
        self._thread.start()
        return {"ok": True}

    def cancel(self) -> dict[str, Any]:
        """Abort active enrollment, wizard, or live voiceprint test."""
        self._cancel_event.set()
        self._step_trigger.set()
        self._finish_early.set()
        self._set_state(active=False, phase="idle", mode="idle", message="Отменено.")
        return {"ok": True}

    def trigger_step(self) -> dict[str, Any]:
        """Trigger current waiting/retry wizard step."""
        with self._lock:
            if not self._state["active"] or self._state["mode"] != "wizard":
                return {"ok": False, "error": "Мастер настройки не запущен."}
        self._step_trigger.set()
        return {"ok": True}

    def finish_wizard(self) -> dict[str, Any]:
        """Finish guided wizard early using already recorded phrases (>= 3)."""
        with self._lock:
            if not self._state["active"] or self._state["mode"] != "wizard":
                return {"ok": False, "error": "Мастер настройки не запущен."}
            if not self._state.get("can_finish_early"):
                return {"ok": False, "error": "Запиши хотя бы 3 фразы перед завершением."}
        self._finish_early.set()
        self._step_trigger.set()
        return {"ok": True}

    def start_wizard(self, voice_listener: Any = None) -> dict[str, Any]:
        """Run Google-style 5-step guided voiceprint enrollment wizard."""
        with self._lock:
            if self._state["active"]:
                return {"ok": False, "error": "Запись или тест уже выполняется."}
            self._cancel_event.clear()
            self._step_trigger.clear()
            self._finish_early.clear()
            first = WIZARD_STEPS[0]
            self._state.update(
                {
                    "active": True,
                    "mode": "wizard",
                    "phase": "preparing",
                    "prompt": first["hint"],
                    "message": "Готовлю микрофон...",
                    "progress": 0.0,
                    "last_rms": 0,
                    "step_index": 0,
                    "total_steps": len(WIZARD_STEPS),
                    "steps_done": 0,
                    "step_title": first["title"],
                    "step_phrase": first["phrase"],
                    "can_finish_early": False,
                    "quality_pct": 0,
                    "quality_label": "",
                    "dead_mic": False,
                    "test_score": None,
                    "test_verified": None,
                    "error": "",
                }
            )

        def _worker() -> None:
            from friday.voice.listener import _play_chime_async

            eng = self._get_engine(voice_listener)
            paused = False
            collected_clips: list[bytes] = []
            n_steps = len(WIZARD_STEPS)

            try:
                if voice_listener is not None:
                    voice_listener.pause_for_training()
                    paused = True

                idx = 0
                while idx < n_steps and not self._cancel_event.is_set() and not self._finish_early.is_set():
                    step = WIZARD_STEPS[idx]
                    base_pct = (len(collected_clips) / float(n_steps)) * 90.0
                    can_early = len(collected_clips) >= 3
                    q_pct, q_lbl = compute_voiceprint_quality(len(collected_clips), n_steps)
                    self._set_state(
                        step_index=idx,
                        total_steps=n_steps,
                        steps_done=len(collected_clips),
                        step_title=step["title"],
                        step_phrase=step["phrase"],
                        prompt=step["hint"],
                        can_finish_early=can_early,
                        quality_pct=q_pct,
                        quality_label=q_lbl,
                        dead_mic=False,
                        progress=round(base_pct, 1),
                    )

                    if step.get("wait_trigger"):
                        self._step_trigger.clear()
                        self._set_state(
                            phase="waiting_trigger",
                            message="Включи тихий фон и нажми «Записать шаг» (Пробел) — или «Завершить сейчас».",
                        )
                        while not self._step_trigger.is_set() and not self._finish_early.is_set() and not self._cancel_event.is_set():
                            self._step_trigger.wait(0.1)
                        if self._cancel_event.is_set() or self._finish_early.is_set():
                            break
                    elif float(step.get("pre_delay") or 0.0) > 0.0:
                        self._set_state(phase="preparing", message="Приготовься...")
                        if self._cancel_event.wait(float(step["pre_delay"])):
                            break

                    if self._cancel_event.is_set() or self._finish_early.is_set():
                        break

                    _play_chime_async("wake")
                    self._set_state(
                        phase="recording",
                        message="Говори фразу на экране...",
                        last_rms=0,
                    )

                    def _on_step_prog(frac: float, rms: int, heard_speech: bool) -> None:
                        step_pct = base_pct + frac * (90.0 / float(n_steps))
                        msg = "Слышу, записываю фразу..." if heard_speech else "Слушаю, произнеси фразу..."
                        self._set_state(
                            progress=round(step_pct, 1),
                            last_rms=int(rms) if rms > 0 else self._state.get("last_rms", 0),
                            message=msg,
                        )

                    pcm, _vsec, ok_heard, cap_reason = _capture_single_phrase_detailed(
                        max_wait_sec=7.5,
                        max_speech_sec=6.5,
                        cancel_event=self._cancel_event,
                        on_progress=_on_step_prog,
                    )
                    if self._cancel_event.is_set():
                        break

                    if ok_heard and pcm:
                        collected_clips.append(pcm)
                        _play_chime_async("confirm")
                        q_pct, q_lbl = compute_voiceprint_quality(len(collected_clips), n_steps)
                        self._set_state(
                            steps_done=len(collected_clips),
                            can_finish_early=len(collected_clips) >= 3,
                            quality_pct=q_pct,
                            quality_label=q_lbl,
                            dead_mic=False,
                            message="Принято!",
                        )
                        idx += 1
                    else:
                        self._step_trigger.clear()
                        is_dead = cap_reason == "dead_mic"
                        retry_msg = (
                            "Микрофон молчит (RMS ≈ 0–2). Проверь, не выключен ли он кнопкой или выбери другой микрофон."
                            if is_dead
                            else "Не расслышала — скажи чуть громче и чётче, затем нажми «Записать шаг» (Пробел)."
                        )
                        self._set_state(
                            phase="retry",
                            can_finish_early=len(collected_clips) >= 3,
                            dead_mic=is_dead,
                            message=retry_msg,
                        )
                        while not self._step_trigger.is_set() and not self._finish_early.is_set() and not self._cancel_event.is_set():
                            self._step_trigger.wait(0.1)

                if self._cancel_event.is_set():
                    self._set_state(active=False, phase="idle", mode="idle", message="Отменено.")
                    return

                if not collected_clips:
                    err = "Не записано ни одной фразы. Попробуй снова."
                    self._set_state(active=False, phase="error", error=err, message=err, progress=0.0)
                    return

                self._set_state(
                    phase="processing",
                    progress=94.0,
                    message="Собираю цифровой отпечаток голоса (ONNX CPU)...",
                )
                res = eng.enroll_from_clips(collected_clips, append=False)
                if not res.get("ok"):
                    err = str(res.get("error") or "Ошибка записи отпечатка.")
                    self._set_state(active=False, phase="error", error=err, message=err, progress=0.0)
                    return

                if voice_listener is not None and hasattr(voice_listener, "reload_voiceprint"):
                    voice_listener.reload_voiceprint()

                _play_chime_async("done")
                self._set_state(
                    active=False,
                    phase="done",
                    progress=100.0,
                    steps_done=len(collected_clips),
                    message=(
                        f"Голос настроен! Записано {res.get('clips_used', len(collected_clips))} фраз "
                        f"(слепков в базе: {res.get('total_windows', 1)})."
                    ),
                )
            except Exception as exc:
                self._set_state(
                    active=False,
                    phase="error",
                    error=str(exc),
                    message=f"Ошибка микрофона: {exc}",
                    progress=0.0,
                )
            finally:
                if paused and voice_listener is not None:
                    voice_listener.resume_after_training()

        self._thread = threading.Thread(target=_worker, name="friday-vp-wizard", daemon=True)
        self._thread.start()
        return {"ok": True}

    def status(self) -> dict[str, Any]:
        """Return current enrollment/test progress snapshot."""
        with self._lock:
            return dict(self._state)
