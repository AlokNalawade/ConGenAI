"""Local ComfyUI client, path/workflow resolver, and high-quality image/video generation service."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlencode, urlparse

import httpx
from PIL import Image

from app.core.config import settings

logger = logging.getLogger(__name__)

_COMFY_PROCS: Dict[str, subprocess.Popen] = {}

_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".gif")
_AUDIO_EXTS = (".mp3", ".wav", ".flac", ".ogg")

_PREFERRED_MODEL_TOKENS = (
    "z_image_turbo",
    "z_image",
    "flux1-dev",
    "flux1-schnell",
    "flux",
    "juggernaut",
    "realvis",
    "sd_xl",
    "sdxl",
    "sd3",
    "dreamshaper",
    "pony",
)
_VIDEO_ONLY_UNET_TOKENS = ("minimax_h3", "pika_h3", "wan", "ltx", "hunyuan_video", "cogvideo", "mochi")


@dataclass
class ComfyUITarget:
    raw: str
    mode: str  # "url" | "workflow" | "install_dir" | "default_host"
    base_url: str
    exists: bool = True
    install_dir: Optional[str] = None
    main_py: Optional[str] = None
    python_exe: Optional[str] = None
    workflow_json_path: Optional[str] = None


def _default_comfy_host() -> str:
    host = (
        getattr(settings, "COMFYUI_HOST", "")
        or os.getenv("COMFYUI_HOST", "http://127.0.0.1:8188")
        or "http://127.0.0.1:8188"
    )
    return host.strip().rstrip("/")


def _find_comfy_install_files(path_str: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Locate (install_dir, main_py, python_exe) from a ComfyUI root, script, or portable folder."""
    if not os.path.exists(path_str):
        return path_str, None, None

    if os.path.isfile(path_str):
        base = os.path.basename(path_str).lower()
        parent = os.path.dirname(path_str)
        if base == "main.py":
            install_dir = parent
        else:
            install_dir = parent
    else:
        install_dir = path_str

    main_candidates = [
        os.path.join(install_dir, "main.py"),
        os.path.join(install_dir, "ComfyUI", "main.py"),
    ]
    main_py = next((c for c in main_candidates if os.path.isfile(c)), None)
    main_root = os.path.dirname(main_py) if main_py else install_dir

    py_candidates = [
        os.path.join(install_dir, "python_embeded", "python.exe"),
        os.path.join(os.path.dirname(main_root), "python_embeded", "python.exe"),
        os.path.join(main_root, ".venv", "Scripts", "python.exe"),
        os.path.join(main_root, "venv", "Scripts", "python.exe"),
        os.path.join(install_dir, ".venv", "Scripts", "python.exe"),
        os.path.join(install_dir, "venv", "Scripts", "python.exe"),
        os.path.join(main_root, ".venv", "bin", "python"),
        os.path.join(main_root, "venv", "bin", "python"),
    ]
    python_exe = next((p for p in py_candidates if os.path.isfile(p)), None)
    if not python_exe and main_py:
        python_exe = sys.executable

    return install_dir, main_py, python_exe


