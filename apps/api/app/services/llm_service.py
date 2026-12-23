from typing import Optional
import json
import httpx

from app.core.config import settings
from app.core.logging import log_manager


class LLMService:
    """Native Ollama client. Uses Ollama's /api endpoints locally."""

    def __init__(self):
        self.host = settings.OLLAMA_HOST.rstrip("/")
        self.default_model = settings.DEFAULT_MODEL or settings.LLM_DEFAULT_MODEL
        self.timeout = httpx.Timeout(180.0, connect=10.0)

    async def _get_tags(self) -> list[str]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(f"{self.host}/api/tags")
            response.raise_for_status()
            payload = response.json()
        return [
            item.get("name") or item.get("model")
            for item in payload.get("models", [])
            if item.get("name") or item.get("model")
        ]

    async def _resolve_model(self, model: str) -> str:
        # Keep the requested model exact. Never silently substitute a different model.
        target = model or self.default_model
        try:
            available = await self._get_tags()
            if available and target not in available:
                logger_message = (
                    f"Requested Ollama model '{target}' is not installed. "
                    f"Available models: {', '.join(available)}"
                )
                raise RuntimeError(logger_message)
        except httpx.HTTPError:
            # Let the actual generation request report the connection/server error.
            pass
        return target

    async def get_available_models(self) -> list[str]:
        try:
            return await self._get_tags()
        except Exception as exc:
            print(f"Error fetching Ollama models: {exc}")
            return []

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        model: str = None,
        json_mode: bool = False,
        temperature: Optional[float] = None,
    ):
        model_to_use = await self._resolve_model(model or self.default_model)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload = {
            "model": model_to_use,
            "messages": messages,
            "stream": False,
        }
        if json_mode:
            payload["format"] = "json"
        if temperature is not None:
            payload["options"] = {"temperature": float(temperature)}

        await log_manager.broadcast(
            f"🦙 [OLLAMA REQUEST] model={model_to_use}",
            agent="LLMService",
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.host}/api/chat", json=payload)
                response.raise_for_status()
                result = response.json()
            content = (result.get("message") or {}).get("content", "")
            if not content:
                raise RuntimeError("Ollama returned an empty message.")
            await log_manager.broadcast(
                f"🦙 [OLLAMA RESPONSE] model={model_to_use} chars={len(content)}",
                agent="LLMService",
            )
            return json.loads(content) if json_mode else content
        except Exception as exc:
            if not settings.ALLOW_QA_FALLBACK:
                raise RuntimeError(
                    f"Ollama generation failed for model {model_to_use} at {self.host}: {type(exc).__name__}: {exc}"
                ) from exc
            mock_res = self._get_mock_response(system_prompt, json_mode)
            mock_str = json.dumps(mock_res, indent=2) if isinstance(mock_res, dict) else str(mock_res)
            await log_manager.broadcast(
                f"⚠️ Ollama request failed; using QA fallback output ({len(mock_str)} chars)",
                agent="LLMService",
            )
            return mock_res

    def _get_mock_response(self, system_prompt: str, json_mode: bool):
        if not json_mode:
            return "This is a mocked response because the local Ollama request failed."

        if "Research" in system_prompt:
            return {
                "summary": "Mocked research summary.",
                "key_points": ["Point 1", "Point 2"],
                "hooks": ["Did you know..."],
            }
        if "Scriptwriter" in system_prompt:
            return {
                "hook": "Mock hook",
                "body": "Mock body text",
                "cta": "Like and subscribe!",
                "estimated_duration": 30,
                "word_count": 50,
            }
        if "Director" in system_prompt or "Scene" in system_prompt:
            return {
                "scenes": [
                    {
                        "scene_number": 1,
                        "duration": 5.0,
                        "narration": "This is scene 1",
                        "visual_description": "A beautiful landscape",
                        "visual_prompt": "Beautiful landscape, 4k",
                    }
                ]
            }
        return {}
