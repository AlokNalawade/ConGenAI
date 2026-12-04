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
    ) -> str:
        """Scale/encode a generated video clip with optional narration audio and kinetic subtitles."""
        filename = f"muxed_{uuid.uuid4()}.mp4"
        filepath = os.path.join(self.output_dir, filename)
        target_w, target_h = target_size
        # Never loop a short generated clip to fill narration: repetition is visibly
        # distracting. If the requested duration is longer, hold the final frame
        # instead; a later editorial pass can replace this hold with generated B-roll.
        input_video = ffmpeg.input(video_path)

        vf_filters = []
        if duration and float(duration) > 0:
            vf_filters.append(f"tpad=stop_mode=clone:stop_duration={float(duration):.3f}")
        vf_filters.extend([
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase:flags=lanczos",
            f"crop={target_w}:{target_h}",
            "setsar=1",
            "format=yuv420p",
        ])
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
        try:
            if audio_path:
                input_audio = ffmpeg.input(audio_path)
                kwargs.update({"acodec": "aac", "ar": "44100", "ac": 2, "af": "volume=1.5"})
                stream = ffmpeg.output(input_video.video, input_audio.audio, filepath, **kwargs)
            else:
                stream = ffmpeg.output(input_video.video, filepath, **kwargs)
            ffmpeg.run(stream, cmd=self.ffmpeg_cmd, overwrite_output=True, capture_stdout=True, capture_stderr=True)
            return filepath
        except ffmpeg.Error as e:
            err_msg = e.stderr.decode("utf8") if e.stderr else str(e)
            raise RuntimeError(f"FFmpeg audio mux error: {err_msg}") from e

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