def _is_loopback_host(host: Optional[str]) -> bool:
    h = (host or "").strip().lower().strip("[]")
    if h in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        import ipaddress
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def validate_comfyui_url(raw_url: str) -> str:
    """Validate a ComfyUI HTTP(S) URL against SSRF and ALLOW_EXTERNAL_GENERATION."""
    import ipaddress

    parsed = urlparse((raw_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid ComfyUI URL: {raw_url}")
    if parsed.username or parsed.password:
        raise ValueError("ComfyUI URL must not contain embedded credentials.")

    host = parsed.hostname.strip().lower().strip("[]")
    if host in {"metadata.google.internal", "0.0.0.0"}:
        raise PermissionError(f"Blocked ComfyUI destination host: {host}")
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise PermissionError(f"Blocked ComfyUI destination IP: {host}")
    except ValueError:
        pass

    if not _is_loopback_host(host) and not getattr(settings, "ALLOW_EXTERNAL_GENERATION", False):
        raise PermissionError(
            f"Remote ComfyUI URL '{raw_url}' is blocked because ALLOW_EXTERNAL_GENERATION=False (loopback only)."
        )
    return raw_url.rstrip("/")


def is_approved_comfyui_install_dir(install_dir: Optional[str]) -> bool:
    """Return True only if install_dir is explicitly approved by server configuration."""
    if not install_dir:
        return False
    norm_target = os.path.normcase(os.path.abspath(install_dir))
    approved: List[str] = []
    raw_roots = (getattr(settings, "APPROVED_COMFYUI_ROOTS", "") or os.getenv("APPROVED_COMFYUI_ROOTS", "")).strip()
    if raw_roots:
        for item in raw_roots.split(","):
            item_s = item.strip()
            if item_s:
                approved.append(os.path.normcase(os.path.abspath(os.path.expanduser(item_s))))
    env_comfy = (getattr(settings, "COMFYUI_PATH", "") or os.getenv("COMFYUI_PATH", "")).strip()
    if env_comfy and not env_comfy.lower().startswith(("http://", "https://", "{")) and not env_comfy.lower().endswith(".json"):
        approved.append(os.path.normcase(os.path.abspath(os.path.expanduser(env_comfy))))

    for root in approved:
        try:
            if os.path.commonpath([norm_target, root]) == root:
                return True
        except ValueError:
            continue
    return False


def resolve_comfyui_target(comfyui_path: Optional[str] = None) -> ComfyUITarget:
    """Resolve a Channel/Idea/env comfyui_path into a URL, workflow JSON, or local install target."""
    raw = (
        (comfyui_path or "").strip()
        or (getattr(settings, "COMFYUI_PATH", "") or "").strip()
        or (os.getenv("COMFYUI_PATH", "") or "").strip()
    )
    default_host = _default_comfy_host()

    if not raw:
        return ComfyUITarget(raw="", mode="default_host", base_url=default_host, exists=True)

    lowered = raw.lower()
    if lowered.startswith("http://") or lowered.startswith("https://"):
        safe_url = validate_comfyui_url(raw)
        return ComfyUITarget(raw=raw, mode="url", base_url=safe_url, exists=True)

    expanded = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
    if lowered.endswith(".json"):
        return ComfyUITarget(
            raw=raw,
            mode="workflow",
            base_url=default_host,
            exists=os.path.isfile(expanded),
            workflow_json_path=expanded,
        )

    install_dir, main_py, python_exe = _find_comfy_install_files(expanded)
    return ComfyUITarget(
        raw=raw,
        mode="install_dir",
        base_url=default_host,
        exists=os.path.exists(expanded),
        install_dir=install_dir,
        main_py=main_py,
        python_exe=python_exe,
    )


def _rank_model_choice(names: List[str]) -> Optional[str]:
    if not names:
        return None
    for token in _PREFERRED_MODEL_TOKENS:
        for name in names:
            if token in name.lower():
                return name
    return names[0]


def _extract_combo_choices(node_info: Dict[str, Any], field_name: str) -> List[str]:
    try:
        required = node_info.get("input", {}).get("required", {})
        field = required.get(field_name)
        if isinstance(field, list) and field:
            if isinstance(field[0], list):
                return [str(x) for x in field[0] if x]
            if field[0] == "COMBO" and len(field) > 1 and isinstance(field[1], dict):
                opts = field[1].get("options")
                if isinstance(opts, list):
                    return [str(x) for x in opts if x]
    except Exception:
        pass
    return []


async def inspect_comfyui_path(comfyui_path: Optional[str] = None) -> Dict[str, Any]:
    """Check whether a ComfyUI path/URL/workflow is valid, reachable, and what models exist."""
    try:
        target = resolve_comfyui_target(comfyui_path)
    except (PermissionError, ValueError) as exc:
        return {
            "configured": bool((comfyui_path or "").strip()),
            "raw": (comfyui_path or "").strip(),
            "mode": "blocked",
            "base_url": _default_comfy_host(),
            "path_exists": False,
            "server_reachable": False,
            "checkpoints": [],
            "unets": [],
            "supports_video": False,
            "supports_minimax_h3": False,
            "workflow_has_video_output": False,
            "error": str(exc),
        }
    info: Dict[str, Any] = {
        "configured": bool(target.raw),
        "raw": target.raw,
        "mode": target.mode,
        "base_url": target.base_url,
        "path_exists": target.exists,
        "main_py": target.main_py,
        "python_exe": target.python_exe,
        "workflow_json_path": target.workflow_json_path,
        "server_reachable": False,
        "checkpoints": [],
        "unets": [],
        "supports_video": False,
        "supports_minimax_h3": False,
        "workflow_has_video_output": False,
        "error": None,
    }

    if target.raw and not target.exists:
        info["error"] = f"Path does not exist: {target.raw}"
        return info

    if target.mode == "workflow" and target.workflow_json_path:
        try:
            with open(target.workflow_json_path, "r", encoding="utf-8") as fh:
                wf = json.load(fh)
            if isinstance(wf, dict) and "nodes" in wf and isinstance(wf["nodes"], list):
                info["error"] = "Workflow JSON is UI graph format; export as API format (File -> Export (API))."
                return info
            if not isinstance(wf, dict) or not any(isinstance(v, dict) and "class_type" in v for v in wf.values()):
                info["error"] = "Invalid ComfyUI API workflow JSON."
                return info
            info["workflow_has_video_output"] = any(
                str(node.get("class_type") or "") in {"SaveVideo", "VHS_VideoCombine", "SaveWEBM"}
                for node in wf.values()
                if isinstance(node, dict)
            )
        except Exception as exc:
            info["error"] = f"Failed reading workflow JSON: {exc}"
            return info

    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            stats_resp = await client.get(f"{target.base_url}/system_stats")
            stats_resp.raise_for_status()
            info["server_reachable"] = True
            discovery = await _discover_server_capabilities(target.base_url, client)
            info["checkpoints"] = discovery["checkpoints"]
            info["unets"] = discovery["unets"]
            info["supports_video"] = discovery["supports_video"]
            info["supports_minimax_h3"] = discovery["supports_minimax_h3"]
    except Exception as exc:
        info["error"] = (
            f"ComfyUI server not running at {target.base_url} yet"
            + (" (can auto-start from install folder)" if target.main_py else "")
            + f": {exc}"
        )

    return info


async def _discover_server_capabilities(base_url: str, client: httpx.AsyncClient) -> Dict[str, Any]:
    caps: Dict[str, Any] = {
        "checkpoints": [],
        "unets": [],
        "clips": [],
        "single_clips": [],
        "vaes": [],
        "loras": [],
        "model_patches": [],
        "audio_encoders": [],
        "clip_visions": [],
        "supports_video": False,
        "has_minimax_h3_node": False,
        "supports_minimax_h3": False,
        "has_flux_kontext_node": False,
        "supports_flux_kontext": False,
        "has_wan_infinitetalk_node": False,
        "supports_wan_infinitetalk": False,
    }
    try:
        ckpt_r = await client.get(f"{base_url}/object_info/CheckpointLoaderSimple")
        if ckpt_r.status_code == 200:
            data = ckpt_r.json().get("CheckpointLoaderSimple", {})
            caps["checkpoints"] = _extract_combo_choices(data, "ckpt_name")
    except Exception:
        pass
    try:
        unet_r = await client.get(f"{base_url}/object_info/UNETLoader")
        if unet_r.status_code == 200:
            data = unet_r.json().get("UNETLoader", {})
            caps["unets"] = _extract_combo_choices(data, "unet_name")
    except Exception:
        pass
    try:
        clip_r = await client.get(f"{base_url}/object_info/DualCLIPLoader")
        if clip_r.status_code == 200:
            data = clip_r.json().get("DualCLIPLoader", {})
            caps["clips"] = _extract_combo_choices(data, "clip_name1")
    except Exception:
        pass
    try:
        sclip_r = await client.get(f"{base_url}/object_info/CLIPLoader")
        if sclip_r.status_code == 200:
            data = sclip_r.json().get("CLIPLoader", {})
            caps["single_clips"] = _extract_combo_choices(data, "clip_name")
    except Exception:
        pass
    try:
        vae_r = await client.get(f"{base_url}/object_info/VAELoader")
        if vae_r.status_code == 200:
            data = vae_r.json().get("VAELoader", {})
            caps["vaes"] = [
                v for v in _extract_combo_choices(data, "vae_name")
                if v.lower() not in {"pixel_space"}
            ]
    except Exception:
        pass
    try:
        lora_r = await client.get(f"{base_url}/object_info/LoraLoaderModelOnly")
        if lora_r.status_code == 200:
            data = lora_r.json().get("LoraLoaderModelOnly", {})
            caps["loras"] = _extract_combo_choices(data, "lora_name")
    except Exception:
        pass
    try:
        h3_r = await client.get(f"{base_url}/object_info/MiniMaxH3ImageToVideo")
        if h3_r.status_code == 200 and "MiniMaxH3ImageToVideo" in (h3_r.json() or {}):
            caps["has_minimax_h3_node"] = True
    except Exception:
        pass
    try:
        ref_r = await client.get(f"{base_url}/object_info/MiniMaxH3ReferenceToVideo")
        if ref_r.status_code == 200 and "MiniMaxH3ReferenceToVideo" in (ref_r.json() or {}):
            caps["has_minimax_h3_ref_node"] = True
    except Exception:
        pass
    try:
        mp_r = await client.get(f"{base_url}/object_info/ModelPatchLoader")
        if mp_r.status_code == 200:
            data = mp_r.json().get("ModelPatchLoader", {})
            caps["model_patches"] = _extract_combo_choices(data, "name")
    except Exception:
        pass
    try:
        ae_r = await client.get(f"{base_url}/object_info/AudioEncoderLoader")
        if ae_r.status_code == 200:
            data = ae_r.json().get("AudioEncoderLoader", {})
            caps["audio_encoders"] = _extract_combo_choices(data, "audio_encoder_name")
    except Exception:
        pass
    try:
        cv_r = await client.get(f"{base_url}/object_info/CLIPVisionLoader")
        if cv_r.status_code == 200:
            data = cv_r.json().get("CLIPVisionLoader", {})
            caps["clip_visions"] = _extract_combo_choices(data, "clip_name")
    except Exception:
        pass
    try:
        fk_r = await client.get(f"{base_url}/object_info/FluxKontextImageScale")
        if fk_r.status_code == 200 and "FluxKontextImageScale" in (fk_r.json() or {}):
            caps["has_flux_kontext_node"] = True
    except Exception:
        pass
    try:
        it_r = await client.get(f"{base_url}/object_info/WanInfiniteTalkToVideo")
        if it_r.status_code == 200 and "WanInfiniteTalkToVideo" in (it_r.json() or {}):
            caps["has_wan_infinitetalk_node"] = True
    except Exception:
        pass
    for node_name in ("SaveVideo", "VHS_VideoCombine"):
        try:
            vr = await client.get(f"{base_url}/object_info/{node_name}")
            if vr.status_code == 200 and node_name in (vr.json() or {}):
                caps["supports_video"] = True
                break
        except Exception:
            pass
    caps["supports_minimax_h3"] = bool(
        caps["has_minimax_h3_node"]
        and caps["supports_video"]
        and any("minimax_h3" in u.lower() for u in caps["unets"])
        and any("minimax" in c.lower() or "qwen3vl" in c.lower() for c in caps["single_clips"])
        and any("minimax_h3_video_vae" in v.lower() for v in caps["vaes"])
    )
    caps["supports_minimax_h3_ref"] = bool(
        caps.get("has_minimax_h3_ref_node")
        and caps["supports_video"]
        and any("minimax_h3" in u.lower() for u in caps["unets"])
        and any("minimax" in c.lower() or "qwen3vl" in c.lower() for c in caps["single_clips"])
        and any("minimax_h3_video_vae" in v.lower() for v in caps["vaes"])
    )
    caps["supports_flux_kontext"] = bool(
        caps["has_flux_kontext_node"]
        and any("kontext" in u.lower() for u in caps["unets"])
        and any("clip_l" in c.lower() for c in caps["clips"])
        and any("t5xxl" in c.lower() for c in caps["clips"])
        and any(v.lower() in {"ae.safetensors", "flux_vae.safetensors"} or "ae" in v.lower() for v in caps["vaes"])
    )
    caps["supports_wan_infinitetalk"] = bool(
        caps["has_wan_infinitetalk_node"]
        and caps["supports_video"]
        and any("wan2.1" in u.lower() and "i2v" in u.lower() for u in caps["unets"])
        and any("infinitetalk" in m.lower() for m in caps["model_patches"])
        and any("wav2vec2" in a.lower() for a in caps["audio_encoders"])
        and any("umt5" in c.lower() for c in caps["single_clips"])
        and any("clip_vision" in cv.lower() for cv in caps["clip_visions"])
        and any("wan" in v.lower() for v in caps["vaes"])
    )
    return caps


def _snap_comfy_dimensions(width: int, height: int) -> tuple[int, int]:
    """Scale target dimensions to Flux/SDXL-friendly multiples of 64 preserving aspect ratio."""
    w = max(512, int(width or 1080))
    h = max(512, int(height or 1920))
    if h > w:
        gen_w, gen_h = 768, 1344
    elif w > h:
        gen_w, gen_h = 1344, 768
    else:
        gen_w, gen_h = 1024, 1024
    return gen_w - (gen_w % 64), gen_h - (gen_h % 64)


def _build_default_image_workflow(
    caps: Dict[str, Any],
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    seed: int,
) -> tuple[Dict[str, Any], str]:
    """Build an API workflow for the best installed ComfyUI Z-Image, Flux UNET, or Checkpoint."""
    gen_w, gen_h = _snap_comfy_dimensions(width, height)
    checkpoints: List[str] = list(caps.get("checkpoints") or [])
    unets: List[str] = [
        u for u in (caps.get("unets") or [])
        if not any(tok in u.lower() for tok in _VIDEO_ONLY_UNET_TOKENS)
    ]
    clips: List[str] = list(caps.get("clips") or [])
    single_clips: List[str] = list(caps.get("single_clips") or []) or clips
    vaes: List[str] = [
        v for v in (caps.get("vaes") or [])
        if "audio_vae" not in v.lower() and "video_vae" not in v.lower() and v.lower() != "pixel_space"
    ]

    best_unet = _rank_model_choice(unets)
    best_ckpt = _rank_model_choice(checkpoints)

    # 1. Z-Image-Turbo / Z-Image-Base (Lumina2 CLIP + AuraFlow + ae.safetensors)
    if best_unet and ("z_image" in best_unet.lower() or "z-image" in best_unet.lower()) and single_clips and vaes:
        clip_name = next(
            (c for c in single_clips if "qwen_3_4b" in c.lower() or "gemma" in c.lower() or "lumina" in c.lower()),
            single_clips[0],
        )
        ae = next((v for v in vaes if "ae" in v.lower() or "flux" in v.lower()), vaes[0])
        is_turbo = "turbo" in best_unet.lower()
        steps = 8 if is_turbo else 24
        workflow = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": best_unet, "weight_dtype": "default"}},
            "2": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
            "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "lumina2", "device": "default"}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
            "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
            "6": {"class_type": "EmptySD3LatentImage", "inputs": {"width": gen_w, "height": gen_h, "batch_size": 1}},
            "7": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": steps,
                    "cfg": 1.0,
                    "sampler_name": "res_multistep",
                    "scheduler": "simple",
                    "denoise": 1.0,
                    "model": ["2", 0],
                    "positive": ["4", 0],
                    "negative": ["5", 0],
                    "latent_image": ["6", 0],
                },
            },
            "8": {"class_type": "VAELoader", "inputs": {"vae_name": ae}},
            "9": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["8", 0]}},
            "10": {"class_type": "SaveImage", "inputs": {"filename_prefix": "congenai_scene", "images": ["9", 0]}},
        }
        return workflow, best_unet

    # 2. Flux UNET (DualCLIPLoader + EmptySD3LatentImage + ae.safetensors)
    if best_unet and "flux" in best_unet.lower() and len(clips) >= 1 and vaes:
        t5 = next((c for c in clips if "t5" in c.lower()), clips[0])
        clip_l = next((c for c in clips if "clip_l" in c.lower()), clips[-1])
        ae = next((v for v in vaes if "ae" in v.lower() or "flux" in v.lower()), vaes[0])
        workflow = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": best_unet, "weight_dtype": "default"}},
            "2": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": t5, "clip_name2": clip_l, "type": "flux"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["2", 0]}},
            "5": {"class_type": "EmptySD3LatentImage", "inputs": {"width": gen_w, "height": gen_h, "batch_size": 1}},
            "6": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": 20,
                    "cfg": 1.0,
                    "sampler_name": "euler",
                    "scheduler": "simple",
                    "denoise": 1.0,
                    "model": ["1", 0],
                    "positive": ["3", 0],
                    "negative": ["4", 0],
                    "latent_image": ["5", 0],
                },
            },
            "7": {"class_type": "VAELoader", "inputs": {"vae_name": ae}},
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["7", 0]}},
            "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "congenai_scene", "images": ["8", 0]}},
        }
        return workflow, best_unet

    if not best_ckpt:
        raise RuntimeError(
            "ComfyUI has no checkpoints in models/checkpoints and no complete Flux UNET/CLIP/VAE setup."
        )

    is_flux_ckpt = "flux" in best_ckpt.lower()
    is_fast = any(tok in best_ckpt.lower() for tok in ("schnell", "turbo", "lightning"))
    steps = 8 if is_fast else (20 if is_flux_ckpt else 28)
    cfg = 1.0 if (is_flux_ckpt or is_fast) else 6.5
    workflow = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": best_ckpt}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": gen_w, "height": gen_h, "batch_size": 1}},
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler" if is_flux_ckpt else "dpmpp_2m_sde",
                "scheduler": "simple" if is_flux_ckpt else "karras",
                "denoise": 1.0,
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
            },
        },
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": "congenai_scene", "images": ["6", 0]}},
    }
    return workflow, best_ckpt


