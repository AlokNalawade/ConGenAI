import logging
import os
import uuid
import shutil
import subprocess
from functools import lru_cache
from typing import Optional
import ffmpeg
import imageio_ffmpeg
from app.services.subtitle_service import SubtitleService
from app.core.config import settings

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def resolve_ffmpeg_exe() -> str:
    """Return an ffmpeg binary that supports libx264, falling back to imageio-ffmpeg."""
    candidates = []
    env_bin = os.getenv("FFMPEG_BIN", "").strip()
    if env_bin:
        candidates.append(env_bin)
    which_bin = shutil.which("ffmpeg")
    if which_bin:
        candidates.append(which_bin)
    for candidate in candidates:
        try:
            out = subprocess.check_output(
                [candidate, "-encoders"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
            if "libx264" in out:
                return candidate
        except Exception:
            continue
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe_media_duration(media_path: str) -> float:
    """Measure media duration in seconds using ffprobe, with ffmpeg -i fallback.

    Returns 0.0 if probing fails or the file is unreadable/synthetic.
    """
    if not media_path or not os.path.exists(media_path):
        return 0.0
    import re
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        try:
            out = subprocess.check_output(
                [
                    ffprobe_bin,
                    "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    media_path,
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).strip()
            val = float(out)
            if val > 0:
                return round(val, 2)
        except Exception:
            pass

    try:
        ffmpeg_bin = resolve_ffmpeg_exe()
        proc = subprocess.run(
            [ffmpeg_bin, "-i", media_path],
            capture_output=True,
            text=True,
            timeout=5,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", proc.stderr or "")
        if m:
            dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            if dur > 0:
                return round(dur, 2)
    except Exception:
        pass
    return 0.0


def extract_video_frame(video_path: str, output_image_path: str, timestamp_seconds: float = 1.5) -> str | None:
    """Extract a single JPEG frame from a rendered MP4 for thumbnail generation."""
    if not video_path or not os.path.exists(video_path):
        return None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(output_image_path)), exist_ok=True)
        ffmpeg_bin = resolve_ffmpeg_exe()
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-ss", str(max(0.0, float(timestamp_seconds))),
                "-i", video_path,
                "-frames:v", "1",
                "-q:v", "2",
                output_image_path,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if os.path.exists(output_image_path) and os.path.getsize(output_image_path) > 500:
            return output_image_path
    except Exception:
        pass
    return None


def resolve_background_music(
    music_dir: str = None,
    preferred_track: str = None,
    duration: float = 6.0,
    generate_fallback_pulse: bool = False,
) -> str | None:
    """Find a local audio track in assets/music (or data/library/music) or synthesize a continuous dark pulse."""
    import random

    search_dirs = [music_dir] if music_dir else [
        os.path.join(settings.ASSETS_DIR, "music"),
        os.path.join(os.path.dirname(os.path.dirname(settings.ASSETS_DIR)), "library", "music"),
    ]
    exts = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")
    tracks: list[str] = []
    for target_dir in search_dirs:
        if not target_dir:
            continue
        os.makedirs(target_dir, exist_ok=True)
        tracks.extend(
            os.path.join(target_dir, f)
            for f in sorted(os.listdir(target_dir))
            if f.lower().endswith(exts) and os.path.isfile(os.path.join(target_dir, f))
        )
    if tracks:
        if preferred_track:
            match = next((t for t in tracks if preferred_track.lower() in os.path.basename(t).lower()), None)
            if match:
                return match
        return random.choice(tracks)

    if not generate_fallback_pulse:
        return None

    try:
        import wave
        import numpy as np

        audio_dir = os.path.join(settings.ASSETS_DIR, "audio")
        os.makedirs(audio_dir, exist_ok=True)
        out_wav = os.path.join(audio_dir, f"bgm_pulse_{uuid.uuid4().hex[:8]}.wav")
        dur = max(2.0, float(duration or 6.0))
        sr = 44100
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)

        # Warm emotional cinematic piano-pad progression (Am -> F -> C -> G) with soft note swells
        chords = [
            (110.00, 220.00, 261.63, 329.63),  # Am
            (87.31, 174.61, 220.00, 261.63),   # F
            (130.81, 196.00, 261.63, 329.63),  # C
            (98.00, 196.00, 246.94, 293.66),   # G
        ]
        bar_len = max(1.5, dur / 4.0)
        wave_mono = np.zeros_like(t)
        for idx, freqs in enumerate(chords):
            start_t = idx * bar_len
            end_t = (idx + 1) * bar_len if idx < len(chords) - 1 else dur + 0.1
            mask = (t >= start_t) & (t < end_t)
            if not np.any(mask):
                continue
            local_t = t[mask] - start_t
            env = np.minimum(1.0, local_t / 0.18) * np.exp(-0.45 * local_t)
            bass_env = np.minimum(1.0, local_t / 0.12) * np.exp(-0.25 * local_t)
            f_bass, f1, f2, f3 = freqs
            pad = (
                0.28 * np.sin(2.0 * np.pi * f_bass * local_t) * bass_env
                + 0.18 * np.sin(2.0 * np.pi * f1 * local_t) * env
                + 0.14 * np.sin(2.0 * np.pi * f2 * local_t) * env
                + 0.10 * np.sin(2.0 * np.pi * f3 * local_t) * env
                + 0.04 * np.sin(4.0 * np.pi * f2 * local_t) * np.exp(-1.1 * local_t)
            )
            wave_mono[mask] = pad
        fade_in = min(int(0.4 * sr), len(t) // 4)
        fade_out = min(int(0.6 * sr), len(t) // 4)
        if fade_in > 0:
            wave_mono[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
        if fade_out > 0:
            wave_mono[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)

        pcm = np.clip(wave_mono * 28000.0, -32767, 32767).astype("<i2")
        stereo = np.column_stack((pcm, pcm)).tobytes()
        with wave.open(out_wav, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(stereo)

        if os.path.exists(out_wav) and os.path.getsize(out_wav) > 1000:
            return out_wav
    except Exception:
        pass
    return None


class VideoService:
    def __init__(self):
        self.output_dir = os.path.join(settings.ASSETS_DIR, "videos")
        os.makedirs(self.output_dir, exist_ok=True)
        self.ffmpeg_cmd = resolve_ffmpeg_exe()

    def create_scene_video(self, image_path: str, audio_path: str = None, text: str = None, duration: float = None, brand_handle: str = None) -> str:
        filename = f"scene_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        
        try:
            # Simple combination of image and optional audio using ffmpeg-python
            input_image = ffmpeg.input(image_path, loop=1)
            
            vf_filters = ['scale=1080:1920:flags=lanczos', 'format=yuv420p']
            if (text and text.strip()) or (brand_handle and brand_handle.strip()):
                try:
                    ass_dir = os.path.join(settings.ASSETS_DIR, "subtitles")
                    os.makedirs(ass_dir, exist_ok=True)
                    ass_path = os.path.join(ass_dir, f"sub_{uuid.uuid4().hex[:8]}.ass")
                    scene_dur = float(duration) if duration and float(duration) > 0 else 5.0
                    from app.services.kinetic_subtitle_service import KineticSubtitleService
                    KineticSubtitleService.generate_kinetic_ass(text or "", scene_dur, ass_path, brand_handle=brand_handle)
                    if os.path.exists(ass_path):
                        escaped_ass = os.path.abspath(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
                        vf_filters.append(f"subtitles='{escaped_ass}'")
                except Exception as sub_err:
                    print(f"Subtitle rendering warning: {sub_err}")

            output_kwargs = {
                'vcodec': 'libx264',
                'crf': 18,
                'preset': 'medium',
                'r': 25,
                'pix_fmt': 'yuv420p',
                'vf': ','.join(vf_filters)
            }
            if duration and float(duration) > 0:
                output_kwargs['t'] = float(duration)
            elif audio_path:
                output_kwargs['shortest'] = None
            else:
                output_kwargs['t'] = 4.0

            if audio_path:
                input_audio = ffmpeg.input(audio_path)
                output_kwargs.update({'acodec': 'aac', 'ar': '44100', 'ac': 2, 'af': 'volume=1.5'})
                stream = ffmpeg.output(input_image.video, input_audio.audio, filepath, **output_kwargs)
            else:
                stream = ffmpeg.output(input_image.video, filepath, **output_kwargs)

            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode('utf8') if e.stderr else str(e)
            print('stdout:', e.stdout.decode('utf8') if e.stdout else '')
            print('stderr:', err_msg)
            raise RuntimeError(f"FFmpeg render error: {err_msg}") from e

    def mux_audio(
        self,
        video_path: str,
        audio_path: str = None,
        duration: float = None,
        text: str = None,
        target_size: tuple[int, int] = (1080, 1920),
        caption_style: str = "kinetic",
        brand_handle: str = None,
        background_music_path: str = None,
        music_volume: float = 0.22,
        sfx_path: str = None,
        sfx_volume: float = 0.42,
        sfx_offset_s: float = 0.0,
    ) -> str:
        """Scale/encode a generated video clip with optional narration, realistic SFX, music, and subtitles."""
        filename = f"muxed_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        target_w, target_h = target_size
        scene_dur = float(duration) if duration and float(duration) > 0 else 5.0

        # Avoid looping short clips repetitively: use gentle slow-mo for quote reels, or tpad final-frame hold.
        slow_mo_filter = []
        if caption_style == "quote_minimal" and not audio_path and duration and 5.1 <= scene_dur <= 8.5:
            src_dur = probe_media_duration(video_path)
            if 2.0 <= src_dur < scene_dur:
                pts_mult = min(1.65, (scene_dur + 0.15) / src_dur)
                slow_mo_filter.append(f"setpts={pts_mult:.3f}*PTS")

        input_video = ffmpeg.input(video_path)
        tpad_filter = [f"tpad=stop_mode=clone:stop_duration={scene_dur:.3f}"] if (duration and float(duration) > 0) else []
        vf_filters = slow_mo_filter + tpad_filter + [
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos",
            f"crop={target_w}:{target_h}",
            "setsar=1",
            "format=yuv420p",
        ]
        if (text and text.strip()) or (brand_handle and brand_handle.strip()):
            try:
                ass_dir = os.path.join(settings.ASSETS_DIR, "subtitles")
                os.makedirs(ass_dir, exist_ok=True)
                ass_path = os.path.join(ass_dir, f"sub_{uuid.uuid4().hex[:8]}.ass")
                from app.services.kinetic_subtitle_service import KineticSubtitleService
                if caption_style == "quote_minimal":
                    KineticSubtitleService.generate_minimal_quote_ass(
                        text or "", scene_dur, ass_path, brand_handle=brand_handle
                    )
                else:
                    KineticSubtitleService.generate_kinetic_ass(
                        text or "", scene_dur, ass_path, brand_handle=brand_handle
                    )
                if os.path.exists(ass_path):
                    escaped_ass = os.path.abspath(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
                    vf_filters.append(f"subtitles='{escaped_ass}'")
            except Exception as sub_err:
                print(f"Subtitle rendering warning: {sub_err}")

        kwargs = {
            "vcodec": "libx264",
            "crf": 18,
            "preset": "medium",
            "r": 25,
            "pix_fmt": "yuv420p",
            "vf": ",".join(vf_filters),
            "movflags": "+faststart",
        }
        if duration and float(duration) > 0:
            kwargs["t"] = float(duration)
        elif audio_path:
            kwargs["shortest"] = None
        has_voice = bool(audio_path and os.path.exists(audio_path))
        has_sfx = bool(sfx_path and os.path.exists(sfx_path) and float(sfx_volume) > 0.0)
        has_music = bool(background_music_path and os.path.exists(background_music_path))

        scene_audio_streams = []
        if has_voice:
            voice_a = (
                ffmpeg.input(audio_path).audio
                .filter("highpass", f=80)
                .filter("acompressor", threshold="-18dB", ratio=3, attack=10, release=120)
                .filter("volume", 1.5)
            )
            if (duration and float(duration) > 0) or has_sfx or has_music:
                voice_a = voice_a.filter("apad")
            scene_audio_streams.append(voice_a)
        if has_sfx:
            sfx_vol = min(float(sfx_volume), 0.25) if has_voice else min(0.85, float(sfx_volume) * 1.65)
            sfx_a = ffmpeg.input(sfx_path).audio.filter("volume", sfx_vol)
            if float(sfx_offset_s or 0.0) > 0:
                delay_ms = int(round(float(sfx_offset_s) * 1000.0))
                sfx_a = sfx_a.filter("adelay", f"{delay_ms}|{delay_ms}")
            if has_voice or has_music or (duration and float(duration) > 0):
                sfx_a = sfx_a.filter("apad")
            scene_audio_streams.append(sfx_a)
        if has_music:
            bgm_vol = float(music_volume) if (has_voice or has_sfx) else 0.85
            bgm_a = ffmpeg.input(background_music_path, stream_loop=-1).audio.filter("volume", bgm_vol)
            if not has_voice and not has_sfx:
                fade_out_start = max(0.2, scene_dur - 0.6)
                bgm_a = bgm_a.filter("afade", t="in", st=0, d=0.35).filter("afade", t="out", st=round(fade_out_start, 2), d=0.6)
            else:
                bgm_a = bgm_a.filter("atrim", start=0, end=round(scene_dur, 3)).filter("asetpts", "PTS-STARTPTS")
            scene_audio_streams.append(bgm_a)

        try:
            if len(scene_audio_streams) > 1:
                mixed_a = ffmpeg.filter(
                    scene_audio_streams,
                    "amix",
                    inputs=len(scene_audio_streams),
                    duration="first",
                    dropout_transition=0,
                    normalize=0,
                )
                if scene_dur > 0.15:
                    mixed_a = mixed_a.filter("afade", t="in", st=0, d=0.015).filter(
                        "afade", t="out", st=round(max(0.05, scene_dur - 0.02), 3), d=0.02
                    )
                kwargs.update({"acodec": "aac", "ar": "44100", "ac": 2})
                stream = ffmpeg.output(input_video.video, mixed_a, filepath, **kwargs)
            elif len(scene_audio_streams) == 1:
                single_a = scene_audio_streams[0]
                if scene_dur > 0.15:
                    single_a = single_a.filter("afade", t="in", st=0, d=0.015).filter(
                        "afade", t="out", st=round(max(0.05, scene_dur - 0.02), 3), d=0.02
                    )
                kwargs.update({"acodec": "aac", "ar": "44100", "ac": 2})
                stream = ffmpeg.output(input_video.video, single_a, filepath, **kwargs)
            else:
                stream = ffmpeg.output(input_video.video, filepath, **kwargs)
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode("utf8") if e.stderr else str(e)
            raise RuntimeError(f"FFmpeg audio mux error: {err_msg}") from e

    def mix_final_background_music(
        self,
        video_path: str,
        background_music_path: str,
        has_voice: bool = True,
        music_volume: float = 0.18,
        music_cues: Optional[list[dict]] = None,
    ) -> str:
        """Overlay one continuous background music track across the entire assembled video."""
        if not background_music_path or not os.path.exists(background_music_path):
            return video_path
        if not video_path or not os.path.exists(video_path):
            return video_path

        total_dur = probe_media_duration(video_path)
        if total_dur <= 0:
            total_dur = 5.0

        has_existing_audio = False
        if has_voice:
            try:
                probe_proc = subprocess.run(
                    [self.ffmpeg_cmd, "-i", video_path],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                has_existing_audio = "Audio:" in (probe_proc.stderr or "")
            except Exception:
                has_existing_audio = False

        filename = f"final_bgm_{uuid.uuid4().hex[:10]}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        fade_out_d = min(0.8, max(0.2, total_dur * 0.15))
        fade_out_start = max(0.2, total_dur - fade_out_d)

        input_vid = ffmpeg.input(video_path)
        input_bgm = ffmpeg.input(background_music_path, stream_loop=-1)
        bgm_vol = float(music_volume) if has_existing_audio else 0.85
        bgm_a = (
            input_bgm.audio
            .filter("volume", bgm_vol)
            .filter("afade", t="in", st=0, d=0.35)
            .filter("afade", t="out", st=round(fade_out_start, 2), d=round(fade_out_d, 2))
        )
        sting_hits = []
        if music_cues:
            cue_expr_parts = []
            for mc in music_cues:
                cue_name = str(mc.get("cue") or "").lower()
                st = round(float(mc.get("start") or 0.0), 3)
                en = round(float(mc.get("end") or st), 3)
                dur_beat = max(0.1, round(en - st, 3))
                if en <= st:
                    continue
                if cue_name in {"drop_silence", "none"}:
                    cue_expr_parts.append(f"if(between(t,{st},{en}),0.0,1.0)")
                elif cue_name == "build":
                    cue_expr_parts.append(f"if(between(t,{st},{en}),0.85+0.55*((t-{st})/{dur_beat}),1.0)")
                elif cue_name == "tension_pulse":
                    cue_expr_parts.append(f"if(between(t,{st},{en}),1.0+0.25*sin(2*PI*2.0*(t-{st})),1.0)")
                elif cue_name == "warm_groove":
                    cue_expr_parts.append(f"if(between(t,{st},{en}),1.08+0.08*sin(2*PI*0.75*(t-{st})),1.0)")
                elif cue_name == "sting":
                    sting_hits.append(st)
                    # Brief dip right after the hit so the reveal impact pops
                    dip_end = round(min(en, st + 0.65), 3)
                    cue_expr_parts.append(f"if(between(t,{st},{dip_end}),0.45,1.0)")
            if cue_expr_parts:
                bgm_a = bgm_a.filter("volume", "*".join(cue_expr_parts), eval="frame")

        if sting_hits:
            from app.services.audio_design_service import render_scene_sfx
            sting_wav = render_scene_sfx("sting", duration=0.75, seed=91)
            if sting_wav and os.path.exists(sting_wav):
                sting_inputs = [bgm_a]
                for hit_s in sting_hits:
                    delay_ms = max(0, int(round(hit_s * 1000.0)))
                    st_a = ffmpeg.input(sting_wav).audio.filter("volume", 0.45)
                    if delay_ms > 0:
                        st_a = st_a.filter("adelay", f"{delay_ms}|{delay_ms}")
                    sting_inputs.append(st_a)
                bgm_a = ffmpeg.filter(
                    sting_inputs,
                    "amix",
                    inputs=len(sting_inputs),
                    duration="first",
                    dropout_transition=0,
                    normalize=0,
                )

        out_kwargs = {
            "vcodec": "copy",
            "acodec": "aac",
            "ar": "44100",
            "ac": 2,
            "t": round(total_dur, 3),
            "movflags": "+faststart",
        }

        try:
            if has_existing_audio:
                voice_split = input_vid.audio.filter("apad").filter_multi_output("asplit")
                voice_main = voice_split[0]
                voice_sc = voice_split[1]
                ducked_bgm = ffmpeg.filter(
                    [bgm_a, voice_sc],
                    "sidechaincompress",
                    threshold=0.03,
                    ratio=6,
                    attack=40,
                    release=350,
                )
                mixed_a = ffmpeg.filter(
                    [voice_main, ducked_bgm],
                    "amix",
                    inputs=2,
                    duration="first",
                    dropout_transition=0,
                    normalize=0,
                ).filter("alimiter", limit=0.95)
                stream = ffmpeg.output(input_vid.video, mixed_a, filepath, **out_kwargs)
            else:
                stream = ffmpeg.output(input_vid.video, bgm_a, filepath, **out_kwargs)
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            if os.path.exists(filepath) and os.path.getsize(filepath) > 1000:
                return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode("utf8") if e.stderr else str(e)
            logger.warning(f"Continuous final BGM mix failed, returning concatenated video: {err_msg}")
        return video_path

    def remix_video_audio(
        self,
        video_path: str,
        voice_segments: Optional[list[dict]] = None,
        sfx_path: Optional[str] = None,
        music_path: Optional[str] = None,
        sfx_volume: float = 0.42,
        music_volume: float = 0.22,
        subtitle_ass_path: Optional[str] = None,
    ) -> str:
        """Replace audio and optionally burn subtitles onto an already-rendered MP4."""
        if not video_path or not os.path.exists(video_path):
            raise ValueError("Source video file not found for audio remix")

        total_dur = probe_media_duration(video_path)
        if total_dur <= 0:
            total_dur = sum(float(s.get("duration") or 5.0) for s in (voice_segments or [])) or 5.0

        filepath = os.path.join(self.output_dir, f"final_mix_{uuid.uuid4().hex[:10]}.mp4")
        input_vid = ffmpeg.input(video_path)
        audio_buses = []

        valid_segments = [s for s in (voice_segments or []) if s.get("path") and os.path.exists(s["path"])]
        has_voice = bool(valid_segments)
        if has_voice:
            delayed_voices = []
            for seg in valid_segments:
                delay_ms = max(0, int(round(float(seg.get("start_seconds") or 0.0) * 1000.0)))
                va = ffmpeg.input(seg["path"]).audio.filter("volume", 1.5)
                if delay_ms > 0:
                    va = va.filter("adelay", f"{delay_ms}|{delay_ms}")
                delayed_voices.append(va)
            if len(delayed_voices) > 1:
                voice_bus = ffmpeg.filter(
                    delayed_voices,
                    "amix",
                    inputs=len(delayed_voices),
                    duration="longest",
                    dropout_transition=0,
                    normalize=0,
                ).filter("apad").filter("atrim", start=0, end=round(total_dur, 3)).filter("asetpts", "PTS-STARTPTS")
            else:
                voice_bus = delayed_voices[0].filter("apad").filter("atrim", start=0, end=round(total_dur, 3)).filter("asetpts", "PTS-STARTPTS")
            audio_buses.append(voice_bus)

        has_sfx = bool(sfx_path and os.path.exists(sfx_path))
        if has_sfx:
            s_vol = float(sfx_volume) if has_voice else (0.52 if music_path else 0.85)
            sfx_bus = (
                ffmpeg.input(sfx_path).audio
                .filter("volume", s_vol)
                .filter("apad")
                .filter("atrim", start=0, end=round(total_dur, 3))
                .filter("asetpts", "PTS-STARTPTS")
            )
            audio_buses.append(sfx_bus)

        has_music = bool(music_path and os.path.exists(music_path))
        if has_music:
            m_vol = float(music_volume) if has_voice else (0.55 if has_sfx else 0.85)
            fade_out_d = min(0.8, max(0.2, total_dur * 0.15))
            fade_out_start = max(0.2, total_dur - fade_out_d)
            music_bus = (
                ffmpeg.input(music_path, stream_loop=-1).audio
                .filter("volume", m_vol)
                .filter("atrim", start=0, end=round(total_dur, 3))
                .filter("asetpts", "PTS-STARTPTS")
                .filter("afade", t="in", st=0, d=0.35)
                .filter("afade", t="out", st=round(fade_out_start, 2), d=round(fade_out_d, 2))
            )
            audio_buses.append(music_bus)

        video_stream = input_vid.video
        video_kwargs: dict = {"vcodec": "copy"}
        sub_cwd: Optional[str] = None
        if subtitle_ass_path and os.path.exists(subtitle_ass_path):
            abs_ass = os.path.abspath(subtitle_ass_path)
            sub_cwd = os.path.dirname(abs_ass)
            video_stream = video_stream.filter("subtitles", os.path.basename(abs_ass))
            video_kwargs = {
                "vcodec": "libx264",
                "crf": 18,
                "preset": "medium",
                "pix_fmt": "yuv420p",
            }

        try:
            if not audio_buses:
                stream = ffmpeg.output(
                    video_stream,
                    filepath,
                    an=None,
                    t=round(total_dur, 3),
                    movflags="+faststart",
                    **video_kwargs,
                )
            elif len(audio_buses) == 1:
                stream = ffmpeg.output(
                    video_stream,
                    audio_buses[0],
                    filepath,
                    acodec="aac",
                    ar="44100",
                    ac=2,
                    t=round(total_dur, 3),
                    movflags="+faststart",
                    **video_kwargs,
                )
            else:
                mixed_bus = ffmpeg.filter(
                    audio_buses,
                    "amix",
                    inputs=len(audio_buses),
                    duration="first",
                    dropout_transition=0,
                    normalize=0,
                )
                if total_dur >= 1.0:
                    mixed_bus = mixed_bus.filter("loudnorm", I=-14, TP=-1.5, LRA=11)
                stream = ffmpeg.output(
                    video_stream,
                    mixed_bus,
                    filepath,
                    acodec="aac",
                    ar="44100",
                    ac=2,
                    t=round(total_dur, 3),
                    movflags="+faststart",
                    **video_kwargs,
                )
            if sub_cwd:
                cmd = stream.compile(cmd=self.ffmpeg_cmd, overwrite_output=True)
                proc = subprocess.run(cmd, cwd=sub_cwd, capture_output=True, text=True)
                if proc.returncode != 0:
                    raise RuntimeError(f"FFmpeg audio remix error: {proc.stderr or proc.stdout}")
            else:
                ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode("utf8") if e.stderr else str(e)
            raise RuntimeError(f"FFmpeg audio remix error: {err_msg}") from e

    def mux_background_music(self, video_path: str, music_path: str, duration: float = None, volume: float = 0.18) -> str:
        """Mix a local soundtrack under a finished video; loop and trim music."""
        if not video_path or not os.path.isfile(video_path):
            raise FileNotFoundError(f"Video file not found: {video_path}")
        if not music_path or not os.path.isfile(music_path):
            raise FileNotFoundError(f"Background music file not found: {music_path}")
        if duration is None or float(duration) <= 0:
            raise ValueError("A valid rendered-video duration is required to trim looping background music safely.")
        duration = float(duration)
        filename = f"music_muxed_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        video = ffmpeg.input(video_path)
        music = ffmpeg.input(music_path, stream_loop=-1)
        mixed = ffmpeg.filter(music.audio, "aformat", sample_rates=44100, channel_layouts="stereo")
        mixed = ffmpeg.filter(mixed, "volume", volume=max(0.0, min(float(volume), 1.0)))
        fade_start = max(0.0, duration - min(1.5, duration * 0.15))
        mixed = ffmpeg.filter(mixed, "atrim", duration=duration)
        mixed = ffmpeg.filter(mixed, "afade", t="out", st=fade_start, d=duration - fade_start)
        kwargs = {"vcodec": "copy", "acodec": "aac", "ar": "44100", "ac": 2, "movflags": "+faststart", "t": duration}
        try:
            stream = ffmpeg.output(video.video, mixed, filepath, **kwargs)
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            return filepath
        except ffmpeg.Error as exc:
            detail = exc.stderr.decode("utf8", errors="replace") if exc.stderr else str(exc)
            raise RuntimeError(f"FFmpeg background music mix error: {detail}") from exc

    def concatenate_videos(self, video_paths: list[str]) -> str:
        if not video_paths:
            raise ValueError("No video paths provided")
            
        filename = f"final_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        
        try:
            # Write files to a text file for ffmpeg concat demuxer
            list_file_path = os.path.join(self.output_dir, f"list_{uuid.uuid4()}.txt")
            with open(list_file_path, 'w') as f:
                for path in video_paths:
                    # ffmpeg requires absolute paths or relative to the list file
                    abs_path = os.path.abspath(path)
                    f.write(f"file '{abs_path}'\n")
            
            stream = ffmpeg.input(list_file_path, format='concat', safe=0)
            stream = ffmpeg.output(stream, filepath, c='copy')
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            
            # Cleanup
            if os.path.exists(list_file_path):
                os.remove(list_file_path)
            
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode('utf8') if e.stderr else str(e)
            print('stdout:', e.stdout.decode('utf8') if e.stdout else '')
            print('stderr:', err_msg)
            raise RuntimeError(f"FFmpeg concat error: {err_msg}") from e

    def create_composition_video(self, composition) -> str:
        """Render a full multi-track composition using CompositionEngine."""
        from app.templates.composition_engine import CompositionEngine
        engine = CompositionEngine(output_dir=self.output_dir)
        return engine.render_composition(composition)

    def overlay_quote_and_handle(
        self,
        video_path: str,
        quote_text: str = "",
        channel_name: str = "",
        caption_style: str = "quote_minimal",
    ) -> str:
        """Burn a quote and channel name/handle onto an existing video while preserving its original audio and resolution."""
        if not video_path or not os.path.isfile(video_path):
            raise FileNotFoundError(f"Source video not found: {video_path}")

        clean_quote = (quote_text or "").strip()
        clean_channel = (channel_name or "").strip()
        if not clean_quote and not clean_channel:
            raise ValueError("Provide a quote, a channel name, or both.")

        dur = probe_media_duration(video_path)
        if dur <= 0:
            dur = 6.0

        ass_dir = os.path.join(settings.ASSETS_DIR, "subtitles")
        os.makedirs(ass_dir, exist_ok=True)
        ass_path = os.path.join(ass_dir, f"overlay_{uuid.uuid4().hex[:8]}.ass")

        from app.services.kinetic_subtitle_service import KineticSubtitleService

        if caption_style == "kinetic":
            KineticSubtitleService.generate_kinetic_ass(
                clean_quote, dur, ass_path, brand_handle=clean_channel or None
            )
        else:
            KineticSubtitleService.generate_minimal_quote_ass(
                clean_quote, dur, ass_path, brand_handle=clean_channel or None
            )

        if not os.path.exists(ass_path):
            raise RuntimeError("Failed to generate ASS subtitle overlay file.")

        escaped_ass = os.path.abspath(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        filename = f"overlay_{uuid.uuid4().hex[:10]}.mp4"
        filepath = os.path.join(self.output_dir, filename)

        cmd = [
            self.ffmpeg_cmd,
            "-y",
            "-i", video_path,
            "-vf", f"subtitles='{escaped_ass}',format=yuv420p",
            "-map", "0:v:0",
            "-map", "0:a?",
            "-c:v", "libx264",
            "-crf", "18",
            "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            filepath,
        ]
        try:
            proc = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
            _ = proc
        except subprocess.CalledProcessError as exc:
            err_msg = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else str(exc)
            raise RuntimeError(f"FFmpeg quote overlay error: {err_msg}") from exc

        if not os.path.exists(filepath) or os.path.getsize(filepath) <= 0:
            raise RuntimeError("FFmpeg produced an empty overlay output file.")
        return filepath

    def _probe_video_stream_info(self, video_path: str) -> dict:
        """Probe width, height, duration, and audio presence of a video file."""
        ffprobe_cmd = shutil.which("ffprobe")
        if not ffprobe_cmd and self.ffmpeg_cmd:
            sibling = os.path.join(
                os.path.dirname(self.ffmpeg_cmd),
                "ffprobe.exe" if os.name == "nt" else "ffprobe",
            )
            if os.path.isfile(sibling):
                ffprobe_cmd = sibling
        info = {"width": 1080, "height": 1920, "duration": probe_media_duration(video_path) or 5.0, "has_audio": False}
        if ffprobe_cmd:
            try:
                proc = subprocess.run(
                    [
                        ffprobe_cmd,
                        "-v", "error",
                        "-show_entries", "stream=codec_type,width,height",
                        "-of", "json",
                        video_path,
                    ],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                )
                import json as _json
                data = _json.loads(proc.stdout.decode("utf-8", errors="replace") or "{}")
                for st in data.get("streams") or []:
                    if st.get("codec_type") == "video" and st.get("width") and st.get("height"):
                        info["width"] = int(st["width"])
                        info["height"] = int(st["height"])
                    elif st.get("codec_type") == "audio":
                        info["has_audio"] = True
                return info
            except Exception:
                pass
        try:
            import re as _re
            proc = subprocess.run(
                [self.ffmpeg_cmd, "-i", video_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            stderr = proc.stderr or ""
            m_res = _re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", stderr)
            if m_res:
                info["width"] = int(m_res.group(1))
                info["height"] = int(m_res.group(2))
            if "Audio:" in stderr:
                info["has_audio"] = True
        except Exception:
            pass
        return info

    def merge_videos(
        self,
        video_paths: list[str],
        fps: int = 25,
    ) -> str:
        """Merge multiple videos into one normalized MP4, handling mismatched sizes and mixed audio/silent clips."""
        if not video_paths or len(video_paths) < 2:
            raise ValueError("Provide at least 2 videos to merge.")
        for vp in video_paths:
            if not vp or not os.path.isfile(vp):
                raise FileNotFoundError(f"Source video not found: {vp}")

        infos = [self._probe_video_stream_info(vp) for vp in video_paths]
        target_w = infos[0]["width"] or 1080
        target_h = infos[0]["height"] or 1920
        # Ensure even dimensions for libx264 yuv420p
        target_w = target_w if target_w % 2 == 0 else target_w + 1
        target_h = target_h if target_h % 2 == 0 else target_h + 1
        any_audio = any(inf["has_audio"] for inf in infos)

        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, inf in enumerate(infos):
            filter_parts.append(
                f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black,"
                f"setsar=1,fps={int(fps)},format=yuv420p[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")
            if any_audio:
                if inf["has_audio"]:
                    filter_parts.append(
                        f"[{idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]"
                    )
                else:
                    dur = max(0.1, float(inf["duration"] or 5.0))
                    filter_parts.append(
                        f"anullsrc=channel_layout=stereo:sample_rate=44100,atrim=duration={dur:.3f}[a{idx}]"
                    )
                concat_inputs.append(f"[a{idx}]")

        n_clips = len(video_paths)
        if any_audio:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_clips}:v=1:a=1[outv][outa]")
        else:
            filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_clips}:v=1:a=0[outv]")

        filename = f"merged_{uuid.uuid4().hex[:10]}.mp4"
        filepath = os.path.join(self.output_dir, filename)

        cmd: list[str] = [self.ffmpeg_cmd, "-y"]
        for vp in video_paths:
            cmd.extend(["-i", vp])
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "[outv]",
        ])
        if any_audio:
            cmd.extend(["-map", "[outa]", "-c:a", "aac", "-b:a", "192k"])
        cmd.extend([
            "-c:v", "libx264",
            "-crf", "18",
            "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            filepath,
        ])
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
        except subprocess.CalledProcessError as exc:
            err_msg = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else str(exc)
            raise RuntimeError(f"FFmpeg merge error: {err_msg}") from exc

        if not os.path.exists(filepath) or os.path.getsize(filepath) <= 0:
            raise RuntimeError("FFmpeg produced an empty merged video file.")
        return filepath



