import asyncio
import importlib.util
import logging
import os
import shutil
import subprocess
import uuid
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)


class TTSService:
    """Local-first text-to-speech service.

    External TTS providers (Edge TTS / gTTS) are disabled unless
    ``settings.ALLOW_EXTERNAL_TTS`` is explicitly enabled.
    """

    def __init__(self):
        self.output_dir = os.path.join(settings.ASSETS_DIR, "audio")
        os.makedirs(self.output_dir, exist_ok=True)
        self.default_voice = "en-US-ChristopherNeural"
        self._kokoro_instance = None
        self._kokoro_paths: Optional[tuple[str, str]] = None

    @staticmethod
    def _has_module(name: str) -> bool:
        return importlib.util.find_spec(name) is not None

    @staticmethod
    def _find_ffmpeg() -> Optional[str]:
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            return ffmpeg
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None

    @staticmethod
    def _delivery_af_chain(emotion: str) -> Optional[str]:
        emo = (emotion or "auto").strip().lower()
        if emo == "whisper":
            return "asetrate=44100*0.97,aresample=44100,atempo=1.0309,highpass=f=120,lowpass=f=4800,volume=0.80"
        if emo == "deadpan":
            return "asetrate=44100*0.97,aresample=44100,atempo=1.0309,highpass=f=95,equalizer=f=2200:t=q:w=1.2:g=2.0,acompressor=threshold=-16dB:ratio=3"
        if emo == "sarcastic":
            return "asetrate=44100*1.02,aresample=44100,atempo=0.9804,highpass=f=95,equalizer=f=2600:t=q:w=1.2:g=3.0,acompressor=threshold=-16dB:ratio=3"
        if emo == "excited":
            return "asetrate=44100*1.04,aresample=44100,atempo=0.9615,highpass=f=85,equalizer=f=3200:t=q:w=1.1:g=3.2,acompressor=threshold=-18dB:ratio=4"
        if emo in {"tense", "intense"}:
            return "asetrate=44100*0.985,aresample=44100,atempo=1.0152,highpass=f=85,equalizer=f=3000:t=q:w=1.1:g=3.0,acompressor=threshold=-18dB:ratio=4"
        return None

    @staticmethod
    def _shape_delivery_text(text: str, emotion: str) -> str:
        """Add subtle punctuation phrasing cues for natural acting rhythm."""
        emo = (emotion or "auto").strip().lower()
        clean = (text or "").strip()
        if not clean:
            return clean
        if emo == "sarcastic" and "," in clean and "..." not in clean:
            return clean.replace(",", "...,", 1)
        if emo == "deadpan" and clean.endswith("!"):
            return clean[:-1] + "."
        return clean

    @staticmethod
    def _pad_wav_silence(wav_path: str, pause_before_ms: int, pause_after_ms: int) -> None:
        if pause_before_ms <= 0 and pause_after_ms <= 0:
            return
        import numpy as np
        import soundfile as sf
        samples, sr = sf.read(wav_path)
        pre = np.zeros(int(sr * max(0, pause_before_ms) / 1000.0), dtype=samples.dtype)
        post = np.zeros(int(sr * max(0, pause_after_ms) / 1000.0), dtype=samples.dtype)
        sf.write(wav_path, np.concatenate([pre, samples, post]), sr)

    async def _convert_wav_to_mp3(self, wav_path: str, mp3_path: str, emotion: str = "auto") -> str:
        ffmpeg = self._find_ffmpeg()
        if not ffmpeg:
            return wav_path

        af_chain = self._delivery_af_chain(emotion)

        def _run() -> str:
            cmd = [ffmpeg, "-y", "-i", wav_path, "-ar", "44100"]
            if af_chain:
                cmd.extend(["-af", af_chain])
            cmd.extend(["-codec:a", "libmp3lame", "-qscale:a", "3", mp3_path])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0 and os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 500:
                try:
                    os.remove(wav_path)
                except OSError:
                    pass
                return mp3_path
            return wav_path

        return await asyncio.to_thread(_run)

    @staticmethod
    def _resolve_kokoro_paths() -> tuple[str, str]:
        model_path = os.getenv("KOKORO_MODEL_PATH", "").strip()
        voices_path = os.getenv("KOKORO_VOICES_PATH", "").strip()
        if model_path and voices_path:
            return model_path, voices_path
        repo_models = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "models", "kokoro")
        )
        default_model = os.path.join(repo_models, "kokoro-v1.0.onnx")
        default_voices = os.path.join(repo_models, "voices-v1.0.bin")
        return model_path or default_model, voices_path or default_voices

    @staticmethod
    def _select_kokoro_voice_and_speed(text: str, voice: Optional[str], emotion: str = "auto") -> tuple[str, float]:
        vh = (voice or "").strip().lower()
        if vh.startswith(("af_", "am_", "bf_", "bm_")):
            selected_voice = vh
        elif "female_crisp" in vh:
            selected_voice = "af_bella"
        elif any(k in vh for k in ("female", "woman", "girl", "zira", "ana", "aria", "jenny")):
            selected_voice = "af_heart"
        elif "male_deep" in vh:
            selected_voice = "am_adam"
        elif any(k in vh for k in ("male", "man", "boy", "david", "christopher")):
            selected_voice = "am_michael"
        else:
            selected_voice = "af_heart"

        emo = (emotion or "auto").strip().lower()
        if emo == "auto":
            if "!" in text:
                emo = "intense"
            elif "..." in text or "?" in text:
                emo = "tense"
            else:
                emo = "dramatic"

        speed_map = {
            "intense": 1.07,
            "excited": 1.08,
            "tense": 0.93,
            "whisper": 0.85,
            "sarcastic": 0.91,
            "deadpan": 0.95,
            "warm": 0.98,
            "dramatic": 0.96,
            "neutral": 1.0,
        }
        return selected_voice, speed_map.get(emo, 0.98)

    async def _synthesize_kokoro(
        self,
        text: str,
        filepath: str,
        voice: Optional[str],
        emotion: str = "auto",
        pause_before_ms: int = 0,
        pause_after_ms: int = 0,
    ) -> Optional[str]:
        if not (self._has_module("kokoro") or self._has_module("kokoro_onnx")):
            return None
        wav_path = os.path.splitext(filepath)[0] + ".wav"
        if self._has_module("kokoro_onnx"):
            model_path, voices_path = self._resolve_kokoro_paths()
            if not (model_path and voices_path and os.path.isfile(model_path) and os.path.isfile(voices_path)):
                return None

            selected_voice, speed = self._select_kokoro_voice_and_speed(text, voice, emotion)

            def _run_kokoro_onnx() -> str:
                import onnxruntime as ort
                import soundfile as sf
                from kokoro_onnx import Kokoro

                if self._kokoro_instance is None or self._kokoro_paths != (model_path, voices_path):
                    requested_provider = (
                        getattr(settings, "KOKORO_ONNX_PROVIDER", "CPUExecutionProvider") or "CPUExecutionProvider"
                    ).strip()
                    avail = set(ort.get_available_providers())
                    chosen_provider = requested_provider if requested_provider in avail else "CPUExecutionProvider"
                    os.environ["ONNX_PROVIDER"] = chosen_provider
                    if hasattr(Kokoro, "from_session") and chosen_provider != "CPUExecutionProvider":
                        sess = ort.InferenceSession(model_path, providers=[chosen_provider, "CPUExecutionProvider"])
                        self._kokoro_instance = Kokoro.from_session(sess, voices_path)
                    else:
                        self._kokoro_instance = Kokoro(model_path, voices_path)
                    self._kokoro_paths = (model_path, voices_path)

                samples, sample_rate = self._kokoro_instance.create(
                    text, voice=selected_voice, speed=speed, lang="en-us"
                )
                if pause_before_ms > 0 or pause_after_ms > 0:
                    import numpy as np
                    pre = np.zeros(int(sample_rate * max(0, pause_before_ms) / 1000.0), dtype=samples.dtype)
                    post = np.zeros(int(sample_rate * max(0, pause_after_ms) / 1000.0), dtype=samples.dtype)
                    samples = np.concatenate([pre, samples, post])
                sf.write(wav_path, samples, sample_rate)
                return wav_path

            try:
                out = await asyncio.to_thread(_run_kokoro_onnx)
                if os.path.isfile(out) and os.path.getsize(out) > 500:
                    return await self._convert_wav_to_mp3(out, filepath, emotion=emotion)
            except Exception as exc:
                logger.warning("Kokoro-ONNX local TTS failed: %s", exc)
        return None

    async def _synthesize_piper(
        self,
        text: str,
        filepath: str,
        emotion: str = "auto",
        pause_before_ms: int = 0,
        pause_after_ms: int = 0,
    ) -> Optional[str]:
        piper_bin = (settings.PIPER_BINARY_PATH or "").strip() or shutil.which("piper")
        piper_model = (settings.PIPER_MODEL_PATH or "").strip()
        if not (piper_bin and piper_model and os.path.isfile(piper_model)):
            return None
        wav_path = os.path.splitext(filepath)[0] + ".wav"
        _, speed = self._select_kokoro_voice_and_speed(text, None, emotion)
        length_scale = round(1.0 / max(0.6, speed), 2)

        def _run_piper() -> str:
            proc = subprocess.run(
                [piper_bin, "--model", piper_model, "--length_scale", str(length_scale), "--output_file", wav_path],
                input=text,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if proc.returncode != 0 or not os.path.isfile(wav_path) or os.path.getsize(wav_path) <= 500:
                raise RuntimeError(proc.stderr.strip() or f"piper exited with {proc.returncode}")
            if pause_before_ms > 0 or pause_after_ms > 0:
                import numpy as np
                import soundfile as sf
                samples, sr = sf.read(wav_path)
                pre = np.zeros(int(sr * max(0, pause_before_ms) / 1000.0), dtype=samples.dtype)
                post = np.zeros(int(sr * max(0, pause_after_ms) / 1000.0), dtype=samples.dtype)
                sf.write(wav_path, np.concatenate([pre, samples, post]), sr)
            return wav_path

        try:
            out = await asyncio.to_thread(_run_piper)
            return await self._convert_wav_to_mp3(out, filepath, emotion=emotion)
        except Exception as exc:
            logger.warning("Piper local TTS failed: %s", exc)
            return None

    @staticmethod
    def _infer_sapi_prosody(text: str, voice_hint: Optional[str], emotion: str = "auto") -> tuple[str, int, int]:
        """Return (voice_token_match, rate_delta, pitch_delta) for expressive local Windows SAPI."""
        vh = (voice_hint or "").lower()
        is_female = any(k in vh for k in ("female", "zira", "ana", "aria", "jenny", "woman", "girl"))
        target_voice = "Zira" if is_female else "David"

        emo = (emotion or "auto").lower()
        if emo == "auto":
            if "!" in text:
                emo = "intense"
            elif "..." in text or "?" in text:
                emo = "tense"
            else:
                emo = "dramatic"

        if emo == "intense":
            return target_voice, 1, 2
        if emo == "tense":
            return target_voice, -2, -2
        if emo == "whisper":
            return target_voice, -3, -3
        return target_voice, -1, 0

    async def _synthesize_windows_sapi(
        self,
        text: str,
        filepath: str,
        voice_hint: Optional[str] = None,
        emotion: str = "auto",
        pause_before_ms: int = 0,
        pause_after_ms: int = 0,
    ) -> Optional[str]:
        if os.name != "nt":
            return None
        wav_path = os.path.splitext(filepath)[0] + ".wav"
        target_voice, rate_val, pitch_val = self._infer_sapi_prosody(text, voice_hint, emotion)

        def _run_sapi() -> str:
            import html
            safe_xml = html.escape(self._shape_delivery_text(text, emotion))
            ssml_text = f'<rate absspeed="{rate_val}"><pitch absmiddle="{pitch_val}">{safe_xml}</pitch></rate>'
            ps_script = (
                "$text = [Console]::In.ReadToEnd(); "
                "$voice = New-Object -ComObject SAPI.SpVoice; "
                f"$match = $voice.GetVoices() | Where-Object {{ $_.GetDescription() -like '*{target_voice}*' }} | Select-Object -First 1; "
                "if ($match) { $voice.Voice = $match }; "
                "$stream = New-Object -ComObject SAPI.SpFileStream; "
                f"$stream.Open('{wav_path.replace(chr(39), chr(39)*2)}', 3); "
                "$voice.AudioOutputStream = $stream; "
                "$voice.Speak($text, 8) | Out-Null; "
                "$stream.Close()"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                input=ssml_text,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if proc.returncode != 0 or not os.path.isfile(wav_path) or os.path.getsize(wav_path) <= 500:
                raise RuntimeError(proc.stderr.strip() or f"Windows SAPI exited with {proc.returncode}")
            self._pad_wav_silence(wav_path, pause_before_ms, pause_after_ms)
            return wav_path

        try:
            out = await asyncio.to_thread(_run_sapi)
            return await self._convert_wav_to_mp3(out, filepath, emotion=emotion)
        except Exception as exc:
            logger.warning("Windows SAPI local TTS failed: %s", exc)
            return None

    async def _synthesize_external(self, text: str, filepath: str, voice: str) -> str:
        # Lazy imports so local-only execution never touches external TTS SDKs unless explicitly enabled.
        try:
            import edge_tts

            communicate = edge_tts.Communicate(text, voice)
            await asyncio.wait_for(communicate.save(filepath), timeout=8.0)
            if os.path.exists(filepath) and os.path.getsize(filepath) > 500:
                return filepath
        except Exception as exc:
            logger.warning("External Edge-TTS failed (%s), attempting gTTS fallback", exc)

        try:
            from gtts import gTTS

            def _gtts_gen():
                tts = gTTS(text=text, lang="en")
                tts.save(filepath)

            await asyncio.to_thread(_gtts_gen)
            if os.path.exists(filepath) and os.path.getsize(filepath) > 500:
                return filepath
        except Exception as exc:
            raise RuntimeError(f"External TTS failed: {exc}") from exc

        raise RuntimeError("External TTS produced an empty audio file.")

    async def generate_voice(
        self,
        text: str,
        voice: Optional[str] = None,
        emotion: str = "auto",
        pause_before_ms: int = 0,
        pause_after_ms: int = 0,
    ) -> str:
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Cannot synthesize voice for empty text.")

        v = voice or self.default_voice
        filename = f"{uuid.uuid4()}.mp3"
        filepath = os.path.join(self.output_dir, filename)

        # 1. Genuine local TTS backends (zero network calls)
        for backend_fn in (
            lambda: self._synthesize_kokoro(
                clean_text,
                filepath,
                v,
                emotion=emotion,
                pause_before_ms=pause_before_ms,
                pause_after_ms=pause_after_ms,
            ),
            lambda: self._synthesize_piper(
                clean_text,
                filepath,
                emotion=emotion,
                pause_before_ms=pause_before_ms,
                pause_after_ms=pause_after_ms,
            ),
            lambda: self._synthesize_windows_sapi(
                clean_text,
                filepath,
                voice_hint=v,
                emotion=emotion,
                pause_before_ms=pause_before_ms,
                pause_after_ms=pause_after_ms,
            ),
        ):
            local_path = await backend_fn()
            if local_path and os.path.isfile(local_path) and os.path.getsize(local_path) > 500:
                return local_path

        # 2. External TTS is strictly opt-in via ALLOW_EXTERNAL_TTS
        if not getattr(settings, "ALLOW_EXTERNAL_TTS", False):
            raise RuntimeError(
                "Local TTS failed/unavailable and external TTS (Edge-TTS/gTTS) is disabled "
                "(ALLOW_EXTERNAL_TTS=False). Configure Kokoro, Piper, or Windows SAPI for offline voice synthesis."
            )

        return await self._synthesize_external(clean_text, filepath, v)
