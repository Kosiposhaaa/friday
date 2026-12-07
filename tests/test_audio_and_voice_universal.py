"""Stage 4 contract tests: smooth chimes, EN confirms, auto TTS voice, WASAPI formats, wake/STT routing."""

from __future__ import annotations

import ctypes
import io
import os
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import MagicMock, patch
import wave

import numpy as np


class AudioAndVoiceUniversalTests(unittest.TestCase):
    def test_chime_48k_stereo_synthesis_and_done_confirm_coalescing(self) -> None:
        from friday.voice import audio_utils as au

        stereo = au._synthesize_chime_stereo("confirm")
        self.assertEqual(stereo.dtype, np.float32)
        self.assertEqual(stereo.ndim, 2)
        self.assertEqual(stereo.shape[1], 2)
        self.assertTrue(np.all(np.isfinite(stereo)))
        self.assertLessEqual(float(np.max(np.abs(stereo))), 0.5)
        self.assertEqual(float(np.max(np.abs(stereo[:100]))), 0.0)
        self.assertEqual(float(np.max(np.abs(stereo[-100:]))), 0.0)

        wav_bytes = au._synthesize_chime_wav("confirm")
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getframerate(), 48000)
            self.assertEqual(wf.getnchannels(), 2)
            self.assertEqual(wf.getsampwidth(), 2)

        written_arrays: list[np.ndarray] = []
        opened_cfgs: list[tuple[int, int, str]] = []

        class _FakeOutStream:
            def __init__(self, samplerate: int, channels: int, dtype: str) -> None:
                opened_cfgs.append((samplerate, channels, dtype))

            def __enter__(self) -> _FakeOutStream:
                return self

            def __exit__(self, *_a: object) -> None:
                return None

            def write(self, data: np.ndarray) -> None:
                written_arrays.append(np.array(data, copy=True))

        with (
            patch.object(au.sd, "query_devices", return_value={"default_samplerate": 44100.0}),
            patch.object(au.sd, "OutputStream", side_effect=lambda **kw: _FakeOutStream(**kw)),
        ):
            ok = au._play_chime_sounddevice("confirm")
        self.assertTrue(ok)
        self.assertEqual(opened_cfgs[0], (44100, 2, "float32"))
        self.assertEqual(written_arrays[0].ndim, 2)
        self.assertEqual(written_arrays[0].shape[1], 2)

        with (
            patch.object(au, "_play_chime_sounddevice", return_value=True),
            patch.object(au.winsound, "PlaySound") as m_win,
        ):
            au._play_chime_blocking("confirm")
            m_win.assert_not_called()

        with (
            patch.object(au, "_play_chime_sounddevice", return_value=False),
            patch.object(au.winsound, "PlaySound") as m_win,
        ):
            au._play_chime_blocking("confirm")
            m_win.assert_called_once()

        gate = threading.Event()
        wake_started = threading.Event()
        all_done = threading.Event()
        played_order: list[str] = []

        def _fake_play_blocking(kind: str) -> None:
            played_order.append(kind)
            if kind == "wake":
                wake_started.set()
                gate.wait(timeout=2.0)
            elif kind == "confirm":
                all_done.set()

        try:
            with (
                patch.object(au, "is_ui_sounds_enabled", return_value=True),
                patch.object(au, "_play_chime_blocking", side_effect=_fake_play_blocking),
            ):
                au._CHIME_LAST_ENQUEUED.clear()
                au._play_chime_async("wake")
                self.assertTrue(wake_started.wait(timeout=2.0))
                au._play_chime_async("done")
                au._play_chime_async("confirm")
                with au._CHIME_COND:
                    queued_snapshot = list(au._CHIME_QUEUE)
                self.assertEqual(queued_snapshot, ["confirm"])
                gate.set()
                self.assertTrue(all_done.wait(timeout=2.0))
                self.assertEqual(played_order, ["wake", "confirm"])
        finally:
            gate.set()
            au._CHIME_LAST_ENQUEUED.clear()

    def test_short_action_confirmations_ru_and_en(self) -> None:
        from friday.ui.action_labels import is_short_action_confirmation

        for phrase in (
            "Готово.",
            "Громкость 70%.",
            "Дальше",
            "Done.",
            "Louder.",
            "Volume set to 50%.",
            "Fullscreen.",
            "Paused.",
        ):
            self.assertTrue(is_short_action_confirmation(phrase), msg=f"Expected True for {phrase!r}")

        for phrase in (
            "Not found.",
            "Error occurred.",
            "Browser extension is not connected.",
            "Done?",
            "Ошибка подключения.",
        ):
            self.assertFalse(is_short_action_confirmation(phrase), msg=f"Expected False for {phrase!r}")

    def test_auto_tts_voice_tracks_ui_language_and_gender(self) -> None:
        from friday.config import voice as cv

        clean_env = dict(os.environ)
        clean_env.pop("FRIDAY_TTS_VOICE", None)
        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch.object(cv, "_load_cfg"),
        ):
            with (
                patch.object(cv, "get_tts_engine", return_value="edge"),
                patch.object(cv, "get_ui_language", return_value="ru"),
                patch.object(cv, "get_assistant_gender", return_value="female"),
            ):
                self.assertEqual(cv.get_tts_voice(), "ru-RU-SvetlanaNeural")
            with (
                patch.object(cv, "get_tts_engine", return_value="edge"),
                patch.object(cv, "get_ui_language", return_value="ru"),
                patch.object(cv, "get_assistant_gender", return_value="male"),
            ):
                self.assertEqual(cv.get_tts_voice(), "ru-RU-DmitryNeural")
            with (
                patch.object(cv, "get_tts_engine", return_value="edge"),
                patch.object(cv, "get_ui_language", return_value="en"),
                patch.object(cv, "get_assistant_gender", return_value="female"),
            ):
                self.assertEqual(cv.get_tts_voice(), "en-US-AriaNeural")
            with (
                patch.object(cv, "get_tts_engine", return_value="edge"),
                patch.object(cv, "get_ui_language", return_value="en"),
                patch.object(cv, "get_assistant_gender", return_value="male"),
            ):
                self.assertEqual(cv.get_tts_voice(), "en-US-GuyNeural")
            with (
                patch.object(cv, "get_tts_engine", return_value="gemini"),
                patch.object(cv, "get_assistant_gender", return_value="female"),
            ):
                self.assertEqual(cv.get_tts_voice(), "Kore")
            with (
                patch.object(cv, "get_tts_engine", return_value="gemini"),
                patch.object(cv, "get_assistant_gender", return_value="male"),
            ):
                self.assertEqual(cv.get_tts_voice(), "Charon")

        with (
            patch.dict(os.environ, {"FRIDAY_TTS_VOICE": "en-GB-SoniaNeural"}),
            patch.object(cv, "_load_cfg"),
        ):
            self.assertEqual(cv.get_tts_voice(), "en-GB-SoniaNeural")

    def test_speaker_tts_model_and_adaptive_output_stream_fallback(self) -> None:
        from friday.voice import speaker as sp

        self.assertEqual(sp.TTS_MODEL, "gemini-2.5-flash-preview-tts")

        written_bytes: list[bytes] = []

        class _FakeRawOut:
            def __init__(self, samplerate: int, channels: int, dtype: str) -> None:
                if samplerate == 24000:
                    raise RuntimeError("Invalid sample rate")
                self.samplerate = samplerate
                self.channels = channels

            def __enter__(self) -> _FakeRawOut:
                return self

            def __exit__(self, *_a: object) -> None:
                return None

            def start(self) -> None:
                return None

            def stop(self) -> None:
                return None

            def abort(self) -> None:
                return None

            def close(self) -> None:
                return None

            def write(self, data: bytes) -> None:
                written_bytes.append(bytes(data))

        with (
            patch.object(sp.sd, "query_devices", return_value={"default_samplerate": 48000.0}),
            patch.object(sp.sd, "RawOutputStream", side_effect=lambda **kw: _FakeRawOut(**kw)),
        ):
            stream, out_ch = sp.TarsSpeaker._open_raw_output_stream(1)
            self.assertIsInstance(stream, sp._AdaptiveRawOutputStream)
            self.assertEqual(out_ch, 1)
            pcm_in = (np.sin(np.linspace(0.0, 20.0, 960)) * 12000.0).astype(np.int16).tobytes()
            with stream:
                stream.write(pcm_in)
        self.assertEqual(len(written_bytes), 1)
        self.assertEqual(len(written_bytes[0]), len(pcm_in) * 4)

    def test_wasapi_packet_to_mono_int16_formats(self) -> None:
        from friday.voice.wasapi_comm_mic import (
            _AUDCLNT_BUFFERFLAGS_SILENT,
            _WAVE_FORMAT_EXTENSIBLE,
            _WAVE_FORMAT_IEEE_FLOAT,
            _WAVE_FORMAT_PCM,
            _packet_to_mono_int16,
        )

        # Silent flag -> zeroed int16 samples
        silent = _packet_to_mono_int16(0, 8, _AUDCLNT_BUFFERFLAGS_SILENT, 2, 32, _WAVE_FORMAT_IEEE_FLOAT)
        self.assertEqual(len(silent), 8)
        self.assertTrue(np.all(silent == 0))

        # 32-bit float stereo
        f32_buf = (ctypes.c_float * 4)(0.5, 0.5, -0.25, -0.75)
        res_f32 = _packet_to_mono_int16(ctypes.addressof(f32_buf), 2, 0, 2, 32, _WAVE_FORMAT_IEEE_FLOAT, is_float=True)
        self.assertAlmostEqual(int(res_f32[0]), 16384, delta=2)
        self.assertAlmostEqual(int(res_f32[1]), -16384, delta=2)

        # 32-bit int PCM stereo (e.g. WAVEFORMATEXTENSIBLE PCM)
        i32_half = int(0.5 * 2147483648)
        i32_buf = (ctypes.c_int32 * 4)(i32_half, i32_half, -i32_half, -i32_half)
        res_i32 = _packet_to_mono_int16(
            ctypes.addressof(i32_buf), 2, 0, 2, 32, _WAVE_FORMAT_EXTENSIBLE, is_float=False
        )
        self.assertAlmostEqual(int(res_i32[0]), 16384, delta=2)
        self.assertAlmostEqual(int(res_i32[1]), -16384, delta=2)

        # 24-bit packed int PCM (+0x400000 and -0x400000, little-endian 3 bytes per sample)
        raw24 = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0xC0])
        u24_buf = (ctypes.c_uint8 * len(raw24))(*raw24)
        res_i24 = _packet_to_mono_int16(ctypes.addressof(u24_buf), 2, 0, 1, 24, _WAVE_FORMAT_PCM, is_float=False)
        self.assertAlmostEqual(int(res_i24[0]), 16384, delta=2)
        self.assertAlmostEqual(int(res_i24[1]), -16384, delta=2)

        # 16-bit int PCM stereo without int16 overflow
        i16_buf = (ctypes.c_int16 * 2)(30000, 30000)
        res_i16 = _packet_to_mono_int16(ctypes.addressof(i16_buf), 1, 0, 2, 16, _WAVE_FORMAT_PCM, is_float=False)
        self.assertEqual(int(res_i16[0]), 30000)

    def test_wake_hey_jarvis_does_not_shadow_vosk_and_auto_gigaam_fallback(self) -> None:
        from friday.core import agent as ag_mod
        from friday.voice import listener as vl_mod
        from friday.voice import listener_live_stt as lls

        vl = vl_mod.VoiceListener.__new__(vl_mod.VoiceListener)
        vl._wake_words = {"пятница", "friday"}
        vl._neural = SimpleNamespace(wake_ready=True, has_custom_wake=False)
        self.assertFalse(vl._should_use_neural_wake("auto"))
        self.assertTrue(vl._should_use_neural_wake("openwakeword"))

        vl._neural = SimpleNamespace(wake_ready=True, has_custom_wake=True)
        self.assertTrue(vl._should_use_neural_wake("auto"))

        with (
            patch.object(vl_mod, "_impl_resolve_live_stt_target", return_value="none"),
            patch.object(vl_mod, "get_wake_engine", return_value="auto"),
            patch.object(vl_mod, "find_custom_wake_onnx", return_value=None),
            patch.object(vl_mod, "find_custom_wake_joblib", return_value=None),
        ):
            self.assertFalse(vl._should_load_oww_wake())

        with (
            patch.object(vl_mod, "get_stt_provider", return_value="auto"),
            patch.object(vl_mod, "get_wake_engine", return_value="auto"),
            patch.object(vl_mod, "get_deepgram_api_key", return_value=""),
            patch.object(vl_mod, "get_voice_api_key", return_value="AIza-gemini-key"),
            patch.object(lls, "is_gigaam_streaming_installed", return_value=True),
        ):
            self.assertEqual(lls.resolve_live_stt_target(), "gigaam")

        with (
            patch.object(ag_mod, "is_gigaam_installed", return_value=True),
            patch.object(ag_mod, "get_stt_provider", return_value="auto"),
            patch.object(ag_mod, "get_deepgram_api_key", return_value=""),
            patch.object(ag_mod, "get_groq_api_key", return_value="gsk_key"),
            patch.object(ag_mod, "get_voice_api_key", return_value="AIza-gemini-key"),
            patch.object(ag_mod, "get_api_keys", return_value=["AIza-gemini-key"]),
        ):
            self.assertTrue(ag_mod.FridayAgent._prefer_gigaam_stt())

        with (
            patch.object(ag_mod, "is_gigaam_installed", return_value=True),
            patch.object(ag_mod, "get_stt_provider", return_value="auto"),
            patch.object(ag_mod, "get_deepgram_api_key", return_value="dg_key"),
        ):
            self.assertFalse(ag_mod.FridayAgent._prefer_gigaam_stt())

    def test_friday_spec_bundles_pedalboard(self) -> None:
        spec_txt = Path("scripts/friday.spec").read_text(encoding="utf-8")
        self.assertIn('"pedalboard"', spec_txt)
        self.assertEqual(spec_txt.count('"pedalboard"'), 2)


if __name__ == "__main__":
    unittest.main()
