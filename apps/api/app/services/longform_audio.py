"""Phase 4: Long-form audio production (separate narration & dialogue tracks, SFX triggers, music, and ducked mix)."""

import os
import subprocess
import uuid
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.audio_design_service import render_scene_sfx
from app.services.longform_director import LongformScreenplay
from app.services.longform_shot_planner import LongformShot, LongformShotPlan
from app.services.tts_service import TTSService
from app.services.video_service import probe_media_duration, resolve_background_music, resolve_ffmpeg_exe


class AudioTrackSegment(BaseModel):
    segment_id: str
    track_type: Literal["narration", "dialogue", "music", "sfx"]
    scene_number: int
    shot_id: Optional[str] = None
    speaker: Optional[str] = None
    voice_profile: Optional[str] = None
    text: str = ""
    prompt: str = ""
    audio_path: Optional[str] = None
    start_time_s: float = 0.0
    actual_duration_s: float = 0.0
    volume: float = 1.0


class LongformAudioPlan(BaseModel):
    narration_segments: List[AudioTrackSegment] = Field(default_factory=list)
    dialogue_segments: List[AudioTrackSegment] = Field(default_factory=list)
    music_segments: List[AudioTrackSegment] = Field(default_factory=list)
    sfx_segments: List[AudioTrackSegment] = Field(default_factory=list)
    mixed_audio_path: Optional[str] = None
    total_audio_duration_s: float = 0.0


