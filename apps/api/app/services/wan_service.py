import asyncio
import gc
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

DEFAULT_WAN_MODEL_ID = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
DEFAULT_NEGATIVE_PROMPT = (
    "split-screen, collage, side-by-side, vs badge, text overlay, subtitle text, "
    "blurry, low quality, distorted, watermark, deformed hands, static frame, flicker"
)

_MOTION_CUES = (
    "dolly", "pan", "tracking", "zoom", "glide", "push-in", "push in", "tilt",
    "drift", "drifting", "flowing", "flicker", "flickering", "walking", "marching",
    "moving", "rotating", "sweeping", "swaying", "rustling", "stepping", "rising",
)

_PIPELINE_LOCK = threading.Lock()
_CACHED_PIPE: Any = None
_CACHED_SOURCE: Optional[str] = None


def sanitize_video_prompt(prompt: str, aspect_ratio: str = "9:16") -> str:
    """Clean static-image / layout artifacts and ensure motion & framing cues for Wan 2.2."""
    cleaned = (prompt or "").strip()
    # Strip aspect-ratio tags, split-screen / UI badge instructions, and image-only buzzwords
    patterns = [
        r"\b(?:16:9|9:16|4:3|1:1)\b",
        r"\bcinematic\s+split[- ]screen(?:\s+comparison)?\b",
        r"\bsplit[- ]screen(?:\s+comparison)?\b",
        r"\bvs\.?\s*badge(?:\s+between\s+them)?\b",
        r"\b(?:8k|4k)\s+resolution\b",
        r"\boctane\s+render\b",
    ]
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)

    # Collapse leftover punctuation/whitespace
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.-")

    lowered = cleaned.lower()
    if not any(cue in lowered for cue in _MOTION_CUES):
        cleaned = f"{cleaned}, smooth slow cinematic camera push-in, subtle natural atmospheric motion"

    if aspect_ratio == "9:16" and "vertical" not in lowered and "portrait" not in lowered:
        cleaned = f"{cleaned}, centered vertical framing"

    return cleaned


def resolve_dimensions(aspect_ratio: str = "9:16", high_res: bool = False) -> tuple[int, int]:
    """Return (width, height) divisible by 32 for Wan2.2 TI2V."""
    ratio = (aspect_ratio or "9:16").strip()
    if ratio == "16:9":
        return (1280, 704) if high_res else (832, 480)
    if ratio == "1:1":
        return (640, 640)
    return (704, 1280) if high_res else (480, 832)


def snap_num_frames(duration_seconds: float, fps: int = 16, max_frames: int = 81) -> int:
    """Snap frame count to Wan's required (4*k + 1) cadence."""
    clamped_dur = max(1.0, float(duration_seconds or 5.0))
    raw = max(17, min(max_frames, int(round(clamped_dur * fps))))
    k = max(4, int(round((raw - 1) / 4)))
    snapped = 4 * k + 1
    while snapped > max_frames and k > 4:
        k -= 1
        snapped = 4 * k + 1
    return snapped


def _evict_ollama_vram_sync() -> None:
    """Unload any GPU-resident Ollama models before loading Wan2.2 onto RTX 5090 VRAM."""
    if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return
    base = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    try:
        import httpx
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(f"{base}/api/ps")
            if resp.status_code != 200:
                return
            for m in resp.json().get("models", []):
                name = m.get("name")
                if name:
                    client.post(f"{base}/api/generate", json={"model": name, "keep_alive": 0})
                    logger.info("Evicted Ollama model '%s' prior to Wan2.2 load", name)
    except Exception as exc:
        logger.debug("Ollama VRAM eviction check skipped: %s", exc)


def unload_wan_pipeline() -> None:
    """Release the cached Wan Diffusers pipeline and free CUDA VRAM."""
    global _CACHED_PIPE, _CACHED_SOURCE
    with _PIPELINE_LOCK:
        if _CACHED_PIPE is not None:
            try:
                _CACHED_PIPE.to("cpu")
            except Exception:
                pass
            _CACHED_PIPE = None
            _CACHED_SOURCE = None
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except ImportError:
        pass


