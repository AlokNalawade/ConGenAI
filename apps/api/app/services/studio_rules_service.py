"""Live DB/JSON-backed Studio Rules tuned on the fly by local Qwen without modifying Python files."""

import json
import os
import re
from typing import Any, Dict, List

from app.core.config import settings

DEFAULT_STUDIO_RULES: Dict[str, Any] = {
    "visual_style_directive": "",
    "negative_prompt_extra": "",
    "dialogue_tone_directive": "",
    "drama_scene_cooldown_seconds": 90,
    "prefer_flux_kontext_keyframes": True,
    "enable_wan_infinitetalk": False,
    "custom_notes": "",
}


def _rules_file_path() -> str:
    data_dir = os.path.dirname(os.path.abspath(settings.ASSETS_DIR))
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "studio_rules.json")


def get_studio_rules() -> Dict[str, Any]:
    path = _rules_file_path()
    rules = dict(DEFAULT_STUDIO_RULES)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                for k, default_val in DEFAULT_STUDIO_RULES.items():
                    if k in loaded and loaded[k] is not None:
                        if isinstance(default_val, bool):
                            rules[k] = bool(loaded[k])
                        elif isinstance(default_val, int):
                            rules[k] = max(0, min(600, int(loaded[k])))
                        else:
                            rules[k] = str(loaded[k]).strip()[:1200]
        except Exception:
            pass
    return rules


def save_studio_rules(updates: Dict[str, Any]) -> Dict[str, Any]:
    current = get_studio_rules()
    for k, default_val in DEFAULT_STUDIO_RULES.items():
        if k not in updates or updates[k] is None:
            continue
        if isinstance(default_val, bool):
            current[k] = bool(updates[k])
        elif isinstance(default_val, int):
            current[k] = max(0, min(600, int(updates[k])))
        else:
            current[k] = str(updates[k]).strip()[:1200]
    path = _rules_file_path()
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(current, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)
    return current


def reset_studio_rules() -> Dict[str, Any]:
    return save_studio_rules(dict(DEFAULT_STUDIO_RULES))


async def apply_qwen_instruction(instruction: str) -> Dict[str, Any]:
    """Use local Qwen LLM to translate a natural-language instruction into safe Studio Rule updates."""
    from app.services.llm_service import LLMService

    clean_inst = (instruction or "").strip()
    if len(clean_inst) < 3:
        raise ValueError("Instruction must be at least 3 characters.")

    current = get_studio_rules()
    system_prompt = (
        "You are ConGenAI's Live Studio Rules Configurator. "
        "Given the current Studio Rules JSON and a user instruction, return ONLY a JSON object containing:\n"
        '1. "updates": a dictionary with ONLY the keys from the schema that should be created or updated:\n'
        '   - "visual_style_directive" (string): global wardrobe, glamour, lens, lighting, or framing rules applied to every scene.\n'
        '   - "negative_prompt_extra" (string): comma-separated terms to avoid in image/video generation.\n'
        '   - "dialogue_tone_directive" (string): rules for script/dialogue tone, pacing, or emotion.\n'
        '   - "drama_scene_cooldown_seconds" (integer 0..600): GPU cooling pause between Drama scenes.\n'
        '   - "prefer_flux_kontext_keyframes" (boolean): whether to use Flux Kontext for identity-locked keyframes.\n'
        '   - "enable_wan_infinitetalk" (boolean): whether to run WanInfiniteTalk audio lip-sync.\n'
        '   - "custom_notes" (string): concise summary of active user preferences.\n'
        '2. "summary": 1-sentence plain-English summary of what you changed.\n'
        "Preserve existing non-conflicting directives when adding new ones."
    )
    user_payload = json.dumps(
        {"current_rules": current, "user_instruction": clean_inst},
        ensure_ascii=False,
        indent=2,
    )
    raw = await LLMService().generate(system_prompt, user_payload, json_mode=True)
    raw_s = str(raw or "").strip()
    if raw_s.startswith("```"):
        raw_s = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_s, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(raw_s)
    except Exception:
        m = re.search(r"\{.*\}", raw_s, re.DOTALL)
        parsed = json.loads(m.group(0)) if m else {}

    updates = parsed.get("updates") if isinstance(parsed, dict) and isinstance(parsed.get("updates"), dict) else {}
    filtered_updates = {k: v for k, v in updates.items() if k in DEFAULT_STUDIO_RULES}
    if not filtered_updates:
        filtered_updates = {"visual_style_directive": clean_inst, "custom_notes": clean_inst}
    updated = save_studio_rules(filtered_updates)
    changed_keys: List[str] = [k for k in filtered_updates if current.get(k) != updated.get(k)]
    return {
        "rules": updated,
        "changed_keys": changed_keys or list(filtered_updates.keys()),
        "summary": str((parsed or {}).get("summary") or f"Updated studio rules from: {clean_inst}").strip(),
    }
