"""Phase 6: Long-form timeline builder, subtitle generation, FFmpeg assembly, and YouTube export metadata."""

import os
import subprocess
import uuid
from typing import Dict, List, Optional
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.longform_audio import LongformAudioPlan
from app.services.longform_director import LongformScreenplay
from app.services.longform_planner import LongformConfig
from app.services.longform_shot_planner import LongformShotPlan
from app.services.video_service import VideoService, extract_video_frame, probe_media_duration, resolve_ffmpeg_exe


class ShotTooShortError(ValueError):
    """Raised when a generated shot clip is too short to fit its timeline slot without >1.45x stretching."""

    def __init__(self, shot_id: str, src_dur: float, target_dur: float, stretch: float):
        self.shot_id = shot_id
        self.src_dur = src_dur
        self.target_dur = target_dur
        self.stretch = stretch
        super().__init__(
            f"Shot {shot_id} clip is {src_dur:.2f}s, too short for {target_dur:.2f}s timeline slot "
            f"(stretch={stretch:.2f}x > 1.45x); regenerate or split shot."
        )


class TimelineEntry(BaseModel):
    shot_id: str
    scene_number: int
    start_s: float
    end_s: float
    duration_s: float
    transition: str = "cut"
    pause_after_s: float = 0.0
    video_path: str


class ChapterTimestamp(BaseModel):
    timestamp: str
    seconds: float
    title: str


class YouTubeExportPackage(BaseModel):
    video_path: str
    thumbnail_path: Optional[str] = None
    subtitle_path: Optional[str] = None
    title: str
    description: str
    chapters: List[ChapterTimestamp] = Field(default_factory=list)
    total_duration_s: float = 0.0


class LongformTimeline(BaseModel):
    entries: List[TimelineEntry] = Field(default_factory=list)
    total_duration_s: float = 0.0


