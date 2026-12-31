"""Phase 4: Long-form audio cue sheet, shot-synchronized narration/dialogue, ComfyUI music, SFX, and ducked mix."""

import os
import subprocess
import uuid
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.core.config import settings
from app.services.audio_design_service import render_scene_sfx
from app.services.comfyui_service import ComfyUIService
from app.services.longform_director import LongformScreenplay
from app.services.longform_shot_planner import LongformShot, LongformShotPlan
from app.services.tts_service import TTSService
from app.services.video_service import probe_media_duration, resolve_background_music, resolve_ffmpeg_exe


class AudioCueItem(BaseModel):
    cue_id: str
    track_type: Literal["narration", "dialogue", "music", "sfx"]
    scene_number: int
    shot_id: Optional[str] = None
    speaker: Optional[str] = None
    voice_profile: Optional[str] = None
    emotion: str = "neutral"
    text: str = ""
    prompt: str = ""
    start_s: float = 0.0
    end_s: float = 0.0
    pause_after_s: float = 0.0


class AudioTrackSegment(BaseModel):
    segment_id: str
    track_type: Literal["narration", "dialogue", "music", "sfx"]
    scene_number: int
    shot_id: Optional[str] = None
    speaker: Optional[str] = None
    voice_profile: Optional[str] = None
    emotion: str = "neutral"
    text: str = ""
    prompt: str = ""
    audio_path: Optional[str] = None
    start_time_s: float = 0.0
    actual_duration_s: float = 0.0
    volume: float = 1.0


class LongformAudioPlan(BaseModel):
    cue_sheet: List[AudioCueItem] = Field(default_factory=list)
    narration_segments: List[AudioTrackSegment] = Field(default_factory=list)
    dialogue_segments: List[AudioTrackSegment] = Field(default_factory=list)
    music_segments: List[AudioTrackSegment] = Field(default_factory=list)
    sfx_segments: List[AudioTrackSegment] = Field(default_factory=list)
    mixed_audio_path: Optional[str] = None
    total_audio_duration_s: float = 0.0