class WanVideoService:
    """Local CUDA text-to-video generator powered by Wan2.2-TI2V-5B-Diffusers."""

    def __init__(self):
        self.model_id = os.getenv("WAN_MODEL_ID", DEFAULT_WAN_MODEL_ID)
        self.model_path = os.getenv("WAN_MODEL_PATH", "").strip()
        self.output_dir = Path(settings.ASSETS_DIR) / "videos" / "wan"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.steps = int(os.getenv("WAN_STEPS", "24"))
        self.guidance_scale = float(os.getenv("WAN_GUIDANCE_SCALE", "5.0"))
        self.fps = int(os.getenv("WAN_FPS", "16"))
        self.max_frames = int(os.getenv("WAN_MAX_FRAMES", "81"))
        self.cpu_offload = os.getenv("WAN_CPU_OFFLOAD", "false").lower() in ("true", "1", "yes")
        self.high_res = os.getenv("WAN_HIGH_RES", "false").lower() in ("true", "1", "yes")

    def _resolve_model_source(self) -> tuple[str, bool]:
        if self.model_path and os.path.isdir(self.model_path):
            return self.model_path, True
        return self.model_id, False

    def _get_or_load_pipeline(self):
        global _CACHED_PIPE, _CACHED_SOURCE
        import torch
        from diffusers import WanPipeline

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA GPU is required for local Wan2.2 video generation.")

        source, local_only = self._resolve_model_source()
        with _PIPELINE_LOCK:
            if _CACHED_PIPE is not None and _CACHED_SOURCE == source:
                return _CACHED_PIPE

            if _CACHED_PIPE is not None:
                _CACHED_PIPE = None
                _CACHED_SOURCE = None
                gc.collect()
                torch.cuda.empty_cache()

            _evict_ollama_vram_sync()
            gc.collect()
            torch.cuda.empty_cache()
            try:
                free_b, total_b = torch.cuda.mem_get_info()
                logger.info(
                    "Loading local Wan2.2 pipeline from %s (local_only=%s, free_vram=%.2f/%.2f GB)",
                    source, local_only, free_b / (1024 ** 3), total_b / (1024 ** 3),
                )
            except Exception:
                logger.info("Loading local Wan2.2 pipeline from %s (local_only=%s)", source, local_only)
            pipe = WanPipeline.from_pretrained(
                source,
                torch_dtype=torch.bfloat16,
                local_files_only=local_only,
            )
            if hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
                pipe.vae.enable_tiling()

            if self.cpu_offload:
                pipe.enable_model_cpu_offload()
            else:
                pipe.to("cuda")

            _CACHED_PIPE = pipe
            _CACHED_SOURCE = source
            return _CACHED_PIPE

    def _generate_sync(
        self,
        prompt: str,
        width: int,
        height: int,
        num_frames: int,
        seed: int,
        negative_prompt: str,
        output_path: Path,
    ) -> Path:
        import torch
        from diffusers.utils import export_to_video

        pipe = self._get_or_load_pipeline()
        generator = torch.Generator(device="cuda").manual_seed(seed)

        with torch.inference_mode():
            result = pipe(
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                num_frames=num_frames,
                num_inference_steps=self.steps,
                guidance_scale=self.guidance_scale,
                generator=generator,
            )

        frames = result.frames[0]
        export_to_video(frames, str(output_path), fps=self.fps)
        return output_path

    async def generate(
        self,
        prompt: str,
        duration: float = 5.0,
        aspect_ratio: str = "9:16",
        seed: int = 42,
        negative_prompt: Optional[str] = None,
    ) -> dict:
        if not prompt or not prompt.strip():
            raise ValueError("Wan video prompt must not be empty")

        width, height = resolve_dimensions(aspect_ratio=aspect_ratio, high_res=self.high_res)
        num_frames = snap_num_frames(duration_seconds=duration, fps=self.fps, max_frames=self.max_frames)
        cleaned_prompt = sanitize_video_prompt(prompt, aspect_ratio=aspect_ratio)
        neg = negative_prompt or DEFAULT_NEGATIVE_PROMPT
        output_path = self.output_dir / f"wan_{uuid.uuid4().hex}.mp4"

        await asyncio.to_thread(
            self._generate_sync,
            cleaned_prompt,
            width,
            height,
            num_frames,
            seed,
            neg,
            output_path,
        )

        if not output_path.exists() or output_path.stat().st_size == 0:
            raise RuntimeError("Wan2.2 pipeline completed without producing an MP4")

        return {
            "path": str(output_path),
            "model": self.model_id,
            "width": width,
            "height": height,
            "num_frames": num_frames,
            "fps": self.fps,
            "duration": round(num_frames / float(self.fps), 2),
            "aspect_ratio": aspect_ratio,
            "prompt": cleaned_prompt,
            "negative_prompt": neg,
        }

    def unload(self) -> None:
        unload_wan_pipeline()