def _patch_custom_workflow(
    raw_workflow: Dict[str, Any],
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    seed: int,
    image_filename: Optional[str] = None,
) -> Dict[str, Any]:
    """Substitute prompt/negative/seed/dimensions placeholders or standard nodes in an API workflow."""
    if "nodes" in raw_workflow and isinstance(raw_workflow["nodes"], list):
        raise ValueError("Workflow JSON is UI graph format; export via ComfyUI File -> Export (API).")

    gen_w, gen_h = _snap_comfy_dimensions(width, height)
    wf = copy.deepcopy(raw_workflow)

    serialized = json.dumps(wf)
    used_tokens = any(
        tok in serialized
        for tok in ("{{positive_prompt}}", "{{negative_prompt}}", "{{seed}}", "{{width}}", "{{height}}")
    )

    def _replace_tokens(obj: Any) -> Any:
        if isinstance(obj, str):
            return (
                obj.replace("{{positive_prompt}}", prompt)
                .replace("{{negative_prompt}}", negative_prompt)
                .replace("{{seed}}", str(seed))
                .replace("{{width}}", str(gen_w))
                .replace("{{height}}", str(gen_h))
                .replace("{{image_path}}", image_filename or "")
            )
        if isinstance(obj, list):
            return [_replace_tokens(item) for item in obj]
        if isinstance(obj, dict):
            return {k: _replace_tokens(v) for k, v in obj.items()}
        return obj

    if used_tokens:
        wf = _replace_tokens(wf)

    # Identify positive vs negative CLIPTextEncode links on sampler nodes
    pos_node_ids: set[str] = set()
    neg_node_ids: set[str] = set()
    for node in wf.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        if isinstance(inputs.get("positive"), list) and inputs["positive"]:
            pos_node_ids.add(str(inputs["positive"][0]))
        if isinstance(inputs.get("negative"), list) and inputs["negative"]:
            neg_node_ids.add(str(inputs["negative"][0]))

    for node_id, node in wf.items():
        if not isinstance(node, dict):
            continue
        ctype = str(node.get("class_type") or "")
        inputs = node.setdefault("inputs", {})
        if not used_tokens and ctype == "CLIPTextEncode":
            title = str(node.get("_meta", {}).get("title") or "").lower()
            if str(node_id) in neg_node_ids or "neg" in title:
                inputs["text"] = negative_prompt
            elif str(node_id) in pos_node_ids or "pos" in title or not neg_node_ids:
                inputs["text"] = prompt
        elif ctype in {"KSampler", "KSamplerAdvanced", "RandomNoise"}:
            if "seed" in inputs:
                inputs["seed"] = int(seed)
            if "noise_seed" in inputs:
                inputs["noise_seed"] = int(seed)
        elif ctype in {"EmptyLatentImage", "EmptySD3LatentImage", "EmptyHunyuanLatentVideo", "EmptyWanLatentVideo"}:
            if "width" in inputs:
                inputs["width"] = gen_w
            if "height" in inputs:
                inputs["height"] = gen_h
        elif image_filename and ctype == "LoadImage" and "image" in inputs:
            inputs["image"] = image_filename

    return wf


