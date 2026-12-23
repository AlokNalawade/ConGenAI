import logging
import math
import os
import random
import re
import uuid
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from app.core.config import settings

logger = logging.getLogger(__name__)

SAMPLE_RATE = 44100
AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")

MUSIC_STYLE_OPTIONS = [
    {"id": "auto", "label": "Auto (Match Topic Mood)"},
    {"id": "space_ambient", "label": "Deep Space / Sci-Fi Ambient"},
    {"id": "dark_pulse", "label": "Dark Cinematic Pulse"},
    {"id": "epic_tension", "label": "Epic Tension / Riser"},
    {"id": "lofi_chill", "label": "Warm Ambient Lo-Fi"},
]

VOICE_OPTIONS = [
    {"id": "en-US-ChristopherNeural", "label": "Christopher (US Male · Calm / Documentary)"},
    {"id": "en-US-GuyNeural", "label": "Guy (US Male · Deep / Narrative)"},
    {"id": "en-US-AriaNeural", "label": "Aria (US Female · Expressive)"},
    {"id": "en-US-JennyNeural", "label": "Jenny (US Female · Clear Explainer)"},
    {"id": "en-GB-RyanNeural", "label": "Ryan (UK Male · Cinematic)"},
    {"id": "en-GB-SoniaNeural", "label": "Sonia (UK Female · Crisp)"},
]


def _assets_music_dirs() -> list[str]:
    return [
        os.path.join(settings.ASSETS_DIR, "music"),
        os.path.join(os.path.dirname(os.path.dirname(settings.ASSETS_DIR)), "library", "music"),
    ]


def _assets_sfx_dirs() -> list[str]:
    return [
        os.path.join(settings.ASSETS_DIR, "sfx"),
        os.path.join(os.path.dirname(os.path.dirname(settings.ASSETS_DIR)), "library", "sfx"),
    ]


def list_local_tracks(dirs: Optional[list[str]] = None) -> list[dict[str, str]]:
    """Return custom local audio tracks available on disk."""
    tracks: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for folder in dirs or _assets_music_dirs():
        if not folder:
            continue
        os.makedirs(folder, exist_ok=True)
        for name in sorted(os.listdir(folder)):
            full = os.path.join(folder, name)
            if name.lower().endswith(AUDIO_EXTENSIONS) and os.path.isfile(full):
                if name.lower() not in seen_names:
                    seen_names.add(name.lower())
                    tracks.append({"filename": name, "path": full})
    return tracks


def list_audio_options() -> Dict[str, Any]:
    """Return available music styles, custom local music/SFX files, and TTS voice presets."""
    music_tracks = list_local_tracks(_assets_music_dirs())
    sfx_tracks = list_local_tracks(_assets_sfx_dirs())
    return {
        "music_styles": MUSIC_STYLE_OPTIONS,
        "custom_tracks": [t["filename"] for t in music_tracks],
        "sfx_files_count": len(sfx_tracks),
        "voices": VOICE_OPTIONS,
    }


def _write_stereo_wav(out_path: str, left: np.ndarray, right: Optional[np.ndarray] = None, peak_scale: float = 28000.0) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    l_arr = np.asarray(left, dtype=np.float32)
    r_arr = l_arr if right is None else np.asarray(right, dtype=np.float32)

    peak = max(float(np.max(np.abs(l_arr))) if l_arr.size else 0.0, float(np.max(np.abs(r_arr))) if r_arr.size else 0.0)
    if peak > 1.0:
        l_arr = l_arr / peak
        r_arr = r_arr / peak

    l_pcm = np.clip(l_arr * peak_scale, -32767, 32767).astype("<i2")
    r_pcm = np.clip(r_arr * peak_scale, -32767, 32767).astype("<i2")
    interleaved = np.column_stack((l_pcm, r_pcm)).tobytes()

    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(interleaved)
    return out_path


def _bandlimited_noise(n: int, low_hz: float, high_hz: float, seed: int = 42) -> np.ndarray:
    """Synthesize bandlimited noise cleanly via FFT without requiring SciPy."""
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n).astype(np.float32)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    spec = np.fft.rfft(white)
    mask = (freqs >= max(1.0, low_hz)) & (freqs <= max(low_hz + 5.0, high_hz))
    pink_tilt = 1.0 / np.sqrt(np.maximum(freqs, 20.0) / 100.0)
    spec *= mask.astype(np.float32) * pink_tilt.astype(np.float32)
    filtered = np.fft.irfft(spec, n=n).astype(np.float32)
    std = float(np.std(filtered)) or 1.0
    return filtered / (3.0 * std)


