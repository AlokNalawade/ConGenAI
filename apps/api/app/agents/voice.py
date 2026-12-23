from app.services.tts_service import TTSService
from app.core.config import settings
from app.core.logging import log_manager

class VoiceAgent:
    def __init__(self):
        self.service = TTSService()
        
    async def generate(
        self,
        text: str,
        voice: str = None,
        emotion: str = "auto",
        pause_before_ms: int = 0,
        pause_after_ms: int = 0,
    ) -> str:
        mode = "external-enabled" if getattr(settings, "ALLOW_EXTERNAL_TTS", False) else "local-only"
        await log_manager.broadcast(f"Synthesizing voice ({mode}, {emotion}) for text: '{text[:50]}...'", agent="VoiceAgent")
        result = await self.service.generate_voice(
            text,
            voice=voice,
            emotion=emotion,
            pause_before_ms=pause_before_ms,
            pause_after_ms=pause_after_ms,
        )
        await log_manager.broadcast("Audio synthesis complete.", agent="VoiceAgent")
        return result

    generate_voice = generate
