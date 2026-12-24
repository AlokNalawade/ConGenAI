import asyncio
import gc
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

DEFAULT_WAN_MODEL_ID = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
DEFAULT_NEGATIVE_PROMPT = (
    "split-screen, collage, side-by-side, vs badge, text overlay, subtitle text, "
    "pitch black, crushed shadows, underexposed, horror, scary, demonic, skull face, monster, zombie, gore, bloodied, "
    "glowing red eyes, melted face, fused armor, hole in chest armor, fire inside armor, "
    "six fingers, extra fingers, extra weapons, two swords in one hand, crossed blades in one hand, floating sword, "
    "tangled limbs, duplicate clones, distorted face, extra limbs, deformed hands, blurry, low quality, distorted, watermark, static frame, flicker"
)

_MOTION_CUES = (
    "dolly", "pan", "tracking", "zoom", "glide", "push-in", "push in", "tilt",
    "drift", "drifting", "flowing", "flicker", "flickering", "walking", "marching",
    "moving", "rotating", "sweeping", "swaying", "rustling", "stepping", "rising",
)

_PIPELINE_LOCK = threading.Lock()
_CACHED_PIPE: Any = None
_CACHED_SOURCE: Optional[str] = None
_CACHED_CPU_OFFLOAD: Optional[bool] = None
_CACHED_MODE: Optional[str] = None


def sanitize_video_prompt(prompt: str, aspect_ratio: str = "9:16", is_animated: Optional[bool] = None) -> str:
    """Clean static-image / layout / contradictory style artifacts and ensure motion & framing cues for Wan 2.2."""
    cleaned = (prompt or "").strip()
    # Strip aspect-ratio tags, split-screen / UI badge instructions, and image-only buzzwords
    patterns = [
        r"\b(?:hard|jump|match)\s+cut\s+to\s+",
        r"\b(?:16:9|9:16|4:3|1:1)\b",
        r"\bcinematic\s+split[- ]screen(?:\s+comparison)?\b",
        r"\bsplit[- ]screen(?:\s+comparison)?\b",
        r"\bvs\.?\s*badge(?:\s+between\s+them)?\b",
        r"\b(?:8k|4k)\s+resolution\b",
        r"\boctane\s+render\b",
        r"\bsingle\s+static\s+frame\b",
        r"\bstatic\s+hold\b",
        r"\b(?:deep\s+|void[- ]|pitch[- ])?crushed\s+blacks?(?:\s+shadows)?(?:\s+surrounds\s+all)?\b",
        r"\bvoid[- ]black\b",
        r"\bnear[- ]silhouette\b",
        r"\bdeep\s+crushed\s+black\s+surrounds\s+all\b",
        r"\brooster[- ]tail\b",
        # Strip high-failure ballistic/explosion clutter that freezes or teleports in 5B TI2V
        r"\b(?:flaming\s+|burning\s+|raining\s+|volley\s+of\s+)?arrows?\s*(?:flying|raining|swarms?|in\s+mid[- ]air)?\b",
        r"\bexploding\s+(?:castle|building|fort|gate)\b",
        r"\bfireball\s+eruption\b",
        r"\bmud\s+splashes?\b",
    ]
    if is_animated is False:
        patterns.extend([
            r"\bno\s+photorealism\b",
            r"\bminimal\s+2d\s+flat[- ]design(?:\s+animated)?(?:\s+illustration)?\b",
            r"\bclean\s+2d\s+(?:flat[- ]design\s+)?(?:animated\s+)?(?:vector\s+)?illustration(?:\s+style)?\b",
            r"\b2d\s+flat[- ]design\b",
            r"\bflat[- ]design\b",
            r"\bclean\s+vector\s+shapes\b",
        ])
    elif is_animated is True:
        patterns.extend([
            r"\bphotorealistic\b",
            r"\blive[- ]action\s+film(?:\s+shot)?\b",
            r"\b35mm\s+film(?:\s+grain|\s+texture|\s+look)?\b",
        ])
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE)

    # Collapse leftover punctuation/whitespace
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.-")

    # Keep diffusion prompts focused (~<= 65 words) so leading visual subjects keep strong attention
    words = cleaned.split()
    if len(words) > 65:
        truncated = " ".join(words[:65])
        if "," in truncated and len(truncated.rsplit(",", 1)[0].split()) >= 28:
            truncated = truncated.rsplit(",", 1)[0]
        cleaned = truncated.strip(" ,.-")

    lowered = cleaned.lower()
    if not any(cue in lowered for cue in _MOTION_CUES):
        cleaned = f"{cleaned}, smooth slow cinematic camera push-in, subtle atmospheric motion"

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


def _is_cuda_oom_error(exc: BaseException) -> bool:
    """Return True when an exception indicates a CUDA out-of-memory failure."""
    msg = str(exc).lower()
    return exc.__class__.__name__ == "OutOfMemoryError" or "out of memory" in msg