def workflow_has_video_output(comfyui_path: Optional[str]) -> bool:
    """Return True when comfyui_path is a workflow JSON containing a video save node."""
    target = resolve_comfyui_target(comfyui_path)
    if target.mode != "workflow" or not target.exists or not target.workflow_json_path:
        return False
    try:
        with open(target.workflow_json_path, "r", encoding="utf-8") as fh:
            wf = json.load(fh)
        return isinstance(wf, dict) and any(
            isinstance(node, dict)
            and str(node.get("class_type") or "") in {"SaveVideo", "VHS_VideoCombine", "SaveWEBM"}
            for node in wf.values()
        )
    except Exception:
        return False


async def _free_local_vram_before_comfy() -> None:
    try:
        from app.services.wan_service import unload_wan_pipeline, _evict_ollama_vram_sync
        await asyncio.to_thread(unload_wan_pipeline)
        await asyncio.to_thread(_evict_ollama_vram_sync)
    except Exception:
        pass


def snap_minimax_h3_frames(duration_seconds: float, fps: int = 24) -> int:
    """Snap duration to MiniMax H3's required 17*k + 5 frame grid at 24 fps."""
    clamped = max(1.0, min(8.0, float(duration_seconds or 5.0)))
    n = max(5, int(round(clamped * fps)))
    while (n - 5) % 17 != 0:
        n += 1
    return min(175, n)


def _build_minimax_h3_video_workflow(
    caps: Dict[str, Any],
    prompt: str,
    width: int,
    height: int,
    duration: float,
    seed: int,
    uploaded_image_name: Optional[str] = None,
    uploaded_last_frame_name: Optional[str] = None,
) -> tuple[Dict[str, Any], str]:
    """Build a local MiniMax H3 Image-to-Video (8-step Turbo when LoRA present) ComfyUI workflow."""
    gen_w, gen_h = _snap_comfy_dimensions(width, height)
    frame_count = snap_minimax_h3_frames(duration, fps=24)

    unets = [u for u in (caps.get("unets") or []) if "minimax_h3" in u.lower()]
    unet_name = next((u for u in unets if "fl2va" in u.lower()), unets[0] if unets else "")
    clips = [c for c in (caps.get("single_clips") or []) if "minimax" in c.lower() or "qwen3vl" in c.lower()]
    clip_name = clips[0] if clips else ""
    vaes = list(caps.get("vaes") or [])
    video_vae = next((v for v in vaes if "minimax_h3_video_vae" in v.lower()), "")
    audio_vae = next((v for v in vaes if "minimax_h3_audio_vae" in v.lower()), "")
    loras = [l for l in (caps.get("loras") or []) if "minimax_h3_fl2v_turbo" in l.lower()]
    turbo_lora = loras[0] if loras else None

    if not (unet_name and clip_name and video_vae):
        raise RuntimeError("ComfyUI MiniMax H3 setup is missing UNET, CLIP, or Video VAE weights.")

    model_ref: list[Any] = ["1", 0]
    steps = 20
    workflow: Dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "minimax", "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": video_vae}},
    }
    if turbo_lora:
        workflow["2"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["1", 0], "lora_name": turbo_lora, "strength_model": 1.0},
        }
        model_ref = ["2", 0]
        steps = 8

    cond_inputs: Dict[str, Any] = {
        "clip": ["3", 0],
        "vae": ["4", 0],
        "prompt": prompt,
        "width": gen_w,
        "height": gen_h,
        "length": frame_count,
    }
    if uploaded_image_name:
        workflow["6"] = {"class_type": "LoadImage", "inputs": {"image": uploaded_image_name}}
        cond_inputs["first_frame"] = ["6", 0]
    if uploaded_last_frame_name:
        workflow["21"] = {"class_type": "LoadImage", "inputs": {"image": uploaded_last_frame_name}}
        cond_inputs["last_frame"] = ["21", 0]

    workflow["7"] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": cond_inputs}
    workflow["8"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}}
    workflow["9"] = {
        "class_type": "BasicScheduler",
        "inputs": {"model": model_ref, "scheduler": "simple", "steps": steps, "denoise": 1.0},
    }
    workflow["10"] = {"class_type": "BasicGuider", "inputs": {"model": model_ref, "conditioning": ["7", 0]}}
    workflow["11"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}}
    workflow["12"] = {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["11", 0],
            "guider": ["10", 0],
            "sampler": ["8", 0],
            "sigmas": ["9", 0],
            "latent_image": ["7", 1],
        },
    }
    workflow["13"] = {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["4", 0]}}

    create_video_inputs: Dict[str, Any] = {"images": ["13", 0], "fps": 24.0}
    if audio_vae:
        workflow["5"] = {"class_type": "VAELoader", "inputs": {"vae_name": audio_vae}}
        workflow["14"] = {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["12", 0], "vae": ["5", 0]}}
        create_video_inputs["audio"] = ["14", 0]

    workflow["15"] = {"class_type": "CreateVideo", "inputs": create_video_inputs}
    workflow["16"] = {
        "class_type": "SaveVideo",
        "inputs": {"video": ["15", 0], "filename_prefix": "congenai_h3", "format": "mp4", "codec": "h264"},
    }
    return workflow, unet_name


def _build_minimax_h3_reference_video_workflow(
    caps: Dict[str, Any],
    prompt: str,
    width: int,
    height: int,
    duration: float,
    seed: int,
    uploaded_ref_names: List[str],
) -> tuple[Dict[str, Any], str]:
    """Build a MiniMax H3 Reference-to-Video ComfyUI workflow using Hero/Villain/Environment sheets."""
    frame_count = snap_minimax_h3_frames(duration, fps=24)
    unets = [u for u in (caps.get("unets") or []) if "minimax_h3" in u.lower()]
    ref_unet = next((u for u in unets if "ref2v" in u.lower()), unets[0] if unets else "")
    clips = [c for c in (caps.get("single_clips") or []) if "minimax" in c.lower() or "qwen3vl" in c.lower()]
    vaes = caps.get("vaes") or []
    video_vae = next((v for v in vaes if "minimax_h3_video_vae" in v.lower()), "")
    audio_vae = next((v for v in vaes if "minimax_h3_audio_vae" in v.lower()), "")
    if not (ref_unet and clips and video_vae and uploaded_ref_names):
        raise RuntimeError("ComfyUI MiniMax H3 Reference setup is missing UNET, CLIP, Video VAE, or reference images.")

    clip_name = next((c for c in clips if "minimax" in c.lower()), clips[0])
    gen_w, gen_h = _snap_comfy_dimensions(min(width, 544), min(height, 960))
    gen_w = max(32, (gen_w // 32) * 32)
    gen_h = max(32, (gen_h // 32) * 32)

    ref_inputs: Dict[str, Any] = {
        "clip": ["2", 0],
        "prompt": prompt,
        "width": gen_w,
        "height": gen_h,
        "length": frame_count,
        "ref_image_size": "match",
        "vae": ["3", 0],
    }
    if audio_vae:
        ref_inputs["audio_vae"] = ["4", 0]

    workflow: Dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": ref_unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "minimax", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": video_vae}},
    }
    if audio_vae:
        workflow["4"] = {"class_type": "VAELoader", "inputs": {"vae_name": audio_vae}}

    for idx, img_name in enumerate(uploaded_ref_names[:9]):
        node_id = str(20 + idx)
        workflow[node_id] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
        ref_inputs[f"ref_images.ref_image_{idx}"] = [node_id, 0]

    workflow["7"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": ref_inputs}
    workflow["8"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}}
    workflow["9"] = {"class_type": "BasicScheduler", "inputs": {"scheduler": "simple", "steps": 14, "denoise": 1.0, "model": ["1", 0]}}
    workflow["10"] = {"class_type": "BasicGuider", "inputs": {"model": ["1", 0], "conditioning": ["7", 0]}}
    workflow["11"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}}
    workflow["12"] = {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["11", 0],
            "guider": ["10", 0],
            "sampler": ["8", 0],
            "sigmas": ["9", 0],
            "latent_image": ["7", 1],
        },
    }
    workflow["13"] = {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["3", 0]}}
    create_video_inputs: Dict[str, Any] = {"images": ["13", 0], "fps": 24.0}
    if audio_vae:
        workflow["14"] = {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["12", 0], "vae": ["4", 0]}}
        create_video_inputs["audio"] = ["14", 0]
    workflow["15"] = {"class_type": "CreateVideo", "inputs": create_video_inputs}
    workflow["16"] = {
        "class_type": "SaveVideo",
        "inputs": {"video": ["15", 0], "filename_prefix": "congenai_h3_ref", "format": "mp4", "codec": "h264"},
    }
    return workflow, ref_unet


