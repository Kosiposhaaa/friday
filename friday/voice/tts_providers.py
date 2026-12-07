"""TTS backend providers (Edge-TTS, Fish Audio, Gemini Live) for TarsSpeaker."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
import socket
import sys
import threading
import time
from typing import Any

import httpx2
import sounddevice as sd
from google.genai import types

from friday.core.bg_pool import submit_bg
from friday.logger import log_event
from friday.network import build_aiohttp_kwargs, get_httpx_client_kwargs, resolve_effective_proxy
from friday.voice.tts_dsp import TTS_SAMPLE_RATE

_SHARED_FISH_LOCK = threading.Lock()
_SHARED_FISH_CLIENT: httpx2.Client | None = None
_SHARED_FISH_PROXY: str = ""


def _build_edge_comm_kwargs(voice_name: str, rate_str: str, proxy_url: str) -> dict[str, Any]:
    """Build edge_tts.Communicate kwargs using IPv4 SOCKS5 connector (rdns=True) inside active event loop."""
    kwargs: dict[str, Any] = {
        "voice": voice_name,
        "rate": rate_str,
        "connect_timeout": 4,
        "receive_timeout": 8,
    }
    aio_kw = build_aiohttp_kwargs(
        "https://speech.platform.bing.com/",
        proxy_override=(proxy_url or ""),
    )
    aio_kw.pop("trust_env", None)
    kwargs.update(aio_kw)
    return kwargs


def _synth_edge_pcm(
    text: str,
    speed: float | None = None,
    voice_name: str | None = None,
    jitter: bool = False,
) -> bytes | None:
    """Synthesize speech via Edge-TTS, decode MP3 via miniaudio, and trim edge silence."""
    import friday.voice.speaker as _sp

    spoken = _sp._prepare_russian_pronunciation(text)
    if not spoken:
        return None
    edge_voice = voice_name or _sp._resolve_edge_voice()
    spd = _sp.get_tts_speed() if speed is None else speed
    rate_str = _sp._compute_edge_rate(spd, spoken, jitter=jitter)
    proxy_url = resolve_effective_proxy("https://speech.platform.bing.com/") or (_sp.get_proxy_url() or "").strip()

    async def _collect() -> bytes:
        t_start = time.perf_counter()
        for attempt in range(2):
            try:
                kwargs = _sp._build_edge_comm_kwargs(edge_voice, rate_str, proxy_url)
                comm = _sp.edge_tts.Communicate(spoken, **kwargs)
                mp3_buf = bytearray()
                async for chunk in comm.stream():
                    if chunk.get("type") == "audio" and chunk.get("data"):
                        mp3_buf.extend(chunk["data"])
                if mp3_buf:
                    return bytes(mp3_buf)
            except Exception:
                if attempt == 1 or (time.perf_counter() - t_start) >= 3.0:
                    raise
            if attempt == 0:
                await asyncio.sleep(0.12)
        return b""

    try:
        mp3_bytes = asyncio.run(_collect())
        if not mp3_bytes:
            return None
        decoded = _sp.miniaudio.decode(
            mp3_bytes,
            output_format=_sp.miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=TTS_SAMPLE_RATE,
        )
        return _sp._trim_silence_pcm(decoded.samples.tobytes())
    except Exception as exc:
        print(f"[TTS] Edge-TTS error: {exc!r}", flush=True)
        return None


def _get_shared_fish_client() -> httpx2.Client:
    """Return persistent HTTP keep-alive client for Fish Audio, rebuilding only if proxy changes."""
    global _SHARED_FISH_CLIENT, _SHARED_FISH_PROXY
    cur_proxy = resolve_effective_proxy("https://api.fish.audio/")
    with _SHARED_FISH_LOCK:
        if _SHARED_FISH_CLIENT is None or _SHARED_FISH_CLIENT.is_closed or _SHARED_FISH_PROXY != cur_proxy:
            if _SHARED_FISH_CLIENT is not None and not _SHARED_FISH_CLIENT.is_closed:
                try:
                    _SHARED_FISH_CLIENT.close()
                except Exception:
                    pass
            kwargs = get_httpx_client_kwargs("https://api.fish.audio/")
            _SHARED_FISH_CLIENT = httpx2.Client(**kwargs, timeout=15.0)
            _SHARED_FISH_PROXY = cur_proxy
        return _SHARED_FISH_CLIENT


def _prewarm_fish_connection() -> None:
    """Warm up the persistent Fish Audio TCP+TLS keep-alive pool in background."""
    import friday.voice.speaker as _sp

    if _sp.get_tts_engine() != "fish" or not _sp.get_fish_audio_api_key():
        return
    if "unittest" in sys.modules:
        return

    def _warm() -> None:
        try:
            _get_shared_fish_client().head("https://api.fish.audio/", timeout=4.0)
        except Exception:
            pass

    submit_bg("fish-prewarm", _warm)


def synth_gemini_pcm(speaker: Any, text: str) -> bytes | None:
    """Synthesize non-streaming 24 kHz mono PCM via Gemini TTS model."""
    import friday.voice.speaker as _sp

    client = speaker._client
    if client is None:
        return None
    voice = _sp._resolve_gemini_voice()
    try:
        resp = client.models.generate_content(
            model=_sp.TTS_MODEL,
            contents=text,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                    )
                ),
            ),
        )
        cand = resp.candidates[0] if resp.candidates else None
        parts = cand.content.parts if cand and cand.content else []
        for p in parts:
            inline = getattr(p, "inline_data", None)
            if inline and getattr(inline, "data", None):
                return _sp._decode_gemini_audio(bytes(inline.data), getattr(inline, "mime_type", ""))
    except Exception:
        return None
    return None


def synth_tts_pcm(speaker: Any, text: str) -> bytes | None:
    """Synthesize clean 24 kHz mono PCM via active engine (Fish, Edge-TTS, or Gemini) with disk WAV cache."""
    import friday.voice.speaker as _sp

    eng = _sp.get_tts_engine()
    spd = _sp.get_tts_speed()
    cache_file = speaker._cache_path(text, engine=eng, speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
    if cache_file is not None:
        cached = _sp._load_wav(cache_file)
        if cached:
            return cached

    if eng == "fish":
        pcm = speaker._synth_fish_pcm(text)
        if pcm:
            if cache_file is not None:
                _sp._save_wav(cache_file, pcm)
            return pcm
        pcm_edge = _sp._synth_edge_pcm(text, speed=spd)
        if pcm_edge:
            fb_cache = speaker._cache_path(text, engine="edge", speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
            if fb_cache is not None:
                _sp._save_wav(fb_cache, pcm_edge)
            return pcm_edge
        return None

    if eng == "edge":
        pcm = _sp._synth_edge_pcm(text, speed=spd)
        if pcm:
            if cache_file is not None:
                _sp._save_wav(cache_file, pcm)
            return pcm
        pcm_fb = speaker._synth_gemini_pcm(text)
        if pcm_fb:
            fb_cache = speaker._cache_path(text, engine="gemini", speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
            if fb_cache is not None:
                _sp._save_wav(fb_cache, pcm_fb)
            return pcm_fb
        return None

    pcm = speaker._synth_gemini_pcm(text)
    if pcm:
        if cache_file is not None:
            _sp._save_wav(cache_file, pcm)
        return pcm
    pcm_edge = _sp._synth_edge_pcm(text, speed=spd)
    if pcm_edge:
        fb_cache = speaker._cache_path(text, engine="edge", speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
        if fb_cache is not None:
            _sp._save_wav(fb_cache, pcm_edge)
        return pcm_edge
    return None


def stream_edge_chunk_live(
    speaker: Any,
    text: str,
    gen_id: int,
    speed: float,
    voice_name: str,
) -> bool:
    """Stream Edge-TTS MP3 chunks live into sounddevice as progressive decode succeeds."""
    import friday.voice.speaker as _sp

    spoken = _sp._prepare_russian_pronunciation(text)
    if not spoken:
        return False
    rate_str = _sp._compute_edge_rate(speed, spoken, jitter=False)
    proxy_url = resolve_effective_proxy("https://speech.platform.bing.com/") or (_sp.get_proxy_url() or "").strip()
    cache_file = speaker._cache_path(text, engine="edge", speed=speed) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
    want_channels = 1
    t0 = time.perf_counter()

    async def _stream_live() -> bool:
        kwargs = _sp._build_edge_comm_kwargs(voice_name, rate_str, proxy_url)
        comm = _sp.edge_tts.Communicate(spoken, **kwargs)
        mp3_buf = bytearray()
        emitted_samples = 0
        last_decode_len = 0
        collected_pcm = bytearray()
        played_any = False
        interrupted = False
        ttfb_ms = 0.0
        stream: sd.RawOutputStream | None = None
        out_channels = 1
        lock_acquired = False

        def _emit_pcm(new_pcm: bytes, is_first: bool, is_last: bool) -> bool:
            nonlocal played_any, interrupted, ttfb_ms, stream, out_channels, lock_acquired
            if not new_pcm:
                return True
            collected_pcm.extend(new_pcm)
            chunk_out = _sp._trim_leading_silence_pcm(new_pcm) if is_first else new_pcm
            if not chunk_out:
                return True
            chunk_out = _sp._apply_ai_voice_fx(chunk_out, TTS_SAMPLE_RATE, reset=is_first)
            if is_first or is_last:
                chunk_out = _sp._apply_edge_fade(chunk_out, fade_ms=8.0, head=is_first, tail=is_last)
            if not lock_acquired:
                speaker._play_lock.acquire()
                lock_acquired = True
                if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                    interrupted = True
                    return False
                speaker._set_speaking(True)
                ttfb_ms = (time.perf_counter() - t0) * 1000.0
                stream, out_channels = speaker._open_raw_output_stream(want_channels)
                stream.start()
            slice_bytes = int(TTS_SAMPLE_RATE * 0.04) * 2 * out_channels
            played_any = True
            assert stream is not None
            for off in range(0, len(chunk_out), slice_bytes):
                if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                    interrupted = True
                    stream.abort()
                    return False
                sl = chunk_out[off : off + slice_bytes]
                speaker._emit_pcm_level(sl)
                stream.write(sl)
            return True

        try:
            async for chunk in comm.stream():
                if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                    interrupted = True
                    break
                if chunk.get("type") == "audio" and chunk.get("data"):
                    mp3_buf.extend(chunk["data"])
                    if len(mp3_buf) - last_decode_len >= 2400:
                        last_decode_len = len(mp3_buf)
                        try:
                            dec = _sp.miniaudio.decode(
                                bytes(mp3_buf),
                                output_format=_sp.miniaudio.SampleFormat.SIGNED16,
                                nchannels=1,
                                sample_rate=TTS_SAMPLE_RATE,
                            )
                            ns = len(dec.samples)
                            if ns - emitted_samples >= 1200:
                                new_pcm = dec.samples[emitted_samples:].tobytes()
                                is_first = not played_any
                                emitted_samples = ns
                                if not _emit_pcm(new_pcm, is_first=is_first, is_last=False):
                                    break
                        except Exception:
                            pass

            if not interrupted and mp3_buf:
                try:
                    dec = _sp.miniaudio.decode(
                        bytes(mp3_buf),
                        output_format=_sp.miniaudio.SampleFormat.SIGNED16,
                        nchannels=1,
                        sample_rate=TTS_SAMPLE_RATE,
                    )
                    ns = len(dec.samples)
                    if ns > emitted_samples:
                        new_pcm = dec.samples[emitted_samples:].tobytes()
                        emitted_samples = ns
                        _emit_pcm(new_pcm, is_first=not played_any, is_last=True)
                except Exception:
                    pass
        finally:
            if stream is not None:
                try:
                    if not interrupted:
                        stream.stop()
                    stream.close()
                except Exception:
                    pass
            if lock_acquired:
                speaker._play_lock.release()

        if played_any:
            total_ms = (time.perf_counter() - t0) * 1000.0
            log_event("TTS", f"edge_stream ttfb_ms={ttfb_ms:.0f} total_ms={total_ms:.0f} chars={len(text)}")
        if played_any and not interrupted and cache_file is not None and collected_pcm:
            trimmed = _sp._trim_silence_pcm(bytes(collected_pcm))
            if trimmed:
                _sp._save_wav(cache_file, trimmed)
        return played_any or interrupted

    if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
        return True
    try:
        return asyncio.run(_stream_live())
    except Exception as exc:
        log_event("WARN", f"edge_stream_error chars={len(text)}: {exc}")
        return False


def stream_edge_and_play(
    speaker: Any,
    text: str,
    gen_id: int,
) -> bool:
    """Stream Edge-TTS live for normal replies or parallel-prefetch chunks for long texts."""
    import friday.voice.speaker as _sp

    spd = _sp.get_tts_speed()
    edge_voice = _sp._resolve_edge_voice()
    if len(text) <= 360:
        if speaker._stream_edge_chunk_live(text, gen_id, spd, edge_voice):
            return True
        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
            return True

    chunks = _sp._split_edge_chunks(text)
    if not chunks:
        return False

    def _get_chunk_pcm(chunk_text: str) -> bytes | None:
        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
            return None
        cfile = speaker._cache_path(chunk_text, engine="edge", speed=spd) if len(chunk_text) <= _sp.TTS_CACHE_MAX_CHARS else None
        if cfile is not None:
            cached = _sp._load_wav(cfile)
            if cached:
                return cached
        use_jitter = len(chunk_text) > 120
        pcm = _sp._synth_edge_pcm(chunk_text, speed=spd, voice_name=edge_voice, jitter=use_jitter)
        if pcm and cfile is not None:
            _sp._save_wav(cfile, pcm)
        return pcm

    def _wait_future(fut: Any) -> bytes | None:
        deadline = 14.0
        elapsed = 0.0
        while elapsed < deadline:
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                return None
            try:
                return fut.result(timeout=0.05)
            except Exception as exc:
                if exc.__class__.__name__ == "TimeoutError":
                    elapsed += 0.05
                    continue
                return None
        return None

    t0 = time.perf_counter()
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="friday-edge")
    played_any = False
    try:
        futs: list[Any] = [pool.submit(_get_chunk_pcm, chunks[0][0])]
        if len(chunks) > 1:
            futs.append(pool.submit(_get_chunk_pcm, chunks[1][0]))
        first_pcm = _wait_future(futs[0])
        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
            return True
        if not first_pcm:
            return False

        cf_bytes = max(16, int(round(TTS_SAMPLE_RATE * 0.024))) * 2
        pending_tail = b""
        pending_gap = 0.0
        want_channels = 1

        with speaker._play_lock:
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                return True
            speaker._set_speaking(True)
            ttfb_ms = (time.perf_counter() - t0) * 1000.0
            try:
                stream, out_channels = speaker._open_raw_output_stream(want_channels)
                slice_bytes = int(TTS_SAMPLE_RATE * 0.04) * 2 * out_channels
                with stream:
                    def _write_buf(buf: bytes) -> bool:
                        out_buf = buf
                        for off in range(0, len(out_buf), slice_bytes):
                            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                                stream.abort()
                                return False
                            sl = out_buf[off : off + slice_bytes]
                            speaker._emit_pcm_level(sl)
                            stream.write(sl)
                        return True

                    for idx in range(len(chunks)):
                        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                            stream.abort()
                            return True
                        if idx + 1 < len(chunks) and len(futs) <= idx + 1:
                            futs.append(pool.submit(_get_chunk_pcm, chunks[idx + 1][0]))
                        raw_pcm = first_pcm if idx == 0 else _wait_future(futs[idx])
                        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                            stream.abort()
                            return True
                        if not raw_pcm:
                            if pending_tail:
                                _write_buf(_sp._apply_edge_fade(pending_tail, fade_ms=10.0, head=False, tail=True))
                                pending_tail = b""
                            return played_any

                        fx_pcm = _sp._apply_ai_voice_fx(raw_pcm, TTS_SAMPLE_RATE, reset=(idx == 0))
                        if idx > 0 and pending_tail:
                            combined = _sp._crossfade_boundary_pcm(
                                pending_tail,
                                fx_pcm,
                                crossfade_ms=24.0,
                                gap_ms=pending_gap,
                            )
                            pending_tail = b""
                        else:
                            combined = _sp._apply_edge_fade(fx_pcm, fade_ms=8.0, head=True, tail=False)

                        has_more = (idx + 1) < len(chunks)
                        if has_more and len(combined) > cf_bytes * 2:
                            to_play = combined[:-cf_bytes]
                            pending_tail = combined[-cf_bytes:]
                            pending_gap = chunks[idx][1]
                        else:
                            to_play = _sp._apply_edge_fade(combined, fade_ms=10.0, head=False, tail=True)
                            pending_tail = b""

                        played_any = True
                        if to_play and not _write_buf(to_play):
                            return True

                    if pending_tail:
                        _write_buf(_sp._apply_edge_fade(pending_tail, fade_ms=10.0, head=False, tail=True))
            except Exception:
                return played_any
        if played_any:
            log_event("TTS", f"edge_chunks ttfb_ms={ttfb_ms:.0f} total_ms={(time.perf_counter()-t0)*1000:.0f} chars={len(text)}")
        return played_any
    except Exception:
        return played_any
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def synth_fish_pcm(
    text: str,
    api_key: str = "",
    voice_id: str = "",
    model: str = "",
) -> bytes | None:
    """Synthesize 24 kHz 16-bit mono PCM via Fish Audio REST API."""
    import friday.voice.speaker as _sp

    key = (api_key or _sp.get_fish_audio_api_key()).strip()
    if not key or not (text or "").strip():
        return None
    ref = (voice_id if voice_id != "" else _sp.get_fish_audio_voice_id()).strip()
    mdl = (model or _sp.get_fish_audio_model()).strip() or "s2.1-pro-free"
    payload: dict[str, Any] = {
        "text": text.strip(),
        "format": "pcm",
        "sample_rate": TTS_SAMPLE_RATE,
        "latency": "balanced",
    }
    if ref:
        payload["reference_id"] = ref
    try:
        client = _get_shared_fish_client()
        resp = client.post(
            "https://api.fish.audio/v1/tts",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "model": mdl,
            },
            json=payload,
        )
        if resp.status_code != 200 or not resp.content:
            err_snip = (resp.text or "")[:180].replace("\n", " ").strip()
            print(f"[TTS] Fish Audio HTTP {resp.status_code}: {err_snip}", flush=True)
            return None
        raw = bytes(resp.content)
        if len(raw) % 2:
            raw = raw[:-1]
        if not raw:
            return None
        return _sp._trim_silence_pcm(raw)
    except Exception as exc:
        print(f"[TTS] Fish Audio error: {exc!r}", flush=True)
        return None


def stream_fish_and_play(
    speaker: Any,
    text: str,
    gen_id: int,
) -> bool:
    """Stream live 24 kHz PCM from Fish Audio over a persistent keep-alive HTTP client."""
    import friday.voice.speaker as _sp

    key = _sp.get_fish_audio_api_key()
    if not key or not (text or "").strip():
        return False
    spd = _sp.get_tts_speed()
    vid = _sp.get_fish_audio_voice_id().strip()
    mdl = _sp.get_fish_audio_model().strip() or "s2.1-pro-free"

    cache_file = speaker._cache_path(text, engine="fish", speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
    if cache_file is not None:
        cached = _sp._load_wav(cache_file)
        if cached:
            t0 = time.perf_counter()
            speaker._play_pcm_blocking(cached, gen_id)
            log_event("TTS", f"fish cached=True play_ms={(time.perf_counter()-t0)*1000:.0f} chars={len(text)}")
            return True

    sents = (
        [text.strip()]
        if len(text) <= 450
        else [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()] or [text.strip()]
    )
    use_stretch = abs(spd - 1.0) >= 0.03
    min_block_bytes = 9600 if use_stretch else 3840
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "model": mdl,
    }

    t0 = time.perf_counter()
    ttfb_ms = 0.0
    played_any = False
    interrupted = False
    collected_pcm = bytearray()
    stream: sd.RawOutputStream | None = None
    out_channels = 1
    lock_acquired = False
    want_channels = 1

    def _flush_pcm_block(block: bytes, is_first: bool, is_last: bool) -> bool:
        nonlocal played_any, interrupted, ttfb_ms, stream, out_channels, lock_acquired
        if not block:
            return True
        collected_pcm.extend(block)
        proc = _sp._trim_leading_silence_pcm(block) if is_first else block
        if not proc:
            return True
        if use_stretch:
            proc = _sp._time_stretch_pcm(proc, spd)
        proc = _sp._apply_ai_voice_fx(proc, TTS_SAMPLE_RATE, reset=is_first)
        if is_first or is_last:
            proc = _sp._apply_edge_fade(proc, fade_ms=8.0, head=is_first, tail=is_last)

        if not lock_acquired:
            speaker._play_lock.acquire()
            lock_acquired = True
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                interrupted = True
                return False
            speaker._set_speaking(True)
            ttfb_ms = (time.perf_counter() - t0) * 1000.0
            stream, out_channels = speaker._open_raw_output_stream(want_channels)
            stream.start()
        slice_bytes = int(TTS_SAMPLE_RATE * 0.04) * 2 * out_channels
        played_any = True
        assert stream is not None
        for off in range(0, len(proc), slice_bytes):
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                interrupted = True
                stream.abort()
                return False
            sl = proc[off : off + slice_bytes]
            speaker._emit_pcm_level(sl)
            stream.write(sl)
        return True

    try:
        client = speaker._get_fish_client()
        first_block_pending = True
        for s_idx, sent in enumerate(sents):
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                interrupted = True
                break
            payload: dict[str, Any] = {
                "text": sent,
                "format": "pcm",
                "sample_rate": TTS_SAMPLE_RATE,
            }
            if vid:
                payload["reference_id"] = vid
            carry = b""
            pending = bytearray()
            with client.stream(
                "POST",
                "https://api.fish.audio/v1/tts",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    err_snip = (resp.read().decode("utf-8", errors="ignore") or "")[:180].replace("\n", " ").strip()
                    print(f"[TTS] Fish Audio HTTP {resp.status_code}: {err_snip}", flush=True)
                    break
                for raw_chunk in resp.iter_bytes(chunk_size=4096):
                    if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                        interrupted = True
                        break
                    if not raw_chunk:
                        continue
                    data = carry + raw_chunk
                    if len(data) % 2:
                        carry = data[-1:]
                        data = data[:-1]
                    else:
                        carry = b""
                    if not data:
                        continue
                    pending.extend(data)
                    if len(pending) >= min_block_bytes:
                        blk = bytes(pending)
                        pending.clear()
                        ok = _flush_pcm_block(blk, is_first=first_block_pending, is_last=False)
                        first_block_pending = False
                        if not ok:
                            break
            if interrupted:
                break
            if pending:
                blk = bytes(pending)
                pending.clear()
                ok = _flush_pcm_block(
                    blk,
                    is_first=first_block_pending,
                    is_last=(s_idx == len(sents) - 1),
                )
                first_block_pending = False
                if not ok:
                    break
    except Exception as exc:
        print(f"[TTS] Fish Audio stream error: {exc!r}", flush=True)
    finally:
        if stream is not None:
            try:
                if not interrupted:
                    stream.stop()
                stream.close()
            except Exception:
                pass
        if lock_acquired:
            speaker._play_lock.release()

    if played_any:
        log_event("TTS", f"fish_stream ttfb_ms={ttfb_ms:.0f} total_ms={(time.perf_counter()-t0)*1000:.0f} chars={len(text)}")
    if played_any and not interrupted and cache_file is not None and collected_pcm:
        trimmed = _sp._trim_silence_pcm(bytes(collected_pcm))
        if trimmed:
            _sp._save_wav(cache_file, trimmed)
    return played_any or interrupted


def stream_live_and_play(
    speaker: Any,
    text: str,
    gen_id: int,
) -> bool:
    """Stream audio from Gemini Live API directly to speakers as chunks arrive."""
    import friday.voice.speaker as _sp

    client = speaker._client
    if client is None:
        return False

    voice = _sp._resolve_gemini_voice()
    spd = _sp.get_tts_speed()
    use_stretch = abs(spd - 1.0) >= 0.03
    pacing_hint = _sp._pacing_instruction(spd)
    cache_file = speaker._cache_path(text, engine="gemini", speed=spd) if len(text) <= _sp.TTS_CACHE_MAX_CHARS else None
    want_channels = 1

    async def _run_live() -> bool:
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                )
            ),
            system_instruction=(
                "Ты — голосовой синтезатор Пятница. Произноси ТОЧНО переданный тебе текст "
                "на русском языке спокойно, уверенно и естественно. "
                f"{pacing_hint} Ничего не добавляй от себя."
            ),
        )
        collected = bytearray()
        raw_pending = bytearray()
        interrupted = False
        played_any = False
        out_channels = 1

        def _write_pcm(out_stream: sd.RawOutputStream, chunk: bytes) -> bool:
            nonlocal interrupted
            fx_chunk = _sp._apply_ai_voice_fx(chunk, TTS_SAMPLE_RATE, reset=False)
            slice_bytes = int(TTS_SAMPLE_RATE * 0.04) * 2 * out_channels
            for off in range(0, len(fx_chunk), slice_bytes):
                if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                    interrupted = True
                    out_stream.abort()
                    return False
                sl = fx_chunk[off : off + slice_bytes]
                speaker._emit_pcm_level(sl)
                out_stream.write(sl)
            return True

        async with client.aio.live.connect(model=_sp.LIVE_AUDIO_MODEL, config=cfg) as session:
            if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                return True
            await session.send_client_content(
                turns=types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=f"Озвучь точно этот текст: {text}")],
                ),
                turn_complete=True,
            )

            stream: sd.RawOutputStream | None = None
            try:
                async for resp in session.receive():
                    if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
                        interrupted = True
                        break
                    sc = getattr(resp, "server_content", None)
                    if not sc:
                        continue
                    mt = getattr(sc, "model_turn", None)
                    if mt and getattr(mt, "parts", None):
                        for part in mt.parts:
                            inline = getattr(part, "inline_data", None)
                            data = getattr(inline, "data", None) if inline else None
                            if not data:
                                continue
                            pcm = _sp._decode_gemini_audio(
                                bytes(data), getattr(inline, "mime_type", "")
                            )
                            if not pcm:
                                continue
                            if stream is None:
                                speaker._set_speaking(True)
                                stream, out_channels = speaker._open_raw_output_stream(want_channels)
                                stream.start()
                            played_any = True
                            collected.extend(pcm)
                            if use_stretch:
                                raw_pending.extend(pcm)
                                if len(raw_pending) >= 9600:
                                    stretched = _sp._time_stretch_pcm(bytes(raw_pending), spd)
                                    raw_pending.clear()
                                    if not _write_pcm(stream, stretched):
                                        break
                            elif not _write_pcm(stream, pcm):
                                break
                        if interrupted:
                            break
                    if interrupted:
                        break
                    if getattr(sc, "turn_complete", False):
                        if use_stretch and raw_pending and stream is not None:
                            stretched = _sp._time_stretch_pcm(bytes(raw_pending), spd)
                            raw_pending.clear()
                            _write_pcm(stream, stretched)
                        break
            finally:
                if stream is not None:
                    try:
                        if not interrupted:
                            stream.stop()
                        stream.close()
                    except Exception:
                        pass

        if played_any and not interrupted and cache_file is not None and collected:
            _sp._save_wav(cache_file, bytes(collected))
        return played_any or interrupted

    with speaker._play_lock:
        if speaker._cancel_event.is_set() or gen_id != speaker._gen_id:
            return True
        try:
            return asyncio.run(_run_live())
        except Exception:
            return False


def speak_segment(
    speaker: Any,
    seg: str,
    my_gen: int,
) -> None:
    """Synthesize and play one text segment across cache, streaming, or fallback engines."""
    import friday.voice.speaker as _sp

    if speaker._cancel_event.is_set() or my_gen != speaker._gen_id:
        return
    eng = _sp.get_tts_engine()
    spd = _sp.get_tts_speed()
    if len(seg) <= _sp.TTS_CACHE_MAX_CHARS:
        cached = _sp._load_wav(speaker._cache_path(seg, engine=eng, speed=spd))
        if cached:
            speaker._play_pcm_blocking(
                cached,
                my_gen,
                speed_override=1.0 if eng == "edge" else None,
            )
            return
    if eng == "fish":
        if speaker._stream_fish_and_play(seg, my_gen):
            return
        if speaker._cancel_event.is_set() or my_gen != speaker._gen_id:
            return
        if speaker._stream_edge_and_play(seg, my_gen):
            return
        if speaker._cancel_event.is_set() or my_gen != speaker._gen_id:
            return
    if eng == "edge":
        if speaker._stream_edge_and_play(seg, my_gen):
            return
        if speaker._cancel_event.is_set() or my_gen != speaker._gen_id:
            return
    if speaker._stream_live_and_play(seg, my_gen):
        return
    if speaker._cancel_event.is_set() or my_gen != speaker._gen_id:
        return
    pcm = speaker._synth_tts_pcm(seg)
    if pcm and not speaker._cancel_event.is_set() and my_gen == speaker._gen_id:
        speaker._play_pcm_blocking(
            pcm,
            my_gen,
            speed_override=1.0 if eng == "edge" else None,
        )


def stream_pcm_24k(
    speaker: Any,
    text: str,
    *,
    apply_fx: bool = False,
    cancel_event: threading.Event | None = None,
):
    """Yield clean 24 kHz mono int16 PCM chunks as they arrive (streaming Fish Audio or fallback)."""
    import friday.voice.speaker as _sp

    clean = _sp._clean_for_speech(text)
    if not clean:
        return
    if len(clean) > 2200:
        cut = clean[:2200]
        last_dot = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
        clean = cut[: last_dot + 1] if last_dot > 120 else cut.rstrip() + "..."
    eng = _sp.get_tts_engine()
    spd = _sp.get_tts_speed()

    cache_file = speaker._cache_path(clean, engine=eng, speed=spd) if len(clean) <= _sp.TTS_CACHE_MAX_CHARS else None
    if cache_file is not None:
        cached = _sp._load_wav(cache_file)
        if cached:
            if eng != "edge" and abs(spd - 1.0) >= 0.03:
                cached = _sp._time_stretch_pcm(cached, spd)
            if apply_fx:
                cached = _sp._apply_ai_voice_fx(cached, TTS_SAMPLE_RATE, reset=True)
            cached = _sp._apply_edge_fade(cached, fade_ms=6.0)
            for off in range(0, len(cached), 9600):
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield cached[off : off + 9600]
            return

    if eng == "fish" and _sp.get_fish_audio_api_key():
        key = _sp.get_fish_audio_api_key()
        vid = _sp.get_fish_audio_voice_id().strip()
        mdl = _sp.get_fish_audio_model().strip() or "s2.1-pro-free"
        use_stretch = abs(spd - 1.0) >= 0.03
        min_block_bytes = 9600 if use_stretch else 4800
        payload: dict[str, Any] = {
            "text": clean,
            "format": "pcm",
            "sample_rate": TTS_SAMPLE_RATE,
            "latency": "balanced",
        }
        if vid:
            payload["reference_id"] = vid
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "model": mdl,
        }
        yielded_any = False
        canceled = False
        collected_pcm = bytearray()
        pending = bytearray()
        carry = b""
        first_block = True

        def _prep_block(raw_blk: bytes, is_first: bool, is_last: bool) -> bytes:
            collected_pcm.extend(raw_blk)
            out = _sp._trim_leading_silence_pcm(raw_blk) if is_first else raw_blk
            if not out:
                return b""
            if use_stretch:
                out = _sp._time_stretch_pcm(out, spd)
            if apply_fx:
                out = _sp._apply_ai_voice_fx(out, TTS_SAMPLE_RATE, reset=is_first)
            if is_first or is_last:
                out = _sp._apply_edge_fade(out, fade_ms=6.0, head=is_first, tail=is_last)
            return out

        try:
            client = speaker._get_fish_client()
            with client.stream(
                "POST",
                "https://api.fish.audio/v1/tts",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    err_snip = (resp.read().decode("utf-8", errors="ignore") or "")[:180].replace("\n", " ").strip()
                    print(f"[TTS] Fish Audio stream HTTP {resp.status_code}: {err_snip}", flush=True)
                else:
                    for raw_chunk in resp.iter_bytes(chunk_size=4096):
                        if cancel_event is not None and cancel_event.is_set():
                            canceled = True
                            break
                        if not raw_chunk:
                            continue
                        data = carry + raw_chunk
                        if len(data) % 2:
                            carry = data[-1:]
                            data = data[:-1]
                        else:
                            carry = b""
                        if not data:
                            continue
                        pending.extend(data)
                        if len(pending) >= min_block_bytes:
                            blk = bytes(pending)
                            pending.clear()
                            ready = _prep_block(blk, is_first=first_block, is_last=False)
                            first_block = False
                            if ready:
                                yielded_any = True
                                yield ready
            if not canceled and pending:
                blk = bytes(pending)
                pending.clear()
                ready = _prep_block(blk, is_first=first_block, is_last=True)
                first_block = False
                if ready:
                    yielded_any = True
                    yield ready
            if yielded_any and not canceled and cache_file is not None and collected_pcm:
                trimmed = _sp._trim_silence_pcm(bytes(collected_pcm))
                if trimmed:
                    _sp._save_wav(cache_file, trimmed)
            if yielded_any or canceled:
                return
        except Exception as exc:
            print(f"[TTS] Fish Audio stream_pcm error: {exc!r}", flush=True)
            if yielded_any:
                return

    pcm = speaker.synthesize_pcm_24k(clean, apply_fx=apply_fx)
    if not pcm:
        return
    for off in range(0, len(pcm), 9600):
        if cancel_event is not None and cancel_event.is_set():
            return
        yield pcm[off : off + 9600]