class LongformAudioProducer:
    """Produces shot-synchronized narration, dialogue, music, and SFX tracks from an audio cue sheet."""

    def __init__(self, narrator_voice: str = "af_heart", comfyui_path: Optional[str] = None):
        self.narrator_voice = narrator_voice
        self.comfyui_path = comfyui_path or getattr(settings, "COMFYUI_HOST", "http://127.0.0.1:8188")
        self.tts = TTSService()

    @staticmethod
    def _build_voice_map(screenplay: LongformScreenplay) -> Dict[str, str]:
        return {c.name.lower(): c.voice_profile for c in screenplay.characters}

    async def _generate_scene_music(self, prompt: str, duration: float, seed: int) -> Optional[str]:
        """Try ComfyUI music generation with constructed prompt first; fall back to local library/pulse."""
        try:
            comfy = ComfyUIService(timeout_seconds=180.0)
            res = await comfy.generate_music(
                prompt=prompt,
                duration=min(30.0, max(4.0, float(duration))),
                seed=seed,
                comfyui_path=self.comfyui_path,
                free_after=False,
            )
            path = (res or {}).get("path")
            if path and os.path.isfile(path):
                return path
        except Exception:
            pass
        return resolve_background_music(
            preferred_track=prompt,
            duration=duration,
            generate_fallback_pulse=True,
        )

    async def produce_audio(
        self,
        screenplay: LongformScreenplay,
        shot_plan: LongformShotPlan,
        output_dir: Optional[str] = None,
    ) -> LongformAudioPlan:
        out_dir = output_dir or os.path.join(settings.ASSETS_DIR, "audio", f"lf_{shot_plan.project_id}")
        os.makedirs(out_dir, exist_ok=True)
        voice_map = self._build_voice_map(screenplay)

        cue_sheet: List[AudioCueItem] = []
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
            shot_cursor = sc_start_s

            # Interleave narration & dialogue per shot using shot.narration_segment and shot.dialogue_indices
            for sh in sc_shots:
                sh_start = shot_cursor
                speech_cursor = sh_start

                if sh.narration_segment.strip():
                    narr_path = await self.tts.generate_voice(
                        text=sh.narration_segment.strip(),
                        voice=self.narrator_voice,
                        emotion="calm",
                    )
                    narr_dur = max(0.4, probe_media_duration(narr_path) or 1.5)
                    seg_id = f"narr_{sh.shot_id}"
                    narration_segs.append(
                        AudioTrackSegment(
                            segment_id=seg_id,
                            track_type="narration",
                            scene_number=sc.scene_number,
                            shot_id=sh.shot_id,
                            speaker="Narrator",
                            voice_profile=self.narrator_voice,
                            emotion="calm",
                            text=sh.narration_segment.strip(),
                            audio_path=narr_path,
                            start_time_s=round(speech_cursor, 3),
                            actual_duration_s=round(narr_dur, 3),
                            volume=1.0,
                        )
                    )
                    cue_sheet.append(
                        AudioCueItem(
                            cue_id=seg_id,
                            track_type="narration",
                            scene_number=sc.scene_number,
                            shot_id=sh.shot_id,
                            speaker="Narrator",
                            voice_profile=self.narrator_voice,
                            emotion="calm",
                            text=sh.narration_segment.strip(),
                            start_s=round(speech_cursor, 3),
                            end_s=round(speech_cursor + narr_dur, 3),
                            pause_after_s=0.2,
                        )
                    )
                    speech_cursor += narr_dur + 0.2

                for d_idx in sh.dialogue_indices:
                    if d_idx < 0 or d_idx >= len(sc.dialogue):
                        continue
                    dl = sc.dialogue[d_idx]
                    char_voice = voice_map.get(dl.speaker.lower(), "am_michael")
                    dl_path = await self.tts.generate_voice(
                        text=dl.line.strip(),
                        voice=char_voice,
                        emotion=dl.emotion or "auto",
                        pause_after_ms=int(round(dl.pause_after_s * 1000)),
                    )
                    dl_dur = max(0.4, probe_media_duration(dl_path) or 1.5)
                    seg_id = f"dial_{sh.shot_id}_{d_idx + 1:02d}"
                    dialogue_segs.append(
                        AudioTrackSegment(
                            segment_id=seg_id,
                            track_type="dialogue",
                            scene_number=sc.scene_number,
                            shot_id=sh.shot_id,
                            speaker=dl.speaker,
                            voice_profile=char_voice,
                            emotion=dl.emotion or "neutral",
                            text=dl.line.strip(),
                            audio_path=dl_path,
                            start_time_s=round(speech_cursor, 3),
                            actual_duration_s=round(dl_dur, 3),
                            volume=1.05,
                        )
                    )
                    cue_sheet.append(
                        AudioCueItem(
                            cue_id=seg_id,
                            track_type="dialogue",
                            scene_number=sc.scene_number,
                            shot_id=sh.shot_id,
                            speaker=dl.speaker,
                            voice_profile=char_voice,
                            emotion=dl.emotion or "neutral",
                            text=dl.line.strip(),
                            start_s=round(speech_cursor, 3),
                            end_s=round(speech_cursor + dl_dur, 3),
                            pause_after_s=float(dl.pause_after_s),
                        )
                    )
                    speech_cursor += dl_dur + float(dl.pause_after_s)

                # Fit shot duration to actual spoken audio in this shot
                spoken_dur = max(0.0, speech_cursor - sh_start)
                sh_dur = round(max(float(sh.target_duration_s), spoken_dur), 2)
                sh.actual_duration_s = sh_dur

                if sh.sfx_prompt:
                    sfx_path = render_scene_sfx(
                        sound_effect=sh.sfx_prompt,
                        visual_prompt=sh.visual_prompt,
                        duration=min(sh_dur, 3.0),
                        seed=sh.scene_number * 100 + sh.shot_index,
                    )
                    if sfx_path and os.path.isfile(sfx_path):
                        sfx_dur = max(0.3, probe_media_duration(sfx_path) or 1.0)
                        sfx_start = round(sh_start + float(sh.sfx_trigger_offset_s), 3)
                        seg_id = f"sfx_{sh.shot_id}"
                        sfx_segs.append(
                            AudioTrackSegment(
                                segment_id=seg_id,
                                track_type="sfx",
                                scene_number=sc.scene_number,
                                shot_id=sh.shot_id,
                                prompt=sh.sfx_prompt,
                                audio_path=sfx_path,
                                start_time_s=sfx_start,
                                actual_duration_s=round(sfx_dur, 3),
                                volume=0.35,
                            )
                        )
                        cue_sheet.append(
                            AudioCueItem(
                                cue_id=seg_id,
                                track_type="sfx",
                                scene_number=sc.scene_number,
                                shot_id=sh.shot_id,
                                prompt=sh.sfx_prompt,
                                start_s=sfx_start,
                                end_s=round(sfx_start + sfx_dur, 3),
                            )
                        )

                shot_cursor += sh_dur

            # Scene-specific music generated from constructed music_prompt
            scene_total_dur = max(0.5, shot_cursor - sc_start_s)
            music_prompt = f"{sc.music_mood}, {sc.story_beat} instrumental underscore for {sc.location} ({sc.time_of_day})"
            bgm_path = await self._generate_scene_music(music_prompt, scene_total_dur, seed=sc.scene_number * 31)
            if bgm_path and os.path.isfile(bgm_path):
                seg_id = f"mus_s{sc.scene_number:02d}"
                music_segs.append(
                    AudioTrackSegment(
                        segment_id=seg_id,
                        track_type="music",
                        scene_number=sc.scene_number,
                        prompt=music_prompt,
                        audio_path=bgm_path,
                        start_time_s=round(sc_start_s, 3),
                        actual_duration_s=round(scene_total_dur, 3),
                        volume=0.22,
                    )
                )
                cue_sheet.append(
                    AudioCueItem(
                        cue_id=seg_id,
                        track_type="music",
                        scene_number=sc.scene_number,
                        prompt=music_prompt,
                        start_s=round(sc_start_s, 3),
                        end_s=round(sc_start_s + scene_total_dur, 3),
                    )
                )

            cursor_s = sc_start_s + scene_total_dur

        plan = LongformAudioPlan(
            cue_sheet=cue_sheet,
            narration_segments=narration_segs,
            dialogue_segments=dialogue_segs,
            music_segments=music_segs,
            sfx_segments=sfx_segs,
            total_audio_duration_s=round(cursor_s, 3),
        )
        self._split_oversized_shots(shot_plan, plan, max_clip_s=6.0)
        plan.mixed_audio_path = self.mix_tracks(plan, out_dir)
        return plan

    @staticmethod
    def _split_oversized_shots(
        shot_plan: LongformShotPlan,
        audio_plan: Optional[LongformAudioPlan] = None,
        max_clip_s: float = 6.0,
    ) -> None:
        """Split any shot whose audio duration exceeds max_clip_s into independently directed sub-shots without duplicating narration."""
        import math
        from app.services.longform_shot_planner import LongformShotPlanner

        new_shots: List[LongformShot] = []
        shots_by_scene: Dict[int, List[LongformShot]] = {}
        for sh in shot_plan.shots:
            shots_by_scene.setdefault(sh.scene_number, []).append(sh)

        # Map old shot_id -> list of new sub-shot IDs (in chronological order)
        id_remap: Dict[str, List[str]] = {}

        for sc_num in sorted(shots_by_scene.keys()):
            running_idx = 1
            for sh in shots_by_scene[sc_num]:
                old_id = sh.shot_id
                dur = float(sh.actual_duration_s or sh.target_duration_s)
                if dur <= max_clip_s:
                    sh.shot_index = running_idx
                    sh.shot_id = f"S{sc_num:02d}_SH{running_idx:02d}"
                    id_remap[old_id] = [sh.shot_id]
                    new_shots.append(sh)
                    running_idx += 1
                    continue

                parts = max(2, int(math.ceil(dur / max_clip_s)))
                sub_dur = round(dur / parts, 2)
                narr_words = (sh.narration_segment or "").split()
                word_chunk = max(1, math.ceil(len(narr_words) / parts)) if narr_words else 0
                orig_dials = list(sh.dialogue_indices or [])
                sub_ids: List[str] = []

                for p_idx in range(parts):
                    cam, act_verb, state_desc, _ = LongformShotPlanner.SHOT_GRAMMAR[(running_idx + p_idx) % len(LongformShotPlanner.SHOT_GRAMMAR)]
                    sub = sh.model_copy(deep=True)
                    sub.shot_index = running_idx
                    sub.shot_id = f"S{sc_num:02d}_SH{running_idx:02d}"
                    sub_ids.append(sub.shot_id)
                    sub.target_duration_s = min(max_clip_s, sub_dur)
                    sub.actual_duration_s = sub_dur
                    sub.camera_direction = cam if p_idx > 0 else sh.camera_direction
                    # Partition narration words so sub-shots never duplicate the full narration
                    if narr_words:
                        sub.narration_segment = " ".join(
                            narr_words[p_idx * word_chunk : (p_idx + 1) * word_chunk]
                        )
                    else:
                        sub.narration_segment = ""
                    # Partition dialogue indices across sub-shots
                    sub.dialogue_indices = [
                        d_i for idx_d, d_i in enumerate(orig_dials) if (idx_d % parts) == p_idx
                    ]
                    if p_idx > 0:
                        sub.character_action = f"Continuation ({p_idx + 1}/{parts}): Subject {act_verb} — {sh.character_action}"
                        sub.character_state = f"{state_desc}; {sh.character_state}".strip("; ")
                        sub.visual_prompt = f"{cam}, {sub.character_action}, {sh.lighting}"
                        sub.sfx_prompt = ""
                    new_shots.append(sub)
                    running_idx += 1

                id_remap[old_id] = sub_ids

        shot_plan.shots = new_shots

        # Update audio_plan cue_sheet and track segments to stay synchronized with each sub-shot
        if audio_plan is not None and id_remap:
            sub_shots_by_id = {sh.shot_id: sh for sh in shot_plan.shots}
            ffmpeg_cmd = resolve_ffmpeg_exe()

            def _slice_audio(src_path: Optional[str], start_off: float, slice_dur: float, tag: str) -> str:
                if not src_path or not os.path.isfile(src_path):
                    raise RuntimeError(f"Cannot slice missing audio file for {tag}: {src_path}")
                base_dir = os.path.dirname(os.path.abspath(src_path))
                out_wav = os.path.join(base_dir, f"{os.path.splitext(os.path.basename(src_path))[0]}_{tag}.wav")
                try:
                    subprocess.run(
                        [
                            ffmpeg_cmd, "-y",
                            "-ss", f"{max(0.0, start_off):.3f}",
                            "-t", f"{max(0.1, slice_dur):.3f}",
                            "-i", src_path,
                            "-c:a", "pcm_s16le", "-ar", "44100",
                            out_wav,
                        ],
                        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                    )
                except subprocess.CalledProcessError as exc:
                    err = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else str(exc)
                    raise RuntimeError(f"Audio slicing failed for {tag} ({src_path}): {err}") from exc

                if not os.path.isfile(out_wav) or os.path.getsize(out_wav) <= 0:
                    raise RuntimeError(f"Audio slicing produced empty file for {tag}: {out_wav}")
                actual_slice_dur = probe_media_duration(out_wav)
                if actual_slice_dur <= 0 or abs(actual_slice_dur - slice_dur) > 0.35:
                    raise RuntimeError(
                        f"Sliced audio duration mismatch for {tag}: expected ~{slice_dur:.2f}s, got {actual_slice_dur:.2f}s."
                    )
                return out_wav

            # Split narration segments & cues across sub-shots
            new_narr_segs: List[AudioTrackSegment] = []
            for seg in audio_plan.narration_segments:
                mapped = id_remap.get(seg.shot_id or "", [])
                if len(mapped) <= 1:
                    if mapped:
                        seg.shot_id = mapped[0]
                    new_narr_segs.append(seg)
                    continue
                parts_n = len(mapped)
                slice_dur = round(max(0.2, seg.actual_duration_s / parts_n), 3)
                words = (seg.text or "").split()
                w_chunk = max(1, (len(words) + parts_n - 1) // parts_n) if words else 0
                for p_i, sub_id in enumerate(mapped):
                    sub_sh = sub_shots_by_id.get(sub_id)
                    sub_text = (sub_sh.narration_segment if sub_sh and sub_sh.narration_segment else " ".join(words[p_i * w_chunk : (p_i + 1) * w_chunk]))
                    sub_start = round(seg.start_time_s + p_i * slice_dur, 3)
                    sub_audio = _slice_audio(seg.audio_path, p_i * slice_dur, slice_dur, f"narr_{sub_id}")
                    new_narr_segs.append(
                        seg.model_copy(update={
                            "segment_id": f"narr_{sub_id}",
                            "shot_id": sub_id,
                            "text": sub_text,
                            "start_time_s": sub_start,
                            "actual_duration_s": slice_dur,
                            "audio_path": sub_audio,
                        })
                    )
            audio_plan.narration_segments = new_narr_segs

            # Synchronize dialogue segments across sub-shots (map by timing window or slice if a single line spans sub-shots)
            new_dial_segs: List[AudioTrackSegment] = []
            dial_remap_by_seg_id: Dict[str, List[AudioTrackSegment]] = {}
            for seg in audio_plan.dialogue_segments:
                mapped = id_remap.get(seg.shot_id or "", [])
                if len(mapped) <= 1:
                    if mapped:
                        seg.shot_id = mapped[0]
                    new_dial_segs.append(seg)
                    continue
                parts_n = len(mapped)
                sub_dur = float(sub_shots_by_id[mapped[0]].actual_duration_s or 5.0)
                # Anchor relative to the earliest speech/cue in this original shot
                shot_base_start = min(
                    [seg.start_time_s]
                    + [ns.start_time_s for ns in new_narr_segs if ns.shot_id in mapped]
                )
                rel_offset = max(0.0, seg.start_time_s - shot_base_start)
                target_sub_idx = min(parts_n - 1, int(rel_offset / max(0.5, sub_dur)))
                if seg.actual_duration_s > sub_dur + 0.35 and parts_n - target_sub_idx > 1:
                    # Long monologue spanning multiple sub-shots: slice its audio cleanly
                    span_parts = parts_n - target_sub_idx
                    d_slice = round(max(0.2, seg.actual_duration_s / span_parts), 3)
                    created: List[AudioTrackSegment] = []
                    for s_i in range(span_parts):
                        sub_id = mapped[target_sub_idx + s_i]
                        sub_audio = _slice_audio(seg.audio_path, s_i * d_slice, d_slice, f"dial_{sub_id}_{s_i + 1}")
                        sub_seg = seg.model_copy(update={
                            "segment_id": f"{seg.segment_id}_p{s_i + 1}",
                            "shot_id": sub_id,
                            "start_time_s": round(seg.start_time_s + s_i * d_slice, 3),
                            "actual_duration_s": d_slice,
                            "audio_path": sub_audio,
                        })
                        new_dial_segs.append(sub_seg)
                        created.append(sub_seg)
                    dial_remap_by_seg_id[seg.segment_id] = created
                else:
                    sub_id = mapped[target_sub_idx]
                    sub_seg = seg.model_copy(update={"shot_id": sub_id})
                    new_dial_segs.append(sub_seg)
                    dial_remap_by_seg_id[seg.segment_id] = [sub_seg]
            audio_plan.dialogue_segments = new_dial_segs

            new_cues: List[AudioCueItem] = []
            for cue in audio_plan.cue_sheet:
                mapped = id_remap.get(cue.shot_id or "", [])
                if len(mapped) <= 1:
                    if mapped:
                        cue.shot_id = mapped[0]
                    new_cues.append(cue)
                    continue
                if cue.track_type == "narration":
                    parts_n = len(mapped)
                    total_c_dur = max(0.2, cue.end_s - cue.start_s)
                    c_slice = round(total_c_dur / parts_n, 3)
                    for p_i, sub_id in enumerate(mapped):
                        sub_sh = sub_shots_by_id.get(sub_id)
                        st = round(cue.start_s + p_i * c_slice, 3)
                        new_cues.append(
                            cue.model_copy(update={
                                "cue_id": f"narr_{sub_id}",
                                "shot_id": sub_id,
                                "text": sub_sh.narration_segment if sub_sh else cue.text,
                                "start_s": st,
                                "end_s": round(st + c_slice, 3),
                            })
                        )
                elif cue.track_type == "dialogue" and cue.cue_id in dial_remap_by_seg_id:
                    for d_seg in dial_remap_by_seg_id[cue.cue_id]:
                        new_cues.append(
                            cue.model_copy(update={
                                "cue_id": d_seg.segment_id,
                                "shot_id": d_seg.shot_id,
                                "start_s": d_seg.start_time_s,
                                "end_s": round(d_seg.start_time_s + d_seg.actual_duration_s, 3),
                            })
                        )
                else:
                    cue.shot_id = mapped[0]
                    new_cues.append(cue)
            audio_plan.cue_sheet = new_cues

            for seg in audio_plan.sfx_segments:
                if seg.shot_id and seg.shot_id in id_remap:
                    seg.shot_id = id_remap[seg.shot_id][0]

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

        def _add_delayed_bus(segs: List[AudioTrackSegment], bus_name: str, gain: float, loop_to_dur: bool = False) -> Optional[str]:
            if not segs:
                return None
            labels = []
            for seg in segs:
                idx = len(all_inputs)
                all_inputs.append(seg.audio_path)  # type: ignore[arg-type]
                delay_ms = max(0, int(round(seg.start_time_s * 1000.0)))
                lbl = f"s{idx}"
                if loop_to_dur and seg.actual_duration_s > 0.5:
                    dur_s = round(float(seg.actual_duration_s), 3)
                    fade_out_st = round(max(0.1, dur_s - 0.6), 3)
                    filter_parts.append(
                        f"[{idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"aloop=loop=-1:size=2000000000,atrim=duration={dur_s},asetpts=PTS-STARTPTS,"
                        f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_st}:d=0.6,"
                        f"volume={gain * seg.volume:.3f},adelay={delay_ms}|{delay_ms}[{lbl}]"
                    )
                else:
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
        music_bus = _add_delayed_bus(music_segs, "music_bus", 1.0, loop_to_dur=True)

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
