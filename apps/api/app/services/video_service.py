import os
import uuid
import shutil
import subprocess
from functools import lru_cache
import ffmpeg
import imageio_ffmpeg
from app.services.subtitle_service import SubtitleService
from app.core.config import settings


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
    """Find a local audio track in assets/music or synthesize a dark ambient pulse via FFmpeg."""
    import random

    target_dir = music_dir or os.path.join(settings.ASSETS_DIR, "music")
    os.makedirs(target_dir, exist_ok=True)
    exts = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")
    tracks = [
        os.path.join(target_dir, f)
        for f in sorted(os.listdir(target_dir))
        if f.lower().endswith(exts) and os.path.isfile(os.path.join(target_dir, f))
    ]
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

        # Deep dark cinematic sub-bass + rhythmic pulse + fifth drone
        pulse = np.exp(-2.8 * (t % 0.625))
        wave_mono = (
            0.34 * np.sin(2.0 * np.pi * 55.0 * t) * (0.45 + 0.55 * pulse)
            + 0.18 * np.sin(2.0 * np.pi * 82.41 * t)
            + 0.12 * np.sin(2.0 * np.pi * 110.0 * t) * pulse
        )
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

    def create_scene_video(self, image_path: str, audio_path: str = None, text: str = None, duration: float = None) -> str:
        filename = f"scene_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        
        try:
            # Simple combination of image and optional audio using ffmpeg-python
            input_image = ffmpeg.input(image_path, loop=1)
            
            vf_filters = ['scale=1080:1920:flags=lanczos', 'format=yuv420p']
            if text and text.strip():
                try:
                    ass_dir = os.path.join(settings.ASSETS_DIR, "subtitles")
                    os.makedirs(ass_dir, exist_ok=True)
                    ass_path = os.path.join(ass_dir, f"sub_{uuid.uuid4().hex[:8]}.ass")
                    scene_dur = float(duration) if duration and float(duration) > 0 else 5.0
                    from app.services.kinetic_subtitle_service import KineticSubtitleService
                    KineticSubtitleService.generate_kinetic_ass(text, scene_dur, ass_path)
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
    ) -> str:
        """Scale/encode a generated video clip with optional narration, background music, and subtitles."""
        filename = f"muxed_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        target_w, target_h = target_size
        scene_dur = float(duration) if duration and float(duration) > 0 else 5.0

        # For voice-free quote reels longer than a 5s Wan clip, smooth slow-mo avoids visible loop cuts.
        slow_mo_filter = []
        if caption_style == "quote_minimal" and not audio_path and duration and 5.1 <= scene_dur <= 8.5:
            src_dur = probe_media_duration(video_path)
            if 2.0 <= src_dur < scene_dur:
                pts_mult = min(1.65, (scene_dur + 0.15) / src_dur)
                slow_mo_filter.append(f"setpts={pts_mult:.3f}*PTS")

        # Loop video if audio/target exceeds clip duration, then trim cleanly to target duration
        input_video = ffmpeg.input(video_path, stream_loop=-1) if (duration and float(duration) > 0) else ffmpeg.input(video_path)

        vf_filters = slow_mo_filter + [
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos",
            f"crop={target_w}:{target_h}",
            "setsar=1",
            "format=yuv420p",
        ]
        if (text and text.strip()) or (caption_style == "quote_minimal" and brand_handle and brand_handle.strip()):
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
                    KineticSubtitleService.generate_kinetic_ass(text or "", scene_dur, ass_path)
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
        has_music = bool(background_music_path and os.path.exists(background_music_path))
        try:
            if audio_path and has_music:
                input_voice = ffmpeg.input(audio_path)
                input_bgm = ffmpeg.input(background_music_path, stream_loop=-1)
                voice_a = input_voice.audio.filter("volume", 1.5)
                if duration and float(duration) > 0:
                    voice_a = voice_a.filter("apad")
                bgm_a = input_bgm.audio.filter("volume", float(music_volume))
                mixed_a = ffmpeg.filter([voice_a, bgm_a], "amix", inputs=2, duration="first", dropout_transition=0)
                kwargs.update({"acodec": "aac", "ar": "44100", "ac": 2})
                stream = ffmpeg.output(input_video.video, mixed_a, filepath, **kwargs)
            elif audio_path:
                input_audio = ffmpeg.input(audio_path)
                kwargs.update({"acodec": "aac", "ar": "44100", "ac": 2, "af": "volume=1.5"})
                stream = ffmpeg.output(input_video.video, input_audio.audio, filepath, **kwargs)
            elif has_music:
                input_bgm = ffmpeg.input(background_music_path, stream_loop=-1)
                fade_out_start = max(0.2, scene_dur - 0.6)
                kwargs.update({
                    "acodec": "aac",
                    "ar": "44100",
                    "ac": 2,
                    "af": f"volume=0.85,afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_start:.2f}:d=0.6",
                })
                stream = ffmpeg.output(input_video.video, input_bgm.audio, filepath, **kwargs)
            else:
                stream = ffmpeg.output(input_video.video, filepath, **kwargs)
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode("utf8") if e.stderr else str(e)
            raise RuntimeError(f"FFmpeg audio mux error: {err_msg}") from e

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