class LongformRenderer:
    """Builds the timeline, generates captions, assembles the YouTube MP4, and creates metadata."""

    @staticmethod
    def _fmt_srt_time(seconds: float) -> str:
        seconds = max(0.0, float(seconds))
        hrs = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        ms = int(round((seconds - int(seconds)) * 1000)) % 1000
        return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"

    @staticmethod
    def _fmt_chapter_time(seconds: float) -> str:
        seconds = max(0, int(round(seconds)))
        hrs = seconds // 3600
        mins = (seconds % 3600) // 60
        secs = seconds % 60
        if hrs > 0:
            return f"{hrs:d}:{mins:02d}:{secs:02d}"
        return f"{mins:02d}:{secs:02d}"

    @classmethod
    def build_timeline(
        cls,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
    ) -> LongformTimeline:
        scene_trans = {sc.scene_number: sc.transition_to_next for sc in screenplay.scenes}
        entries: List[TimelineEntry] = []
        cursor = 0.0
        for idx, sh in enumerate(shot_plan.shots):
            if not sh.video_path or not os.path.isfile(sh.video_path):
                raise FileNotFoundError(f"Shot {sh.shot_id} is missing rendered video file.")
            dur = float(sh.actual_duration_s or probe_media_duration(sh.video_path) or sh.target_duration_s)
            next_sc = shot_plan.shots[idx + 1].scene_number if idx + 1 < len(shot_plan.shots) else sh.scene_number
            is_scene_end = next_sc != sh.scene_number
            trans = scene_trans.get(sh.scene_number, "cut") if is_scene_end else "cut"
            pause_s = 0.25 if is_scene_end and idx < len(shot_plan.shots) - 1 else 0.0
            entries.append(
                TimelineEntry(
                    shot_id=sh.shot_id,
                    scene_number=sh.scene_number,
                    start_s=round(cursor, 3),
                    end_s=round(cursor + dur, 3),
                    duration_s=round(dur, 3),
                    transition=trans,
                    pause_after_s=pause_s,
                    video_path=sh.video_path,
                )
            )
            cursor += dur + pause_s
        return LongformTimeline(entries=entries, total_duration_s=round(cursor, 3))

    @classmethod
    def generate_srt_subtitles(cls, audio_plan: LongformAudioPlan, out_path: str) -> str:
        """Generate synchronized SRT subtitles from narration and dialogue tracks."""
        segs = sorted(
            audio_plan.narration_segments + audio_plan.dialogue_segments,
            key=lambda s: s.start_time_s,
        )
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        blocks: List[str] = []
        for idx, seg in enumerate(segs, start=1):
            text = (seg.text or "").strip()
            if not text:
                continue
            prefix = f"{seg.speaker}: " if seg.track_type == "dialogue" and seg.speaker else ""
            st = cls._fmt_srt_time(seg.start_time_s)
            en = cls._fmt_srt_time(seg.start_time_s + max(0.4, seg.actual_duration_s))
            blocks.append(f"{idx}\n{st} --> {en}\n{prefix}{text}\n")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(blocks))
        return out_path

    @classmethod
    def build_chapters(
        cls,
        screenplay: LongformScreenplay,
        timeline: LongformTimeline,
    ) -> List[ChapterTimestamp]:
        first_by_scene: Dict[int, float] = {}
        for ent in timeline.entries:
            first_by_scene.setdefault(ent.scene_number, ent.start_s)
        chapters: List[ChapterTimestamp] = []
        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number):
            st = first_by_scene.get(sc.scene_number, 0.0)
            chapters.append(
                ChapterTimestamp(
                    timestamp=cls._fmt_chapter_time(st),
                    seconds=round(st, 2),
                    title=sc.title,
                )
            )
        return chapters

    @classmethod
    def render_final_package(
        cls,
        config: LongformConfig,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
        audio_plan: LongformAudioPlan,
    ) -> tuple[LongformTimeline, YouTubeExportPackage]:
        timeline = cls.build_timeline(screenplay, shot_plan)
        w, h = config.target_dimensions
        fps = int(config.fps)

        out_dir = os.path.join(settings.ASSETS_DIR, "longform", shot_plan.project_id)
        os.makedirs(out_dir, exist_ok=True)
        srt_path = os.path.join(out_dir, f"captions_{shot_plan.project_id}.srt")
        cls.generate_srt_subtitles(audio_plan, srt_path)

        ffmpeg_cmd = resolve_ffmpeg_exe()
        final_mp4 = os.path.join(settings.ASSETS_DIR, "videos", f"longform_{shot_plan.project_id}_{uuid.uuid4().hex[:6]}.mp4")
        os.makedirs(os.path.dirname(final_mp4), exist_ok=True)

        # Build normalized video stream across all timeline entries, reconciling actual clip duration & scene transitions
        filter_parts: List[str] = []
        v_labels: List[str] = []
        clip_durs: List[float] = []
        xfade_dur = 0.35
        cmd: List[str] = [ffmpeg_cmd, "-y"]
        for idx, ent in enumerate(timeline.entries):
            cmd.extend(["-i", ent.video_path])
            src_dur = max(0.2, probe_media_duration(ent.video_path) or ent.duration_s)
            use_xfade = idx < len(timeline.entries) - 1 and (ent.transition or "cut").lower() != "cut"
            extra_overlap = xfade_dur if use_xfade else 0.0
            target_clip_dur = round(ent.duration_s + ent.pause_after_s + extra_overlap, 3)
            clip_durs.append(target_clip_dur)
            if src_dur + 0.05 < target_clip_dur:
                pts_mult = round(target_clip_dur / src_dur, 4)
                if pts_mult > 1.45:
                    raise ShotTooShortError(ent.shot_id, src_dur, target_clip_dur, pts_mult)
                dur_filter = f",setpts={pts_mult}*PTS,trim=duration={target_clip_dur:.3f},setpts=PTS-STARTPTS"
            else:
                dur_filter = f",trim=duration={target_clip_dur:.3f},setpts=PTS-STARTPTS"
            filter_parts.append(
                f"[{idx}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps={fps},format=yuv420p"
                f"{dur_filter}[v{idx}]"
            )
            v_labels.append(f"[v{idx}]")

        if len(v_labels) == 1:
            filter_parts.append(f"{v_labels[0]}copy[vcat]")
        else:
            cur_lbl = v_labels[0]
            running_dur = clip_durs[0]
            for idx in range(1, len(v_labels)):
                prev_ent = timeline.entries[idx - 1]
                trans_name = (prev_ent.transition or "cut").lower()
                out_lbl = "vcat" if idx == len(v_labels) - 1 else f"vx{idx}"
                if trans_name != "cut":
                    xf_type = trans_name if trans_name in {"fade", "dissolve", "wipeleft", "wiperight", "slideleft"} else "fade"
                    offset_s = round(max(0.1, running_dur - xfade_dur), 3)
                    filter_parts.append(
                        f"{cur_lbl}{v_labels[idx]}xfade=transition={xf_type}:duration={xfade_dur}:offset={offset_s}[{out_lbl}]"
                    )
                    running_dur = (running_dur - xfade_dur) + clip_durs[idx]
                else:
                    filter_parts.append(f"{cur_lbl}{v_labels[idx]}concat=n=2:v=1:a=0[{out_lbl}]")
                    running_dur += clip_durs[idx]
                cur_lbl = f"[{out_lbl}]"
        if os.path.isfile(srt_path) and os.path.getsize(srt_path) > 0:
            esc_srt = os.path.abspath(srt_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
            filter_parts.append(
                f"[vcat]subtitles='{esc_srt}':force_style='FontName=Inter,FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2'[vout]"
            )
            v_map = "[vout]"
        else:
            v_map = "[vcat]"

        has_mix = bool(audio_plan.mixed_audio_path and os.path.isfile(audio_plan.mixed_audio_path))
        if has_mix:
            audio_idx = len(timeline.entries)
            cmd.extend(["-i", audio_plan.mixed_audio_path])  # type: ignore[arg-type]

        cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", v_map])
        if has_mix:
            cmd.extend(["-map", f"{audio_idx}:a", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"])
        cmd.extend([
            "-c:v", "libx264",
            "-crf", "18",
            "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-t", f"{timeline.total_duration_s:.3f}",
            final_mp4,
        ])
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)

        thumb_path = os.path.join(settings.ASSETS_DIR, "thumbnails", f"lf_thumb_{shot_plan.project_id}.jpg")
        os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
        extracted_thumb = extract_video_frame(final_mp4, thumb_path, timestamp_seconds=min(2.0, timeline.total_duration_s * 0.25))

        chapters = cls.build_chapters(screenplay, timeline)
        chapter_lines = "\n".join(f"{c.timestamp} {c.title}" for c in chapters)
        description = (
            f"{screenplay.logline}\n\n"
            f"Chapters:\n{chapter_lines}\n"
        )
        final_dur = probe_media_duration(final_mp4) or timeline.total_duration_s

        pkg = YouTubeExportPackage(
            video_path=final_mp4,
            thumbnail_path=extracted_thumb,
            subtitle_path=srt_path,
            title=screenplay.title,
            description=description,
            chapters=chapters,
            total_duration_s=round(final_dur, 2),
        )
        return timeline, pkg
