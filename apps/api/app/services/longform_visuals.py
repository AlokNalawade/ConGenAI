"""Phase 5: Long-form reference generation, keyframe generation, video clips (T2V/I2V/R2V), shot retry, and resume."""

import asyncio
import json
import os
from typing import Callable, Dict, List, Optional
from pydantic import BaseModel

from app.core.config import settings
from app.core.logging import log_manager
from app.services.comfyui_service import ComfyUIService
from app.services.longform_planner import LongformConfig
from app.services.longform_shot_planner import LongformShot, LongformShotPlan, ReferenceAssetSpec
from app.services.wan_service import WanVideoService


class LongformVisualGenerator:
    """Generates reference sheets, keyframes, and shot clips with per-shot checkpointing and retry."""

    def __init__(self, comfyui_path: Optional[str] = None, backend: str = "auto"):
        self.comfyui_path = comfyui_path or getattr(settings, "COMFYUI_HOST", "http://127.0.0.1:8188")
        self.backend = backend

    @staticmethod
    def checkpoint_path(project_id: str) -> str:
        base_dir = os.path.join(settings.ASSETS_DIR, "longform", project_id)
        os.makedirs(base_dir, exist_ok=True)
        return os.path.join(base_dir, "checkpoint.json")

    @classmethod
    def save_checkpoint(cls, project_id: str, payload: dict) -> str:
        path = cls.checkpoint_path(project_id)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, path)
        return path

    @classmethod
    def load_checkpoint(cls, project_id: str) -> Optional[dict]:
        path = cls.checkpoint_path(project_id)
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    async def generate_reference_assets(
        self,
        config: LongformConfig,
        shot_plan: LongformShotPlan,
        on_checkpoint: Optional[Callable[[LongformShotPlan], None]] = None,
    ) -> LongformShotPlan:
        """Generate character & environment reference images before shot rendering (resumable per ref)."""
        comfy = ComfyUIService(timeout_seconds=180.0)
        w, h = config.target_dimensions
        all_refs: List[ReferenceAssetSpec] = shot_plan.character_refs + shot_plan.environment_refs
        for idx, ref in enumerate(all_refs):
            if ref.image_path and os.path.isfile(ref.image_path):
                continue
            res = await comfy.generate_image(
                prompt=ref.prompt,
                width=w,
                height=h,
                seed=1000 + idx,
                comfyui_path=self.comfyui_path,
            )
            ref.image_path = res.get("path")
            if on_checkpoint:
                on_checkpoint(shot_plan)
        return shot_plan

    async def _generate_shot_clip(
        self,
        config: LongformConfig,
        shot: LongformShot,
        ref_map: Dict[str, str],
        prev_keyframe: Optional[str],
        seed_offset: int = 0,
    ) -> LongformShot:
        w, h = config.target_dimensions
        dur = min(6.0, max(2.0, float(shot.actual_duration_s or shot.target_duration_s)))
        seed = 4200 + shot.scene_number * 100 + shot.shot_index + seed_offset

        comfy = ComfyUIService(timeout_seconds=600.0)

        # Gather reference images for character + environment + previous shot continuity
        ref_images: List[str] = []
        for cid in shot.character_ref_ids:
            if cid in ref_map and os.path.isfile(ref_map[cid]):
                ref_images.append(ref_map[cid])
        if shot.environment_ref_id in ref_map and os.path.isfile(ref_map[shot.environment_ref_id]):
            ref_images.append(ref_map[shot.environment_ref_id])

        # Keyframe generation for key shots or I2V mode
        if (shot.is_key_shot or shot.generation_mode == "i2v") and not (shot.keyframe_path and os.path.isfile(shot.keyframe_path)):
            if prev_keyframe and os.path.isfile(prev_keyframe):
                kf_res = await comfy.generate_kontext_keyframe(
                    prompt=f"{shot.visual_prompt}. Continuity: {shot.continuity_instructions}",
                    reference_images=[prev_keyframe],
                    width=w,
                    height=h,
                    seed=seed,
                    comfyui_path=self.comfyui_path,
                )
            else:
                kf_res = await comfy.generate_image(
                    prompt=shot.visual_prompt,
                    width=w,
                    height=h,
                    seed=seed,
                    comfyui_path=self.comfyui_path,
                )
            shot.keyframe_path = (kf_res or {}).get("path")

        # Determine video generation mode: r2v, i2v, or t2v
        use_comfy = self.backend == "comfyui" or (
            self.backend == "auto" and await comfy.supports_video_generation(self.comfyui_path)
        )
        cond_image = shot.keyframe_path if (shot.generation_mode in {"i2v", "r2v"} and shot.keyframe_path and os.path.isfile(shot.keyframe_path)) else None
        r2v_refs = ref_images if (shot.generation_mode == "r2v" and ref_images) else None

        shot.attempts += 1
        if use_comfy:
            res = await comfy.generate_video(
                prompt=shot.visual_prompt,
                width=w,
                height=h,
                duration=dur,
                seed=seed,
                image_path=cond_image,
                reference_images=r2v_refs,
                comfyui_path=self.comfyui_path,
            )
            shot.video_path = res.get("path")
        else:
            wan = WanVideoService()
            try:
                res = await wan.generate(
                    prompt=shot.visual_prompt,
                    duration=min(5.0, dur),
                    aspect_ratio=config.aspect_ratio,
                    seed=seed,
                    image_path=cond_image,
                )
                shot.video_path = res.get("path")
            finally:
                wan.unload()

        if shot.video_path and os.path.isfile(shot.video_path):
            shot.approved = True
            shot.last_error = None
        return shot

    @staticmethod
    async def _pause_gpu_cooldown(label: str, cooldown_secs: float) -> None:
        """Pause between consecutive GPU renders to avoid PSU/thermal restarts."""
        if cooldown_secs <= 0 or os.getenv("TESTING"):
            return
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        await log_manager.broadcast(
            f"❄️ {label}: GPU/PSU cooldown pause ({cooldown_secs:.0f}s)...",
            agent="LongformVisualGenerator",
        )
        await asyncio.sleep(float(cooldown_secs))

    async def generate_all_shots(
        self,
        config: LongformConfig,
        shot_plan: LongformShotPlan,
        on_checkpoint: Optional[Callable[[LongformShotPlan], None]] = None,
    ) -> LongformShotPlan:
        """Generate all shots sequentially, skipping already-approved shots on resume."""
        await self.generate_reference_assets(config, shot_plan, on_checkpoint=on_checkpoint)

        ref_map: Dict[str, str] = {
            r.ref_id: r.image_path
            for r in (shot_plan.character_refs + shot_plan.environment_refs)
            if r.image_path
        }

        raw_cd = getattr(WanVideoService(), "scene_cooldown_seconds", 0)
        cooldown_secs = float(raw_cd) if isinstance(raw_cd, (int, float)) else 0.0

        prev_keyframe: Optional[str] = None
        total_shots = len(shot_plan.shots)
        for idx, shot in enumerate(shot_plan.shots):
            if shot.approved and shot.video_path and os.path.isfile(shot.video_path):
                prev_keyframe = shot.keyframe_path or prev_keyframe
                continue
            try:
                await self._generate_shot_clip(config, shot, ref_map, prev_keyframe)
                prev_keyframe = shot.keyframe_path or prev_keyframe
            except Exception as exc:
                shot.approved = False
                shot.last_error = str(exc)
            if on_checkpoint:
                on_checkpoint(shot_plan)
            if idx < total_shots - 1:
                await self._pause_gpu_cooldown(f"Long-form {shot.shot_id}", cooldown_secs)

        failed = [f"{s.shot_id} ({s.last_error or 'missing video'})" for s in shot_plan.shots if not s.approved or not s.video_path or not os.path.isfile(s.video_path)]
        if failed:
            raise RuntimeError("Shot generation blocked by failed shots: " + "; ".join(failed))
        return shot_plan

    async def retry_single_shot(
        self,
        config: LongformConfig,
        shot_plan: LongformShotPlan,
        shot_id: str,
        prompt_override: Optional[str] = None,
    ) -> LongformShot:
        """Retry one specific shot without regenerating any other shot."""
        ref_map: Dict[str, str] = {
            r.ref_id: r.image_path
            for r in (shot_plan.character_refs + shot_plan.environment_refs)
            if r.image_path
        }
        target_idx = next((i for i, s in enumerate(shot_plan.shots) if s.shot_id == shot_id), None)
        if target_idx is None:
            raise KeyError(f"Shot '{shot_id}' not found.")

        shot = shot_plan.shots[target_idx]
        if prompt_override and prompt_override.strip():
            shot.visual_prompt = prompt_override.strip()
        shot.approved = False
        shot.video_path = None
        prev_kf = shot_plan.shots[target_idx - 1].keyframe_path if target_idx > 0 else None
        return await self._generate_shot_clip(
            config,
            shot,
            ref_map,
            prev_kf,
            seed_offset=shot.attempts * 97,
        )
