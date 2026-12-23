"""Drama Series Studio service: multi-episode Story Bible, Character/Location/Prop sheets,
ComfyUI-only reference-locked scene rendering with GPU cooldowns, and HITL editing/approvals.
"""

import asyncio
import json
import logging
import os
import re
import uuid
from typing import Any, Dict, List, Optional

from app.core.logging import log_manager
from app.services.comfyui_service import ComfyUIService
from app.services.llm_service import LLMService

logger = logging.getLogger(__name__)


_DRAMA_GPU_LOCKS: Dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


def _get_drama_gpu_lock() -> asyncio.Lock:
    """Serialize Drama Series GPU stages so multiple clicks never run concurrently on RTX 5090."""
    loop = asyncio.get_running_loop()
    lock = _DRAMA_GPU_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _DRAMA_GPU_LOCKS[loop] = lock
    return lock


def _parse_json_object(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip()
        fence = "`" * 3
        if cleaned.startswith(fence + "json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith(fence):
            cleaned = cleaned[3:]
        if cleaned.endswith(fence):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("LLM did not return a valid JSON object.")


class DramaSeriesService:
    """Orchestrates optional multi-episode Drama Series creation with full HITL checkpoints."""

    def __init__(self, model: Optional[str] = None):
        self.llm = LLMService()
        self.model = model

    async def generate_series_bible(
        self,
        premise: str,
        style_theme: str = "K-Drama",
        episode_count: int = 5,
        episode_duration: int = 45,
    ) -> Dict[str, Any]:
        """Use local Qwen LLM to build a binge-watchable multi-episode Story Bible & character cast."""
        ep_count = max(1, min(20, int(episode_count or 5)))
        ep_dur = max(15, min(180, int(episode_duration or 45)))
        system_prompt = (
            "You are an elite short-form Drama Showrunner creating binge-watchable vertical mini-series (Reels/YouTube Shorts). "
            "Given a premise, visual aesthetic/character style (e.g. K-pop, Indian, 90s retro), episode count, and episode length, "
            "design a cohesive Series Story Bible with memorable characters and tightly linked cliffhanger episodes.\n"
            "CRITICAL RULES:\n"
            "1. Create 2 to 4 recurring characters (main leads + antagonist/side character) with vivid, consistent visual appearance.\n"
            "2. For each character's 'sheet_prompt', write a clean 22-35 word portrait prompt on a plain neutral studio background "
            "(matching the exact requested style_theme, full upper body/face clearly visible, NO text labels, NO collage).\n"
            "3. Every episode MUST advance the plot and end with a sharp emotional or suspense cliffhanger feeding the next episode.\n"
            "Return ONLY JSON:\n"
            "{\n"
            '  "title": "Series Title",\n'
            '  "logline": "One gripping hook sentence",\n'
            '  "tone": "Visual & emotional tone",\n'
            '  "characters": [\n'
            "    {\n"
            '      "name": "Character Name",\n'
            '      "role": "main|villain|side",\n'
            '      "appearance": "Age, hair, clothing, signature accessory",\n'
            '      "voice_profile": "male_calm|male_deep|female_warm|female_crisp",\n'
            '      "sheet_prompt": "Neutral background studio portrait prompt matching style_theme"\n'
            "    }\n"
            "  ],\n"
            '  "episodes_outline": [\n'
            "    {\n"
            '      "episode_number": 1,\n'
            '      "title": "Episode Title",\n'
            '      "hook": "Opening 3-second hook",\n'
            '      "synopsis": "2-3 sentence dramatic beat summary with key dialogue conflict",\n'
            '      "cliffhanger": "Final twist or cliffhanger"\n'
            "    }\n"
            "  ]\n"
            "}"
        )
        user_prompt = json.dumps(
            {
                "premise": premise,
                "style_theme": style_theme,
                "episode_count": ep_count,
                "episode_duration_seconds": ep_dur,
            },
            ensure_ascii=False,
            indent=2,
        )
        await log_manager.broadcast(
            f"🎬 [DramaSeries] Generating {ep_count}-episode Story Bible ({style_theme})...",
            agent="DramaDirector",
        )
        raw = await self.llm.generate(system_prompt, user_prompt, model=self.model, json_mode=True)
        parsed = _parse_json_object(raw)

        chars = []
        for c in (parsed.get("characters") or [])[:6]:
            if not isinstance(c, dict) or not str(c.get("name") or "").strip():
                continue
            chars.append({
                "id": uuid.uuid4().hex[:8],
                "name": str(c.get("name")).strip(),
                "role": str(c.get("role") or "main").strip().lower(),
                "appearance": str(c.get("appearance") or "").strip(),
                "voice_profile": str(c.get("voice_profile") or "female_warm").strip(),
                "sheet_prompt": str(c.get("sheet_prompt") or f"{style_theme} portrait of {c.get('name')}, {c.get('appearance')}, plain neutral studio background, sharp focus").strip(),
                "image_path": "",
                "approved": False,
            })

        outlines = []
        raw_eps = parsed.get("episodes_outline") or []
        for idx in range(ep_count):
            ep_obj = raw_eps[idx] if idx < len(raw_eps) and isinstance(raw_eps[idx], dict) else {}
            outlines.append({
                "episode_number": idx + 1,
                "title": str(ep_obj.get("title") or f"Episode {idx + 1}").strip(),
                "hook": str(ep_obj.get("hook") or "").strip(),
                "synopsis": str(ep_obj.get("synopsis") or premise).strip(),
                "cliffhanger": str(ep_obj.get("cliffhanger") or "").strip(),
            })

        return {
            "title": str(parsed.get("title") or premise[:60]).strip(),
            "logline": str(parsed.get("logline") or premise).strip(),
            "tone": str(parsed.get("tone") or style_theme).strip(),
            "characters": chars,
            "seasons": [{"season_number": 1, "title": "Season 1", "arc": str(parsed.get("logline") or premise).strip()}],
            "episodes_outline": outlines,
        }

    async def generate_next_season_outline(
        self,
        series_title: str,
        premise: str,
        style_theme: str,
        story_bible: Dict[str, Any],
        next_season_number: int,
        episode_count: int = 4,
        episode_duration: int = 45,
        season_premise: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate Season N arc and episode outlines continuing from the prior season."""
        ep_count = max(1, min(20, int(episode_count or 4)))
        chars = [
            {"name": c.get("name"), "role": c.get("role"), "appearance": c.get("appearance")}
            for c in (story_bible.get("characters") or [])
        ]
        prev_outlines = (story_bible.get("episodes_outline") or [])[-3:]
        system_prompt = (
            "You are an elite short-form Drama Showrunner writing the next Season of a hit binge-watchable series. "
            "Continue seamlessly from the previous season's finale/cliffhanger using the existing characters while escalating stakes.\n"
            "Return ONLY JSON:\n"
            "{\n"
            '  "season_title": "Season Title",\n'
            '  "season_arc": "1-2 sentence Season arc",\n'
            '  "episodes_outline": [\n'
            "    {\n"
            '      "episode_number": 1,\n'
            '      "title": "Episode Title",\n'
            '      "hook": "Opening 3-second hook",\n'
            '      "synopsis": "2-3 sentence dramatic beat summary",\n'
            '      "cliffhanger": "Final twist or cliffhanger"\n'
            "    }\n"
            "  ]\n"
            "}"
        )
        user_prompt = json.dumps(
            {
                "series_title": series_title,
                "original_premise": premise,
                "style_theme": style_theme,
                "next_season_number": next_season_number,
                "season_premise_hint": season_premise or "",
                "episode_count": ep_count,
                "episode_duration_seconds": episode_duration,
                "existing_characters": chars,
                "previous_season_ending_episodes": prev_outlines,
            },
            ensure_ascii=False,
            indent=2,
        )
        await log_manager.broadcast(
            f"🎬 [DramaSeries] Generating Season {next_season_number} ({ep_count} episodes)...",
            agent="DramaDirector",
        )
        raw = await self.llm.generate(system_prompt, user_prompt, model=self.model, json_mode=True)
        parsed = _parse_json_object(raw)

        outlines = []
        raw_eps = parsed.get("episodes_outline") or []
        for idx in range(ep_count):
            ep_obj = raw_eps[idx] if idx < len(raw_eps) and isinstance(raw_eps[idx], dict) else {}
            outlines.append({
                "season_number": next_season_number,
                "episode_number": idx + 1,
                "title": str(ep_obj.get("title") or f"S{next_season_number} Episode {idx + 1}").strip(),
                "hook": str(ep_obj.get("hook") or "").strip(),
                "synopsis": str(ep_obj.get("synopsis") or season_premise or premise).strip(),
                "cliffhanger": str(ep_obj.get("cliffhanger") or "").strip(),
            })

        return {
            "season_number": next_season_number,
            "title": str(parsed.get("season_title") or f"Season {next_season_number}").strip(),
            "arc": str(parsed.get("season_arc") or season_premise or premise).strip(),
            "episodes_outline": outlines,
        }

    async def generate_character_sheets(
        self,
        story_bible: Dict[str, Any],
        comfyui_path: Optional[str] = None,
        character_index: Optional[int] = None,
        cooldown_seconds: int = 0,
    ) -> Dict[str, Any]:
        """Generate or recreate ComfyUI portrait reference sheets for series characters (strictly serialized)."""
        async with _get_drama_gpu_lock():
            return await self._generate_character_sheets_locked(
                story_bible,
                comfyui_path=comfyui_path,
                character_index=character_index,
                cooldown_seconds=cooldown_seconds,
            )

    async def _generate_character_sheets_locked(
        self,
        story_bible: Dict[str, Any],
        comfyui_path: Optional[str] = None,
        character_index: Optional[int] = None,
        cooldown_seconds: int = 0,
    ) -> Dict[str, Any]:
        chars = list(story_bible.get("characters") or [])
        indices = [character_index] if character_index is not None else list(range(len(chars)))
        comfy = ComfyUIService(timeout_seconds=600.0)
        neg = "text, watermark, label, split-screen, collage, extra limbs, distorted face, blurry, dark silhouette"

        for pos, idx in enumerate(indices):
            if idx < 0 or idx >= len(chars):
                continue
            ch = dict(chars[idx])
            prompt = str(ch.get("sheet_prompt") or ch.get("appearance") or ch.get("name") or "character portrait").strip()
            seed = 1000 + idx * 137 + int(uuid.uuid4().int % 997)
            await log_manager.broadcast(
                f"🎨 [DramaSeries] Generating character sheet for {ch.get('name')}...",
                agent="ImageAgent",
            )
            res = await comfy.generate_image(
                prompt=f"{prompt}, clean studio lighting, neutral plain background, single character portrait",
                negative_prompt=neg,
                width=768,
                height=1024,
                seed=seed,
                comfyui_path=comfyui_path,
                free_after=(pos == len(indices) - 1),
            )
            ch["image_path"] = res["path"]
            ch["approved"] = False
            chars[idx] = ch
            if pos < len(indices) - 1 and cooldown_seconds > 0 and not os.getenv("TESTING"):
                await asyncio.sleep(min(10, cooldown_seconds))

        updated = dict(story_bible)
        updated["characters"] = chars
        return updated

    async def generate_episode_plan(
        self,
        series_title: str,
        style_theme: str,
        episode_duration: int,
        story_bible: Dict[str, Any],
        episode_number: int,
        episode_title: str,
        episode_synopsis: str,
        episode_cliffhanger: str = "",
    ) -> Dict[str, Any]:
        """Run Director + Scene planning for a single episode, producing scenes, dialogues, locations, and props."""
        clip_count = max(4, min(32, round(max(20, int(episode_duration or 45)) / 5.5)))
        char_summary = [
            {"name": c.get("name"), "role": c.get("role"), "appearance": c.get("appearance")}
            for c in (story_bible.get("characters") or [])
        ]
        from app.services.studio_rules_service import get_studio_rules
        studio_rules = get_studio_rules()
        custom_rule_lines = []
        if studio_rules.get("visual_style_directive"):
            custom_rule_lines.append(f"GLOBAL VISUAL STYLE DIRECTIVE: {studio_rules['visual_style_directive']}")
        if studio_rules.get("dialogue_tone_directive"):
            custom_rule_lines.append(f"GLOBAL DIALOGUE TONE DIRECTIVE: {studio_rules['dialogue_tone_directive']}")
        custom_rules_block = ("\n" + "\n".join(custom_rule_lines) + "\n") if custom_rule_lines else ""
        system_prompt = (
            "You are the Director & Scene Architect for a dramatic short-form series episode rendered in ComfyUI MiniMax H3. "
            "Break the episode into consecutive 5-6 second shots with crisp spoken dialogues, clear visual action, "
            "and dedicated Location & Prop reference sheet prompts so every shot keeps visual consistency.\n"
            "MINIMAX H3 PROMPT FORMULA FOR EVERY SCENE'S 'visual_prompt':\n"
            "[Shot size (Medium shot / Close-up / Cowboy shot / Low-angle hero shot / Tracking shot / Wide shot)], [35mm, 50mm, or 85mm lens], [ONE camera move (slow dolly-in / tracking shot / slow pan / tilt up / subtle handheld / static)]. "
            "[Visual subject description — NEVER write character proper names like Jae-Min or Sora, describe hair/outfit/props visually] [ONE physical action + EXPLICIT EYELINE/FACING]. [Environment]. [1 Lighting cue]. [1 Weather/atmosphere cue]. "
            "Photorealistic, shot on ARRI Alexa, 24fps, 180-degree shutter, natural skin texture with sweat and dust, subtle film grain. Keep crowds in wide shots only; NO on-screen text.\n"
            "EYELINE & BLOCKING RULES (CRITICAL — prevents characters looking/pointing at empty space):\n"
            "- Every scene with a speaking character MUST specify exact gaze/facing: for solo shots use 'facing slightly off-camera left/right, eyes locked intensely on the unseen listener' (or 'looking directly into the lens'); for two-shots use 'facing each other, locked in tense eye contact'.\n"
            "- In shot-reverse-shot dialogue across consecutive scenes, alternate eyelines (Scene N looks frame-right, Scene N+1 looks frame-left).\n"
            "- NEVER write vague pointing gestures ('points', 'gestures vaguely'). Keep hands on a prop, coat lapel, sword hilt, or reaching directly toward the other character in frame.\n"
            "HIGH-STAKES DRAMATIC DIALOGUE & SILENCE RULES:\n"
            "- Only give a scene a 'dialogue_line' (4-12 words) when spoken words sharpen conflict, subtext, an ultimatum, a secret, or a confession.\n"
            "- Use 'dialogue_line': \"\" (empty string) for silent reaction, glance, reveal, or physical tension beats where silence/expression is stronger than talking.\n"
            "- STRICTLY FORBIDDEN: casual small talk, greetings, or filler ('Hey', 'How are you?', 'Wait, what?', 'Let\\'s go', 'Are you okay?').\n"
            "- BAD (casual): 'Hey, why did you come here tonight?' -> GOOD: 'You burned the ledger, and you still expect mercy?'\n"
            "- BAD (casual): 'I didn\\'t mean to do that.' -> GOOD: 'Say one more word, and the whole city learns your name.'\n"
            f"{custom_rules_block}"
            "Return ONLY JSON:\n"
            "{\n"
            '  "locations": [{"name": "Location Name", "description": "Visual details", "prompt": "Empty atmospheric location background prompt matching style_theme, NO characters, NO text"}],\n'
            '  "props": [{"name": "Prop Name", "description": "Visual details", "prompt": "Isolated object prop on neutral background, 20 words, NO text"}],\n'
            '  "scenes": [\n'
            "    {\n"
            '      "scene_number": 1,\n'
            '      "duration": 5.5,\n'
            '      "location_name": "Location Name",\n'
            '      "props": ["Prop Name"],\n'
            '      "characters": ["Character Name"],\n'
            '      "dialogue_speaker": "Character Name or Narrator",\n'
            '      "dialogue_line": "Sharp dramatic line with conflict/subtext (6-12 words)",\n'
            '      "dialogue_emotion": "intense|tense|whisper|dramatic",\n'
            '      "action": "One concrete visible physical action with clear eyeline",\n'
            '      "camera": "Shot size, 35/50/85mm lens, one camera move",\n'
            '      "visual_prompt": "Medium close-up, 50mm lens, slow dolly-in. A silver-haired young man in a rain-soaked black coat stands facing slightly off-camera right, eyes locked intensely on the unseen listener, gripping his coat lapel on a stone rooftop. Neon-lit city skyline, warm rim light, steady monsoon rain. Photorealistic, shot on ARRI Alexa, 24fps, natural skin texture, subtle film grain."\n'
            "    }\n"
            "  ]\n"
            "}"
        )
        user_prompt = json.dumps(
            {
                "series_title": series_title,
                "style_theme": style_theme,
                "episode_number": episode_number,
                "episode_title": episode_title,
                "episode_synopsis": episode_synopsis,
                "episode_cliffhanger": episode_cliffhanger,
                "target_scene_count": clip_count,
                "target_duration_seconds": episode_duration,
                "characters": char_summary,
            },
            ensure_ascii=False,
            indent=2,
        )
        await log_manager.broadcast(
            f"🎥 [DramaDirector] Directing Episode {episode_number}: '{episode_title}' ({clip_count} scenes)...",
            agent="DirectorAgent",
        )
        raw = await self.llm.generate(system_prompt, user_prompt, model=self.model, json_mode=True)
        parsed = _parse_json_object(raw)

        locations = []
        for loc in (parsed.get("locations") or [])[:6]:
            if not isinstance(loc, dict) or not str(loc.get("name") or "").strip():
                continue
            locations.append({
                "name": str(loc.get("name")).strip(),
                "description": str(loc.get("description") or "").strip(),
                "prompt": str(loc.get("prompt") or f"{style_theme} {loc.get('name')}, {loc.get('description')}, empty location, cinematic lighting, no people").strip(),
                "image_path": "",
                "approved": False,
            })

        props = []
        for pr in (parsed.get("props") or [])[:6]:
            if not isinstance(pr, dict) or not str(pr.get("name") or "").strip():
                continue
            props.append({
                "name": str(pr.get("name")).strip(),
                "description": str(pr.get("description") or "").strip(),
                "prompt": str(pr.get("prompt") or f"{pr.get('name')}, {pr.get('description')}, isolated object on neutral background, sharp detail").strip(),
                "image_path": "",
                "approved": False,
            })

        scenes = []
        for idx, sc in enumerate(parsed.get("scenes") or [], 1):
            if not isinstance(sc, dict):
                continue
            dur = min(6.0, max(4.0, float(sc.get("duration") or 5.5)))
            scenes.append({
                "scene_number": int(sc.get("scene_number") or idx),
                "duration": dur,
                "location_name": str(sc.get("location_name") or (locations[0]["name"] if locations else "")).strip(),
                "props": [str(p).strip() for p in (sc.get("props") or []) if str(p).strip()],
                "characters": [str(c).strip() for c in (sc.get("characters") or []) if str(c).strip()],
                "dialogue_speaker": str(sc.get("dialogue_speaker") or "").strip(),
                "dialogue_line": str(sc.get("dialogue_line") or "").strip(),
                "dialogue_emotion": str(sc.get("dialogue_emotion") or "dramatic").strip().lower(),
                "action": str(sc.get("action") or "").strip(),
                "camera": str(sc.get("camera") or "medium shot").strip(),
                "visual_prompt": str(sc.get("visual_prompt") or sc.get("action") or episode_title).strip(),
                "seed": 42 + idx * 101,
                "audio_path": "",
                "video_path": "",
                "approved": False,
            })

        if not scenes:
            raise RuntimeError(f"Episode {episode_number} planning produced no scenes.")

        return {
            "locations": locations,
            "props": props,
            "script_json": {"scenes": scenes},
        }

    async def generate_episode_sheets(
        self,
        items: List[Dict[str, Any]],
        kind: str,
        comfyui_path: Optional[str] = None,
        item_index: Optional[int] = None,
        cooldown_seconds: int = 0,
    ) -> List[Dict[str, Any]]:
        """Generate or recreate Location or Prop reference sheets via ComfyUI (strictly serialized)."""
        async with _get_drama_gpu_lock():
            return await self._generate_episode_sheets_locked(
                items,
                kind=kind,
                comfyui_path=comfyui_path,
                item_index=item_index,
                cooldown_seconds=cooldown_seconds,
            )

    async def _generate_episode_sheets_locked(
        self,
        items: List[Dict[str, Any]],
        kind: str,
        comfyui_path: Optional[str] = None,
        item_index: Optional[int] = None,
        cooldown_seconds: int = 0,
    ) -> List[Dict[str, Any]]:
        updated = [dict(x) for x in items]
        indices = [item_index] if item_index is not None else list(range(len(updated)))
        comfy = ComfyUIService(timeout_seconds=600.0)
        w, h = (768, 1344) if kind == "location" else (768, 768)
        neg = "text, watermark, split-screen, collage, blurry" + (", people, person, character" if kind == "location" else "")

        for pos, idx in enumerate(indices):
            if idx < 0 or idx >= len(updated):
                continue
            item = updated[idx]
            prompt = str(item.get("prompt") or item.get("description") or item.get("name") or kind).strip()
            seed = 2000 + idx * 173 + int(uuid.uuid4().int % 997)
            await log_manager.broadcast(
                f"🖼️ [DramaSeries] Generating {kind} sheet for '{item.get('name')}'...",
                agent="ImageAgent",
            )
            res = await comfy.generate_image(
                prompt=prompt,
                negative_prompt=neg,
                width=w,
                height=h,
                seed=seed,
                comfyui_path=comfyui_path,
                free_after=(pos == len(indices) - 1),
            )
            item["image_path"] = res["path"]
            item["approved"] = False
            updated[idx] = item
            if pos < len(indices) - 1 and cooldown_seconds > 0 and not os.getenv("TESTING"):
                await asyncio.sleep(min(15, cooldown_seconds))
        return updated

    async def render_episode_scenes(
        self,
        series_cfg: Dict[str, Any],
        story_bible: Dict[str, Any],
        episode_data: Dict[str, Any],
        scene_numbers: Optional[List[int]] = None,
        on_scene_complete: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Render episode scenes via ComfyUI ONLY with reference sheets, GPU cooling pauses, and optional TTS/subtitles (strictly serialized)."""
        async with _get_drama_gpu_lock():
            return await self._render_episode_scenes_locked(
                series_cfg=series_cfg,
                story_bible=story_bible,
                episode_data=episode_data,
                scene_numbers=scene_numbers,
                on_scene_complete=on_scene_complete,
            )

    async def _render_episode_scenes_locked(
        self,
        series_cfg: Dict[str, Any],
        story_bible: Dict[str, Any],
        episode_data: Dict[str, Any],
        scene_numbers: Optional[List[int]] = None,
        on_scene_complete: Optional[Any] = None,
    ) -> Dict[str, Any]:
        from app.services.studio_rules_service import get_studio_rules
        studio_rules = get_studio_rules()
        comfy_path = (series_cfg.get("comfyui_path") or "").strip() or "http://127.0.0.1:8188"
        raw_cooldown = series_cfg.get("cooldown_seconds")
        default_cd = int(studio_rules.get("drama_scene_cooldown_seconds") or 90)
        cooldown = max(0, int(default_cd if raw_cooldown is None else raw_cooldown))
        enable_tts = bool(series_cfg.get("enable_tts", True))
        enable_subtitles = bool(series_cfg.get("enable_subtitles", True))

        comfy = ComfyUIService(timeout_seconds=600.0)
        if not await comfy.supports_video_generation(comfy_path):
            raise RuntimeError(f"Drama Series requires ComfyUI video generation (MiniMax H3 or video workflow) at '{comfy_path}'.")

        def _norm_key(val: str) -> str:
            return re.sub(r"[\s\-_]+", "", (val or "").strip().lower())

        char_map = {
            _norm_key(str(c.get("name") or "")): str(c.get("image_path") or "").strip()
            for c in (story_bible.get("characters") or [])
            if str(c.get("image_path") or "").strip() and os.path.isfile(str(c.get("image_path")))
        }
        char_voice_map = {
            _norm_key(str(c.get("name") or "")): str(c.get("voice_profile") or "").strip()
            for c in (story_bible.get("characters") or [])
        }
        char_appearance_map = {
            _norm_key(str(c.get("name") or "")): str(c.get("appearance") or "").strip()
            for c in (story_bible.get("characters") or [])
            if str(c.get("appearance") or "").strip()
        }
        style_theme_str = str(series_cfg.get("style_theme") or "").strip()
        loc_map = {
            _norm_key(str(l.get("name") or "")): str(l.get("image_path") or "").strip()
            for l in (episode_data.get("locations_json") or [])
            if str(l.get("image_path") or "").strip() and os.path.isfile(str(l.get("image_path")))
        }
        default_loc_img = next(iter(loc_map.values()), None)
        prop_map = {
            _norm_key(str(p.get("name") or "")): str(p.get("image_path") or "").strip()
            for p in (episode_data.get("props_json") or [])
            if str(p.get("image_path") or "").strip() and os.path.isfile(str(p.get("image_path")))
        }

        scenes = [dict(s) for s in ((episode_data.get("script_json") or {}).get("scenes") or [])]
        target_set = set(int(n) for n in scene_numbers) if scene_numbers else None

        from app.services.tts_service import TTSService
        from app.services.video_service import VideoService

        tts = TTSService() if enable_tts else None
        vid_svc = VideoService()

        rendered_count = 0
        prev_scene_last_frame: Optional[str] = None
        prev_loc_key: str = ""
        prev_char_key: str = ""
        for idx, sc in enumerate(scenes):
            sc_num = int(sc.get("scene_number") or (idx + 1))
            if target_set is not None and sc_num not in target_set:
                continue
            existing_vid = str(sc.get("video_path") or "").strip()
            if target_set is None and existing_vid and os.path.isfile(existing_vid) and os.path.getsize(existing_vid) > 1000:
                await log_manager.broadcast(
                    f"⏩ [DramaRender] Scene {sc_num}/{len(scenes)} already rendered; skipping ({os.path.basename(existing_vid)})",
                    agent="ComfyUIVideo",
                )
                continue

            if rendered_count > 0 and cooldown > 0 and not os.getenv("TESTING"):
                await log_manager.broadcast(
                    f"❄️ [DramaSeries] Cooling GPU for {cooldown}s before Scene {sc_num}...",
                    agent="DramaRender",
                )
                await asyncio.sleep(cooldown)

            refs: List[str] = []
            scene_char_names = [str(c).strip() for c in (sc.get("characters") or []) if str(c).strip()]
            speaker_norm = _norm_key(str(sc.get("dialogue_speaker") or ""))
            # Put speaking character first for highest identity weight, then up to 1 co-star
            if speaker_norm and speaker_norm in char_map:
                refs.append(char_map[speaker_norm])
            for cname in scene_char_names:
                p = char_map.get(_norm_key(cname))
                if p and p not in refs and len(refs) < 2:
                    refs.append(p)
            loc_p = loc_map.get(_norm_key(str(sc.get("location_name") or ""))) or default_loc_img
            if loc_p and loc_p not in refs:
                refs.append(loc_p)
            # Only attach prop sheet when there are <=1 characters so character faces are never diluted
            if len([r for r in refs if r != loc_p]) <= 1:
                for pname in sc.get("props") or []:
                    pp = prop_map.get(_norm_key(str(pname)))
                    if pp and pp not in refs:
                        refs.append(pp)
                        break

            seed = int(sc.get("seed") or (42 + sc_num * 101))
            if target_set is not None:
                seed += 7919
                sc["seed"] = seed

            base_prompt = str(sc.get("visual_prompt") or sc.get("action") or "cinematic drama scene").strip()
            dialogue_line = str(sc.get("dialogue_line") or "").strip()
            speaker_name = str(sc.get("dialogue_speaker") or "").strip()
            speaker_norm = _norm_key(speaker_name)
            locked_appearances: List[str] = []
            if speaker_norm and speaker_norm in char_appearance_map:
                locked_appearances.append(char_appearance_map[speaker_norm])
            for cname in scene_char_names:
                app_txt = char_appearance_map.get(_norm_key(cname))
                if app_txt and app_txt not in locked_appearances and len(locked_appearances) < 2:
                    locked_appearances.append(app_txt)
            identity_prefix = ""
            if locked_appearances:
                identity_prefix = f"Character identity lock ({style_theme_str or 'drama'}): {'; '.join(locked_appearances)}. "
            elif style_theme_str:
                identity_prefix = f"Style & cast lock ({style_theme_str}). "
            extra_style = str(studio_rules.get("visual_style_directive") or "").strip()
            extra_style_prefix = f"{extra_style}. " if extra_style else ""
            anti_hallucination_guard = (
                f"{identity_prefix}{extra_style_prefix}{base_prompt}. Preserve exact facial features, ethnicity, hair, and outfit from the reference image. "
                "ONLY the specified subject(s) in frame, empty background behind them, "
                "focused eyeline toward listener or camera, no aimless pointing at empty space, "
                "no extra background people, no duplicate characters, clean natural anatomy"
            )
            dialogue_emotion = str(sc.get("dialogue_emotion") or "auto").strip().lower() or "auto"
            voice_profile = char_voice_map.get(_norm_key(speaker_name), "")
            is_female = any(k in voice_profile.lower() for k in ("female", "woman", "girl")) or any(
                k in speaker_name.lower() for k in ("yuna", "sora", "mei", "hana", "ji-", "su-")
            )
            if dialogue_emotion == "intense":
                voice_desc = "a fierce, urgent young woman's voice" if is_female else "a furious, commanding young man's voice"
            elif dialogue_emotion == "whisper":
                voice_desc = "a cold, menacing young woman's whispered voice" if is_female else "a low, dangerous young man's whispered voice"
            elif dialogue_emotion == "tense":
                voice_desc = "a trembling, tense young woman's voice" if is_female else "a tight, strained young man's voice"
            else:
                voice_desc = "a deeply emotional young woman's expressive voice" if is_female else "a deep, emotional young man's voice"

            from app.services.visual_dna_service import VisualDNAService
            # Single authoritative speech source: suppress H3 spoken dialogue whenever Kokoro TTS is enabled
            h3_prompt = VisualDNAService.append_minimax_audio_line(
                anti_hallucination_guard,
                dialogue_line=dialogue_line,
                voice_desc=voice_desc,
                allow_spoken=bool(dialogue_line and not enable_tts),
            )
            dur = min(6.0, max(4.0, float(sc.get("duration") or 5.5)))

            # Generate Kokoro TTS audio first so WanInfiniteTalkToVideo can sync lips directly to it
            audio_path = None
            if enable_tts and tts is not None and dialogue_line:
                tts_voice = voice_profile or ("female" if is_female else "male")
                audio_path = await tts.generate_voice(dialogue_line, voice=tts_voice, emotion=dialogue_emotion)
                sc["audio_path"] = audio_path

            cur_loc_key = _norm_key(str(sc.get("location_name") or ""))
            cur_char_key = speaker_norm or (_norm_key(scene_char_names[0]) if scene_char_names else "")
            is_last_scene = (idx == len(scenes) - 1)
            extra_neg = str(studio_rules.get("negative_prompt_extra") or "").strip()
            neg_vid = (
                "cartoon, CGI game look, plastic skin, airbrushed, oversaturated, deformed hands, "
                "extra fingers, morphing face, duplicate people, extra background people, text, watermark, subtitles"
                + (f", {extra_neg}" if extra_neg else "")
            )

            # 1. Identity-locked Keyframe (last-frame continuation or Flux Kontext)
            keyframe_path: Optional[str] = None
            if not os.getenv("TESTING"):
                if (
                    prev_scene_last_frame
                    and os.path.isfile(prev_scene_last_frame)
                    and target_set is None
                    and cur_loc_key == prev_loc_key
                    and cur_char_key == prev_char_key
                ):
                    keyframe_path = prev_scene_last_frame
                    await log_manager.broadcast(
                        f"🔗 [DramaContinuity] Chaining Scene {sc_num} from previous shot's final frame.",
                        agent="ComfyUIVideo",
                    )
                elif refs and bool(studio_rules.get("prefer_flux_kontext_keyframes", True)):
                    try:
                        # Pass only primary character sheet to Flux Kontext so the face isn't shrunk by side-by-side stitching
                        char_only_refs = [r for r in refs if r != loc_p][:1] or refs[:1]
                        kf_res = await comfy.generate_kontext_keyframe(
                            prompt=f"Keep the exact same person (face, ethnicity, hair, outfit) from the reference image. {anti_hallucination_guard}",
                            reference_images=char_only_refs,
                            width=544,
                            height=960,
                            seed=seed,
                            comfyui_path=comfy_path,
                            free_after=False,
                        )
                        if kf_res and os.path.isfile(str(kf_res.get("path") or "")):
                            keyframe_path = kf_res["path"]
                            sc["keyframe_path"] = keyframe_path
                            await log_manager.broadcast(
                                f"🎨 [DramaKontext] Identity-locked keyframe ready for Scene {sc_num}.",
                                agent="ImageAgent",
                            )
                            await comfy.free_vram(comfy_path)
                            await log_manager.broadcast(
                                f"❄️ [DramaSeries] Cooling GPU for 30s after Flux Kontext keyframe before Scene {sc_num} video...",
                                agent="DramaRender",
                            )
                            await asyncio.sleep(30)
                    except Exception as kf_exc:
                        logger.debug("Flux Kontext keyframe skipped for Scene %s (%s)", sc_num, kf_exc)

            # 2. Best available local video engine: InfiniteTalk (opt-in dialogue) -> H3 I2V (keyframe) -> H3 Ref2V
            from app.core.config import settings as _drama_settings
            res: Optional[Dict[str, Any]] = None
            if (
                (getattr(_drama_settings, "ENABLE_WAN_INFINITETALK", False) or bool(studio_rules.get("enable_wan_infinitetalk", False)))
                and not os.getenv("TESTING")
                and dialogue_line
                and audio_path
                and keyframe_path
                and len(scene_char_names) <= 1
            ):
                try:
                    await log_manager.broadcast(
                        f"👄 [DramaInfiniteTalk] Rendering audio-synced Scene {sc_num}/{len(scenes)}...",
                        agent="ComfyUIVideo",
                    )
                    res = await comfy.generate_infinitetalk_video(
                        prompt=anti_hallucination_guard,
                        image_path=keyframe_path,
                        audio_path=audio_path,
                        negative_prompt=neg_vid,
                        width=544,
                        height=960,
                        duration=dur,
                        seed=seed,
                        comfyui_path=comfy_path,
                        free_after=is_last_scene,
                    )
                except Exception as inf_exc:
                    logger.debug("Wan InfiniteTalk fallback to MiniMax H3 for Scene %s (%s)", sc_num, inf_exc)
                    res = None
                    await comfy.free_vram(comfy_path)
                    await log_manager.broadcast(
                        f"❄️ [DramaSeries] Cooling GPU for 30s before MiniMax H3 fallback for Scene {sc_num}...",
                        agent="DramaRender",
                    )
                    await asyncio.sleep(30)

            if res is None and keyframe_path and not os.getenv("TESTING"):
                await log_manager.broadcast(
                    f"🎬 [DramaRender] Animating locked keyframe for Scene {sc_num}/{len(scenes)} (MiniMax H3 FL2VA)...",
                    agent="ComfyUIVideo",
                )
                res = await comfy.generate_video(
                    prompt=h3_prompt,
                    negative_prompt=neg_vid,
                    width=544,
                    height=960,
                    duration=dur,
                    seed=seed,
                    image_path=keyframe_path,
                    comfyui_path=comfy_path,
                    free_after=is_last_scene,
                )

            if res is None:
                await log_manager.broadcast(
                    f"🎬 [DramaRender] Rendering Scene {sc_num}/{len(scenes)} in ComfyUI ({len(refs)} reference sheets)...",
                    agent="ComfyUIVideo",
                )
                res = await comfy.generate_video(
                    prompt=h3_prompt,
                    negative_prompt=neg_vid,
                    width=544,
                    height=960,
                    duration=dur,
                    seed=seed,
                    reference_images=refs or None,
                    comfyui_path=comfy_path,
                    free_after=is_last_scene,
                )
            clip_path = res["path"]

            # Local Vision QA check to catch hallucinated/duplicate scenes with 1 auto-retry
            from app.core.config import settings as _app_settings
            if getattr(_app_settings, "ENABLE_RENDERED_SCENE_REVIEW", False) and not os.getenv("TESTING"):
                try:
                    from app.services.rendered_scene_review import RenderedSceneReviewService
                    reviewer = RenderedSceneReviewService()
                    char_appearances = "; ".join(
                        f"{c.get('name')}: {c.get('appearance')}"
                        for c in (story_bible.get("characters") or [])
                        if _norm_key(str(c.get("name") or "")) in {_norm_key(x) for x in scene_char_names}
                    )
                    audit_prompt = (
                        f"{base_prompt}. Characters: {char_appearances or ', '.join(scene_char_names)}. "
                        f"Location: {sc.get('location_name') or ''}. Props: {', '.join(sc.get('props') or [])}."
                    )
                    rev = await reviewer.review_clip(
                        video_path=clip_path,
                        scene_number=sc_num,
                        narration=dialogue_line,
                        visual_prompt=audit_prompt,
                        topic=str(story_bible.get("title") or ""),
                    )
                    if not rev.get("passed"):
                        repair = (rev.get("repair_prompt") or base_prompt).strip()
                        await log_manager.broadcast(
                            f"♻️ [DramaReview] Scene {sc_num} failed QA ({rev.get('score', 0):.0f}/100: {rev.get('summary', '')}); retrying once...",
                            agent="RenderedSceneReview",
                        )
                        retry_prompt = VisualDNAService.append_minimax_audio_line(
                            f"{repair}. ONLY the specified subject(s), no extra background people, no duplicate characters",
                            dialogue_line=dialogue_line,
                            voice_desc=voice_desc,
                            allow_spoken=bool(dialogue_line),
                        )
                        retry_res = await comfy.generate_video(
                            prompt=retry_prompt,
                            negative_prompt="cartoon, CGI game look, plastic skin, deformed hands, duplicate people, extra background people, text, watermark",
                            width=544,
                            height=960,
                            duration=dur,
                            seed=seed + 7919,
                            reference_images=refs or None,
                            comfyui_path=comfy_path,
                            free_after=is_last_scene,
                        )
                        clip_path = retry_res["path"]
                except Exception as qa_exc:
                    logger.warning("Drama scene %s QA skipped (%s)", sc_num, qa_exc)

            if not os.getenv("TESTING"):
                prev_scene_last_frame = ComfyUIService.extract_last_frame(clip_path)
                prev_loc_key = cur_loc_key
                prev_char_key = cur_char_key

            overlay_text = dialogue_line if (enable_subtitles and dialogue_line) else None

            if audio_path or overlay_text:
                await log_manager.broadcast(
                    f"🗣️ [DramaVoice] Muxing dialogue/subtitles for Scene {sc_num}...",
                    agent="DramaRender",
                )
                clip_path = await asyncio.to_thread(
                    vid_svc.mux_audio,
                    clip_path,
                    audio_path,
                    dur,
                    overlay_text,
                    (544, 960),
                )

            sc["video_path"] = clip_path
            sc["approved"] = False
            scenes[idx] = sc
            rendered_count += 1
            if on_scene_complete is not None:
                await on_scene_complete([dict(s) for s in scenes])
            await log_manager.broadcast(
                f"✅ [DramaRender] Scene {sc_num}/{len(scenes)} ready: {os.path.basename(clip_path)}",
                agent="ComfyUIVideo",
            )

        return {"scenes": scenes}

    async def assemble_episode(
        self,
        series_cfg: Dict[str, Any],
        episode_data: Dict[str, Any],
    ) -> str:
        """Concatenate rendered episode scenes and optionally mix a ComfyUI content-aware musical score."""
        scenes = (episode_data.get("script_json") or {}).get("scenes") or []
        clip_paths = [str(s.get("video_path") or "") for s in scenes if str(s.get("video_path") or "") and os.path.isfile(str(s.get("video_path")))]
        if not clip_paths:
            raise RuntimeError("No rendered scene clips available to assemble this episode.")

        from app.services.video_service import VideoService, probe_media_duration
        vid_svc = VideoService()
        await log_manager.broadcast(
            f"🎞️ [DramaAssembly] Concatenating {len(clip_paths)} scene clips...",
            agent="DramaAssembly",
        )
        final_path = await asyncio.to_thread(vid_svc.concatenate_videos, clip_paths)

        if bool(series_cfg.get("enable_music", True)) and not os.getenv("TESTING"):
            total_dur = await asyncio.to_thread(probe_media_duration, final_path) or (len(clip_paths) * 5.5)
            topic_hint = f"{series_cfg.get('title', '')} {series_cfg.get('style_theme', '')} {episode_data.get('title', '')}"
            bgm_path: Optional[str] = None
            try:
                score_prompt = ComfyUIService.build_music_prompt(topic_hint=topic_hint, music_style="auto", duration=total_dur)
                await log_manager.broadcast(
                    f"🎵 [DramaMusic] Generating ComfyUI score: {score_prompt[:80]}...",
                    agent="DramaMusic",
                )
                score_res = await ComfyUIService(timeout_seconds=600.0).generate_music(
                    prompt=score_prompt,
                    duration=total_dur,
                    seed=777,
                    comfyui_path=series_cfg.get("comfyui_path"),
                    free_after=True,
                )
                bgm_path = score_res.get("path")
            except Exception as exc:
                logger.warning("ComfyUI drama music fallback (%s)", exc)
                await log_manager.broadcast(
                    "⚠️ [DramaMusic] ComfyUI score unavailable; using local procedural score.",
                    agent="DramaMusic",
                )
                from app.services.audio_design_service import resolve_or_generate_music_track
                bgm_path = resolve_or_generate_music_track("auto", None, total_dur, True, topic_hint=topic_hint)

            if bgm_path and os.path.isfile(bgm_path):
                final_path = await asyncio.to_thread(
                    vid_svc.mix_final_background_music,
                    final_path,
                    bgm_path,
                    has_voice=bool(series_cfg.get("enable_tts", True)),
                )

        from app.core.config import settings as _app_settings
        if getattr(_app_settings, "ENABLE_RENDERED_SCENE_REVIEW", False) and not os.getenv("TESTING"):
            try:
                from app.services.final_story_audit import FinalStoryAuditService
                audit_svc = FinalStoryAuditService()
                story_summary = " | ".join(
                    f"S{s.get('scene_number')}: {s.get('action') or s.get('visual_prompt') or ''}"
                    for s in scenes
                )
                audit = await audit_svc.audit_final_video(
                    video_path=final_path,
                    topic=str(episode_data.get("title") or series_cfg.get("title") or "Drama Episode"),
                    story_summary=story_summary,
                )
                await log_manager.broadcast(
                    f"🧐 [DramaAudit] Episode visual/story audit: {audit.get('summary', 'checked')} (score={audit.get('score', 'n/a')})",
                    agent="FinalStoryAudit",
                )
            except Exception as audit_exc:
                logger.warning("Drama final story audit skipped (%s)", audit_exc)

        await log_manager.broadcast(
            f"🏁 [DramaAssembly] Episode ready: {os.path.basename(final_path)}",
            agent="DramaAssembly",
        )
        return final_path