def _build_flux_kontext_workflow(
    caps: Dict[str, Any],
    prompt: str,
    width: int,
    height: int,
    seed: int,
    uploaded_ref_names: List[str],
) -> tuple[Dict[str, Any], str]:
    """Build a Flux.1 Kontext Dev workflow for identity-locked scene keyframes."""
    unet_name = next((u for u in (caps.get("unets") or []) if "kontext" in u.lower()), "")
    clips = caps.get("clips") or []
    clip_l = next((c for c in clips if "clip_l" in c.lower()), "")
    t5xxl = next((c for c in clips if "t5xxl" in c.lower()), "")
    vaes = caps.get("vaes") or []
    vae_name = next((v for v in vaes if v.lower() == "ae.safetensors"), next((v for v in vaes if "ae" in v.lower() or "flux" in v.lower()), ""))
    if not (unet_name and clip_l and t5xxl and vae_name and uploaded_ref_names):
        raise RuntimeError("ComfyUI Flux Kontext setup is missing UNET, CLIP-L/T5XXL, VAE, or reference image.")

    gen_w, gen_h = _snap_comfy_dimensions(width, height)
    workflow: Dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "2": {"class_type": "DualCLIPLoader", "inputs": {"clip_name1": clip_l, "clip_name2": t5xxl, "type": "flux"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "LoadImage", "inputs": {"image": uploaded_ref_names[0]}},
    }
    scaled_img_ref: list[Any] = ["6", 0]
    if len(uploaded_ref_names) >= 2:
        workflow["7"] = {"class_type": "LoadImage", "inputs": {"image": uploaded_ref_names[1]}}
        workflow["8"] = {
            "class_type": "ImageStitch",
            "inputs": {
                "image1": ["6", 0],
                "image2": ["7", 0],
                "direction": "right",
                "match_image_size": True,
                "spacing_width": 0,
                "spacing_color": "white",
            },
        }
        scaled_img_ref = ["8", 0]

    workflow["9"] = {"class_type": "FluxKontextImageScale", "inputs": {"image": scaled_img_ref}}
    workflow["10"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["3", 0]}}
    workflow["11"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["4", 0], "latent": ["10", 0]}}
    workflow["12"] = {"class_type": "FluxGuidance", "inputs": {"conditioning": ["11", 0], "guidance": 2.5}}
    workflow["13"] = {"class_type": "EmptySD3LatentImage", "inputs": {"width": gen_w, "height": gen_h, "batch_size": 1}}
    workflow["14"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": int(seed),
            "steps": 20,
            "cfg": 1.0,
            "sampler_name": "euler",
            "scheduler": "simple",
            "denoise": 1.0,
            "model": ["1", 0],
            "positive": ["12", 0],
            "negative": ["5", 0],
            "latent_image": ["13", 0],
        },
    }
    workflow["15"] = {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["3", 0]}}
    workflow["16"] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "congenai_kontext", "images": ["15", 0]}}
    return workflow, unet_name


def _build_wan_infinitetalk_workflow(
    caps: Dict[str, Any],
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    duration: float,
    seed: int,
    uploaded_image_name: str,
    uploaded_audio_name: str,
) -> tuple[Dict[str, Any], str]:
    """Build a Wan 2.1 I2V + WanInfiniteTalkToVideo workflow for audio-synced talking shots."""
    unet_name = next((u for u in (caps.get("unets") or []) if "wan2.1" in u.lower() and "i2v" in u.lower()), "")
    patch_name = next(
        (m for m in (caps.get("model_patches") or []) if "infinitetalk" in m.lower() and "single" in m.lower()),
        next((m for m in (caps.get("model_patches") or []) if "infinitetalk" in m.lower()), ""),
    )
    clip_name = next((c for c in (caps.get("single_clips") or []) if "umt5" in c.lower()), "")
    vae_name = next((v for v in (caps.get("vaes") or []) if "wan" in v.lower()), "")
    cv_name = next((cv for cv in (caps.get("clip_visions") or []) if "clip_vision" in cv.lower()), "")
    ae_name = next((a for a in (caps.get("audio_encoders") or []) if "wav2vec2" in a.lower()), "")
    if not (unet_name and patch_name and clip_name and vae_name and cv_name and ae_name):
        raise RuntimeError("ComfyUI Wan InfiniteTalk setup is missing required weights.")

    gen_w, gen_h = _snap_comfy_dimensions(min(width, 544), min(height, 960))
    raw_frames = max(25, int(round(max(2.0, float(duration)) * 24)))
    frame_count = ((raw_frames - 1 + 3) // 4) * 4 + 1  # Wan 4k+1 grid

    neg = negative_prompt or (
        "static mouth, closed mouth, distorted face, extra limbs, blurry, cartoon, plastic skin, text, watermark"
    )
    workflow: Dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
        "2": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "3": {"class_type": "ModelPatchLoader", "inputs": {"name": patch_name}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "wan", "device": "default"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
        "6": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": cv_name}},
        "7": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": ae_name}},
        "8": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 0]}},
        "9": {"class_type": "CLIPTextEncode", "inputs": {"text": neg, "clip": ["4", 0]}},
        "10": {"class_type": "LoadImage", "inputs": {"image": uploaded_image_name}},
        "11": {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["6", 0], "image": ["10", 0], "crop": "center"}},
        "12": {"class_type": "LoadAudio", "inputs": {"audio": uploaded_audio_name}},
        "13": {"class_type": "AudioEncoderEncode", "inputs": {"audio_encoder": ["7", 0], "audio": ["12", 0]}},
        "14": {
            "class_type": "WanInfiniteTalkToVideo",
            "inputs": {
                "mode": "single_speaker",
                "model": ["2", 0],
                "model_patch": ["3", 0],
                "positive": ["8", 0],
                "negative": ["9", 0],
                "vae": ["5", 0],
                "width": gen_w,
                "height": gen_h,
                "length": frame_count,
                "audio_encoder_output_1": ["13", 0],
                "motion_frame_count": 9,
                "audio_scale": 1.0,
                "clip_vision_output": ["11", 0],
                "start_image": ["10", 0],
            },
        },
        "15": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": 14,
                "cfg": 5.0,
                "sampler_name": "uni_pc",
                "scheduler": "simple",
                "denoise": 1.0,
                "model": ["14", 0],
                "positive": ["14", 1],
                "negative": ["14", 2],
                "latent_image": ["14", 3],
            },
        },
        "16": {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["5", 0]}},
        "17": {"class_type": "CreateVideo", "inputs": {"images": ["16", 0], "fps": 24.0, "audio": ["12", 0]}},
        "18": {
            "class_type": "SaveVideo",
            "inputs": {"video": ["17", 0], "filename_prefix": "congenai_inftalk", "format": "mp4", "codec": "h264"},
        },
    }
    return workflow, unet_name


def get_gpu_telemetry() -> Optional[Dict[str, Any]]:
    """Query local NVIDIA GPU temperature and power status via nvidia-smi."""
    import subprocess

    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,power.draw,power.limit",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
        if len(parts) < 4:
            return None
        temp_c = float(parts[1])
        power_draw = float(parts[2])
        power_limit = float(parts[3])
        return {
            "name": parts[0],
            "temp_c": int(round(temp_c)),
            "power_draw_w": round(power_draw, 1),
            "power_limit_w": round(power_limit, 1),
            "power_warning": power_limit > 475.0,
        }
    except Exception:
        return None