def unload_wan_pipeline() -> None:
    """Release the cached Wan Diffusers pipeline and free CUDA VRAM."""
    global _CACHED_PIPE, _CACHED_SOURCE, _CACHED_CPU_OFFLOAD, _CACHED_MODE
    with _PIPELINE_LOCK:
        if _CACHED_PIPE is not None:
            try:
                if hasattr(_CACHED_PIPE, "maybe_free_model_hooks"):
                    _CACHED_PIPE.maybe_free_model_hooks()
            except Exception:
                pass
            try:
                _CACHED_PIPE.to("cpu")
            except Exception:
                pass
            _CACHED_PIPE = None
            _CACHED_SOURCE = None
            _CACHED_CPU_OFFLOAD = None
            _CACHED_MODE = None
    gc.collect()
    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            try:
                torch.cuda.synchronize()
            except Exception:
                pass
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
        self.high_res = os.getenv("WAN_HIGH_RES", "false").lower() in ("true", "1", "yes")
        cpu_offload_raw = os.getenv("WAN_CPU_OFFLOAD", "auto").strip().lower()
        if cpu_offload_raw in ("true", "1", "yes"):
            self.cpu_offload = True
        elif cpu_offload_raw in ("false", "0", "no"):
            self.cpu_offload = False
        else:
            # 704x1280 x 81 frames + T5-XXL + VAE decode can exceed 32 GB without model CPU offload
            self.cpu_offload = self.high_res
        raw_cooldown = os.getenv("WAN_SCENE_COOLDOWN_SECONDS")
        if raw_cooldown is None or not raw_cooldown.strip():
            self.scene_cooldown_seconds = 30.0
        else:
            self.scene_cooldown_seconds = max(0.0, float(raw_cooldown))

    def _resolve_model_source(self) -> tuple[str, bool]:
        if self.model_path and os.path.isdir(self.model_path):
            return self.model_path, True
        return self.model_id, False

    def _get_or_load_pipeline(self, image_to_video: bool = False):
        global _CACHED_PIPE, _CACHED_SOURCE, _CACHED_CPU_OFFLOAD, _CACHED_MODE
        import torch
        from diffusers import WanPipeline, WanImageToVideoPipeline

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA GPU is required for local Wan2.2 video generation.")

        target_mode = "i2v" if image_to_video else "t2v"
        target_cls = WanImageToVideoPipeline if image_to_video else WanPipeline
        source, local_only = self._resolve_model_source()
        with _PIPELINE_LOCK:
            if (
                _CACHED_PIPE is not None
                and _CACHED_SOURCE == source
                and _CACHED_CPU_OFFLOAD == self.cpu_offload
                and _CACHED_MODE == target_mode
            ):
                return _CACHED_PIPE

            if (
                _CACHED_PIPE is not None
                and _CACHED_SOURCE == source
                and _CACHED_CPU_OFFLOAD == self.cpu_offload
                and hasattr(target_cls, "from_pipe")
            ):
                logger.info("Switching cached Wan2.2 pipeline mode -> %s via from_pipe()", target_mode)
                pipe = target_cls.from_pipe(_CACHED_PIPE)
                if self.cpu_offload:
                    pipe.enable_model_cpu_offload()
                _CACHED_PIPE = pipe
                _CACHED_MODE = target_mode
                return _CACHED_PIPE

            if _CACHED_PIPE is not None:
                try:
                    if hasattr(_CACHED_PIPE, "maybe_free_model_hooks"):
                        _CACHED_PIPE.maybe_free_model_hooks()
                except Exception:
                    pass
                try:
                    _CACHED_PIPE.to("cpu")
                except Exception:
                    pass
                _CACHED_PIPE = None
                _CACHED_SOURCE = None
                _CACHED_CPU_OFFLOAD = None
                _CACHED_MODE = None
                gc.collect()
                gc.collect()
                torch.cuda.empty_cache()

            _evict_ollama_vram_sync()
            gc.collect()
            torch.cuda.empty_cache()
            try:
                free_b, total_b = torch.cuda.mem_get_info()
                logger.info(
                    "Loading local Wan2.2 %s pipeline from %s (local_only=%s, cpu_offload=%s, free_vram=%.2f/%.2f GB)",
                    target_mode, source, local_only, self.cpu_offload, free_b / (1024 ** 3), total_b / (1024 ** 3),
                )
            except Exception:
                logger.info(
                    "Loading local Wan2.2 %s pipeline from %s (local_only=%s, cpu_offload=%s)",
                    target_mode, source, local_only, self.cpu_offload,
                )
            pipe = target_cls.from_pretrained(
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
            _CACHED_CPU_OFFLOAD = self.cpu_offload
            _CACHED_MODE = target_mode
            return _CACHED_PIPE

    def _should_stop(self) -> bool:
        ev = getattr(self, "_cancel_event", None)
        if ev is not None and ev.is_set():
            return True
        chk = getattr(self, "_cancel_check", None)
        if chk is not None:
            try:
                return bool(chk())
            except Exception:
                return False
        return False

    def _generate_sync(
        self,
        prompt: str,
        width: int,
        height: int,
        num_frames: int,
        seed: int,
        negative_prompt: str,
        output_path: Path,
        image_path: Optional[str] = None,
    ) -> Path:
        import inspect
        import torch
        from diffusers.utils import export_to_video
        from app.workflows.cancellation import PipelineCancelledError

        use_i2v = bool(image_path and os.path.isfile(image_path))
        attempts = 2 if not self.cpu_offload else 1
        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            if self._should_stop():
                raise PipelineCancelledError("Pipeline stopped by user before Wan2.2 render.")

            pipe = None
            generator = None
            result = None
            try:
                pipe = self._get_or_load_pipeline(image_to_video=True) if use_i2v else self._get_or_load_pipeline()
                if self._should_stop():
                    raise PipelineCancelledError("Pipeline stopped by user before Wan2.2 inference.")
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                generator = torch.Generator(device="cuda").manual_seed(seed)

                call_kwargs: dict[str, Any] = {
                    "prompt": prompt,
                    "negative_prompt": negative_prompt,
                    "width": width,
                    "height": height,
                    "num_frames": num_frames,
                    "num_inference_steps": self.steps,
                    "guidance_scale": self.guidance_scale,
                    "generator": generator,
                }
                if use_i2v and image_path:
                    from PIL import Image, ImageOps
                    with Image.open(image_path) as im:
                        cond_img = ImageOps.fit(im.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)
                    call_kwargs["image"] = cond_img
                try:
                    sig = inspect.signature(pipe.__call__)
                    if "callback_on_step_end" in sig.parameters:
                        def _on_step_end(pipe_obj, step_idx, timestep, callback_kwargs):
                            if self._should_stop():
                                try:
                                    pipe_obj._interrupt = True
                                except Exception:
                                    pass
                                raise PipelineCancelledError("Pipeline stopped by user during Wan2.2 render.")
                            cb = getattr(self, "_progress_callback", None)
                            if cb is not None:
                                try:
                                    cb(int(step_idx) + 1, int(self.steps))
                                except Exception:
                                    pass
                            return callback_kwargs

                        call_kwargs["callback_on_step_end"] = _on_step_end
                except Exception:
                    pass

                with torch.inference_mode():
                    result = pipe(**call_kwargs)

                if self._should_stop():
                    raise PipelineCancelledError("Pipeline stopped by user after Wan2.2 inference.")

                frames = result.frames[0]
                del result
                result = None
                del generator
                generator = None
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                export_to_video(frames, str(output_path), fps=self.fps)
                return output_path
            except BaseException as exc:
                del result
                del generator
                del pipe
                unload_wan_pipeline()
                if isinstance(exc, (PipelineCancelledError, asyncio.CancelledError)):
                    raise
                if not isinstance(exc, Exception):
                    raise
                last_exc = exc
                if _is_cuda_oom_error(exc) and not self.cpu_offload and attempt + 1 < attempts:
                    logger.warning(
                        "CUDA OOM during Wan2.2 generation (%dx%d, %d frames); "
                        "unloading pipeline and retrying with model CPU offload enabled.",
                        width,
                        height,
                        num_frames,
                    )
                    self.cpu_offload = True
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        return output_path

    async def generate(
        self,
        prompt: str,
        duration: float = 5.0,
        aspect_ratio: str = "9:16",
        seed: int = 42,
        negative_prompt: Optional[str] = None,
        cancel_check: Optional[Any] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        image_path: Optional[str] = None,
    ) -> dict:
        if not prompt or not prompt.strip():
            raise ValueError("Wan video prompt must not be empty")

        width, height = resolve_dimensions(aspect_ratio=aspect_ratio, high_res=self.high_res)
        num_frames = snap_num_frames(duration_seconds=duration, fps=self.fps, max_frames=self.max_frames)
        cleaned_prompt = sanitize_video_prompt(prompt, aspect_ratio=aspect_ratio)
        neg = negative_prompt or DEFAULT_NEGATIVE_PROMPT
        output_path = self.output_dir / f"wan_{uuid.uuid4().hex}.mp4"

        self._cancel_event = threading.Event()
        self._cancel_check = cancel_check
        self._progress_callback = progress_callback
        loop = asyncio.get_running_loop()
        sync_args: tuple[Any, ...] = (
            cleaned_prompt,
            width,
            height,
            num_frames,
            seed,
            neg,
            output_path,
        )
        if image_path and os.path.isfile(image_path):
            sync_args = sync_args + (image_path,)
        future = loop.run_in_executor(
            None,
            self._generate_sync,
            *sync_args,
        )
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            self._cancel_event.set()
            try:
                await asyncio.wait_for(future, timeout=15.0)
            except BaseException:
                pass
            raise
        finally:
            self._cancel_event = None
            self._cancel_check = None
            self._progress_callback = None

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
