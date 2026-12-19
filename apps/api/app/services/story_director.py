"""Local pre-render story direction and visual-state continuity enforcement."""
import json
import re
from difflib import SequenceMatcher
from typing import Any

from app.services.llm_service import LLMService
from app.core.logging import log_manager


class StoryDirectorService:
    SYSTEM_PROMPT = """
You direct short-form films assembled from independently generated clips. Make this sequence ONE causal story, not a collection of attractive illustrations.
Never change, paraphrase, reorder, omit, or add to narration, scene numbers, durations, or on-screen text. Direct visuals only.
Keep the exact user subject, era, location, and requested medium (if medieval/castle/knights are requested, keep forged steel armor and stone castles — NEVER convert into sci-fi tech-plate, glowing cores, cyberpunk, or industrial corridors). Use exactly the supplied scene count.
Every scene needs one visible physical action, a cause, and a resulting state change. Scene 1 establishes the situation and question. Later scenes respond to or advance the previous scene. The last scene visibly resolves the central question.
Maintain a visual-state ledger: scene N's state_after becomes scene N+1's state_before. Preserve identity, appearance, location, orientation, damage, and props unless the story changes them.
Vary shot scale and camera grammar without leaving the story world. Avoid repeated actions and compositions. Each prompt must be a concise single continuous shot, no montage, split-screen, or text in the generated image. Follow the visual style direction.
DIFFUSION SAFETY (PREVENT HALLUCINATIONS): Never describe tangled heaps/piles of foreground bodies, overlapping limbs, complex skeletons, or unsupported upright objects hovering in dirt (every shovel/weapon/tool must be held or resting flat/leaned). Keep at most 1-3 clearly separated foreground subjects (for war/battle requests, keep 1-2 clear hero warriors clashing/charging in the foreground while placing distant armies, siege fire, arrows, and banners in the atmospheric background), and keep historical scenes strictly free of modern cafes, patio umbrellas, streetlights, sci-fi glowing cores, or modern clothes.

Return ONLY JSON:
{
 "story_arc":"One concise premise-to-payoff sentence",
 "continuity_contract":{
  "character_identity":"Exact protagonist appearance, age, physique, face",
  "environment":"Shared setting, era, time of day, weather/lighting",
  "props_and_clothing":"Recurring attire, colors, armor, and key props",
  "screen_direction":"Consistent movement direction and spatial progression"
 },
 "scenes":[
  {"scene_number":1,"narrative_beat":"hook","cause":"Why this beat happens",
   "action":"One concrete visible physical action",
   "state_before":"Exact visual state at start",
   "state_after":"Exact visual state at end; it changes",
   "intended_outcome":"What the viewer must understand after this scene",
   "continuity_anchor":"Specific recurring identity and appearance",
   "camera_plan":"Shot scale, angle, one gentle camera move",
   "visual_description":"Literal visible content",
   "visual_prompt":"Concise continuous-shot text-to-video prompt"}
 ]
}
"""

    def __init__(self, model: str | None = None):
        self.model = model
        self.llm = LLMService()

    @staticmethod
    def _normalise(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", str(value or "").lower()))

    @staticmethod
    def _similarity(left: str, right: str) -> float:
        return SequenceMatcher(None, left, right, autojunk=False).ratio()

    @staticmethod
    def _parse_response(raw: Any) -> dict:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            fence = chr(96) * 3
            cleaned = raw.strip()
            if cleaned.startswith(fence + "json"):
                cleaned = cleaned[7:]
            elif cleaned.startswith(fence):
                cleaned = cleaned[3:]
            if cleaned.endswith(fence):
                cleaned = cleaned[:-3]
            parsed = json.loads(cleaned.strip())
            if isinstance(parsed, dict):
                return parsed
        raise ValueError("Story Director must return a JSON object.")

    def _apply(self, plan, output: dict):
        arc = str(output.get("story_arc") or "").strip()
        items = output.get("scenes")
        if not arc or not isinstance(items, list) or len(items) != len(plan.scenes):
            raise ValueError("Director must return a story arc and exactly one entry per scene.")
        scenes = sorted(plan.scenes, key=lambda s: s.scene_number)
        prior_state, actions, prompts = None, [], []
        for index, (scene, item) in enumerate(zip(scenes, items)):
            if not isinstance(item, dict) or int(item.get("scene_number", -1)) != scene.scene_number:
                raise ValueError(f"Director scene ordering mismatch at scene {scene.scene_number}.")
            keys = ("cause","action","state_before","state_after","continuity_anchor","camera_plan","visual_description","visual_prompt")
            missing = [key for key in keys if not str(item.get(key) or "").strip()]
            if missing:
                raise ValueError(f"Director scene {scene.scene_number} omitted: {', '.join(missing)}.")
            action, after = str(item["action"]).strip(), str(item["state_after"]).strip()
            before = prior_state or str(item["state_before"]).strip()
            if self._similarity(self._normalise(before), self._normalise(after)) >= 0.96:
                raise ValueError(f"Scene {scene.scene_number} does not produce a visible state change.")
            action_norm = self._normalise(action)
            if any(self._similarity(action_norm, old) >= 0.88 for old in actions):
                raise ValueError(f"Scene {scene.scene_number} repeats an earlier scene action.")
            prompt = str(item["visual_prompt"]).strip()
            prompt_norm = self._normalise(prompt)
            if any(self._similarity(prompt_norm, old) >= 0.92 for old in prompts):
                raise ValueError(f"Scene {scene.scene_number} repeats an earlier visual prompt.")
            beat = str(item.get("narrative_beat") or scene.narrative_beat or "").strip().lower()
            if beat:
                scene.narrative_beat = beat
            scene.continuity_anchor = str(item["continuity_anchor"]).strip()
            scene.expected_outcome = str(item.get("intended_outcome") or after).strip()
            raw_desc = str(item["visual_description"]).strip()
            scene.visual_description = f"{raw_desc} (State shift: {before} -> {after})".strip()

            # Write a clean natural-language Wan diffusion prompt (no pseudo-code tags like STORY/BEFORE)
            # trimmed cleanly at phrase boundaries (<= 58 words) without dangling prepositions.
            shot_clean = prompt.rstrip(". ")
            cam_clean = str(item["camera_plan"]).strip().rstrip(". ")
            anchor_clean = scene.continuity_anchor.rstrip(". ")
            combined = f"{shot_clean}, {cam_clean}, {anchor_clean}".strip(" ,.")
            words = combined.split()
            if len(words) > 58:
                trimmed = " ".join(words[:58])
                cut_idx = max(trimmed.rfind(","), trimmed.rfind("."))
                if cut_idx >= 120:
                    trimmed = trimmed[:cut_idx]
                dangling = {"of", "the", "a", "an", "in", "on", "at", "to", "from", "with", "through", "by", "as", "and", "or", "into"}
                t_words = trimmed.split()
                while len(t_words) > 12 and t_words[-1].lower().strip(",.") in dangling:
                    t_words.pop()
                scene.visual_prompt = " ".join(t_words).rstrip(" ,.")
            else:
                scene.visual_prompt = combined
            prior_state = after
            actions.append(action_norm)
            prompts.append(prompt_norm)
        from app.models.ai_contracts import VisualContinuityContract
        raw_contract = output.get("continuity_contract") if isinstance(output.get("continuity_contract"), dict) else {}
        anchors = [s.continuity_anchor for s in scenes if s.continuity_anchor]
        beats_summary = [
            f"Scene {s.scene_number} ({s.narrative_beat or 'beat'}): {s.expected_outcome or s.visual_description}"[:180]
            for s in scenes
        ]
        plan.continuity_contract = VisualContinuityContract(
            character_identity=str(raw_contract.get("character_identity") or (anchors[0] if anchors else arc))[:300],
            environment=str(raw_contract.get("environment") or arc)[:300],
            props_and_clothing=str(raw_contract.get("props_and_clothing") or (anchors[0] if anchors else ""))[:300],
            screen_direction=str(raw_contract.get("screen_direction") or "Consistent forward narrative progression")[:240],
            story_beats_summary=beats_summary,
        )
        plan.story_arc, plan.scenes = arc, scenes
        plan.validate_story_structure()
        return plan

    async def direct(self, scene_plan, script_data: dict, topic: str,
                     description: str = "", visual_style: str = "",
                     target_duration: int | None = None):
        if len(scene_plan.scenes) < 2:
            return scene_plan
        from app.services.story_pacing import build_reel_story_blueprint

        inferred_dur = target_duration or max(5, int(round(sum(float(s.duration or 5.0) for s in scene_plan.scenes))))
        blueprint = build_reel_story_blueprint(inferred_dur, reel_format="standard")
        original = [
            {"scene_number":s.scene_number,"duration":s.duration,"narration":s.narration,
             "visual_description":s.visual_description,"visual_prompt":s.visual_prompt,
             "onscreen_text":s.onscreen_text,"narrative_beat":s.narrative_beat,
             "continuity_anchor":s.continuity_anchor}
            for s in sorted(scene_plan.scenes,key=lambda s:s.scene_number)
        ]
        request={"topic":topic,"creative_brief":description,"visual_style":visual_style,
                 "story_scope":blueprint.tier,"target_duration_seconds":blueprint.target_duration,
                 "script":script_data,"scene_plan":{"story_arc":scene_plan.story_arc,"scenes":original}}
        last_error=None
        for _ in range(2):
            prompt=("Direct this complete storyboard. Preserve all narration/timing. Return exactly one entry per scene. "
                    "Copy scene N state_after verbatim into scene N+1 state_before. Resolve the story in the final scene.\n"
                    f"Reel Pacing Target: {blueprint.director_directive}\n\n"
                    +json.dumps(request,ensure_ascii=False))
            if last_error:
                prompt += "\n\nPrevious response rejected: "+last_error+". Return a corrected full JSON."
            raw=await self.llm.generate(self.SYSTEM_PROMPT,prompt,model=self.model,json_mode=True)
            try:
                result=self._apply(scene_plan,self._parse_response(raw))
                result.validate_script_coverage(script_data)
                await log_manager.broadcast(
                    f"Story Director approved {len(result.scenes)} scenes with causal actions and a continuity ledger.",
                    agent="StoryDirector")
                return result
            except (TypeError,ValueError,KeyError) as exc:
                last_error=str(exc)
                for scene,source in zip(sorted(scene_plan.scenes,key=lambda s:s.scene_number),original):
                    scene.visual_prompt=source["visual_prompt"]
                    scene.visual_description=source["visual_description"]
                    scene.continuity_anchor=source["continuity_anchor"]
                    scene.narrative_beat=source["narrative_beat"]
                scene_plan.story_arc=request["scene_plan"]["story_arc"]
        raise RuntimeError("Local Story Director rejected the storyboard after one repair: "+str(last_error))