def _infer_music_style(topic_hint: str) -> str:
    text = (topic_hint or "").lower()
    if any(k in text for k in ("space", "black hole", "blackhole", "cosmos", "planet", "galaxy", "spaceship", "universe", "void", "star", "quantum")):
        return "space_ambient"
    if any(k in text for k in ("epic", "battle", "war", "knight", "discipline", "warrior", "sigma", "stoic", "conquer")):
        return "epic_tension"
    if any(k in text for k in ("lofi", "study", "calm", "morning", "habit", "coding", "guide", "tutorial", "chill")):
        return "lofi_chill"
    return "dark_pulse"


def synthesize_music_wav(duration: float, style: str = "dark_pulse", topic_hint: str = "") -> str:
    """Synthesize a continuous stereo music bed across full duration in the requested mood."""
    resolved = style if style in {"space_ambient", "dark_pulse", "epic_tension", "lofi_chill"} else _infer_music_style(topic_hint)
    dur = max(2.0, float(duration or 6.0))
    n = int(SAMPLE_RATE * dur)
    t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)

    if resolved == "space_ambient":
        # Lush cosmic pad: D2 sub + A2 fifth + F#3/A3 shimmer with slow orbital LFO + soft cosmic air
        lfo1 = 0.55 + 0.45 * np.sin(2.0 * np.pi * 0.11 * t)
        lfo2 = 0.6 + 0.4 * np.sin(2.0 * np.pi * 0.17 * t + 1.1)
        pad_l = (
            0.34 * np.sin(2.0 * np.pi * 55.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * 110.0 * t) * lfo1
            + 0.16 * np.sin(2.0 * np.pi * 164.81 * t + 0.4 * np.sin(2.0 * np.pi * 0.25 * t)) * lfo2
            + 0.08 * np.sin(2.0 * np.pi * 220.0 * t) * lfo1
        )
        pad_r = (
            0.34 * np.sin(2.0 * np.pi * 55.0 * t + 0.15)
            + 0.22 * np.sin(2.0 * np.pi * 110.45 * t) * lfo2
            + 0.16 * np.sin(2.0 * np.pi * 164.25 * t + 0.4 * np.cos(2.0 * np.pi * 0.23 * t)) * lfo1
            + 0.08 * np.sin(2.0 * np.pi * 277.18 * t) * lfo2
        )
        air = _bandlimited_noise(n, 250.0, 1400.0, seed=101) * (0.06 * lfo1)
        left, right = pad_l + air, pad_r + air
    elif resolved == "epic_tension":
        # Slow cinematic chord hits + sub impact thuds every 1.25s + rising harmonic shimmer
        beat = np.exp(-3.4 * (t % 1.25))
        swell = 0.55 + 0.45 * np.sin(2.0 * np.pi * 0.18 * t - math.pi / 2)
        sub = 0.42 * np.sin(2.0 * np.pi * 49.0 * t) * (0.45 + 0.55 * beat)
        brass = (
            0.22 * np.sin(2.0 * np.pi * 98.0 * t)
            + 0.16 * np.sin(2.0 * np.pi * 146.83 * t)
            + 0.12 * np.sin(2.0 * np.pi * 196.0 * t)
        ) * swell
        texture = _bandlimited_noise(n, 180.0, 900.0, seed=202) * (0.07 * swell)
        left = sub + brass + texture
        right = sub + brass * 0.96 + 0.08 * np.sin(2.0 * np.pi * 293.66 * t) * swell - texture * 0.5
    elif resolved == "lofi_chill":
        # Warm electric piano chord loop (Cmaj7 -> Am7) with gentle room warmth
        chord_idx = ((t // 2.5).astype(np.int32)) % 2
        f1 = np.where(chord_idx == 0, 130.81, 110.0)
        f2 = np.where(chord_idx == 0, 164.81, 130.81)
        f3 = np.where(chord_idx == 0, 196.00, 164.81)
        f4 = np.where(chord_idx == 0, 246.94, 196.00)
        env = np.exp(-0.9 * (t % 2.5)) * (1.0 - np.exp(-28.0 * (t % 2.5)))
        chords = (
            0.28 * np.sin(2.0 * np.pi * f1 * t)
            + 0.18 * np.sin(2.0 * np.pi * f2 * t)
            + 0.15 * np.sin(2.0 * np.pi * f3 * t)
            + 0.11 * np.sin(2.0 * np.pi * f4 * t)
        ) * (0.35 + 0.65 * env)
        warmth = _bandlimited_noise(n, 120.0, 1100.0, seed=303) * 0.03
        left = chords + warmth
        right = chords * 0.97 + 0.05 * np.sin(2.0 * np.pi * f3 * t + 0.5) * env - warmth * 0.4
    else:
        # dark_pulse
        pulse = np.exp(-2.8 * (t % 0.625))
        mono = (
            0.34 * np.sin(2.0 * np.pi * 55.0 * t) * (0.45 + 0.55 * pulse)
            + 0.18 * np.sin(2.0 * np.pi * 82.41 * t)
            + 0.12 * np.sin(2.0 * np.pi * 110.0 * t) * pulse
        )
        left, right = mono, mono

    fade_in = min(int(0.4 * SAMPLE_RATE), n // 4)
    fade_out = min(int(0.6 * SAMPLE_RATE), n // 4)
    if fade_in > 0:
        ramp = np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
        left[:fade_in] *= ramp
        right[:fade_in] *= ramp
    if fade_out > 0:
        ramp = np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
        left[-fade_out:] *= ramp
        right[-fade_out:] *= ramp

    audio_dir = os.path.join(settings.ASSETS_DIR, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    out_wav = os.path.join(audio_dir, f"bgm_synth_{resolved}_{uuid.uuid4().hex[:8]}.wav")
    return _write_stereo_wav(out_wav, left, right)


def resolve_or_generate_music_track(
    music_style: str = "auto",
    preferred_track: Optional[str] = None,
    duration: float = 6.0,
    generate_fallback: bool = True,
    topic_hint: str = "",
) -> Optional[str]:
    """Select a local custom music file or synthesize a style-matched continuous track."""
    tracks = list_local_tracks(_assets_music_dirs())
    if preferred_track:
        needle = preferred_track.strip().lower()
        match = next((t["path"] for t in tracks if needle in t["filename"].lower()), None)
        if match:
            return match

    style_norm = (music_style or "auto").strip().lower()
    if tracks and style_norm == "auto" and not preferred_track:
        return random.choice(tracks)["path"]

    if style_norm in {"space_ambient", "dark_pulse", "epic_tension", "lofi_chill"}:
        try:
            return synthesize_music_wav(duration=duration, style=style_norm, topic_hint=topic_hint)
        except Exception as exc:
            logger.warning(f"Music synthesis failed: {exc}")

    if tracks and not generate_fallback:
        return random.choice(tracks)["path"]

    if generate_fallback:
        try:
            return synthesize_music_wav(duration=duration, style=style_norm, topic_hint=topic_hint)
        except Exception as exc:
            logger.warning(f"Fallback music synthesis failed: {exc}")

    return random.choice(tracks)["path"] if tracks else None


def _render_scene_sfx_stereo(cue_text: str, duration: float, seed: int = 1) -> tuple[np.ndarray, np.ndarray]:
    """Generate realistic multi-layered stereo ambient + foley WAV arrays for a single scene."""
    dur = max(0.5, float(duration or 5.0))
    n = int(SAMPLE_RATE * dur)
    t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
    text = (cue_text or "").lower()

    left = np.zeros(n, dtype=np.float32)
    right = np.zeros(n, dtype=np.float32)

    # 0. Explicit silence / awkward pause -> true silence
    if not text or any(k in text for k in ("awkward_silence", "drop_silence", "pure_silence")) or text in {"none", "silence", "quiet"}:
        return left, right

    # 1. Phone notification chime / message / alert
    if any(k in text for k in ("phone", "notification", "chime", "alert", "ding")):
        for offset_s, freq in ((0.2, 1046.5), (0.34, 1318.5)):
            idx = int(offset_s * SAMPLE_RATE)
            blen = min(int(0.28 * SAMPLE_RATE), n - idx)
            if blen > 20:
                bt = np.linspace(0.0, blen / SAMPLE_RATE, blen, endpoint=False, dtype=np.float32)
                bell = (0.32 * np.sin(2.0 * np.pi * freq * bt) + 0.10 * np.sin(2.0 * np.pi * freq * 2.0 * bt)) * np.exp(-11.0 * bt)
                left[idx:idx + blen] += bell
                right[idx:idx + blen] += bell

    # 2. Camera shutter / door latch / cup clink / footsteps
    if any(k in text for k in ("shutter", "camera", "snap", "door", "latch", "clink", "cup", "mug", "footstep", "step")):
        hits = [0.25, 0.34] if any(k in text for k in ("shutter", "camera")) else [0.35, 0.95, 1.55]
        for h_s in hits:
            if h_s >= dur - 0.08:
                continue
            idx = int(h_s * SAMPLE_RATE)
            hlen = min(int(0.06 * SAMPLE_RATE), n - idx)
            if hlen > 10:
                ht = np.linspace(0.0, hlen / SAMPLE_RATE, hlen, endpoint=False, dtype=np.float32)
                f0 = 2600.0 if any(k in text for k in ("clink", "cup", "mug")) else 1400.0
                click = _bandlimited_noise(hlen, 400.0, 4200.0, seed=seed + idx) * 0.25 * np.exp(-65.0 * ht)
                tone = 0.22 * np.sin(2.0 * np.pi * f0 * ht) * np.exp(-55.0 * ht)
                left[idx:idx + hlen] += click + tone
                right[idx:idx + hlen] += click + tone

    # 3. Comedic sting / punchline / record scratch
    if any(k in text for k in ("sting", "scratch", "punchline", "reveal_hit", "boom")):
        idx = int(min(0.15, dur * 0.1) * SAMPLE_RATE)
        slen = min(int(0.35 * SAMPLE_RATE), n - idx)
        if slen > 20:
            st = np.linspace(0.0, slen / SAMPLE_RATE, slen, endpoint=False, dtype=np.float32)
            sweep = 480.0 * np.exp(-6.0 * st) + 55.0
            sting = 0.35 * np.sin(2.0 * np.pi * np.cumsum(sweep) / SAMPLE_RATE) * np.exp(-7.5 * st)
            left[idx:idx + slen] += sting
            right[idx:idx + slen] += sting

    # 4. Mechanical / cockpit / engine / electrical hum
    if any(k in text for k in ("hum", "mechanical", "engine", "cockpit", "console", "ship", "spaceship", "hull", "spacesuit", "machine")):
        mod = 0.85 + 0.15 * np.sin(2.0 * np.pi * 0.45 * t)
        hum = (
            0.22 * np.sin(2.0 * np.pi * 58.0 * t)
            + 0.11 * np.sin(2.0 * np.pi * 116.0 * t)
            + 0.05 * np.sin(2.0 * np.pi * 174.0 * t)
        ) * mod
        vent_air = _bandlimited_noise(n, 160.0, 680.0, seed=seed + 11) * 0.10
        left += hum + vent_air
        right += hum * 0.96 + vent_air * 0.85

    # 2. Console ticks / watch / clock / telemetry pings / keyboard
    if any(k in text for k in ("tick", "watch", "clock", "sonar", "ping", "beep", "telemetry", "keyboard", "click")):
        interval = 0.5 if "keyboard" in text else 1.0
        cur_t = 0.25
        rng = random.Random(seed + 17)
        while cur_t < dur - 0.15:
            idx = int(cur_t * SAMPLE_RATE)
            tick_len = min(int(0.045 * SAMPLE_RATE), n - idx)
            if tick_len > 10:
                lt = np.linspace(0.0, tick_len / SAMPLE_RATE, tick_len, endpoint=False, dtype=np.float32)
                freq = 2150.0 if ("tick" in text or "watch" in text or "clock" in text) else rng.choice([1280.0, 1640.0])
                tick_wave = (
                    0.34 * np.sin(2.0 * np.pi * freq * lt)
                    + 0.18 * np.sin(2.0 * np.pi * (freq * 1.92) * lt)
                ) * np.exp(-95.0 * lt)
                pan = 0.6 if rng.random() > 0.5 else 0.4
                left[idx:idx + tick_len] += tick_wave * (1.0 - pan * 0.4)
                right[idx:idx + tick_len] += tick_wave * (0.6 + pan * 0.4)
            cur_t += interval + (rng.uniform(-0.18, 0.12) if "keyboard" in text else 0.0)

    # 3. Deep sub-bass drone / gravitational void / black hole / rumble
    if any(k in text for k in ("sub-bass", "sub bass", "drone", "gravity", "black hole", "blackhole", "void", "abyss", "rumble", "deep", "thunder")):
        lfo = 0.65 + 0.35 * np.sin(2.0 * np.pi * 0.22 * t)
        sub_drone = (
            0.38 * np.sin(2.0 * np.pi * 41.2 * t) * lfo
            + 0.20 * np.sin(2.0 * np.pi * 61.7 * t)
            + 0.10 * np.sin(2.0 * np.pi * 82.4 * t) * lfo
        )
        rumble_noise = _bandlimited_noise(n, 35.0, 180.0, seed=seed + 23) * (0.24 * lfo)
        left += sub_drone + rumble_noise
        right += sub_drone + rumble_noise * 0.92

    # 4. Energy crackle / plasma / fire / static / electricity
    if any(k in text for k in ("crackle", "energy", "spark", "static", "plasma", "electric", "fire", "flame", "distortion")):
        rng = np.random.default_rng(seed + 31)
        crackle_band_l = _bandlimited_noise(n, 1800.0, 7200.0, seed=seed + 37)
        crackle_band_r = _bandlimited_noise(n, 2000.0, 7600.0, seed=seed + 41)
        spikes_l = (rng.random(n) > 0.9965).astype(np.float32) * rng.uniform(0.35, 1.0, size=n).astype(np.float32)
        spikes_r = (rng.random(n) > 0.9965).astype(np.float32) * rng.uniform(0.35, 1.0, size=n).astype(np.float32)
        left += crackle_band_l * 0.14 + spikes_l * 0.24
        right += crackle_band_r * 0.14 + spikes_r * 0.24

    # 5. Wind / rain / storm / ocean / forest ambiance
    if any(k in text for k in ("wind", "rain", "storm", "ocean", "waves", "forest", "breeze", "atmosphere", "mist", "fog")):
        gust = 0.45 + 0.55 * (0.5 + 0.5 * np.sin(2.0 * np.pi * 0.28 * t))
        air_l = _bandlimited_noise(n, 220.0, 2600.0, seed=seed + 53) * (0.26 * gust)
        air_r = _bandlimited_noise(n, 240.0, 2800.0, seed=seed + 59) * (0.26 * gust)
        left += air_l
        right += air_r

    # 6. Whoosh / transition / passby
    if any(k in text for k in ("whoosh", "swipe", "flyby", "pass")):
        center = min(0.45, dur * 0.25)
        env = np.exp(-((t - center) ** 2) / (2 * 0.14 ** 2))
        whoosh_l = _bandlimited_noise(n, 300.0, 2400.0, seed=seed + 61) * (0.35 * env)
        left += whoosh_l
        right += whoosh_l * 0.85

    # 7. Rising swell / collapse / impact / silence drop
    has_riser = any(k in text for k in ("rising", "riser", "swell", "tension", "build"))
    has_silence_drop = any(k in text for k in ("silence", "collapsing", "cutoff", "mute", "stops"))
    if has_riser or has_silence_drop:
        progress = np.linspace(0.0, 1.0, n, dtype=np.float32)
        freq_sweep = 70.0 + 360.0 * (progress ** 1.7)
        phase = 2.0 * np.pi * np.cumsum(freq_sweep) / SAMPLE_RATE
        riser_wave = 0.24 * np.sin(phase) * (0.25 + 0.75 * progress)
        riser_air = _bandlimited_noise(n, 400.0, 3200.0, seed=seed + 71) * (0.22 * (progress ** 1.5))
        left += riser_wave + riser_air
        right += riser_wave + riser_air * 0.9

        if has_silence_drop:
            # Drop cleanly to near-total stillness at ~78% of the scene
            cutoff = int(n * 0.78)
            fade = int(0.08 * SAMPLE_RATE)
            if cutoff > fade:
                env_drop = np.ones(n, dtype=np.float32)
                env_drop[cutoff - fade:cutoff] = np.linspace(1.0, 0.0, fade, dtype=np.float32)
                env_drop[cutoff:] = 0.0
                left *= env_drop
                right *= env_drop

    # 8. If no specific SFX tokens matched, stay clean and silent (no artificial 62Hz hum).
    if not np.any(left):
        return left, right

    # Normalize gently + short edge fade to avoid inter-scene clicks
    fade_len = min(int(0.08 * SAMPLE_RATE), n // 8)
    if fade_len > 0:
        fade_in = np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
        fade_out = np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
        left[:fade_len] *= fade_in
        right[:fade_len] *= fade_in
        left[-fade_len:] *= fade_out
        right[-fade_len:] *= fade_out

    return left, right


_SFX_ALIASES: Dict[str, tuple[str, ...]] = {
    "phone": ("phone", "notification", "chime", "ding", "bell", "message", "text", "alert", "ping"),
    "camera": ("shutter", "camera", "snap", "photo", "click", "record"),
    "door": ("door", "latch", "knock", "slam", "creak"),
    "footstep": ("footstep", "step", "walk", "heel", "shoe"),
    "cup": ("clink", "cup", "mug", "glass", "ceramic"),
    "sting": ("sting", "scratch", "punchline", "boom", "hit", "impact", "thud"),
    "whoosh": ("whoosh", "swipe", "swoosh", "transition"),
}


def find_matching_local_sfx(cue_text: str) -> Optional[str]:
    """Return a matching real audio file from assets/sfx or library/sfx using semantic aliases."""
    tracks = list_local_tracks(_assets_sfx_dirs())
    if not tracks:
        return None
    raw_words = [w for w in re.findall(r"[a-z0-9]+", (cue_text or "").lower()) if len(w) >= 3]
    expanded: list[str] = list(raw_words)
    for w in raw_words:
        for group in _SFX_ALIASES.values():
            if w in group:
                expanded.extend(group)
    for word in dict.fromkeys(expanded):
        for t in tracks:
            if word in t["filename"].lower():
                return t["path"]
    return None


def render_scene_sfx(sound_effect: str, visual_prompt: str = "", duration: float = 5.0, seed: int = 1) -> Optional[str]:
    """Create a realistic per-scene ambient/foley WAV file on disk, or None for silent beats."""
    raw_sfx = (sound_effect or "").strip().lower()
    if raw_sfx in {"none", "silence", "awkward_silence", "drop_silence", "quiet"}:
        return None
    cue = (sound_effect or "").strip() or (visual_prompt or "").strip()
    if not cue:
        return None
    existing_sfx = find_matching_local_sfx(cue)
    if existing_sfx:
        return existing_sfx

    left, right = _render_scene_sfx_stereo(cue, duration=duration, seed=seed)
    if not np.any(left) and not np.any(right):
        return None
    audio_dir = os.path.join(settings.ASSETS_DIR, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    out_wav = os.path.join(audio_dir, f"sfx_sc_{uuid.uuid4().hex[:8]}.wav")
    return _write_stereo_wav(out_wav, left, right, peak_scale=22000.0)


def render_timeline_sfx(scenes: List[Dict[str, Any]]) -> Optional[str]:
    """Synthesize a continuous stereo SFX/ambience WAV spanning all scenes in order."""
    if not scenes:
        return None
    left_parts: list[np.ndarray] = []
    right_parts: list[np.ndarray] = []
    for idx, sc in enumerate(scenes):
        dur = float(sc.get("duration") or 5.0)
        cue = f"{sc.get('sound_effect') or ''} {sc.get('visual_prompt') or ''}".strip()
        l_arr, r_arr = _render_scene_sfx_stereo(cue, duration=dur, seed=100 + idx * 13)
        left_parts.append(l_arr)
        right_parts.append(r_arr)

    if not left_parts:
        return None
    full_l = np.concatenate(left_parts)
    full_r = np.concatenate(right_parts)
    audio_dir = os.path.join(settings.ASSETS_DIR, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    out_wav = os.path.join(audio_dir, f"sfx_timeline_{uuid.uuid4().hex[:8]}.wav")
    return _write_stereo_wav(out_wav, full_l, full_r, peak_scale=22000.0)