async def _wait_for_gpu_cool_if_hot(
    threshold_c: int = 80, target_c: int = 72, max_wait_s: int = 90
) -> None:
    """Pause briefly before heavy ComfyUI video generation if GPU temp exceeds threshold."""
    if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return
    info = await asyncio.to_thread(get_gpu_telemetry)
    if not info or info["temp_c"] < threshold_c:
        return
    await log_manager.broadcast(
        f"🌡️ [ThermalGuard] GPU at {info['temp_c']}°C (>= {threshold_c}°C); cooling toward {target_c}°C...",
        agent="ComfyUIVideo",
    )
    waited = 0
    while waited < max_wait_s:
        await asyncio.sleep(10)
        waited += 10
        cur = await asyncio.to_thread(get_gpu_telemetry)
        if not cur or cur["temp_c"] <= target_c:
            break


_COMFY_GPU_LOCKS: Dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


def _get_comfy_gpu_lock() -> asyncio.Lock:
    """Serialize all ComfyUI GPU workflows (1 at a time) per active event loop."""
    loop = asyncio.get_running_loop()
    lock = _COMFY_GPU_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _COMFY_GPU_LOCKS[loop] = lock
    return lock


class ComfyUIService:
    """Async client for executing ComfyUI workflows and saving generated images/videos."""

    def __init__(self, timeout_seconds: float = 600.0):
        self.timeout_seconds = timeout_seconds

    async def supports_video_generation(self, comfyui_path: Optional[str] = None) -> bool:
        """Return True if comfyui_path points to a video workflow JSON or a server with MiniMax H3."""
        if workflow_has_video_output(comfyui_path):
            return True
        target = resolve_comfyui_target(comfyui_path)
        if not target.raw and os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
            return False
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(f"{target.base_url}/system_stats")
                if r.status_code != 200:
                    return False
                caps = await _discover_server_capabilities(target.base_url, client)
                return bool(caps.get("supports_minimax_h3"))
        except Exception:
            return False

    async def upload_image(self, base_url: str, image_path: str) -> str:
        """Upload a local image into ComfyUI's input directory and return its server filename."""
        import io
        ext = os.path.splitext(image_path)[1].lower() or ".png"
        filename = f"congen_{uuid.uuid4().hex[:10]}.png"
        try:
            with Image.open(image_path) as im:
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="PNG")
                img_bytes = buf.getvalue()
        except Exception as exc:
            raise ValueError(f"Invalid or unreadable reference image '{image_path}': {exc}") from exc
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{base_url}/upload/image",
                files={"image": (filename, img_bytes, "image/png")},
                data={"overwrite": "true"},
            )
            resp.raise_for_status()
            return str((resp.json() or {}).get("name") or filename)

    async def ensure_server_ready(
        self,
        target: ComfyUITarget,
        startup_timeout: float = 45.0,
    ) -> str:
        if target.raw and not target.exists:
            raise FileNotFoundError(f"Configured ComfyUI path does not exist: {target.raw}")

        async with httpx.AsyncClient(timeout=4.0) as client:
            try:
                r = await client.get(f"{target.base_url}/system_stats")
                if r.status_code == 200:
                    return target.base_url
            except Exception:
                pass

        is_testing = os.getenv("TESTING", "").lower() in ("true", "1", "yes")
        if target.mode == "install_dir" and target.main_py and target.python_exe and not is_testing:
            if not getattr(settings, "ALLOW_COMFYUI_AUTO_LAUNCH", False) or not is_approved_comfyui_install_dir(target.install_dir):
                raise PermissionError(
                    f"Auto-launching ComfyUI from unapproved path '{target.install_dir}' is disabled. "
                    "Start ComfyUI manually on http://127.0.0.1:8188 or register it in APPROVED_COMFYUI_ROOTS with ALLOW_COMFYUI_AUTO_LAUNCH=true."
                )
            await _free_local_vram_before_comfy()
            parsed = urlparse(target.base_url)
            listen_host = parsed.hostname or "127.0.0.1"
            listen_port = parsed.port or 8188
            proc = _COMFY_PROCS.get(target.base_url)
            if proc is None or proc.poll() is not None:
                logger.info(
                    "Auto-starting ComfyUI from %s (%s) on %s:%s",
                    target.main_py,
                    target.python_exe,
                    listen_host,
                    listen_port,
                )
                proc = subprocess.Popen(
                    [target.python_exe, target.main_py, "--listen", listen_host, "--port", str(listen_port)],
                    cwd=os.path.dirname(target.main_py),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                _COMFY_PROCS[target.base_url] = proc

            deadline = time.monotonic() + startup_timeout
            async with httpx.AsyncClient(timeout=3.0) as client:
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError(f"ComfyUI exited unexpectedly (code={proc.returncode}) at {target.main_py}")
                    try:
                        r = await client.get(f"{target.base_url}/system_stats")
                        if r.status_code == 200:
                            return target.base_url
                    except Exception:
                        pass
                    await asyncio.sleep(1.5)

        raise RuntimeError(
            f"ComfyUI server is not reachable at {target.base_url}. "
            + (
                f"Start ComfyUI at '{target.raw}' or configure a running ComfyUI URL."
                if target.raw
                else "Start ComfyUI on port 8188 or configure a valid ComfyUI path/URL."
            )
        )

    async def free_vram(self, comfyui_path: Optional[str] = None) -> None:
        target = resolve_comfyui_target(comfyui_path)
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    f"{target.base_url}/free",
                    json={"unload_models": True, "free_memory": True},
                )
        except Exception as exc:
            logger.debug("ComfyUI /free skipped (%s): %s", target.base_url, exc)

    async def _run_workflow_and_download(
        self,
        base_url: str,
        workflow: Dict[str, Any],
        output_dir: str,
        allowed_exts: tuple[str, ...],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> str:
        async with _get_comfy_gpu_lock():
            return await self._run_workflow_and_download_locked(
                base_url=base_url,
                workflow=workflow,
                output_dir=output_dir,
                allowed_exts=allowed_exts,
                cancel_check=cancel_check,
            )

    async def _run_workflow_and_download_locked(
        self,
        base_url: str,
        workflow: Dict[str, Any],
        output_dir: str,
        allowed_exts: tuple[str, ...],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> str:
        os.makedirs(output_dir, exist_ok=True)
        client_id = uuid.uuid4().hex
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{base_url}/prompt",
                json={"prompt": workflow, "client_id": client_id},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"ComfyUI rejected workflow ({resp.status_code}): {resp.text[:400]}")
            prompt_id = (resp.json() or {}).get("prompt_id")
            if not prompt_id:
                raise RuntimeError("ComfyUI did not return a prompt_id")

            start_ts = time.monotonic()
            deadline = start_ts + self.timeout_seconds
            last_heartbeat = start_ts
            entry: Optional[Dict[str, Any]] = None
            while time.monotonic() < deadline:
                if cancel_check and cancel_check():
                    try:
                        await client.post(f"{base_url}/interrupt")
                    except Exception:
                        pass
                    raise RuntimeError("Cancelled while waiting for ComfyUI execution")

                now_ts = time.monotonic()
                if (now_ts - last_heartbeat) >= 30.0:
                    last_heartbeat = now_ts
                    elapsed = int(now_ts - start_ts)
                    try:
                        from app.core.logging import log_manager
                        await log_manager.broadcast(
                            f"⏳ [ComfyUI] Still rendering... ({elapsed // 60}m {elapsed % 60:02d}s elapsed)",
                            agent="ComfyUIVideo",
                        )
                    except Exception:
                        pass

                hist_r = await client.get(f"{base_url}/history/{prompt_id}")
                if hist_r.status_code == 200:
                    hist_data = hist_r.json() or {}
                    if prompt_id in hist_data:
                        entry = hist_data[prompt_id]
                        status_info = entry.get("status") or {}
                        if status_info.get("status_str") == "error":
                            raise RuntimeError(f"ComfyUI execution failed: {status_info.get('messages')}")
                        if entry.get("outputs"):
                            break
                await asyncio.sleep(0.75)

            if not entry or not entry.get("outputs"):
                try:
                    await client.post(f"{base_url}/queue", json={"delete": [prompt_id]})
                    await client.post(f"{base_url}/interrupt")
                except Exception:
                    pass
                raise TimeoutError(f"ComfyUI workflow timed out after {self.timeout_seconds}s")

            chosen: Optional[Dict[str, str]] = None
            for node_out in entry["outputs"].values():
                if not isinstance(node_out, dict):
                    continue
                for key in ("audio", "videos", "gifs", "images"):
                    items = node_out.get(key)
                    if not isinstance(items, list):
                        continue
                    for item in items:
                        if not isinstance(item, dict) or not item.get("filename"):
                            continue
                        fname = str(item["filename"])
                        if fname.lower().endswith(allowed_exts):
                            chosen = item
                            break
                    if chosen:
                        break
                if chosen:
                    break

            if not chosen:
                raise RuntimeError("ComfyUI completed workflow without producing expected output media.")

            query = urlencode(
                {
                    "filename": chosen["filename"],
                    "subfolder": chosen.get("subfolder", ""),
                    "type": chosen.get("type", "output"),
                }
            )
            dl_r = await client.get(f"{base_url}/view?{query}", timeout=60.0)
            dl_r.raise_for_status()
            if len(dl_r.content) < 100:
                raise RuntimeError("ComfyUI returned empty output artifact")

            ext = os.path.splitext(chosen["filename"])[1] or allowed_exts[0]
            out_path = os.path.join(output_dir, f"comfy_{uuid.uuid4().hex}{ext}")
            with open(out_path, "wb") as fh:
                fh.write(dl_r.content)
            return out_path

    async def generate_image(
        self,
        prompt: str,
        negative_prompt: str = "",
        width: int = 1080,
        height: int = 1920,
        seed: int = 42,
        comfyui_path: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        free_after: bool = False,
    ) -> Dict[str, Any]:
        target = resolve_comfyui_target(comfyui_path)
        await _wait_for_gpu_cool_if_hot()
        await _free_local_vram_before_comfy()
        base_url = await self.ensure_server_ready(target)

        if target.mode == "workflow" and target.workflow_json_path:
            with open(target.workflow_json_path, "r", encoding="utf-8") as fh:
                raw_wf = json.load(fh)
            workflow = _patch_custom_workflow(
                raw_wf,
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                seed=seed,
            )
            model_label = os.path.basename(target.workflow_json_path)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                caps = await _discover_server_capabilities(base_url, client)
            workflow, model_label = _build_default_image_workflow(
                caps=caps,
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                seed=seed,
            )

        out_dir = os.path.join(settings.ASSETS_DIR, "images")
        raw_path = await self._run_workflow_and_download(
            base_url=base_url,
            workflow=workflow,
            output_dir=out_dir,
            allowed_exts=_IMAGE_EXTS,
            cancel_check=cancel_check,
        )

        # Normalize saved image cleanly to JPEG at target aspect dimensions
        jpg_path = os.path.join(out_dir, f"{uuid.uuid4().hex}.jpg")
        try:
            with Image.open(raw_path) as im:
                rgb = im.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
                rgb.save(jpg_path, format="JPEG", quality=95)
            if os.path.exists(raw_path) and raw_path != jpg_path:
                os.remove(raw_path)
        except Exception:
            jpg_path = raw_path

        if free_after:
            await self.free_vram(comfyui_path)

        return {
            "path": jpg_path,
            "provider": "comfyui",
            "model": model_label,
            "width": width,
            "height": height,
            "seed": seed,
            "base_url": base_url,
        }

    async def generate_video(
        self,
        prompt: str,
        negative_prompt: str = "",
        width: int = 768,
        height: int = 1344,
        duration: float = 5.0,
        seed: int = 42,
        image_path: Optional[str] = None,
        reference_images: Optional[List[str]] = None,
        comfyui_path: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        free_after: bool = True,
    ) -> Dict[str, Any]:
        target = resolve_comfyui_target(comfyui_path)
        await _wait_for_gpu_cool_if_hot()
        await _free_local_vram_before_comfy()
        base_url = await self.ensure_server_ready(target)

        uploaded_name: Optional[str] = None
        if image_path and os.path.isfile(image_path):
            uploaded_name = await self.upload_image(base_url, image_path)

        valid_refs = [p for p in (reference_images or []) if p and os.path.isfile(str(p))]

        if target.mode == "workflow" and target.workflow_json_path:
            with open(target.workflow_json_path, "r", encoding="utf-8") as fh:
                raw_wf = json.load(fh)
            workflow = _patch_custom_workflow(
                raw_wf,
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                seed=seed,
                image_filename=uploaded_name,
            )
            model_label = os.path.basename(target.workflow_json_path)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                caps = await _discover_server_capabilities(base_url, client)
            if valid_refs and caps.get("supports_minimax_h3_ref"):
                uploaded_refs: List[str] = []
                for ref_path in valid_refs[:4]:
                    uploaded_refs.append(await self.upload_image(base_url, str(ref_path)))
                workflow, model_label = _build_minimax_h3_reference_video_workflow(
                    caps=caps,
                    prompt=prompt,
                    width=width,
                    height=height,
                    duration=duration,
                    seed=seed,
                    uploaded_ref_names=uploaded_refs,
                )
            elif caps.get("supports_minimax_h3"):
                workflow, model_label = _build_minimax_h3_video_workflow(
                    caps=caps,
                    prompt=prompt,
                    width=width,
                    height=height,
                    duration=duration,
                    seed=seed,
                    uploaded_image_name=uploaded_name,
                )
            else:
                raise RuntimeError(
                    "ComfyUI server does not have local MiniMax H3 video models/nodes or a video workflow JSON."
                )

        out_dir = os.path.join(settings.ASSETS_DIR, "videos", "comfyui")
        vid_path = await self._run_workflow_and_download(
            base_url=base_url,
            workflow=workflow,
            output_dir=out_dir,
            allowed_exts=_VIDEO_EXTS,
            cancel_check=cancel_check,
        )
        if free_after:
            await self.free_vram(comfyui_path)
        return {
            "path": vid_path,
            "provider": "comfyui",
            "model": model_label,
            "width": width,
            "height": height,
            "seed": seed,
            "base_url": base_url,
        }

    async def upload_audio(self, base_url: str, audio_path: str) -> str:
        """Upload/copy an audio file into ComfyUI's input directory and return its filename."""
        import shutil

        if not os.path.isfile(audio_path):
            raise FileNotFoundError(f"Audio file not found: {audio_path}")
        orig_name = f"congen_aud_{uuid.uuid4().hex[:10]}{os.path.splitext(audio_path)[1] or '.mp3'}"
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                with open(audio_path, "rb") as fh:
                    resp = await client.post(
                        f"{base_url}/upload/image",
                        files={"image": (orig_name, fh, "application/octet-stream")},
                        data={"overwrite": "true"},
                    )
                if resp.status_code < 400:
                    return (resp.json() or {}).get("name") or orig_name
        except Exception:
            pass

        shared_input = os.path.join(
            os.path.expanduser("~"), "AppData", "Local", "Comfy-Desktop", "ComfyUI-Shared", "input"
        )
        if os.path.isdir(shared_input):
            dest = os.path.join(shared_input, orig_name)
            shutil.copy2(audio_path, dest)
            return orig_name
        raise RuntimeError(f"Unable to upload audio '{audio_path}' to ComfyUI input directory.")

    @staticmethod
    def extract_last_frame(video_path: str) -> Optional[str]:
        """Extract the final frame of a rendered MP4 clip for seamless scene-to-scene chaining."""
        import subprocess
        from app.services.video_service import resolve_ffmpeg_exe

        if not video_path or not os.path.isfile(video_path):
            return None
        ffmpeg_exe = resolve_ffmpeg_exe()
        out_dir = os.path.join(settings.ASSETS_DIR, "images")
        os.makedirs(out_dir, exist_ok=True)
        out_jpg = os.path.join(out_dir, f"lastframe_{uuid.uuid4().hex[:10]}.jpg")
        try:
            proc = subprocess.run(
                [ffmpeg_exe, "-y", "-sseof", "-0.12", "-i", video_path, "-frames:v", "1", "-q:v", "2", out_jpg],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and os.path.isfile(out_jpg) and os.path.getsize(out_jpg) > 500:
                return out_jpg
        except Exception as exc:
            logger.debug("extract_last_frame skipped (%s): %s", video_path, exc)
        return None

    async def generate_kontext_keyframe(
        self,
        prompt: str,
        reference_images: List[str],
        width: int = 544,
        height: int = 960,
        seed: int = 42,
        comfyui_path: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        free_after: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Generate an identity-locked scene keyframe via Flux.1 Kontext if available."""
        valid_refs = [p for p in (reference_images or []) if p and os.path.isfile(str(p))]
        if not valid_refs:
            return None
        target = resolve_comfyui_target(comfyui_path)
        await _free_local_vram_before_comfy()
        base_url = await self.ensure_server_ready(target)
        async with httpx.AsyncClient(timeout=10.0) as client:
            caps = await _discover_server_capabilities(base_url, client)
        if not caps.get("supports_flux_kontext"):
            return None

        uploaded_refs: List[str] = []
        for rp in valid_refs[:2]:
            uploaded_refs.append(await self.upload_image(base_url, rp))

        workflow, model_label = _build_flux_kontext_workflow(
            caps=caps,
            prompt=prompt,
            width=width,
            height=height,
            seed=seed,
            uploaded_ref_names=uploaded_refs,
        )
        out_dir = os.path.join(settings.ASSETS_DIR, "images")
        raw_path = await self._run_workflow_and_download(
            base_url=base_url,
            workflow=workflow,
            output_dir=out_dir,
            allowed_exts=_IMAGE_EXTS,
            cancel_check=cancel_check,
        )
        jpg_path = os.path.join(out_dir, f"{uuid.uuid4().hex}.jpg")
        try:
            with Image.open(raw_path) as im:
                im.convert("RGB").resize((width, height), Image.Resampling.LANCZOS).save(jpg_path, format="JPEG", quality=95)
            if os.path.exists(raw_path) and raw_path != jpg_path:
                os.remove(raw_path)
        except Exception:
            jpg_path = raw_path
        if free_after:
            await self.free_vram(comfyui_path)
        return {"path": jpg_path, "provider": "comfyui_kontext", "model": model_label, "width": width, "height": height}

    async def generate_infinitetalk_video(
        self,
        prompt: str,
        image_path: str,
        audio_path: str,
        negative_prompt: str = "",
        width: int = 544,
        height: int = 960,
        duration: float = 5.0,
        seed: int = 42,
        comfyui_path: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        free_after: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Render a syllable-synced talking video via Wan 2.1 + WanInfiniteTalkToVideo if available."""
        if not (image_path and os.path.isfile(image_path) and audio_path and os.path.isfile(audio_path)):
            return None
        target = resolve_comfyui_target(comfyui_path)
        await _wait_for_gpu_cool_if_hot()
        await _free_local_vram_before_comfy()
        base_url = await self.ensure_server_ready(target)
        async with httpx.AsyncClient(timeout=10.0) as client:
            caps = await _discover_server_capabilities(base_url, client)
        if not caps.get("supports_wan_infinitetalk"):
            return None

        up_img = await self.upload_image(base_url, image_path)
        up_aud = await self.upload_audio(base_url, audio_path)
        workflow, model_label = _build_wan_infinitetalk_workflow(
            caps=caps,
            prompt=prompt,
            negative_prompt=negative_prompt,
            width=width,
            height=height,
            duration=duration,
            seed=seed,
            uploaded_image_name=up_img,
            uploaded_audio_name=up_aud,
        )
        out_dir = os.path.join(settings.ASSETS_DIR, "videos")
        clip_path = await self._run_workflow_and_download(
            base_url=base_url,
            workflow=workflow,
            output_dir=out_dir,
            allowed_exts=_VIDEO_EXTS,
            cancel_check=cancel_check,
        )
        if free_after:
            await self.free_vram(comfyui_path)
        return {
            "path": clip_path,
            "provider": "comfyui_infinitetalk",
            "model": model_label,
            "width": width,
            "height": height,
            "seed": seed,
            "base_url": base_url,
        }

    @staticmethod
    def build_music_prompt(topic_hint: str = "", music_style: str = "auto", duration: float = 12.0) -> str:
        """Build a content-aware instrumental music score prompt for ComfyUI."""
        combined = f"{topic_hint} {music_style}".lower()
        if any(k in combined for k in ("medieval", "knight", "armor", "castle", "sword", "war", "battle", "epic", "viking", "spartan")):
            return (
                "Epic orchestral medieval war score, deep war drums, resonant brass horns, "
                "tense cinematic strings, heroic battle atmosphere, instrumental background music only, no vocals"
            )
        if any(k in combined for k in ("stoic", "discipline", "gym", "workout", "dark", "sigma", "mindset", "focus")):
            return (
                "Deep atmospheric dark cinematic film score, low cello ostinato, subtle pulse bass, "
                "solemn ambient synth pads, intense motivational tension, instrumental only, no vocals"
            )
        if any(k in combined for k in ("history", "mystery", "space", "cosmos", "science", "documentary")):
            return (
                "Cinematic documentary underscore, warm analog synth textures, plucked strings, "
                "subtle evolving ambient pads, curious dramatic mood, instrumental only, no vocals"
            )
        if any(k in combined for k in ("funny", "comedy", "cartoon", "upbeat", "news", "happy")):
            return (
                "Playful upbeat pizzicato strings, light percussion groove, bouncy quirky instrumental underscore, no vocals"
            )
        return (
            "Cinematic atmospheric film score, warm piano and strings, subtle low percussion, "
            "emotional storytelling background music, instrumental only, no vocals"
        )

    async def generate_music(
        self,
        prompt: str,
        duration: float = 12.0,
        seed: int = 42,
        comfyui_path: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        free_after: bool = True,
    ) -> Dict[str, Any]:
        """Generate a content-aware instrumental musical score using local ComfyUI audio capabilities."""
        target = resolve_comfyui_target(comfyui_path)
        await _wait_for_gpu_cool_if_hot()
        await _free_local_vram_before_comfy()
        base_url = await self.ensure_server_ready(target)

        async with httpx.AsyncClient(timeout=10.0) as client:
            caps = await _discover_server_capabilities(base_url, client)

        audio_vae = next((v for v in (caps.get("vaes") or []) if "minimax_h3_audio_vae" in v.lower()), "")
        unets = [u for u in (caps.get("unets") or []) if "minimax_h3" in u.lower()]
        clips = [c for c in (caps.get("single_clips") or []) if "minimax" in c.lower() or "qwen3vl" in c.lower()]

        if not (caps.get("supports_minimax_h3") and audio_vae and unets and clips):
            raise RuntimeError(
                "ComfyUI server does not have MiniMax H3 audio VAE / UNET / CLIP weights ready for musical score generation."
            )

        frame_count = snap_minimax_h3_frames(min(max(3.0, float(duration)), 12.0), fps=24)
        loras = [l for l in (caps.get("loras") or []) if "minimax_h3_fl2v_turbo" in l.lower()]
        steps = 8 if loras else 16
        cfg = 1.0 if loras else 3.5

        workflow: Dict[str, Any] = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unets[0], "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clips[0], "type": "minimax", "device": "default"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": audio_vae}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
            "5": {"class_type": "CLIPTextEncode", "inputs": {"text": "vocals, singing, speech, talking, noise, clipping", "clip": ["2", 0]}},
            "6": {"class_type": "EmptyMiniMaxH3LatentAV", "inputs": {"width": 256, "height": 256, "length": frame_count}},
            "7": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": int(seed),
                    "steps": steps,
                    "cfg": cfg,
                    "sampler_name": "euler",
                    "scheduler": "simple",
                    "denoise": 1.0,
                    "model": ["10", 0] if loras else ["1", 0],
                    "positive": ["4", 0],
                    "negative": ["5", 0],
                    "latent_image": ["6", 0],
                },
            },
            "8": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
            "9": {"class_type": "SaveAudioMP3", "inputs": {"audio": ["8", 0], "filename_prefix": "congenai_score", "quality": "V0"}},
        }
        if loras:
            workflow["10"] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {"model": ["1", 0], "lora_name": loras[0], "strength_model": 1.0},
            }

        out_dir = os.path.join(settings.ASSETS_DIR, "audio")
        os.makedirs(out_dir, exist_ok=True)
        audio_path = await self._run_workflow_and_download(
            base_url=base_url,
            workflow=workflow,
            output_dir=out_dir,
            allowed_exts=_AUDIO_EXTS,
            cancel_check=cancel_check,
        )
        if free_after:
            await self.free_vram(comfyui_path)
        return {
            "path": audio_path,
            "provider": "comfyui",
            "model": unets[0],
            "prompt": prompt,
            "base_url": base_url,
        }
