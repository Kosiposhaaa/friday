"""Sentence-streaming TTS queue session with background prefetch."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import queue
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from friday.voice.speaker import TarsSpeaker


class _SpeechStreamSession:
    """Thread-safe queue that streams sentence 1 live and prefetches sentence 2+ in parallel."""

    def __init__(self, speaker: TarsSpeaker, gen_id: int) -> None:
        self._speaker = speaker
        self._gen_id = gen_id
        self._queue: queue.Queue[tuple[str, Any] | None] = queue.Queue()
        self._closed = False
        self._pushed_count = 0
        self.has_pushed = False
        self._prefetch_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="friday-tts-prefetch")
        self._thread = threading.Thread(
            target=self._worker,
            name="friday-tts-stream-session",
            daemon=True,
        )
        self._thread.start()

    def _prefetch_pcm(self, clean: str, eng: str, spd: float) -> tuple[bytes | None, float | None]:
        import friday.voice.speaker as _sp

        sp = self._speaker
        my_gen = self._gen_id
        if sp._cancel_event.is_set() or my_gen != sp._gen_id:
            return None, None
        cache_file = sp._cache_path(clean, engine=eng, speed=spd) if len(clean) <= _sp.TTS_CACHE_MAX_CHARS else None
        if cache_file is not None:
            cached = _sp._load_wav(cache_file)
            if cached:
                return cached, (1.0 if eng == "edge" else None)
        if eng == "fish" and _sp.get_fish_audio_api_key():
            pcm = _sp.TarsSpeaker._synth_fish_pcm(clean)
            if pcm and cache_file is not None:
                _sp._save_wav(cache_file, pcm)
            return pcm, None
        if eng == "edge":
            pcm = _sp._synth_edge_pcm(clean, speed=spd, voice_name=_sp._resolve_edge_voice(), jitter=False)
            if pcm and cache_file is not None:
                _sp._save_wav(cache_file, pcm)
            return pcm, 1.0
        return None, None

    def push_sentence(self, text: str) -> None:
        import friday.voice.speaker as _sp

        if self._closed or self._speaker._cancel_event.is_set() or self._gen_id != self._speaker._gen_id:
            return
        clean = _sp._clean_for_speech(text)
        if not clean:
            return
        self.has_pushed = True
        self._pushed_count += 1
        with self._speaker._lock:
            if self._gen_id == self._speaker._gen_id:
                self._speaker._current_text = (
                    f"{self._speaker._current_text} {clean}".strip()
                    if self._speaker._current_text
                    else clean
                )
        fut = None
        eng = _sp.get_tts_engine()
        if self._pushed_count >= 2 and eng in ("fish", "edge"):
            spd = _sp.get_tts_speed()
            try:
                fut = self._prefetch_pool.submit(self._prefetch_pcm, clean, eng, spd)
            except Exception:
                fut = None
        self._queue.put((clean, fut))

    def finish(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)

    def _speak_one(self, clean: str) -> None:
        import friday.voice.speaker as _sp

        sp = self._speaker
        my_gen = self._gen_id
        eng = _sp.get_tts_engine()
        if eng == "fish":
            if sp._stream_fish_and_play(clean, my_gen):
                return
            if sp._cancel_event.is_set() or my_gen != sp._gen_id:
                return
            if sp._stream_edge_and_play(clean, my_gen):
                return
            if sp._cancel_event.is_set() or my_gen != sp._gen_id:
                return
            sp._stream_live_and_play(clean, my_gen)
            return
        if eng == "edge":
            if sp._stream_edge_and_play(clean, my_gen):
                return
            if sp._cancel_event.is_set() or my_gen != sp._gen_id:
                return
            sp._stream_live_and_play(clean, my_gen)
            return
        sp._speak_segment(clean, my_gen)

    def _worker(self) -> None:
        sp = self._speaker
        my_gen = self._gen_id
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                if sp._cancel_event.is_set() or my_gen != sp._gen_id:
                    break
                clean, fut = item
                if fut is not None:
                    pcm: bytes | None = None
                    speed_override: float | None = None
                    try:
                        pcm, speed_override = fut.result()
                    except Exception:
                        pcm = None
                    if sp._cancel_event.is_set() or my_gen != sp._gen_id:
                        break
                    if pcm:
                        sp._play_pcm_blocking(pcm, my_gen, speed_override=speed_override)
                        continue
                self._speak_one(clean)
        finally:
            try:
                self._prefetch_pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            with sp._lock:
                if my_gen == sp._gen_id:
                    sp._set_speaking(False)