class LongformAudioProducer:
    """Produces independent narration, dialogue, music, and SFX tracks and adjusts shot timing."""

    def __init__(self, narrator_voice: str = "af_heart"):
        self.narrator_voice = narrator_voice
        self.tts = TTSService()

    @staticmethod
    def _build_voice_map(screenplay: LongformScreenplay) -> Dict[str, str]:
        return {c.name.lower(): c.voice_profile for c in screenplay.characters}

    async def produce_audio(
        self,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
        output_dir: Optional[str] = None,
    ) -> LongformAudioPlan:
        out_dir = output_dir or os.path.join(settings.ASSETS_DIR, "audio", f"lf_{shot_plan.project_id}")
        os.makedirs(out_dir, exist_ok=True)
        voice_map = self._build_voice_map(screenplay)

        narration_segs: List[AudioTrackSegment] = []
        dialogue_segs: List[AudioTrackSegment] = []
        music_segs: List[AudioTrackSegment] = []
        sfx_segs: List[AudioTrackSegment] = []

        shots_by_scene: Dict[int, List[LongformShot]] = {}
        for sh in shot_plan.shots:
            shots_by_scene.setdefault(sh.scene_number, []).append(sh)

        cursor_s = 0.0
        for sc in sorted(screenplay.scenes, key=lambda s: s.scene_number):
            sc_start_s = cursor_s
            sc_shots = shots_by_scene.get(sc.scene_number, [])
            speech_cursor = sc_start_s

            # 1. Narration track (independent of dialogue)
            if sc.narration.strip():
                narr_path = await self.tts.generate_voice(
                    text=sc.narration.strip(),
                    voice=self.narrator_voice,
                    emotion="calm",
                )
                narr_dur = max(0.5, probe_media_duration(narr_path) or 2.0)
                narration_segs.append(
                    AudioTrackSegment(
                        segment_id=f"narr_s{sc.scene_number:02d}",
                        track_type="narration",
                        scene_number=sc.scene_number,
                        speaker="Narrator",
                        voice_profile=self.narrator_voice,
                        text=sc.narration.strip(),
                        audio_path=narr_path,
                        start_time_s=round(speech_cursor, 3),
                        actual_duration_s=round(narr_dur, 3),
                        volume=1.0,
                    )
                )
                speech_cursor += narr_dur + 0.3

            # 2. Dialogue track with per-character consistent voice profiles
            for d_idx, dl in enumerate(sc.dialogue):
                char_voice = voice_map.get(dl.speaker.lower(), "am_michael")
                dl_path = await self.tts.generate_voice(
                    text=dl.line.strip(),
                    voice=char_voice,
                    emotion=dl.emotion or "auto",
                    pause_after_ms=int(round(dl.pause_after_s * 1000)),
                )
                dl_dur = max(0.4, probe_media_duration(dl_path) or 1.5)
                dialogue_segs.append(
                    AudioTrackSegment(
                        segment_id=f"dial_s{sc.scene_number:02d}_{d_idx + 1:02d}",
                        track_type="dialogue",
                        scene_number=sc.scene_number,
                        speaker=dl.speaker,
                        voice_profile=char_voice,
                        text=dl.line.strip(),
                        audio_path=dl_path,
                        start_time_s=round(speech_cursor, 3),
                        actual_duration_s=round(dl_dur, 3),
                        volume=1.05,
                    )
                )
                speech_cursor += dl_dur + float(dl.pause_after_s)

            # 3. Adjust shot durations in this scene to fit actual generated speech duration
            actual_spoken_dur = max(0.0, speech_cursor - sc_start_s)
            planned_shot_sum = sum(float(sh.target_duration_s) for sh in sc_shots) or 1.0
            effective_scene_dur = max(planned_shot_sum, actual_spoken_dur)
            scale_factor = effective_scene_dur / planned_shot_sum

            shot_cursor = sc_start_s
            for sh in sc_shots:
                adj_dur = round(max(1.5, float(sh.target_duration_s) * scale_factor), 2)
                sh.actual_duration_s = adj_dur
                if sh.sfx_prompt:
                    sfx_path = render_scene_sfx(
                        sound_effect=sh.sfx_prompt,
                        visual_prompt=sh.visual_prompt,
                        duration=min(adj_dur, 3.0),
                        seed=sh.scene_number * 100 + sh.shot_index,
                    )
                    if sfx_path and os.path.isfile(sfx_path):
                        sfx_dur = max(0.3, probe_media_duration(sfx_path) or 1.0)
                        sfx_segs.append(
                            AudioTrackSegment(
                                segment_id=f"sfx_{sh.shot_id}",
                                track_type="sfx",
                                scene_number=sc.scene_number,
                                shot_id=sh.shot_id,
                                prompt=sh.sfx_prompt,
                                audio_path=sfx_path,
                                start_time_s=round(shot_cursor + float(sh.sfx_trigger_offset_s), 3),
                                actual_duration_s=round(sfx_dur, 3),
                                volume=0.35,
                            )
                        )
                shot_cursor += adj_dur

            # 4. Scene-specific music track
            scene_total_dur = max(effective_scene_dur, shot_cursor - sc_start_s)
            music_prompt = f"{sc.music_mood}, {sc.story_beat} underscore for {sc.location}"
            bgm_path = resolve_background_music(
                preferred_track=sc.music_mood,
                duration=scene_total_dur,
                generate_fallback_pulse=True,
            )
            if bgm_path and os.path.isfile(bgm_path):
                music_segs.append(
                    AudioTrackSegment(
                        segment_id=f"mus_s{sc.scene_number:02d}",
                        track_type="music",
                        scene_number=sc.scene_number,
                        prompt=music_prompt,
                        audio_path=bgm_path,
                        start_time_s=round(sc_start_s, 3),
                        actual_duration_s=round(scene_total_dur, 3),
                        volume=0.22,
                    )
                )

            cursor_s = sc_start_s + scene_total_dur

        plan = LongformAudioPlan(
            narration_segments=narration_segs,
            dialogue_segments=dialogue_segs,
            music_segments=music_segs,
            sfx_segments=sfx_segs,
            total_audio_duration_s=round(cursor_s, 3),
        )
        plan.mixed_audio_path = self.mix_tracks(plan, out_dir)
        return plan

    @staticmethod
    def mix_tracks(plan: LongformAudioPlan, output_dir: str) -> Optional[str]:
        """Mix narration, dialogue, SFX, and music with automatic sidechain ducking on music."""
        speech_segs = [s for s in (plan.narration_segments + plan.dialogue_segments) if s.audio_path and os.path.isfile(s.audio_path)]
        sfx_segs = [s for s in plan.sfx_segments if s.audio_path and os.path.isfile(s.audio_path)]
        music_segs = [s for s in plan.music_segments if s.audio_path and os.path.isfile(s.audio_path)]

        if not speech_segs and not sfx_segs and not music_segs:
            return None

        ffmpeg_cmd = resolve_ffmpeg_exe()
        os.makedirs(output_dir, exist_ok=True)
        out_wav = os.path.join(output_dir, f"longform_mix_{uuid.uuid4().hex[:8]}.wav")

        all_inputs: List[str] = []
        filter_parts: List[str] = []

        def _add_delayed_bus(segs: List[AudioTrackSegment], bus_name: str, gain: float) -> Optional[str]:
            if not segs:
                return None
            labels = []
            for seg in segs:
                idx = len(all_inputs)
                all_inputs.append(seg.audio_path)  # type: ignore[arg-type]
                delay_ms = max(0, int(round(seg.start_time_s * 1000.0)))
                lbl = f"s{idx}"
                filter_parts.append(
                    f"[{idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"volume={gain * seg.volume:.3f},adelay={delay_ms}|{delay_ms}[{lbl}]"
                )
                labels.append(f"[{lbl}]")
            if len(labels) == 1:
                filter_parts.append(f"{labels[0]}acopy[{bus_name}]")
            else:
                filter_parts.append(
                    f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0[{bus_name}]"
                )
            return f"[{bus_name}]"

        speech_bus = _add_delayed_bus(speech_segs, "speech_bus", 1.0)
        sfx_bus = _add_delayed_bus(sfx_segs, "sfx_bus", 1.0)
        music_bus = _add_delayed_bus(music_segs, "music_bus", 1.0)

        mix_inputs: List[str] = []
        if speech_bus and music_bus:
            filter_parts.append("[speech_bus]asplit=2[sp_mix][sp_sc]")
            filter_parts.append(
                "[music_bus][sp_sc]sidechaincompress=threshold=0.02:ratio=6:attack=25:release=350[music_ducked]"
            )
            mix_inputs.extend(["[sp_mix]", "[music_ducked]"])
        elif speech_bus:
            mix_inputs.append(speech_bus)
        elif music_bus:
            mix_inputs.append(music_bus)

        if sfx_bus:
            mix_inputs.append(sfx_bus)

        if len(mix_inputs) == 1:
            filter_parts.append(f"{mix_inputs[0]}alimiter=limit=0.95[outa]")
        else:
            filter_parts.append(
                f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=longest:dropout_transition=0:normalize=0,"
                f"alimiter=limit=0.95[outa]"
            )

        cmd = [ffmpeg_cmd, "-y"]
        for inp in all_inputs:
            cmd.extend(["-i", inp])
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "[outa]",
            "-c:a", "pcm_s16le",
            "-ar", "44100",
            out_wav,
        ])
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
        return out_wav
